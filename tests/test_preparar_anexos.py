"""Paso «preparar anexos»: indexa la entrevista de ejemplo como una subida real, sin red ni BD."""

from datetime import date

import pytest

pytest.importorskip("psycopg")

from app.adapters.tools.archivos_subidos_tool_provider import _cuerpo, _descripcion  # noqa: E402
from app.domain.services.carga_documentos import es_archivo_subido, nombre_visible  # noqa: E402
from evaluacion import preparar_anexos as pa  # noqa: E402
from evaluacion.guardias import EscrituraBloqueada, GuardiaBaseDatos  # noqa: E402

TEXTO = "Don Aurelio contó que en la sequía la laguna bajó mucho."
HOY = date(2026, 12, 10)


class StoreFalso:
    def __init__(self, fuentes=()):
        self.chunks = {f: "viejo" for f in fuentes}
        self.borradas = []

    def fuentes(self, prefijo):
        return [f for f in self.chunks if f.startswith(prefijo)]

    def borrar_fuente(self, fuente):
        self.borradas.append(fuente)
        return 1 if self.chunks.pop(fuente, None) is not None else 0


class RagFalso:
    def __init__(self, store):
        self.store, self.ingestas = store, []

    def ingest_document(self, source, text, collection="documents"):
        self.ingestas.append((source, text, collection))
        self.store.chunks[source] = text
        return 2


@pytest.fixture
def archivo(tmp_path, monkeypatch):
    monkeypatch.setenv("EVAL_BASE_DESECHABLE", "1")
    ruta = tmp_path / "entrevista_ejemplo.txt"
    ruta.write_text(TEXTO, encoding="utf-8")
    return ruta


def test_ingesta_como_la_subida_real(archivo):
    store = StoreFalso()
    rag = RagFalso(store)
    r = pa.preparar(archivo, rag, store, hoy=HOY)
    fuente, texto, coleccion = rag.ingestas[0]
    assert coleccion == "documents"
    assert fuente == f"documentos/entrevista/2026-12-10-{r.sha256[:8]}-entrevista_ejemplo.txt"
    assert es_archivo_subido(fuente) and nombre_visible(fuente) == "entrevista_ejemplo.txt"
    assert texto.startswith("Archivo: entrevista_ejemplo.txt\nDescripción de quien subió el archivo: ")
    # la herramienta de archivos subidos lo lee igual que una subida real
    assert _descripcion(texto) == pa.DESCRIPCION and _cuerpo(texto) == TEXTO
    assert r.fragmentos == 2 and r.reemplazadas == []


def test_repetirlo_reemplaza_la_fuente(archivo):
    vieja = "documentos/entrevista/2026-11-01-0badc0de-entrevista_ejemplo.txt"
    otra = "documentos/entrevista/2026-11-01-12345678-otra.txt"
    store = StoreFalso([vieja, otra])
    rag = RagFalso(store)
    r1 = pa.preparar(archivo, rag, store, hoy=HOY)
    assert r1.reemplazadas == [vieja] and otra in store.chunks and vieja not in store.chunks
    r2 = pa.preparar(archivo, rag, store, hoy=HOY)  # mismo día y contenido: misma fuente, se rehace
    assert r2.fuente == r1.fuente and store.borradas.count(r1.fuente) == 1
    assert [f for f in store.chunks if f.endswith("-entrevista_ejemplo.txt")] == [r1.fuente]


def test_solo_con_base_desechable(archivo, monkeypatch):
    monkeypatch.delenv("EVAL_BASE_DESECHABLE")
    store = StoreFalso()
    with pytest.raises(pa.PreparacionInvalida, match="EVAL_BASE_DESECHABLE=1"):
        pa.preparar(archivo, RagFalso(store), store)
    assert store.chunks == {}


def test_sin_archivo_avisa_y_no_escribe(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("EVAL_BASE_DESECHABLE", "1")
    monkeypatch.setenv("EVALUACION_ANEXOS", str(tmp_path / "vacia"))
    assert pa.main([]) == 2
    assert "se omitirán" in capsys.readouterr().err


def test_la_guardia_solo_abre_document_chunks_al_preparar():
    with pytest.raises(EscrituraBloqueada):
        GuardiaBaseDatos().revisar("INSERT INTO document_chunks (source) VALUES (%s)")
    abierta = GuardiaBaseDatos(permitir_document_chunks=True)
    abierta.revisar("INSERT INTO document_chunks (source) VALUES (%s)")
    abierta.revisar("DELETE FROM document_chunks WHERE source = %s")
    for sql in ("INSERT INTO mediciones_chat (gas) VALUES (%s)", "TRUNCATE document_chunks",
                "ALTER TABLE document_chunks DROP COLUMN embedding", "DELETE FROM observaciones_grupo"):
        with pytest.raises(EscrituraBloqueada):
            abierta.revisar(sql)
    GuardiaBaseDatos().revisar("ALTER TABLE observaciones_grupo ADD COLUMN IF NOT EXISTS x TEXT")
