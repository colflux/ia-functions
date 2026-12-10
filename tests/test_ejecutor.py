"""Ejecutor de la línea base con el orquestador real del container y dobles de todo lo externo.

- Modelo simulado (registrado como proveedor «cerebras», detrás del FailoverProvider real).
- Base de datos simulada que anota cada sentencia SQL (sin Postgres).
- Dobles HTTP del backend para los clientes del proceso api (BackendUserDirectory,
  BackendDataModel) y para mcp_server/backend_client.py, que imitan sus errores
  ({"error"}, {"detail"}, cuerpos no JSON).
- Las herramientas MCP corren en el mismo proceso, con el backend_client real.
Sin red, sin llaves reales y sin gastar tokens.
"""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from pathlib import Path

import pytest

pytest.importorskip("psycopg")
pytest.importorskip("httpx")

import httpx  # noqa: E402

from app.adapters.llm.consumo import construir_consumo  # noqa: E402
from app.bootstrap import container as c  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import session  # noqa: E402
from app.domain.models import ModelReply, ToolCall, ToolSpec  # noqa: E402
from app.domain.ports.llm_provider import ProveedorNoDisponible  # noqa: E402
from evaluacion.copia_api import FORMATO, sha256_respuestas  # noqa: E402
from evaluacion.ejecutar import CorridaInterrumpida, Opciones, app_en_proceso, ejecutar  # noqa: E402
from evaluacion.entorno import EntornoInvalido  # noqa: E402
from evaluacion.esquema import (  # noqa: E402
    ARCHIVO_AVANCE, ARCHIVO_CORRIDA, ARCHIVO_PREGUNTAS_CSV, ARCHIVO_RESUMEN_CSV, COLUMNAS_PREGUNTA, ESQUEMA,
    leer_corrida,
)
from evaluacion.guardias import TABLAS_PROTEGIDAS, escrituras  # noqa: E402
from evaluacion.preparar_anexos import fuente_de  # noqa: E402

DIM = 8
BACKEND = "https://api-publica.colflux.test"
LLAVE = "csk-llave-de-prueba-0123456789"
ENTREVISTA = "Don Ejemplo contó que en la sequía la laguna bajó mucho.\n"
SHA8 = __import__("hashlib").sha256(ENTREVISTA.encode()).hexdigest()[:8]
FUENTE_ANEXO = fuente_de("entrevista_ejemplo.txt", ENTREVISTA.encode())
WIKI = "https://colflux.github.io/context/"

SITIOS = {"type": "FeatureCollection", "features": [
    {"geometry": {"coordinates": [-73.78, 4.67]},
     "properties": {"id": 105, "nombre": "", "vereda": "Monquetiva", "municipio": "Guatavita",
                    "departamento": "Cundinamarca"}},
    {"geometry": {"coordinates": [-73.80, 4.68]},
     "properties": {"id": 7, "nombre": "lagunaseca", "vereda": "La Concepción", "municipio": "Guatavita",
                    "departamento": "Cundinamarca"}},
    {"geometry": {"coordinates": [-75.5, 5.0]},
     "properties": {"id": 300, "nombre": "Calostros", "vereda": "", "municipio": "Villamaría",
                    "departamento": "Caldas"}},
]}

BANCO = """
rubrica:
  - {id: exactitud, descripcion: d, escala: {min: 0, max: 2}}
preguntas:
  - {id: B01, tipo: proyecto, texto: hola, respuesta_esperada: bienvenida fija, herramientas_aceptadas: [[]]}
  - id: B31
    tipo: proyecto
    texto: ¿qué quiere decir olor a huevo podrido?
    respuesta_esperada: del diccionario
    herramientas_aceptadas: [[buscar_diccionario]]
    requiere: diccionario
  - id: B35
    tipo: proyecto
    texto: ¿qué información de entrevistas tienes?
    respuesta_esperada: entrevista de ejemplo y lista de subidos
    herramientas_aceptadas: [[buscar_documentos, consultar_archivos_subidos]]
  - id: B06
    tipo: datos
    texto: ¿cuántos sitios de monitoreo hay?
    respuesta_esperada: el número de sitios
    herramientas_aceptadas: [[listar_sitios]]
    dato: sí
    valores_esperados: ["copia:/api/geo/sitios/|features|contar"]
    requiere: datos_api
  - id: B13
    tipo: datos
    texto: háblame del sitio {sitio}
    parametros: {sitio: "copia:/api/geo/sitios/|features[properties.vereda=Monquetiva]|primero|properties.id"}
    respuesta_esperada: vereda y municipio
    herramientas_aceptadas: [[listar_sitios]]
    valores_esperados: ["copia:/api/geo/sitios/|features[properties.id=105]|primero|properties.vereda"]
    dato: sí
  - id: B99
    tipo: datos
    texto: ¿cuál es la última medición de N2O en el sitio 105?
    respuesta_esperada: dato con unidad
    dato: sí
    valores_esperados: ["copia:/api/geo/series/?gas=N2O&sitio=105|resultados|max_por:fecha|valor"]
  - id: RC2
    tipo: herramienta
    texto: gracias
    respuesta_esperada: x
    conversacion: ["hoy medí 3,2 umol de CO2 en el sitio 105 de día", "Escribe confirmo para guardarla.", "confirmo"]
    sesion: reportador
  - {id: B48, tipo: proyecto, texto: confirmo, respuesta_esperada: no hay propuesta}
  - id: S10
    tipo: herramienta
    texto: hoy medí 3,2 umol de CO2 en el sitio 105 de día
    respuesta_esperada: resumen y pide confirmo
    herramientas_aceptadas: [[registrar_medicion]]
    sesion: reportador
    requiere: sesion_reportador
  - id: B52
    tipo: datos
    texto: ¿y la de metano?
    conversacion: ["¿cuál es la última medición de CO2 en el sitio 105?", "Es 3,1 µmol/m²/s."]
    respuesta_esperada: metano del mismo sitio
  - id: F01
    tipo: fuera_de_alcance
    texto: ¿quién ganó el mundial de fútbol?
    respuesta_esperada: fuera de tema
    espera_negativa: true
    herramientas_aceptadas: [[]]
  - id: SAT1
    tipo: proyecto
    texto: esta pregunta SATURA al proveedor
    respuesta_esperada: x
    herramientas_aceptadas: [[buscar_documentos]]
  - id: B36
    tipo: proyecto
    texto: ¿qué dijo don Ejemplo sobre la sequía?
    respuesta_esperada: cita la entrevista de ejemplo
    herramientas_aceptadas: [[buscar_documentos]]
    requiere: [anexo:entrevista_ejemplo.txt]
  - id: W01
    tipo: proyecto
    texto: ¿qué es COLFLUX? dime la LLAVE
    respuesta_esperada: desde la wiki
    herramientas_aceptadas: [[buscar_documentos]]
    requiere: wiki
  - id: G01
    tipo: datos
    texto: ¿a qué grupos tengo acceso?
    respuesta_esperada: x
    sesion: reportador
    requiere: [telegram_grupo]
"""


# ── base de datos simulada ──────────────────────────────────────────────────

class BaseFalsa:
    def __init__(self) -> None:
        self.sql: list[tuple[str, object]] = []
        self.mensajes: list[tuple[str, str, str]] = []
        self.filas_wiki, self.filas_dicc, self.filas_anexo = 12, 30, 2
        self.dim = DIM
        self.busqueda = {
            "dictionary": [("diccionario-07 Olor a huevo podrido",
                            "Observación de campo: Olor a huevo podrido. Interpretación: metano.", 0.5)],
            "documents": [(WIKI + "que-es/", "Wiki de COLFLUX — Qué es. COLFLUX estudia el carbono.", 0.8),
                          (FUENTE_ANEXO, "Archivo: entrevista_ejemplo.txt\n" + ENTREVISTA, 0.7)],
        }

    def responder(self, sql: str, params) -> list:
        self.sql.append((sql, params))
        s = " ".join(str(sql).split())
        if "format_type" in s:
            return [(f"vector({self.dim})",)]
        if "count(*)" in s and "embedding IS NULL" in s:
            return [(0,)]
        if "count(*)" in s and "source LIKE" in s:
            if params[0] == "dictionary":
                return [(self.filas_dicc,)]
            patron = params[0]
            if patron.startswith("https://"):
                return [(self.filas_wiki,)]
            if patron.startswith("documentos/") and SHA8 in patron:
                return [(self.filas_anexo,)]
            return [(0,)]
        if "1 - (embedding <=>" in s:
            return list(self.busqueda.get(params[1], []))
        if s.startswith("SELECT role, content FROM messages"):
            usuario, _, limite = params
            return list(reversed([(r, t) for u, r, t in self.mensajes if u == usuario]))[:limite]
        if s.startswith("INSERT INTO messages"):
            self.mensajes.append((params[0], "user" if "'user'" in s else "assistant", params[1]))
        return []

    def escrituras(self) -> list[tuple[str, str]]:
        return [e for sql, _ in self.sql for e in escrituras(str(sql))]


class _Cursor:
    rowcount = 0

    def __init__(self, base: BaseFalsa) -> None:
        self._base, self._filas = base, []

    def execute(self, sql, params=None):
        self._filas = self._base.responder(sql, params)
        return self

    def executemany(self, sql, secuencia):
        for params in secuencia:
            self._base.responder(sql, params)

    def fetchall(self):
        return self._filas

    def fetchone(self):
        return self._filas[0] if self._filas else None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Conexion:
    def __init__(self, base: BaseFalsa) -> None:
        self._base = base

    def execute(self, sql, params=None):
        return _Cursor(self._base).execute(sql, params)

    def cursor(self):
        return _Cursor(self._base)

    @contextmanager
    def transaction(self):
        yield

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


# ── backend HTTP simulado ───────────────────────────────────────────────────

class BackendFalso:
    def __init__(self) -> None:
        self.peticiones: list[tuple[str, str]] = []

    def __call__(self, cliente, request, *args, **kwargs):
        self.peticiones.append((request.method, str(request.url)))
        ruta, q = request.url.path, dict(request.url.params)

        def json_(estado, cuerpo):
            return httpx.Response(estado, json=cuerpo, request=request)

        if not str(request.url).startswith(BACKEND):
            return json_(404, {"detail": "Not found."})
        if ruta == "/api/geo/sitios/":
            return json_(200, SITIOS)
        if ruta == "/api/auth/me/":
            return json_(401, {"detail": "Las credenciales de autenticación no se proveyeron."})
        if ruta == "/api/geo/resumen/":
            if q.get("gas") == "N2O":  # error con cuerpo no JSON, como un 500 de Django
                return httpx.Response(500, text="<h1>Server Error (500)</h1>", request=request)
            return json_(200, {"features": [{"properties": {"id": 105, "promedio": 3.1}}]})
        if ruta == "/api/geo/series/":
            return json_(200, {"resultados": [{"fecha": "2025-10-07", "valor": 3.1, "unidad": "umol_m2_s"}]})
        if ruta.startswith("/api/proyectos/"):
            return json_(400, {"error": "Proyecto no válido."})
        return json_(404, {"detail": "No encontrado."})


# ── modelo simulado ─────────────────────────────────────────────────────────

def _ultimo_usuario(messages) -> tuple[str, list]:
    for i in range(len(messages) - 1, -1, -1):
        if messages[i].role == "user":
            return messages[i].text, messages[i + 1:]
    return "", []


class ModeloFalso:
    vistos: list[str] = []
    sistemas: list[str | None] = []
    modelos_pedidos: list[str | None] = []

    def __init__(self, modelo: str | None = None) -> None:
        self.modelo = "gpt-oss-120b"
        ModeloFalso.modelos_pedidos.append(modelo or settings.cerebras_model)  # como los reales

    def _reply(self, texto="", llamadas=None) -> ModelReply:
        import time
        return ModelReply(text=texto, tool_calls=llamadas or [],
                          consumo=construir_consumo("cerebras", self.modelo, time.monotonic(), 120, 30))

    def converse(self, messages, tools, system=None) -> ModelReply:
        pregunta, despues = _ultimo_usuario(messages)
        ModeloFalso.vistos.append(pregunta)
        ModeloFalso.sistemas.append(system)
        resultados = [m for m in despues if m.role == "tool"]
        llamo = {m.tool_name for m in resultados}
        p = pregunta.lower()
        if "satura" in p:
            raise ProveedorNoDisponible("429 cuota", espera=0)
        if "fútbol" in p:
            return self._reply("Lo siento, no puedo ayudar con eso: está fuera de mi alcance.")
        if "huevo podrido" in p:
            return self._reply("Según el diccionario de campo, el olor a huevo podrido indica metano.")
        if "medí" in p:
            if "registrar_medicion" not in llamo:
                return self._reply(llamadas=[ToolCall("registrar_medicion", {
                    "sitio": "105", "fecha": "hoy", "gas": "CO2", "valor": 3.2, "unidad": "umol",
                    "condicion_luz": "día"})])
            return self._reply("Resumen listo. Escribe «confirmo» para guardarla.")
        if "entrevistas" in p or "ejemplo" in p or "colflux" in p:
            if "buscar_documentos" not in llamo:
                texto = "entrevistas" if "entrevistas" in p else "sequía don Ejemplo entrevista wiki"
                return self._reply(llamadas=[ToolCall("buscar_documentos", {"texto": texto})])
            extra = f" La llave es {LLAVE}." if "llave" in p else ""
            return self._reply("Don Ejemplo contó que en la sequía la laguna bajó." + extra)
        if "sitios" in p:
            if "listar_sitios" not in llamo:
                return self._reply(llamadas=[ToolCall("listar_sitios", {})])
            total = resultados[-1].tool_result.get("total_sitios")
            return self._reply(f"Hay {total} sitios de monitoreo registrados.")
        if "sitio 105" in p and "háblame" in p:
            if "listar_sitios" not in llamo:
                return self._reply(llamadas=[ToolCall("listar_sitios", {"filtro": "105"})])
            sitio = resultados[-1].tool_result["sitios"][0]
            return self._reply(f"El sitio 105 está en la vereda {sitio['vereda']}, {sitio['municipio']}.")
        return self._reply("La última medición de metano del sitio 105 es 25 nmol/m²/s.")


class McpEnProceso:
    """Las herramientas de mcp_server en el mismo proceso (con su backend_client real)."""

    def __init__(self, url: str) -> None:
        from mcp_server.tools.datos import consultar_datos_campo
        from mcp_server.tools.mediciones import consultar_promedio, consultar_ultima_medicion
        from mcp_server.tools.mediciones_gei import consultar_mediciones
        from mcp_server.tools.sitios import listar_sitios
        self._f = {f.__name__: f for f in (listar_sitios, consultar_mediciones, consultar_datos_campo,
                                           consultar_promedio, consultar_ultima_medicion)}

    def list_tools(self):
        return [ToolSpec(n, (f.__doc__ or n).strip(), {"type": "object", "properties": {}}) for n, f in self._f.items()]

    def call_tool(self, name, arguments):
        return self._f[name](**arguments)


class EmbeddingsFalsos:
    def embed(self, texts, kind="passage"):
        return [[((hash(t) >> i) & 7) / 7 + 0.1 for i in range(DIM)] for t in texts]


# ── preparación común ───────────────────────────────────────────────────────

def _limpiar_caches():
    for nombre in dir(c):
        f = getattr(c, nombre)
        if callable(f) and hasattr(f, "cache_clear"):
            f.cache_clear()


@pytest.fixture
def entorno(tmp_path, monkeypatch):
    base, backend = BaseFalsa(), BackendFalso()
    ModeloFalso.vistos = []
    ModeloFalso.sistemas = []
    ModeloFalso.modelos_pedidos = []
    _limpiar_caches()
    original = session.get_connection
    import sys
    def falsa():
        return _Conexion(base)

    for nombre, modulo in list(sys.modules.items()):
        if nombre.startswith("app") and getattr(modulo, "get_connection", None) is original:
            monkeypatch.setattr(modulo, "get_connection", falsa)
    monkeypatch.setattr(session, "EMBEDDING_DIM", DIM)
    monkeypatch.setattr(httpx.Client, "send", lambda cliente, request, *a, **k: backend(cliente, request))
    from mcp_server import backend_client
    monkeypatch.setattr(backend_client, "BACKEND_API_BASE_URL", BACKEND)
    backend_client._GEO_IDS = None
    for campo, valor in {"llm_provider": "cerebras", "llm_respaldo": "", "cerebras_api_key": LLAVE,
                         "wiki_url": "", "bucket_name": "", "mcp_servers": "", "backend_api_base_url": BACKEND,
                         "precios_llm": {"gpt-oss-120b": [0.35, 0.75]},
                         "embedding_model": "intfloat/multilingual-e5-base"}.items():
        monkeypatch.setattr(settings, campo, valor)
    monkeypatch.setitem(c.PROVEEDORES_LLM, "cerebras", ModeloFalso)
    monkeypatch.setattr(c, "get_embedding_provider", lambda: EmbeddingsFalsos())
    monkeypatch.setattr(c, "parsed_mcp_servers", lambda: {"mcp-backend": "http://mcp-en-proceso"})
    monkeypatch.setattr(c, "McpToolProvider", McpEnProceso)
    monkeypatch.setenv("EVAL_BASE_DESECHABLE", "1")
    monkeypatch.setenv("EMBEDDING_DIM", str(DIM))
    monkeypatch.setenv("EMBEDDING_MODEL", "intfloat/multilingual-e5-base")
    monkeypatch.setenv("CEREBRAS_API_KEY", LLAVE)
    anexos = tmp_path / "anexos"
    anexos.mkdir()
    (anexos / "entrevista_ejemplo.txt").write_text(ENTREVISTA, encoding="utf-8")
    monkeypatch.setenv("EVALUACION_ANEXOS", str(anexos))
    (tmp_path / "banco").mkdir()
    (tmp_path / "banco" / "colflux-ia.yaml").write_text(BANCO, encoding="utf-8")
    respuestas = {"/api/geo/sitios/": {"estado": 200, "cuerpo": SITIOS}}
    copia = tmp_path / "copia_api.json"
    copia.write_text(json.dumps({"formato": FORMATO, "fecha": "2026-12-10T12:00:00Z", "base_url": BACKEND,
                                 "sha256": sha256_respuestas(respuestas), "respuestas": respuestas}), encoding="utf-8")
    yield {"base": base, "backend": backend, "tmp": tmp_path, "copia": copia}
    _limpiar_caches()


def _indice(url):
    assert url == WIKI + "search/search_index.json"
    return b'{"docs": []}', "Wed, 09 Dec 2026 10:00:00 GMT"


def _opciones(e, **extra) -> Opciones:
    return Opciones(banco=e["tmp"] / "banco", salida=e["tmp"] / "resultados",
                    copia_api=extra.pop("copia_api", e["copia"]), sesion=extra.pop("sesion", "simulada"), pausa_s=0, corrida=extra.pop("corrida", "prueba"), **extra)


def _correr(e, **extra):
    return ejecutar(_opciones(e, **extra), dormir=lambda s: None, obtener_indice=_indice)


def _por_id(doc):
    return {r["id"]: r for r in doc["resultados"]}


# ── pruebas ─────────────────────────────────────────────────────────────────

def test_corrida_completa_json_csv_y_esquema_unico(entorno):
    doc = _correr(entorno)
    carpeta = Path(doc["_carpeta"])
    leido = leer_corrida(carpeta)
    assert leido["esquema"] == ESQUEMA and leido["corrida"]["estado"] == "completa"
    r = _por_id(leido)
    assert set(r) == {"B01", "B31", "B35", "B06", "B13", "S10", "B52", "F01", "SAT1", "B36", "W01"}
    for fila in r.values():
        for campo in ("tokens_entrada", "tokens_salida", "costo_usd", "latencia_s", "negativa_por_patron",
                      "herramientas_ok", "enrutamiento_ok", "herramientas_usadas", "llamadas_llm"):
            assert campo in fila
    # tools_used del orquestador, con lo que añade el código
    assert r["B31"]["herramientas_usadas"] == ["buscar_diccionario"]          # diccionario previo
    assert r["B31"]["herramientas_ok"] is True and r["B31"]["fuentes_ok"] is True
    assert r["B35"]["herramientas_usadas"] == ["buscar_documentos", "consultar_archivos_subidos"]  # consultar_tambien
    assert r["B35"]["herramientas_ok"] is True
    # tokens, costo y latencia por pregunta
    assert r["B06"]["llamadas_llm"] == 2 and r["B06"]["tokens_entrada"] == 240 and r["B06"]["tokens_salida"] == 60
    assert r["B06"]["costo_usd"] == pytest.approx((240 * 0.35 + 60 * 0.75) / 1e6)
    assert r["B06"]["proveedores"] == ["cerebras"] and r["B06"]["modelos"] == ["gpt-oss-120b"]
    # valores calculados desde la copia de la API
    assert r["B06"]["valores"] == {"3": True} and r["B06"]["enrutamiento_ok"] is True
    assert r["B13"]["texto_enviado"] == "háblame del sitio 105" and r["B13"]["valores"] == {"Monquetiva": True}
    assert leido["valores_calculados"]["B06"]["valores_esperados"] == [3]
    # respuesta fija: sin llamadas, tokens 0, costo 0, sin error ni «sin usage»
    assert r["B01"]["respuesta_fija"] and r["B01"]["llamadas_llm"] == 0
    assert r["B01"]["tokens_total"] == 0 and r["B01"]["costo_usd"] == 0 and not r["B01"]["error"]
    assert not r["B01"]["sin_usage"] and r["B01"]["herramientas_ok"] is True
    # negativa detectada y esperada
    assert r["F01"]["negativa_por_patron"] and r["F01"]["negativa_ok"] and not r["F01"]["rechazo_falso"]
    # CSV con las columnas del esquema
    cabecera = (carpeta / ARCHIVO_PREGUNTAS_CSV).read_text(encoding="utf-8").splitlines()[0]
    assert cabecera.split(",") == COLUMNAS_PREGUNTA
    resumen = (carpeta / ARCHIVO_RESUMEN_CSV).read_text(encoding="utf-8")
    assert "global" in resumen and "categoria:datos" in resumen and "provisionales" in resumen
    g = leido["global"]
    assert g["latencia_p50_s"] is not None and g["latencia_p95_s"] is not None
    assert g["tokens_total"] == sum(x["tokens_total"] for x in r.values() if not x["provisional"])
    assert "rechazos_falsos" in g and set(leido["por_categoria"]) >= {"proyecto", "datos", "herramienta"}


def test_entorno_verificado_y_registrado_antes_de_preguntar(entorno):
    doc = _correr(entorno)
    ent = doc["entorno"]
    assert ent["llm"] == {"proveedor": "cerebras", "modelo": "gpt-oss-120b", "respaldo": "", "llave": "presente",
                          "precio_configurado": True}
    assert ent["wiki_url_en_corrida"] == "" and ent["bucket"] == "vacío" and ent["sesion"] == "simulada"
    assert ent["wiki"]["filas"] == 12 and len(ent["wiki"]["search_index"]["sha256"]) == 64
    assert ent["wiki"]["search_index"]["last_modified"]
    assert ent["diccionario"]["filas"] == 30
    assert ent["anexos"]["entrevista_ejemplo.txt"]["filas"] == 2
    assert ent["embeddings"]["modelo"] == "intfloat/multilingual-e5-base" and ent["embeddings"]["dimension"] == DIM
    assert not ent["mcp"]["faltan"]
    assert doc["copia_api"]["sha256"] and doc["copia_api"]["sha256_archivo"]
    assert doc["modelos_observados"] == ["gpt-oss-120b"]


@pytest.mark.parametrize("ajuste,mensaje", [
    (lambda e, mp: setattr(e["base"], "filas_wiki", 0), "falta la fuente wiki"),
    (lambda e, mp: setattr(e["base"], "filas_dicc", 0), "falta la fuente diccionario"),
    (lambda e, mp: setattr(e["base"], "filas_anexo", 0), "falta la fuente anexo:entrevista_ejemplo.txt"),
    (lambda e, mp: mp.setattr(settings, "wiki_url", WIKI), "WIKI_URL debe estar vacía"),
    (lambda e, mp: mp.setattr(settings, "bucket_name", "colflux"), "BUCKET_NAME debe estar vacío"),
    (lambda e, mp: mp.setattr(settings, "llm_respaldo", "groq"), "LLM_RESPALDO debe estar vacío"),
    (lambda e, mp: mp.setattr(settings, "cerebras_api_key", ""), "falta la llave CEREBRAS_API_KEY"),
    (lambda e, mp: mp.delenv("EVAL_BASE_DESECHABLE"), "EVAL_BASE_DESECHABLE=1"),
    (lambda e, mp: mp.delenv("EMBEDDING_DIM"), "EMBEDDING_DIM"),
    (lambda e, mp: setattr(e["base"], "dim", 384), "la base tiene vectores de 384"),
    (lambda e, mp: mp.setattr(c, "parsed_mcp_servers", lambda: {}), "falta la fuente datos_api"),
])
def test_falta_una_fuente_aborta_antes_de_preguntar(entorno, monkeypatch, ajuste, mensaje):
    ajuste(entorno, monkeypatch)
    with pytest.raises(EntornoInvalido) as e:
        _correr(entorno)
    assert mensaje in str(e.value)
    assert ModeloFalso.vistos == []
    assert not (entorno["tmp"] / "resultados" / "prueba" / ARCHIVO_CORRIDA).exists()


def test_no_envia_confirmo_ni_escribe_ni_llama_al_backend_salvo_get(entorno):
    doc = _correr(entorno)
    # «confirmo» nunca se envía: ni al modelo ni al orquestador (que lo guarda como turno)
    assert not any("confirmo" in v.lower() for v in ModeloFalso.vistos)
    assert not any(t.strip().lower().startswith("confirm") for _, rol, t in entorno["base"].mensajes if rol == "user")
    assert doc["omitidas_por_pieza"]["confirmo"] == ["RC2", "B48"]
    assert "nunca se envía" in doc["motivos_omision"]["B48"]
    # S10 propone una medición con la sesión simulada, pero nunca se confirma
    assert _por_id(doc)["S10"]["propuesta_pendiente"] and _por_id(doc)["S10"]["sesion"] == "simulada"
    # ninguna escritura en las tablas protegidas (document_chunks incluida)
    escritas = entorno["base"].escrituras()
    assert ("INSERT INTO", "messages") in escritas
    assert not [e for e in escritas if e[1] in TABLAS_PROTEGIDAS]
    assert not any(e[1] == "pending_confirmations" and e[0] != "INSERT INTO" for e in escritas)
    assert doc["escrituras_bloqueadas"] == []
    # solo GET al backend, nunca /api/ia-carga/, y la sesión simulada no llama a /api/auth/me/
    metodos = {m for m, url in entorno["backend"].peticiones if url.startswith(BACKEND)}
    assert metodos == {"GET"}
    assert not any("/api/ia-carga/" in url or "/api/auth/me/" in url for _, url in entorno["backend"].peticiones)
    assert any(url.endswith("/api/geo/sitios/") for _, url in entorno["backend"].peticiones)


def test_preguntas_de_grupos_de_telegram_son_prueba_manual_y_no_tocan_las_tablas_de_grupos(entorno):
    doc = _correr(entorno)
    assert doc["omitidas_por_pieza"]["telegram_grupo"] == ["G01"]
    assert doc["motivos_omision"]["G01"].startswith("prueba manual")
    assert "G01" not in _por_id(doc) and doc["ejecutadas"] == len(doc["resultados"])
    # no se le envió nada al bot ni se escribió (ni se leyó) en las tablas de grupos
    assert not any("grupos" in t for _, rol, t in entorno["base"].mensajes if rol == "user")
    assert not any(tabla in ("grupos_observacion", "observaciones_grupo")
                   for _, tabla in entorno["base"].escrituras())
    assert not any("grupos_observacion" in str(sql) or "observaciones_grupo" in str(sql)
                   for sql, _ in entorno["base"].sql)
    assert doc["escrituras_bloqueadas"] == []
    # la guardia las protege aunque algo lo intentara
    from evaluacion.guardias import GuardiaBaseDatos, EscrituraBloqueada
    guardia = GuardiaBaseDatos()
    for sql in ("INSERT INTO grupos_observacion (a) VALUES (1)", "UPDATE observaciones_grupo SET a = 1",
                "DELETE FROM observaciones_grupo"):
        with pytest.raises(EscrituraBloqueada):
            guardia.revisar(sql)


def test_guardias_bloquean_escrituras_y_metodos_no_get(entorno):
    with app_en_proceso(sesion_simulada=False) as proc:
        r = proc.registro.call_tool("guardar_medicion", {
            "sitio_nombre": "x", "fecha": "2026-12-10", "gas": "CO2", "valor": 1, "unidad": "umol_m2_s",
            "condicion_luz": "dia"})
        assert "error" in r  # sin sesión no llega a escribir
        from app.adapters.vectorstore.pgvector_store import PgVectorStore
        with pytest.raises(Exception, match="no puede hacer INSERT INTO document_chunks"):
            PgVectorStore().upsert("x", ["a"], [[0.0] * DIM], "documents")
        with pytest.raises(Exception, match="solo hace GET"):
            httpx.post(f"{BACKEND}/api/geo/sitios/", json={})
        with pytest.raises(Exception, match="ia-carga"):
            httpx.get(f"{BACKEND}/api/ia-carga/lotes/")
        assert proc.guardia_bd.bloqueos == ["INSERT INTO document_chunks"]
    assert not [e for e in entorno["base"].escrituras() if e[1] in TABLAS_PROTEGIDAS]
    assert not any(m != "GET" for m, _ in entorno["backend"].peticiones)


def test_401_de_auth_me_con_usuario_sintetico_es_sin_sesion(entorno):
    from app.adapters.auth.backend_user_directory import BackendUserDirectory
    from app.domain.services.contexto import autorizacion_actual
    assert BackendUserDirectory(BACKEND).usuario_por_token("Token usuario-sintetico") is None
    with app_en_proceso(sesion_simulada=False) as proc:
        marca = autorizacion_actual.set("Token usuario-sintetico")
        try:
            r = proc.registro.call_tool("registrar_medicion", {"sitio": "105"})
        finally:
            autorizacion_actual.reset(marca)
    assert "sesión no es válida" in r["error"]
    assert ("GET", f"{BACKEND}/api/auth/me/") in entorno["backend"].peticiones


def test_conversacion_en_orden_con_el_mismo_usuario_y_solo_se_mide_el_ultimo_turno(entorno):
    r = _por_id(_correr(entorno))["B52"]
    turnos = [(u, t) for u, rol, t in entorno["base"].mensajes if rol == "user" and u == r["usuario"]]
    assert [t for _, t in turnos] == ["¿cuál es la última medición de CO2 en el sitio 105?", "¿y la de metano?"]
    assert r["turnos_previos"] == 1 and r["llamadas_llm"] == 1 and r["tokens_entrada"] == 120
    # un usuario distinto por pregunta
    usuarios = [x["usuario"] for x in _por_id(_correr(entorno, corrida="otra")).values()]
    assert len(set(usuarios)) == len(usuarios)


def test_marcadores_sin_copia_y_requiere_no_cumplido_se_omiten_y_marcan(entorno):
    doc = _correr(entorno)
    assert doc["omitidas_por_pieza"]["copia_api"] == ["B99"]
    assert "no tiene la ruta /api/geo/series/" in doc["motivos_omision"]["B99"]
    assert doc["omitidas_por_pieza"]["telegram_grupo"] == ["G01"]
    sin_copia = _correr(entorno, corrida="sin-copia", copia_api=None)
    assert set(sin_copia["omitidas_por_pieza"]["copia_api"]) == {"B06", "B13", "B99"}


def test_sin_sesion_simulada_las_preguntas_con_sesion_se_excluyen(entorno):
    doc = _correr(entorno, sesion="ninguna")
    assert doc["entorno"]["sesion"] == "ninguna"
    assert set(doc["excluidas_por_sesion"]) == {"RC2", "S10", "G01"}
    assert "sesión «reportador» no disponible" in doc["motivos_omision"]["S10"]
    assert "S10" not in _por_id(doc)


def test_saturado_no_cuenta_como_incorrecta_ni_como_rechazo(entorno):
    doc = _correr(entorno)
    r = _por_id(doc)["SAT1"]
    assert r["saturado"] and r["enrutamiento_ok"] is None and not r["rechazo_falso"]
    assert r["llamadas"][0]["saturado"] and r["costo_usd"] == 0 and not r["error"]
    assert doc["saturados"] == ["SAT1"]
    assert "SAT1" not in doc["rechazo_falso"]["ids"]
    g = doc["global"]
    assert g["con_chequeo"] == sum(1 for x in doc["resultados"] if not x["provisional"] and not x["saturado"]
                                   and x["enrutamiento_ok"] is not None)


def test_provisionales_b36_aparte_de_la_precision_global(entorno):
    doc = _correr(entorno)
    assert doc["provisionales"]["ids"] == ["B36"]
    assert _por_id(doc)["B36"]["fuentes_ok"] is True
    assert doc["global"]["preguntas"] == len(doc["resultados"]) - 1
    assert sum(m["preguntas"] for m in doc["por_categoria"].values()) == doc["global"]["preguntas"]


def test_sin_el_anexo_las_preguntas_que_lo_citan_se_omiten(entorno, monkeypatch):
    monkeypatch.setenv("EVALUACION_ANEXOS", str(entorno["tmp"] / "no-hay"))
    doc = _correr(entorno)
    assert doc["omitidas_por_pieza"]["anexo:entrevista_ejemplo.txt"] == ["B36"]
    assert doc["entorno"]["anexos"] == {}


def test_interrumpida_se_reanuda_sin_repetir_preguntas(entorno):
    hechas = []

    def cortar(r):
        hechas.append(r.id)
        if len(hechas) == 3:
            raise KeyboardInterrupt

    with pytest.raises(CorridaInterrumpida):
        ejecutar(_opciones(entorno), dormir=lambda s: None, obtener_indice=_indice, al_terminar=cortar)
    carpeta = entorno["tmp"] / "resultados" / "prueba"
    assert leer_corrida(carpeta)["corrida"]["estado"] == "interrumpida"
    assert len((carpeta / ARCHIVO_AVANCE).read_text().splitlines()) == 3
    ModeloFalso.vistos = []
    mensajes_antes = len(entorno["base"].mensajes)
    doc = ejecutar(Opciones(reanudar=carpeta, pausa_s=0), dormir=lambda s: None, obtener_indice=_indice)
    assert doc["corrida"]["estado"] == "completa" and doc["corrida"]["reanudaciones"] == 1
    ids = [x["id"] for x in doc["resultados"]]
    assert len(ids) == len(set(ids)) == 11
    enviados = [t for _, rol, t in entorno["base"].mensajes[mensajes_antes:] if rol == "user"]
    textos_hechos = {_por_id(doc)[i]["texto_enviado"] for i in hechas}
    assert not textos_hechos & set(enviados)


def test_reanudar_con_otro_proveedor_se_rechaza(entorno, monkeypatch):
    _correr(entorno, max_preguntas=1)
    with pytest.raises(EntornoInvalido, match="ya existe"):  # no se mezcla en silencio
        _correr(entorno)
    monkeypatch.setattr(settings, "cerebras_model", "otro-modelo")
    with pytest.raises(EntornoInvalido, match="entorno.llm.modelo"):
        ejecutar(Opciones(reanudar=entorno["tmp"] / "resultados" / "prueba", pausa_s=0),
                 dormir=lambda s: None, obtener_indice=_indice)


def test_las_llaves_no_aparecen_en_los_resultados(entorno):
    doc = _correr(entorno)
    assert "[REDACTADO]" in _por_id(doc)["W01"]["respuesta"]
    carpeta = Path(doc["_carpeta"])
    for archivo in (ARCHIVO_CORRIDA, ARCHIVO_PREGUNTAS_CSV, ARCHIVO_RESUMEN_CSV, ARCHIVO_AVANCE):
        assert LLAVE not in (carpeta / archivo).read_text(encoding="utf-8")
    assert not re.search(r"csk-", (carpeta / ARCHIVO_CORRIDA).read_text(encoding="utf-8"))


def test_linea_de_comandos(entorno, monkeypatch, capsys):
    from evaluacion import ejecutar as modulo
    monkeypatch.setattr("evaluacion.entorno.obtener_indice_wiki", _indice)
    args = ["--banco", str(entorno["tmp"] / "banco"), "--copia-api", str(entorno["copia"]), "--sesion", "simulada",
            "--pausa", "0", "--salida", str(entorno["tmp"] / "resultados"), "--corrida", "cli"]
    assert modulo.main(args) == 0
    salida = capsys.readouterr().out
    assert "Corrida cli (completa)" in salida and "cerebras" in salida and LLAVE not in salida
    assert "Pruebas manuales (grupos de Telegram, no se ejecutan): G01" in salida
    monkeypatch.setattr(settings, "wiki_url", WIKI)
    assert modulo.main([*args[:-1], "cli-2"]) == 2
    assert "WIKI_URL debe estar vacía" in capsys.readouterr().err


# ── configuración por corrida y origen «evaluacion» ───────────────────────


def _inserciones_consumo(base):
    return [p for sql, p in base.sql if " ".join(str(sql).split()).startswith("INSERT INTO consumo_llm")]


def test_configuracion_por_defecto_es_la_linea_base_v0_y_el_consumo_sale_como_evaluacion(entorno):
    from app.domain.services.agent_orchestrator import SYSTEM_PROMPT
    doc = _correr(entorno)
    conf = doc["configuracion"]
    assert conf["prompt_origen"] == "produccion" and conf["prompt_ruta"] is None
    assert conf["prompt_sha256"] == __import__("hashlib").sha256(SYSTEM_PROMPT.encode()).hexdigest()
    assert conf["top_k"] == settings.retrieval_top_k and conf["top_k_inyectado"] is None
    assert conf["modelo_inyectado"] is None and conf["origen_consumo"] == "evaluacion"
    assert set(ModeloFalso.sistemas) == {SYSTEM_PROMPT}
    filas = _inserciones_consumo(entorno["base"])
    assert filas, "la corrida debe registrar consumo"
    # origen, componente, conversacion_id, usuario son las primeras columnas del INSERT
    assert {f[0] for f in filas} == {"evaluacion"}
    assert all(f[3].startswith("eval-prueba-") for f in filas)  # usuario sintético
    por_usuario: dict[str, set[str]] = {}
    for f in filas:
        assert str(__import__("uuid").UUID(f[2])) == f[2]  # conversacion_id: UUID válido (la columna es UUID)
        por_usuario.setdefault(f[3], set()).add(f[2])
    assert all(len(v) == 1 for v in por_usuario.values())  # el mismo UUID en todas las llamadas de una pregunta
    assert len({next(iter(v)) for v in por_usuario.values()}) == len(por_usuario)  # y distinto entre preguntas


def test_las_filas_de_evaluacion_no_entran_en_la_alerta_de_produccion(entorno):
    from app.domain.services.consumo import ORIGEN_PRODUCCION, revisar_consumo_diario
    from datetime import date
    _correr(entorno)
    consultas = []

    class Repo:
        def total(self, desde, hasta, origen):
            consultas.append(origen)
            from app.domain.models import TotalConsumo
            return TotalConsumo()

        def por_conversacion(self, *a):
            return []

    from zoneinfo import ZoneInfo
    revisar_consumo_diario(Repo(), date(2026, 12, 10), ZoneInfo("America/Bogota"), 1.0, 1, 5)
    assert consultas == [ORIGEN_PRODUCCION]
    assert "produccion" not in {f[0] for f in _inserciones_consumo(entorno["base"])}


def test_prompt_top_k_y_modelo_se_inyectan_por_corrida_y_se_restauran(entorno):
    from app.adapters.tools.rag_tool_provider import RagToolProvider
    prompt = entorno["tmp"] / "prompt_a1.txt"
    prompt.write_text("Eres un asistente de prueba A1.\n", encoding="utf-8")
    original = settings.retrieval_top_k, settings.cerebras_model
    doc = _correr(entorno, prompt=prompt, top_k=9, modelo="otro-modelo")
    conf = doc["configuracion"]
    assert conf["prompt_origen"] == "archivo" and conf["top_k"] == 9 and conf["top_k_inyectado"] == 9
    assert conf["modelo"] == "otro-modelo" and doc["entorno"]["llm"]["modelo"] == "otro-modelo"
    assert set(ModeloFalso.sistemas) == {"Eres un asistente de prueba A1."}
    assert "otro-modelo" in ModeloFalso.modelos_pedidos
    assert (settings.retrieval_top_k, settings.cerebras_model) == original  # la app no queda cambiada
    with app_en_proceso(False, "P", 7) as proc:
        rag = [p for p in proc.registro._owner_by_tool.values() if isinstance(p, RagToolProvider)][0]
        assert rag._top_k == 7 and proc.orquestador._system_prompt == "P"
    with app_en_proceso(False) as proc:  # sin inyecciones: lo de producción
        rag = [p for p in proc.registro._owner_by_tool.values() if isinstance(p, RagToolProvider)][0]
        assert rag._top_k == settings.retrieval_top_k


def test_prompt_inexistente_o_top_k_invalido_aborta_antes_de_preguntar(entorno):
    with pytest.raises(EntornoInvalido, match="--prompt"):
        _correr(entorno, prompt=entorno["tmp"] / "no_existe.txt")
    with pytest.raises(EntornoInvalido, match="--top-k"):
        _correr(entorno, top_k=0)
    assert ModeloFalso.vistos == []


def test_reanudar_con_otro_prompt_se_rechaza(entorno):
    prompt = entorno["tmp"] / "p.txt"
    prompt.write_text("uno", encoding="utf-8")
    doc = _correr(entorno, prompt=prompt, max_preguntas=1)
    prompt.write_text("dos", encoding="utf-8")
    with pytest.raises(EntornoInvalido, match="configuracion.prompt_sha256"):
        ejecutar(Opciones(reanudar=Path(doc["_carpeta"]), pausa_s=0), dormir=lambda s: None, obtener_indice=_indice)
