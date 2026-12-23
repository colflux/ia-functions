"""Guardar los fragmentos: su apartado, el modelo de su vector, sin duplicar ni reemplazar por /ingest.

Casi todo va con dobles. Las pruebas con ``postgres`` comprueban el SQL y la migración contra una
base de verdad y se saltan si no hay una:

    PRUEBAS_DATABASE_URL=postgresql://usuario:clave@127.0.0.1:5432/postgres \
        .venv/bin/python -m pytest -q tests/test_guardado_de_fragmentos.py

Tiene que ser un servidor desechable con pgvector, nunca el de producción: cada prueba crea en él una
base nueva y la borra al terminar.
"""

import os
import threading
import uuid
from unittest.mock import MagicMock

import pytest

pytest.importorskip("psycopg")
pytest.importorskip("fastapi")

import psycopg  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from psycopg.conninfo import make_conninfo  # noqa: E402

from app.adapters.tools.archivos_subidos_tool_provider import ArchivosSubidosToolProvider  # noqa: E402
from app.adapters.vectorstore.pgvector_store import PgVectorStore  # noqa: E402
from app.api import routes  # noqa: E402
from app.bootstrap import container  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import session  # noqa: E402
from app.domain.services.chunking import Apartado  # noqa: E402
from app.domain.services.rag_service import FuenteExistente, RagService  # noqa: E402
from app.scripts import cargar_diccionario  # noqa: E402

DIM = 3
TEXTO = "La turbera guarda carbono bajo el agua desde hace siglos. " * 40
OTRO = "La sabana inundable respira distinto en la época seca. " * 40


class Embeddings:
    """Vectores distintos por modelo: el mismo texto no da lo mismo en dos modelos."""

    def __init__(self, eje=0):
        self.eje, self.textos = eje, []

    def embed(self, textos, kind="passage"):
        self.textos.extend(textos)
        return [[1.0 if i == self.eje else 0.1 for i in range(DIM)] for _ in textos]


class Almacen:
    """La tabla en memoria, con lo que el servicio usa de VectorStore."""

    def __init__(self):
        self.filas = []

    def _agregar(self, fuente, chunks, embeddings, coleccion, apartados, modelo):
        self.filas += [dict(fuente=fuente, texto=c, coleccion=coleccion, vector=v, apartado=a, modelo=modelo)
                       for c, v, a in zip(chunks, embeddings, apartados, strict=True)]
        return len(chunks)

    def upsert(self, fuente, chunks, embeddings, coleccion, apartados=None, modelo=None):
        if self.fragmentos(fuente):
            return 0
        return self._agregar(fuente, chunks, embeddings, coleccion, apartados, modelo)

    def reemplazar(self, fuente, chunks, embeddings, coleccion, apartados=None, modelo=None):
        self.filas = [f for f in self.filas if f["fuente"] != fuente]
        return self._agregar(fuente, chunks, embeddings, coleccion, apartados, modelo)

    def fragmentos(self, fuente, coleccion=None):
        return [f["texto"] for f in self.filas if f["fuente"] == fuente and coleccion in (None, f["coleccion"])]


@pytest.fixture
def almacen():
    return Almacen()


@pytest.fixture
def rag(almacen):
    return RagService(Embeddings(), almacen, "modelo-a")


# --- con dobles -------------------------------------------------------------------

def test_cada_fragmento_guarda_su_apartado_y_su_modelo(rag, almacen):
    rag.ingest_document("nota.md", f"# Turberas\n\n{TEXTO}")
    rag.actualizar_fuente("https://w/p/", [Apartado("Uno", TEXTO), Apartado("Dos", OTRO)], encabezado="Wiki — P")
    assert {(f["fuente"], f["apartado"], f["modelo"]) for f in almacen.filas} == {
        ("nota.md", "Turberas", "modelo-a"), ("https://w/p/", "Uno", "modelo-a"), ("https://w/p/", "Dos", "modelo-a")}


def test_repetir_la_carga_no_agrega_ni_recalcula(rag, almacen):
    assert rag.ingest_document("nota.txt", TEXTO) == len(almacen.filas) > 1
    antes = list(almacen.filas)
    rag._embeddings.textos.clear()
    assert rag.ingest_document("nota.txt", TEXTO) == 0
    assert almacen.filas == antes and rag._embeddings.textos == []


@pytest.mark.parametrize("texto, coleccion", [(OTRO, "documents"), (TEXTO, "dictionary")])
def test_una_fuente_que_existe_con_otra_cosa_no_se_toca(rag, almacen, texto, coleccion):
    rag.ingest_document("nota.txt", TEXTO)
    antes = list(almacen.filas)
    with pytest.raises(FuenteExistente, match="nota.txt"):
        rag.ingest_document("nota.txt", texto, coleccion)
    assert almacen.filas == antes


@pytest.mark.parametrize("texto", [TEXTO, OTRO])
def test_dos_cargas_a_la_vez_no_duplican(rag, almacen, texto):
    """La otra carga termina mientras esta calcula sus vectores."""
    otra = RagService(Embeddings(), almacen, "modelo-a")
    calcular = rag._embeddings.embed

    def embed(textos, kind="passage"):
        otra.ingest_document("nota.txt", TEXTO)
        return calcular(textos, kind)

    rag._embeddings.embed = embed
    if texto == TEXTO:
        assert rag.ingest_document("nota.txt", texto) == 0
    else:
        with pytest.raises(FuenteExistente):
            rag.ingest_document("nota.txt", texto)
    assert "".join(almacen.fragmentos("nota.txt")).count("sabana") == 0


def test_ingest_responde_409_con_un_mensaje_claro(rag, almacen, rutas_falsas):
    rutas_falsas["get_rag_service"].return_value = rag
    app = FastAPI()
    app.include_router(routes.router)
    cliente = TestClient(app)
    nota = {"source": "nota.txt", "text": TEXTO}
    primera = cliente.post("/ingest", json=nota)
    assert primera.status_code == 200 and primera.json()["chunks_indexed"] == len(almacen.filas)
    antes = list(almacen.filas)
    assert cliente.post("/ingest", json=nota).json() == {"chunks_indexed": 0}
    otra = cliente.post("/ingest", json={**nota, "text": OTRO})
    assert otra.status_code == 409 and "No se cambió nada" in otra.json()["detail"]
    assert almacen.filas == antes


def test_el_container_pasa_el_modelo_configurado(monkeypatch):
    monkeypatch.setattr(container, "get_embedding_provider", MagicMock())
    monkeypatch.setattr(settings, "embedding_model", "intfloat/multilingual-e5-base")
    container.get_rag_service.cache_clear()
    try:
        assert container.get_rag_service()._modelo == "intfloat/multilingual-e5-base"
    finally:
        container.get_rag_service.cache_clear()


class Conexion:
    """Anota el SQL; ``responder`` da las filas de cada consulta."""

    def __init__(self, responder=lambda sql: []):
        self.sql, self.responder, self.rowcount = [], responder, 0

    def execute(self, sql, parametros=()):
        self.sql.append((" ".join(sql.split()), parametros))
        return MagicMock(fetchone=lambda: next(iter(self.responder(sql)), None), rowcount=5)

    def cursor(self):
        return self

    def fetchall(self):
        return []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_la_migracion_se_puede_repetir_y_no_toca_el_texto(monkeypatch, capsys):
    conn = Conexion(lambda sql: [(f"vector({DIM})",)] if "format_type" in sql else [])
    monkeypatch.setattr(session, "get_connection", lambda: conn)
    monkeypatch.setattr(session, "EMBEDDING_DIM", DIM)
    monkeypatch.setattr(settings, "embedding_model", "modelo-b")
    session.init_schema()
    cambios = [(s, p) for s, p in conn.sql if s.startswith(("ALTER", "UPDATE", "DELETE", "DROP"))]
    assert all("ADD COLUMN IF NOT EXISTS" in s or "DROP NOT NULL" in s for s, _ in cambios if s.startswith("ALTER"))
    (vaciar, parametros), = [c for c in cambios if not c[0].startswith("ALTER")]
    assert vaciar.startswith("UPDATE document_chunks SET embedding = NULL, embedding_model = NULL WHERE")
    assert "embedding_model IS DISTINCT FROM %s" in vaciar and parametros == ("modelo-b",)
    assert "5 fragmentos" in capsys.readouterr().out


def test_la_busqueda_solo_mira_vectores_del_modelo_configurado(monkeypatch):
    conn = Conexion()
    monkeypatch.setattr("app.adapters.vectorstore.pgvector_store.get_connection", lambda: conn)
    assert RagService(Embeddings(), PgVectorStore(), "modelo-b").retrieve("turbera", 4, 0.3) == []
    (sql, parametros), = conn.sql
    assert "embedding IS NOT NULL AND embedding_model = %s" in sql and parametros[1:3] == ("documents", "modelo-b")


# --- con Postgres -------------------------------------------------------------------

SERVIDOR = os.environ.get("PRUEBAS_DATABASE_URL", "")
TABLA_DE_ANTES = f"""
    CREATE TABLE document_chunks (
        id SERIAL PRIMARY KEY,
        source TEXT NOT NULL,
        content TEXT NOT NULL,
        collection TEXT NOT NULL DEFAULT 'documents',
        embedding VECTOR({DIM}) NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )"""


@pytest.fixture
def postgres(monkeypatch):
    if not SERVIDOR:
        pytest.skip("sin PRUEBAS_DATABASE_URL")
    nombre = f"pruebas_{uuid.uuid4().hex}"
    with psycopg.connect(SERVIDOR, autocommit=True) as conn:
        conn.execute(f"CREATE DATABASE {nombre}")
    monkeypatch.setattr(settings, "database_url", make_conninfo(SERVIDOR, dbname=nombre))
    monkeypatch.setattr(settings, "embedding_model", "modelo-a")
    monkeypatch.setattr(session, "EMBEDDING_DIM", DIM)
    try:
        yield PgVectorStore()
    finally:
        with psycopg.connect(SERVIDOR, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE {nombre} WITH (FORCE)")


def filas(columnas="source, content, section, embedding_model, embedding IS NULL"):
    with session.get_connection() as conn:
        return conn.execute(f"SELECT {columnas} FROM document_chunks ORDER BY id").fetchall()


def test_migrar_la_tabla_de_antes_conserva_el_texto_y_se_puede_repetir(postgres):
    with session.get_connection() as conn:
        conn.execute(TABLA_DE_ANTES)
        for i in range(70):
            conn.execute("INSERT INTO document_chunks (source, content, embedding) VALUES (%s, %s, '[1,0,0]')",
                         (f"f{i // 10}", f"texto {i}"))
    antes = filas("id, source, content, collection, created_at")
    session.init_schema()
    session.init_schema()
    assert filas("id, source, content, collection, created_at") == antes
    assert {f[2:] for f in filas()} == {(None, None, True)}  # no se supone de qué modelo eran

    rag = RagService(Embeddings(), postgres, "modelo-a")
    assert rag.retrieve("algo", 4, 0.3) == []  # sin vectores no falla
    assert rag.reindexar_pendientes() == 70
    session.init_schema()  # el siguiente arranque ya no vacía nada
    assert {f[2:] for f in filas()} == {(None, "modelo-a", False)}
    assert rag.reindexar_pendientes() == 0 and len(rag.retrieve("algo", 4, 0.3)) == 4


def test_cambiar_a_otro_modelo_de_la_misma_dimension(postgres, monkeypatch):
    session.init_schema()
    RagService(Embeddings(0), postgres, "modelo-a").ingest_document("nota.txt", TEXTO)
    textos = postgres.fragmentos("nota.txt")
    nuevo = RagService(Embeddings(1), postgres, "modelo-b")
    # Antes de migrar, con los vectores del otro modelo todavía guardados: no se comparan.
    assert nuevo.retrieve("turbera", 4, 0.0) == []

    monkeypatch.setattr(settings, "embedding_model", "modelo-b")
    session.init_schema()
    pendiente, *_ = postgres.pendientes_de_reindexar(1)
    postgres.guardar_embeddings([(pendiente[0], [0.1, 1.0, 0.1])], "modelo-b")
    a_medias = nuevo.retrieve("turbera", 10, 0.0)  # la mitad recalculada y el resto sin vector
    assert [m.content for m in a_medias] == textos[:1]
    assert nuevo.reindexar_pendientes() == len(textos) - 1
    assert sorted(m.content for m in nuevo.retrieve("turbera", 50, 0.9)) == sorted(textos)
    assert postgres.fragmentos("nota.txt") == textos and {f[3] for f in filas()} == {"modelo-b"}


def test_cambiar_de_dimension_sigue_funcionando(postgres, monkeypatch):
    session.init_schema()
    RagService(Embeddings(), postgres, "modelo-a").ingest_document("nota.txt", TEXTO)
    monkeypatch.setattr(session, "EMBEDDING_DIM", DIM + 1)
    monkeypatch.setattr(settings, "embedding_model", "modelo-b")
    session.init_schema()
    assert {f[3:] for f in filas()} <= {("modelo-a", True), (None, True)}
    vectores = MagicMock(embed=lambda textos, kind="passage": [[1.0] * (DIM + 1) for _ in textos])
    rag = RagService(vectores, postgres, "modelo-b")
    assert rag.retrieve("x", 4, 0.0) == [] and rag.reindexar_pendientes() == len(filas())
    assert {f[3:] for f in filas()} == {("modelo-b", False)}


def test_guardar_reemplazar_y_no_duplicar_en_la_base(postgres):
    session.init_schema()
    rag = RagService(Embeddings(), postgres, "modelo-a")
    rag.ingest_document("nota.md", f"# Turberas\n\n{TEXTO}")
    antes = filas()
    assert {f[2:4] for f in antes} == {("Turberas", "modelo-a")}
    assert rag.ingest_document("nota.md", f"# Turberas\n\n{TEXTO}") == 0
    with pytest.raises(FuenteExistente):
        rag.ingest_document("nota.md", OTRO)
    assert postgres.upsert("nota.md", ["x"], [[1.0, 0.0, 0.0]], "documents") == 0
    assert filas() == antes

    pagina = [Apartado("Uno", TEXTO), Apartado("Dos", OTRO)]
    assert rag.actualizar_fuente("https://w/p/", pagina, encabezado="Wiki") > 2
    assert rag.actualizar_fuente("https://w/p/", pagina, encabezado="Wiki") is None
    assert rag.actualizar_fuente("https://w/p/", pagina[1:], encabezado="Wiki") > 0
    assert {f[2] for f in filas() if f[0] == "https://w/p/"} == {"Dos"}


def test_dos_cargas_simultaneas_en_la_base(postgres):
    session.init_schema()
    barrera, resultados = threading.Barrier(4), []

    def cargar():
        barrera.wait()
        resultados.append(postgres.upsert("nota.txt", ["a", "b"], [[1.0, 0.0, 0.0]] * 2, "documents", ["", ""], "modelo-a"))

    hilos = [threading.Thread(target=cargar) for _ in range(4)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    assert sorted(resultados) == [0, 0, 0, 2] and postgres.fragmentos("nota.txt") == ["a", "b"]


def test_archivos_subidos_busqueda_exacta_lectura_y_lista(postgres):
    session.init_schema()
    rag = RagService(Embeddings(), postgres, "modelo-a")
    datos = [f"2024-05-{i % 28 + 1:02d}\tCO2\t{i}.5" for i in range(2000)]
    cabecera = "Archivo: {0}\nDescripción de quien subió el archivo: {1}\n\n"
    rag.ingest_document("documentos/datos/2026-12-01-aaaaaaaa-flujos.csv",
                        cabecera.format("flujos.csv", "flujos de mayo") + "fecha\tgas\tvalor\n" + "\n".join(datos))
    entrevista = "\n\n".join(f"Respuesta {i}. " + TEXTO[:600] for i in range(40))
    rag.ingest_document("documentos/entrevista/2026-12-02-bbbbbbbb-entrevista.txt",
                        cabecera.format("entrevista.txt", "charla con doña Ana") + entrevista)
    herramienta = ArchivosSubidosToolProvider(postgres)

    def consultar(**argumentos):
        return herramienta.call_tool("consultar_archivos_subidos", argumentos)

    lista = consultar()["archivos"]
    assert [(a["archivo"], a["descripcion"]) for a in lista] == [
        ("entrevista.txt", "charla con doña Ana"), ("flujos.csv", "flujos de mayo")]
    exacta = consultar(terminos=["2024-05-03", "CO2"])["archivos"]
    esperadas = [f for f in datos if f.startswith("2024-05-03")]
    assert [a["archivo"] for a in exacta] == ["flujos.csv"]
    assert exacta[0]["filas_encontradas"] == len(esperadas) and exacta[0]["filas"] == esperadas[:40]
    # El salto inicial es del primer fragmento, que solo trae lo que se dijo del archivo al subirlo.
    assert consultar(archivo="flujos")["contenido"].startswith("\nfecha\tgas\tvalor\n2024-05-01\tCO2\t0.5\n")
    # Un archivo de más de 12 fragmentos se lee desde el comienzo.
    assert consultar(archivo="entrevista")["contenido"].startswith("Respuesta 0.")


def test_cargar_el_diccionario_anota_termino_y_modelo(postgres, monkeypatch, capsys):
    session.init_schema()
    terminos = [("diccionario-01 Olor a huevo podrido", "Observación de campo: Olor a huevo podrido."),
                ("diccionario-02 Suelo rojo", "Observación de campo: Suelo rojo.")]
    monkeypatch.setattr(cargar_diccionario, "leer", lambda ruta: terminos)
    monkeypatch.setattr(cargar_diccionario, "get_embedding_provider", Embeddings)
    monkeypatch.setattr("sys.argv", ["cargar_diccionario", "d.xlsx", "--aplicar"])
    cargar_diccionario.main()
    cargar_diccionario.main()
    assert filas() == [(*terminos[0], "Olor a huevo podrido", "modelo-a", False),
                       (*terminos[1], "Suelo rojo", "modelo-a", False)]
