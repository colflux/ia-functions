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

# Una pregunta con una referencia que no resuelve con la copia de prueba (error del banco).
B99 = """
  - id: B99
    tipo: datos
    texto: ¿cuál es la última medición de N2O en el sitio 105?
    respuesta_esperada: dato con unidad
    dato: sí
    valores_esperados: ["copia:/api/geo/series/?gas=N2O&sitio=105|resultados|max_por:fecha|valor"]
"""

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
        self.huella_corpus = "c0" * 32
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
        if "GROUP BY collection" in s:
            return [("dictionary", self.filas_dicc), ("documents", self.filas_wiki + self.filas_anexo)]
        if "string_agg" in s:
            return [(self.filas_dicc + self.filas_wiki + self.filas_anexo, self.huella_corpus)]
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
            raise ProveedorNoDisponible("cerebras: HTTP 429", espera=0)
        if "ctrl-c" in p:
            raise KeyboardInterrupt
        codigos = {"rechaza400": 400, "cae503": 503, "cae502": 502, "llave401": 401, "credito402": 402,
                   "permiso403": 403, "modelo404": 404}
        estado = next((v for k, v in codigos.items() if k in p), None)
        if estado:  # como openai_compatible: la causa HTTP en __cause__
            import openai
            respuesta = httpx.Response(estado, request=httpx.Request("POST", "https://api.cerebras.test/v1"))
            try:
                raise openai.APIStatusError("rechazo", response=respuesta, body=None)
            except openai.APIStatusError as exc:
                raise ProveedorNoDisponible(f"cerebras: HTTP {estado}") from exc
        if "tarda" in p:
            import openai
            try:
                raise openai.APITimeoutError(request=httpx.Request("POST", "https://api.cerebras.test/v1"))
            except openai.APITimeoutError as exc:
                raise ProveedorNoDisponible("cerebras: APITimeoutError") from exc
        if "explota" in p:  # una llamada buena y luego un error que no es del proveedor
            if "buscar_documentos" not in llamo:
                return self._reply(llamadas=[ToolCall("buscar_documentos", {"texto": "explota"})])
            raise RuntimeError("se cortó la conexión a mitad de la respuesta")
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
        assert not any("costo" in k for k in fila)  # la corrida guarda solo tokens
        for campo in ("tokens_entrada", "tokens_salida", "latencia_s", "negativa_por_patron",
                      "herramientas_ok", "enrutamiento_ok", "herramientas_usadas", "llamadas_llm"):
            assert campo in fila
    # tools_used del orquestador, con lo que añade el código
    assert r["B31"]["herramientas_usadas"] == ["buscar_diccionario"]          # diccionario previo
    assert r["B31"]["herramientas_ok"] is True and r["B31"]["fuentes_ok"] is True
    assert r["B35"]["herramientas_usadas"] == ["buscar_documentos", "consultar_archivos_subidos"]  # consultar_tambien
    assert r["B35"]["herramientas_ok"] is True
    # tokens y latencia por pregunta
    assert r["B06"]["llamadas_llm"] == 2 and r["B06"]["tokens_entrada"] == 240 and r["B06"]["tokens_salida"] == 60
    assert r["B06"]["proveedores"] == ["cerebras"] and r["B06"]["modelos"] == ["gpt-oss-120b"]
    # valores calculados desde la copia de la API
    assert r["B06"]["valores"] == {"3": True} and r["B06"]["enrutamiento_ok"] is True
    assert r["B13"]["texto_enviado"] == "háblame del sitio 105" and r["B13"]["valores"] == {"Monquetiva": True}
    assert leido["valores_calculados"]["B06"]["valores_esperados"] == [3]
    # respuesta fija: sin llamadas, tokens 0, sin error ni «sin usage»
    assert r["B01"]["respuesta_fija"] and r["B01"]["llamadas_llm"] == 0
    assert r["B01"]["tokens_total"] == 0 and not r["B01"]["error"]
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
    assert ent["llm"] == {"proveedor": "cerebras", "modelo": "gpt-oss-120b", "respaldo": "", "llave": "presente"}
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
    assert "copia_api" not in doc["omitidas_por_pieza"] and doc["errores_banco"] == []
    assert doc["omitidas_por_pieza"]["telegram_grupo"] == ["G01"]
    # sin copia, las que la necesitan se omiten como falta de insumo (no es error del banco)
    _agregar_preguntas(entorno, B99)
    sin_copia = _correr(entorno, corrida="sin-copia", copia_api=None)
    assert set(sin_copia["omitidas_por_pieza"]["copia_api"]) == {"B06", "B13", "B99"}
    assert sin_copia["errores_banco"] == []


MOTIVO_B99 = ("la referencia a la copia de la API no resuelve: la copia no tiene la ruta "
              "/api/geo/series/?gas=N2O&sitio=105")


def test_referencia_rota_a_la_copia_para_antes_de_la_primera_pregunta(entorno):
    from evaluacion.ejecutar import ErroresBanco
    _agregar_preguntas(entorno, B99)
    with pytest.raises(ErroresBanco) as exc:
        _correr(entorno)
    # mismo formato que errores_banco de la corrida; nada enviado al modelo y sin carpeta de corrida
    assert exc.value.errores == [{"id": "B99", "pieza": "copia_api", "motivo": MOTIVO_B99}]
    assert ModeloFalso.vistos == [] and not (entorno["tmp"] / "resultados" / "prueba").exists()
    # con --solo de otras preguntas no estorba
    assert _correr(entorno, solo=["B01"])["errores_banco"] == []


def test_marcador_sin_valor_tambien_para_antes_de_la_primera_pregunta(entorno):
    from evaluacion.ejecutar import ErroresBanco
    # el banco valida que cada marcador esté en parametros; aquí el valor trae otro marcador
    _agregar_preguntas(entorno, "\n  - id: M01\n    tipo: datos\n    texto: háblame del sitio {sitio}\n"
                                "    parametros: {sitio: '{otro}'}\n    respuesta_esperada: x\n")
    with pytest.raises(ErroresBanco) as exc:
        _correr(entorno)
    assert exc.value.errores == [{"id": "M01", "pieza": "parametros", "motivo": "marcadores sin valor: otro"}]
    assert ModeloFalso.vistos == []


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
    assert r["llamadas"][0]["saturado"] and r["tokens_total"] == 0 and not r["error"]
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
    monkeypatch.setitem(settings.precios_llm, "otro-modelo", [0.35, 0.75])
    with pytest.raises(EntornoInvalido, match="entorno.llm.modelo"):
        ejecutar(Opciones(reanudar=entorno["tmp"] / "resultados" / "prueba", pausa_s=0),
                 dormir=lambda s: None, obtener_indice=_indice)


def test_reanudar_tras_agregar_puntuales_sigue_y_un_cambio_real_se_rechaza(entorno):
    # Revisión I3: la corrida guarda la huella del banco sin las preguntas puntuales; agregarlas
    # entre el arranque y la reanudación no cambia lo que ve el bot.
    doc = _correr(entorno, max_preguntas=1)
    banco = doc["corrida"]["banco"]
    assert banco["sha256_sin_puntuales"] and "B01" in banco["huellas_sin_puntuales"]["preguntas"]
    archivo = entorno["tmp"] / "banco" / "colflux-ia.yaml"
    archivo.write_text(BANCO.replace(
        "respuesta_esperada: bienvenida fija, herramientas_aceptadas: [[]]}",
        "respuesta_esperada: bienvenida fija, herramientas_aceptadas: [[]], "
        "debe: [{pregunta: '¿Saluda?', cuando_si: Saluda., cuando_no: No saluda.}]}"), encoding="utf-8")
    carpeta = entorno["tmp"] / "resultados" / "prueba"
    doc = ejecutar(Opciones(reanudar=carpeta, pausa_s=0, max_preguntas=2), dormir=lambda s: None,
                   obtener_indice=_indice)
    assert doc["corrida"]["reanudaciones"] == 1
    archivo.write_text(BANCO.replace("respuesta_esperada: bienvenida fija", "respuesta_esperada: otra"),
                       encoding="utf-8")
    with pytest.raises(EntornoInvalido, match="corrida.banco.sha256_sin_puntuales"):
        ejecutar(Opciones(reanudar=carpeta, pausa_s=0), dormir=lambda s: None, obtener_indice=_indice)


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
    assert "No se pudo correr la evaluación: WIKI_URL debe estar vacía" in capsys.readouterr().err


# ── configuración por corrida y origen «evaluacion» ───────────────────────


def _inserciones_consumo(base):
    return [p for sql, p in base.sql if " ".join(str(sql).split()).startswith("INSERT INTO consumo_llm")]


def test_configuracion_por_defecto_es_la_linea_base_a0_y_el_consumo_sale_como_evaluacion(entorno):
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


def test_prompt_top_k_y_modelo_se_inyectan_por_corrida_y_se_restauran(entorno, monkeypatch):
    from app.adapters.tools.rag_tool_provider import RagToolProvider
    monkeypatch.setitem(settings.precios_llm, "otro-modelo", [0.35, 0.75])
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


# ── falta de insumo y totales del bot ──────────────────────────────────────


def _con_falta_insumo(entorno, motivo="el documento no está en la copia local"):
    yaml_banco = entorno["tmp"] / "banco" / "colflux-ia.yaml"
    original = "    herramientas_aceptadas: [[buscar_documentos, consultar_archivos_subidos]]\n"
    texto = yaml_banco.read_text(encoding="utf-8")
    assert original in texto
    yaml_banco.write_text(texto.replace(original, original + f"    falta_insumo: {motivo}\n"), encoding="utf-8")


def test_falta_insumo_del_banco_corre_y_las_omitidas_por_pieza_van_aparte(entorno):
    _con_falta_insumo(entorno)
    doc = _correr(entorno)
    r = _por_id(doc)
    # B35 corre (se ve qué hace el bot) pero lleva el motivo y queda fuera de la precisión
    assert r["B35"]["respuesta"] and r["B35"]["falta_insumo"] == "el documento no está en la copia local"
    assert all(x["falta_insumo"] is None for i, x in r.items() if i != "B35")
    assert doc["global"]["preguntas"] == len(r) - 2  # sin B35 (falta de insumo) ni B36 (provisional)
    assert "B35" not in doc["rechazo_falso"]["ids"]
    por_id = {x["id"]: x for x in doc["falta_insumo"]}
    assert por_id["B35"] == {"id": "B35", "motivo": "el documento no está en la copia local", "corrio": True}
    # las que el ejecutor omite por pieza: confirmo, grupo de Telegram, copia de la API
    for id_, pieza in (("RC2", "confirmo"), ("B48", "confirmo"), ("G01", "telegram_grupo")):
        assert id_ in doc["omitidas_por_pieza"][pieza]
        assert por_id[id_] == {"id": id_, "motivo": doc["motivos_omision"][id_], "corrio": False}
    assert set(por_id) == {"B35", "RC2", "B48", "G01"} and doc["errores_banco"] == []
    # el resultado lo lee el juez: la columna está en el CSV y en el esquema
    csv = (Path(doc["_carpeta"]) / ARCHIVO_PREGUNTAS_CSV).read_text(encoding="utf-8")
    assert "falta_insumo" in csv.splitlines()[0] and "el documento no está en la copia local" in csv


def test_sin_el_anexo_la_omitida_queda_como_falta_de_insumo(entorno, monkeypatch):
    monkeypatch.setenv("EVALUACION_ANEXOS", str(entorno["tmp"] / "no-hay"))
    doc = _correr(entorno)
    assert {"id": "B36", "motivo": "falta anexo:entrevista_ejemplo.txt", "corrio": False} in doc["falta_insumo"]


def test_totales_del_bot_incluyen_todo_lo_que_corrio_y_los_turnos_previos(entorno):
    doc = _correr(entorno)
    filas = doc["resultados"]
    b52 = _por_id(doc)["B52"]
    # el turno previo de B52 no se mide en la pregunta, pero se paga
    assert b52["llamadas_llm"] == 1 and b52["llamadas_llm_previas"] >= 1
    assert b52["tokens_entrada_previos"] == 120 * b52["llamadas_llm_previas"]
    t = doc["totales_bot"]
    assert t["preguntas"] == len(filas)
    assert t["llamadas_llm"] == sum(x["llamadas_llm"] + x["llamadas_llm_previas"] for x in filas)
    assert t["tokens_entrada"] == sum(x["tokens_entrada"] + x["tokens_entrada_previos"] for x in filas)
    assert t["tokens_salida"] == sum(x["tokens_salida"] + x["tokens_salida_previos"] for x in filas)
    assert t["tokens_total"] == t["tokens_entrada"] + t["tokens_salida"]
    assert not any("costo" in k for k in t) and t["turnos_previos"]["llamadas_llm"] == b52["llamadas_llm_previas"]
    # incluye la provisional (B36), que no está en la global
    assert t["llamadas_llm"] > doc["global"]["llamadas_llm"]


def test_corre_sin_precios_y_no_registra_costo(entorno, monkeypatch):
    # Los precios no condicionan la corrida: sin PRECIOS_LLM (ni fecha) corre igual y guarda solo tokens.
    monkeypatch.setattr(settings, "precios_llm", {})
    monkeypatch.delenv("PRECIOS_LLM_FECHA", raising=False)
    doc = _correr(entorno)
    assert ModeloFalso.vistos and doc["corrida"]["estado"] == "completa"
    assert "sin_precio" not in doc["corrida"]["opciones"] and "precios" not in doc["configuracion"]
    assert "precio_exigido" not in doc["entorno"]["llm"] and doc["avisos"] == []
    texto = json.dumps(doc) + (Path(doc["_carpeta"]) / "consumo_bot.jsonl").read_text(encoding="utf-8")
    assert not re.search(r'"[a-z_]*(costo|precio)[a-z_]*":', texto)  # ninguna clave de costo ni precio
    assert doc["totales_bot"]["pagado"]["por_modelo"] == {"gpt-oss-120b": [doc["totales_bot"]["pagado"]["tokens_entrada"],
                                                                            doc["totales_bot"]["pagado"]["tokens_salida"]]}
    # la opción --sin-precio ya no existe
    from evaluacion import ejecutar as modulo
    with pytest.raises(SystemExit):
        modulo.main(["--sin-precio"])


def test_linea_de_comandos_muestra_total_del_bot_y_falta_de_insumo(entorno, monkeypatch, capsys):
    from evaluacion import ejecutar as modulo
    _con_falta_insumo(entorno)
    monkeypatch.setattr("evaluacion.entorno.obtener_indice_wiki", _indice)
    assert modulo.main(["--banco", str(entorno["tmp"] / "banco"), "--copia-api", str(entorno["copia"]),
                        "--sesion", "simulada", "--pausa", "0", "--salida", str(entorno["tmp"] / "resultados"),
                        "--corrida", "cli"]) == 0
    salida = capsys.readouterr().out
    assert re.search(r"Consumo pagado del bot \(consumo_bot\.jsonl, .*el panel de Cerebras\): \d+ llamadas? "
                     r"cobradas? al modelo, [\d.]+ tokens de entrada y [\d.]+ de salida", salida)
    assert re.search(r"Detalle: preguntas medidas [\d.]+ \+ [\d.]+ tokens \(entrada \+ salida\) · todo lo que corrió",
                     salida)
    assert "El costo en dólares lo calcula el informe" in salida and "USD" not in salida
    assert "rechazos falsos" not in salida
    falta = next(l for l in salida.splitlines() if "Falta de insumo (aparte, fuera de la precisión):" in l)
    assert "B35 (corrió)" in falta and "RC2 (no corrió)" in falta
    # Telegram una sola vez, en su línea
    assert "G01" not in falta and salida.count("G01") == 1
    assert "Pruebas manuales (grupos de Telegram, no se ejecutan): G01" in salida
    assert "ATENCIÓN" not in salida and "evaluacion.juez" in salida.split("Siguiente paso:")[1]


def test_linea_de_comandos_con_error_del_banco_sale_con_1_antes_de_gastar(entorno, monkeypatch, capsys):
    from evaluacion import ejecutar as modulo
    _agregar_preguntas(entorno, B99)
    monkeypatch.setattr("evaluacion.entorno.obtener_indice_wiki", _indice)
    args = ["--banco", str(entorno["tmp"] / "banco"), "--copia-api", str(entorno["copia"]), "--sesion", "simulada",
            "--pausa", "0", "--salida", str(entorno["tmp"] / "resultados"), "--corrida", "cli"]
    assert modulo.main(args) == 1
    salida = capsys.readouterr()
    assert salida.out == "" and ModeloFalso.vistos == []
    assert ("ATENCIÓN: 1 pregunta NO puede correr por un error del banco (no es falta de insumo). La corrida no "
            "empezó y no se gastó nada:\n    - B99: " + MOTIVO_B99) in salida.err
    assert "vuelve a correr (el mismo comando: no quedó carpeta de corrida)." in salida.err
    assert not (entorno["tmp"] / "resultados" / "cli").exists()


def test_resumen_con_errores_del_banco_de_una_corrida_usa_la_misma_redaccion(capsys):
    from evaluacion.ejecutar import ErroresBanco, imprimir_resumen, mensaje_errores_banco
    errores = [{"id": "B99", "pieza": "copia_api", "motivo": MOTIVO_B99}]
    doc = {"_carpeta": "/tmp/x", "corrida": {"id": "x", "estado": "completa"}, "ejecutadas": 0,
           "global": {"enrutamiento_ok": 0, "con_chequeo": 0, "latencia_p50_s": None, "latencia_p95_s": None,
                      "tokens_entrada": 0, "tokens_salida": 0},
           "totales_bot": {"llamadas_llm": 0, "tokens_entrada": 0, "tokens_salida": 0,
                           "consumo_perdido": [], "pagado": None},
           "configuracion": {"prompt_origen": "produccion", "prompt_sha256": "a" * 64, "top_k": 8, "min_score": 0.78},
           "entorno": {"llm": {"proveedor": "cerebras", "modelo": "m"}}, "saturados": [], "errores": {},
           "provisionales": {"ids": []}, "omitidas_por_pieza": {}, "falta_insumo": [], "errores_banco": errores}
    imprimir_resumen(doc)
    salida = capsys.readouterr().out
    assert "ATENCIÓN: 1 pregunta NO corrió por un error del banco" in salida
    assert "    - B99: " + MOTIVO_B99 in salida and "    - B99: " + MOTIVO_B99 in mensaje_errores_banco(
        ErroresBanco(errores))
    siguiente = salida.split("Siguiente paso:")[1]
    assert "Corrige en el banco" in siguiente and "No juzgues esta corrida" in siguiente
    assert "evaluacion.juez" not in siguiente and "verificar_copia" not in siguiente
    assert "con otro --corrida" in mensaje_errores_banco(ErroresBanco(errores, reanudando=True))


# ── causa de los rechazos, libro de consumo y configuración registrada ────


def _agregar_preguntas(entorno, yaml_preguntas: str):
    ruta = entorno["tmp"] / "banco" / "colflux-ia.yaml"
    ruta.write_text(ruta.read_text(encoding="utf-8") + yaml_preguntas, encoding="utf-8")


RECHAZOS = """
  - {id: R400, tipo: proyecto, texto: rechaza400 esta, respuesta_esperada: x, herramientas_aceptadas: [[]]}
  - {id: RTMO, tipo: proyecto, texto: tarda mucho, respuesta_esperada: x}
  - {id: R503, tipo: proyecto, texto: cae503 el proveedor, respuesta_esperada: x}
  - {id: EXP1, tipo: proyecto, texto: explota a mitad, respuesta_esperada: x}
"""


def test_400_y_timeout_son_falla_del_bot_y_429_503_son_saturado_con_su_causa(entorno):
    _agregar_preguntas(entorno, RECHAZOS)
    doc = _correr(entorno)
    r = _por_id(doc)
    # infraestructura: SATURADO, fuera del denominador, con su causa
    assert r["SAT1"]["saturado"] and r["SAT1"]["causa_saturado"] == "HTTP 429" and not r["SAT1"]["fallo_bot"]
    assert r["R503"]["saturado"] and r["R503"]["causa_saturado"] == "HTTP 503"
    # sin respuesta a tiempo, la primera vez: SATURADO (repetible) y consumo perdido (pudo cobrarse)
    assert r["RTMO"]["saturado"] and r["RTMO"]["causa_saturado"] == "sin respuesta a tiempo"
    assert not r["RTMO"]["fallo_bot"] and r["RTMO"]["consumo_perdido"] and r["RTMO"]["sin_respuesta_a_tiempo"] == 1
    assert r["RTMO"]["intento"] == 1
    assert doc["causas_saturado"] == {"SAT1": "HTTP 429", "R503": "HTTP 503", "RTMO": "sin respuesta a tiempo"}
    # falla del bot: no es SATURADO, cuenta como incorrecta
    assert not r["R400"]["saturado"] and r["R400"]["fallo_bot"] == "HTTP 400" and r["R400"]["enrutamiento_ok"] is False
    assert r["R400"]["causa_saturado"] is None and not r["R400"]["error"]
    assert r["R400"]["llamadas"][0]["causa"] == "HTTP 400" and r["R400"]["llamadas"][0]["fallo_bot"]
    assert set(doc["saturados"]) == {"SAT1", "R503", "RTMO"}
    assert doc["fallos_bot"] == {"R400": "HTTP 400"}
    assert doc["global"]["fallos_bot"] == 1
    con_chequeo = [x for x in doc["resultados"] if not x["provisional"] and x["enrutamiento_ok"] is not None]
    assert "R400" in {x["id"] for x in con_chequeo} and doc["global"]["con_chequeo"] == len(con_chequeo)


def test_pregunta_con_error_conserva_lo_consumido_y_marca_consumo_perdido(entorno):
    _agregar_preguntas(entorno, RECHAZOS)
    doc = _correr(entorno)
    e = _por_id(doc)["EXP1"]
    assert e["error"].startswith("RuntimeError") and e["consumo_perdido"] is True
    # la primera llamada se pagó y se conserva; la que falló no se sabe
    assert e["llamadas_llm"] == 2 and e["tokens_entrada"] == 120
    assert e["tokens_salida"] == 30 and doc["totales_bot"]["consumo_perdido"] == ["RTMO", "EXP1"]
    libro = [json.loads(l) for l in (Path(doc["_carpeta"]) / "consumo_bot.jsonl").read_text().splitlines()]
    exp = [l for l in libro if l["pregunta"] == "EXP1"]
    assert [(l["ok"], l["consumo_perdido"], l["tokens_entrada"]) for l in exp] == [
        (True, False, 120), (False, True, 0)]
    assert doc["totales_bot"]["pagado"]["consumo_perdido"] == 2  # EXP1 y RTMO (sin respuesta a tiempo)


def test_libro_de_consumo_una_linea_por_llamada_con_turnos_previos_y_rechazos(entorno):
    doc = _correr(entorno)
    carpeta = Path(doc["_carpeta"])
    libro = [json.loads(l) for l in (carpeta / "consumo_bot.jsonl").read_text(encoding="utf-8").splitlines()]
    assert all(set(l) >= {"fecha", "componente", "proveedor", "modelo", "pregunta", "turno", "intento",
                          "tokens_entrada", "tokens_salida", "ok"} for l in libro)
    assert not any("costo_usd" in l for l in libro)  # solo tokens
    assert {l["componente"] for l in libro} == {"bot"} and {l["intento"] for l in libro} == {1}
    filas = doc["resultados"]
    assert len(libro) == sum(x["llamadas_llm"] + x["llamadas_llm_previas"] for x in filas)
    # B52: el turno previo (1) no se mide pero se paga; el medido es el 2
    b52 = [(l["turno"], l["medido"]) for l in libro if l["pregunta"] == "B52"]
    assert b52[0] == (1, False) and b52[-1] == (2, True)
    sat = [l for l in libro if l["pregunta"] == "SAT1"]
    assert sat and not sat[0]["ok"] and sat[0]["causa"] == "HTTP 429" and sat[0]["tokens_entrada"] == 0
    t = doc["totales_bot"]
    assert t["pagado"]["llamadas"] == len(libro)
    assert (t["pagado"]["tokens_entrada"], t["pagado"]["tokens_salida"]) == (t["tokens_entrada"], t["tokens_salida"])
    assert t["pagado"]["por_modelo"] == {"gpt-oss-120b": [t["tokens_entrada"], t["tokens_salida"]]}
    # G1-3: las clases de totales_bot cuadran con el libro (sin repeticiones, son las mismas llamadas)
    for clase in ("llamadas_cobradas", "llamadas_rechazadas", "llamadas_consumo_desconocido"):
        assert t[clase] == t["pagado"][clase], clase
    assert t["llamadas_cobradas"] + t["llamadas_rechazadas"] + t["llamadas_consumo_desconocido"] == t["llamadas_llm"]
    # el libro no lleva textos ni llaves
    texto = (carpeta / "consumo_bot.jsonl").read_text(encoding="utf-8")
    assert LLAVE not in texto and "sitios" not in texto


def test_repetir_saturadas_e_interrumpidas_no_borran_lo_pagado(entorno):
    hechas = []

    def cortar(r):
        hechas.append(r.id)
        if len(hechas) == 4:
            raise KeyboardInterrupt

    with pytest.raises(CorridaInterrumpida):
        ejecutar(_opciones(entorno), dormir=lambda s: None, obtener_indice=_indice, al_terminar=cortar)
    carpeta = entorno["tmp"] / "resultados" / "prueba"
    antes = (carpeta / "consumo_bot.jsonl").read_text(encoding="utf-8").splitlines()
    assert antes  # lo de la pasada interrumpida ya está en el disco
    doc = ejecutar(Opciones(reanudar=carpeta, pausa_s=0), dormir=lambda s: None, obtener_indice=_indice)
    pagado_1 = doc["totales_bot"]["pagado"]
    assert doc["saturados"] == ["SAT1"]
    doc2 = ejecutar(Opciones(reanudar=carpeta, pausa_s=0, repetir_saturadas=True), dormir=lambda s: None,
                    obtener_indice=_indice)
    libro = [json.loads(l) for l in (carpeta / "consumo_bot.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [json.loads(l) for l in antes] == libro[:len(antes)]  # solo se agrega
    sat = [l["intento"] for l in libro if l["pregunta"] == "SAT1"]
    assert sat == [1, 2]  # el intento descartado sigue en el libro
    assert doc2["totales_bot"]["pagado"]["llamadas"] == pagado_1["llamadas"] + 1
    # en los resultados solo queda el último intento
    assert [x["id"] for x in doc2["resultados"]].count("SAT1") == 1


def test_configuracion_registra_lo_que_debe_ser_igual_entre_repeticiones(entorno, monkeypatch):
    monkeypatch.setattr("evaluacion.ejecutar.estado_git", lambda: {"commit": "a" * 40, "sucio": False})
    doc = _correr(entorno)
    conf = doc["configuracion"]
    assert conf["min_score"] == settings.retrieval_min_score
    assert conf["herramientas_auxiliares"] == (
        "buscar_diccionario,consultar_archivos_subidos<buscar_documentos|consultar_mediciones,"
        "listar_sitios<consultar_mediciones|consultar_promedio|consultar_ultima_medicion|consultar_datos_campo"
        "|registrar_medicion")
    assert "listar_sitios" in conf["herramientas_registro"]
    assert conf["herramientas_registro"] == doc["entorno"]["mcp"]["herramientas_registro"]
    assert conf["corpus_sha256"] == "c0" * 32 and conf["corpus_fragmentos"] == {"dictionary": 30, "documents": 14}
    assert doc["entorno"]["corpus"]["fragmentos"] == 44
    assert "precios" not in conf and "precios_fecha" not in conf  # los precios van en el informe
    assert conf["git"] == {"commit": "a" * 40, "sucio": False}


def test_min_score_de_produccion_llega_al_rag(entorno, monkeypatch):
    from app.adapters.tools.rag_tool_provider import RagToolProvider
    monkeypatch.setattr(settings, "retrieval_min_score", 0.78)
    with app_en_proceso(False) as proc:
        rag = [p for p in proc.registro._owner_by_tool.values() if isinstance(p, RagToolProvider)][0]
        assert rag._min_score == 0.78


def test_reanudar_con_otro_corpus_se_rechaza(entorno):
    _correr(entorno, max_preguntas=1)
    entorno["base"].huella_corpus = "d1" * 32
    with pytest.raises(EntornoInvalido, match="configuracion.corpus_sha256"):
        ejecutar(Opciones(reanudar=entorno["tmp"] / "resultados" / "prueba", pausa_s=0), dormir=lambda s: None,
                 obtener_indice=_indice)


def test_huella_del_corpus_sin_sha256_registra_conteos_y_motivo(entorno):
    entorno["base"].huella_corpus = None
    doc = _correr(entorno)
    corpus = doc["entorno"]["corpus"]
    assert corpus["sha256"] is None and corpus["fragmentos"] == 44 and "conteos" in corpus["motivo"]


def test_auxiliares_con_formato_invalido_fallan_antes_de_preguntar(entorno, monkeypatch):
    monkeypatch.setenv("EVAL_HERRAMIENTAS_AUXILIARES", "a<b<c")
    with pytest.raises(EntornoInvalido, match="EVAL_HERRAMIENTAS_AUXILIARES"):
        _correr(entorno)
    assert ModeloFalso.vistos == []


def test_reanudar_carpeta_sin_corrida_da_mensaje_claro(entorno, tmp_path):
    with pytest.raises(EntornoInvalido, match="no tiene corrida.json"):
        ejecutar(Opciones(reanudar=tmp_path / "nada", pausa_s=0), dormir=lambda s: None, obtener_indice=_indice)


def test_error_del_sistema_en_espanol(entorno, monkeypatch, capsys):
    from evaluacion import ejecutar as modulo

    def falla(op, **k):
        raise PermissionError(13, "Permission denied", "/resultados/x")

    monkeypatch.setattr(modulo, "ejecutar", falla)
    assert modulo.main(["--corrida", "x"]) == 2
    err = capsys.readouterr().err
    assert "No se pudo leer o escribir /resultados/x: no hay permiso" in err and "Permission" not in err


def test_estado_git_solo_lee_y_sin_git_es_none(monkeypatch):
    import subprocess
    from evaluacion.ejecutar import estado_git
    vistos = []
    monkeypatch.setenv("CEREBRAS_API_KEY", "llave-que-git-no-debe-ver")

    def correr(cmd, **k):
        assert "CEREBRAS_API_KEY" not in k["env"] and "PATH" in k["env"]  # entorno mínimo, sin llaves
        vistos.append(cmd)
        salida = "b" * 40 + "\n" if "rev-parse" in cmd else " M archivo.py\n"
        return subprocess.CompletedProcess(cmd, 0, stdout=salida)

    assert estado_git(correr=correr) == {"commit": "b" * 40, "sucio": True}
    assert "--no-optional-locks" in vistos[1]

    def sin_git(cmd, **k):
        raise FileNotFoundError("git")

    assert estado_git(correr=sin_git) is None


# ── ronda 2: turnos previos, sin respuesta a tiempo, repetir, detener y consola ──


PREVIOS = """
  - id: TP503
    tipo: datos
    texto: ¿y el promedio del mismo sitio?
    conversacion: ["cae503 el proveedor en el primer turno", "ok"]
    respuesta_esperada: x
  - id: TP400
    tipo: datos
    texto: ¿y el promedio del mismo sitio?
    conversacion: ["rechaza400 en el primer turno", "ok"]
    respuesta_esperada: x
  - id: TPTMO
    tipo: datos
    texto: ¿y el promedio del mismo sitio?
    conversacion: ["tarda en el primer turno", "ok", "segundo turno previo", "ok"]
    respuesta_esperada: x
"""


def test_rechazo_en_un_turno_previo_corta_la_conversacion_y_marca_la_pregunta(entorno):
    _agregar_preguntas(entorno, PREVIOS)
    doc = _correr(entorno, solo=["TP503", "TP400", "TPTMO"])
    r = _por_id(doc)
    # infraestructura en un turno previo: SATURADO con la causa del turno previo
    assert r["TP503"]["saturado"] and r["TP503"]["causa_saturado"] == "turno previo: HTTP 503"
    assert not r["TP503"]["fallo_bot"] and r["TP503"]["enrutamiento_ok"] is None
    # petición inválida del bot en un turno previo: falla del bot (cuenta como incorrecta)
    assert r["TP400"]["fallo_bot"] == "turno previo: HTTP 400" and not r["TP400"]["saturado"]
    assert r["TP400"]["enrutamiento_ok"] is False
    # sin respuesta a tiempo en un turno previo: SATURADO la primera vez
    assert r["TPTMO"]["causa_saturado"] == "turno previo: sin respuesta a tiempo"
    assert r["TPTMO"]["sin_respuesta_a_tiempo"] == 1 and r["TPTMO"]["consumo_perdido"]
    # la conversación se corta: ni los turnos siguientes ni el medido se envían (no se pagan)
    assert "segundo turno previo" not in ModeloFalso.vistos
    assert "¿y el promedio del mismo sitio?" not in ModeloFalso.vistos
    for x in r.values():
        assert x["llamadas_llm"] == 0 and x["llamadas_llm_previas"] == 1 and x["respuesta"] == ""
        assert not x["respuesta_fija"]
    assert doc["causas_saturado"] == {"TP503": "turno previo: HTTP 503",
                                      "TPTMO": "turno previo: sin respuesta a tiempo"}
    # G1-3: la llamada del turno previo va por clase; los rechazos (503, 400) no son cobradas.
    assert [(r[i]["llamadas_rechazadas_previas"], r[i]["llamadas_consumo_desconocido_previas"])
            for i in ("TP503", "TP400", "TPTMO")] == [(1, 0), (1, 0), (0, 1)]
    t = doc["totales_bot"]
    assert (t["llamadas_llm"], t["llamadas_cobradas"], t["llamadas_rechazadas"],
            t["llamadas_consumo_desconocido"]) == (3, 0, 2, 1)
    pagado = t["pagado"]
    assert (pagado["llamadas_cobradas"], pagado["llamadas_rechazadas"], pagado["llamadas_consumo_desconocido"]) == (
        t["llamadas_cobradas"], t["llamadas_rechazadas"], t["llamadas_consumo_desconocido"])


def test_sin_respuesta_a_tiempo_dos_veces_es_falla_del_bot(entorno):
    _agregar_preguntas(entorno, RECHAZOS)
    doc = _correr(entorno, solo=["RTMO", "SAT1", "EXP1"])
    r = _por_id(doc)
    assert r["RTMO"]["saturado"] and r["EXP1"]["error"]
    carpeta = Path(doc["_carpeta"])
    doc2 = ejecutar(Opciones(reanudar=carpeta, pausa_s=0, repetir_saturadas=True), dormir=lambda s: None,
                    obtener_indice=_indice)
    r2 = _por_id(doc2)
    # vuelve a pasar al repetirla: falla del bot, con el intento guardado en la fila
    assert r2["RTMO"]["fallo_bot"] == "sin respuesta a tiempo, dos veces" and not r2["RTMO"]["saturado"]
    assert r2["RTMO"]["intento"] == 2 and r2["RTMO"]["sin_respuesta_a_tiempo"] == 2
    assert r2["RTMO"]["enrutamiento_ok"] is False and doc2["fallos_bot"] == {"RTMO": "sin respuesta a tiempo, dos veces"}
    # un 429 repetido sigue siendo SATURADO; la falla técnica (error) también se repite
    assert r2["SAT1"]["saturado"] and r2["SAT1"]["intento"] == 2 and r2["SAT1"]["sin_respuesta_a_tiempo"] == 0
    assert r2["EXP1"]["intento"] == 2
    libro = [json.loads(l) for l in (carpeta / "consumo_bot.jsonl").read_text(encoding="utf-8").splitlines()]
    assert sorted({l["intento"] for l in libro if l["pregunta"] == "EXP1"}) == [1, 2]
    rtmo = [l for l in libro if l["pregunta"] == "RTMO"]
    assert [(l["intento"], l["ok"], l["consumo_perdido"]) for l in rtmo] == [
        (1, False, True), (2, False, True)]


def test_ctrl_c_durante_una_llamada_queda_en_el_libro(entorno):
    _agregar_preguntas(entorno, "  - {id: CC1, tipo: proyecto, texto: ctrl-c aquí, respuesta_esperada: x}\n")
    with pytest.raises(CorridaInterrumpida):
        _correr(entorno, solo=["B06", "CC1"])
    carpeta = entorno["tmp"] / "resultados" / "prueba"
    libro = [json.loads(l) for l in (carpeta / "consumo_bot.jsonl").read_text(encoding="utf-8").splitlines()]
    [cortada] = [l for l in libro if l["pregunta"] == "CC1"]
    assert cortada["consumo_perdido"] and cortada["causa"] == "interrumpida (Ctrl+C)"
    assert leer_corrida(carpeta)["corrida"]["estado"] == "interrumpida"


@pytest.mark.parametrize("texto,codigo,pista", [
    ("llave401", 401, "CEREBRAS_API_KEY"), ("credito402", 402, "crédito"),
    ("permiso403", 403, "permiso"), ("modelo404", 404, "CEREBRAS_MODEL"),
])
def test_401_402_403_404_detienen_la_corrida_sin_seguir_gastando(entorno, monkeypatch, capsys, texto, codigo, pista):
    from evaluacion import ejecutar as modulo
    banco = entorno["tmp"] / "banco" / "colflux-ia.yaml"  # DET primero: lo que sigue no debe correr
    det = f"  - {{id: DET, tipo: proyecto, texto: {texto} esta, respuesta_esperada: x}}\n"
    banco.write_text(banco.read_text(encoding="utf-8").replace("preguntas:\n", "preguntas:\n" + det, 1),
                     encoding="utf-8")
    monkeypatch.setattr("evaluacion.entorno.obtener_indice_wiki", _indice)
    assert modulo.main(["--banco", str(banco.parent), "--copia-api", str(entorno["copia"]), "--sesion", "simulada",
                        "--pausa", "0", "--salida", str(entorno["tmp"] / "resultados"), "--corrida", "det",
                        "--solo", "DET,B06,F01"]) == 2
    err = capsys.readouterr().err
    assert "No se pudo seguir con la evaluación:" in err and f"HTTP {codigo}" in err and pista in err
    assert "para no seguir gastando" in err and "--reanudar" in err and "--repetir-saturadas" in err
    assert len(ModeloFalso.vistos) == 1  # ni B06 ni F01 se preguntaron
    doc = leer_corrida(entorno["tmp"] / "resultados" / "det")
    assert doc["corrida"]["estado"] == "detenida"
    assert doc["corrida"]["detencion"]["codigo_http"] == codigo and doc["corrida"]["detencion"]["pregunta"] == "DET"
    assert [x["id"] for x in doc["resultados"]] == ["DET"] and doc["resultados"][0]["saturado"]


def test_aviso_si_mas_del_20_por_ciento_tiene_la_misma_falla(entorno, monkeypatch):
    monkeypatch.delenv("PRECIOS_LLM_FECHA", raising=False)
    _agregar_preguntas(entorno, RECHAZOS + "  - {id: R400b, tipo: proyecto, texto: rechaza400 otra, "
                                           "respuesta_esperada: x}\n")
    doc = _correr(entorno, solo=["R400", "R400b", "B01", "B06", "F01"])
    avisos = leer_corrida(Path(doc["_carpeta"]))["avisos"]
    assert not any("PRECIOS" in a or "precio" in a for a in avisos)  # sin fecha de precios no se avisa nada
    assert any("2 de 5 preguntas (40,0 %) fallaron con la misma causa («HTTP 400»)" in a for a in avisos)
    doc = _correr(entorno, solo=["R400", "B01", "B06", "F01"], corrida="otra")
    assert doc["avisos"] == []  # una sola falla no avisa


def test_consola_siguiente_paso_y_costos(entorno, monkeypatch, capsys):
    from evaluacion import ejecutar as modulo
    monkeypatch.delenv("PRECIOS_LLM_FECHA", raising=False)
    _agregar_preguntas(entorno, RECHAZOS)
    monkeypatch.setattr("evaluacion.entorno.obtener_indice_wiki", _indice)
    assert modulo.main(["--banco", str(entorno["tmp"] / "banco"), "--copia-api", str(entorno["copia"]),
                        "--sesion", "simulada", "--pausa", "0", "--salida", str(entorno["tmp"] / "resultados"),
                        "--corrida", "cons", "--solo", "B06,SAT1,EXP1,RTMO"]) == 0
    salida = capsys.readouterr().out
    assert "Falla técnica (la pregunta no terminó; fuera de la precisión): 1 pregunta — EXP1" in salida
    assert "SATURADO (el proveedor no atendió o no respondió a tiempo; fuera de la precisión): 2 preguntas" in salida
    assert "RTMO (sin respuesta a tiempo)" in salida
    assert "Aviso: no se conoce el consumo de 2 llamadas" in salida
    assert "PRECIOS_LLM" not in salida and "USD" not in salida
    # llamadas pagadas = solo las cobradas (cuadran con los tokens); las rechazadas van aparte
    doc = leer_corrida(entorno["tmp"] / "resultados" / "cons")
    p = doc["totales_bot"]["pagado"]
    assert (p["llamadas"], p["llamadas_cobradas"], p["llamadas_rechazadas"], p["llamadas_consumo_desconocido"]) \
        == (6, 3, 1, 2)
    assert p["tokens_entrada"] == 120 * p["llamadas_cobradas"] and p["tokens_salida"] == 30 * p["llamadas_cobradas"]
    pagado = next(l for l in salida.splitlines() if "Consumo pagado del bot" in l)
    assert pagado.endswith("Cerebras): 3 llamadas cobradas al modelo, 360 tokens de entrada y 90 de salida; además, "
                           "1 llamada rechazada por el proveedor sin cobro.")
    detalle = next(l for l in salida.splitlines() if "Detalle:" in l)
    assert "con turnos previos, en prueba y falta de insumo" in detalle and "provisional" not in salida
    siguiente = salida.split("Siguiente paso:")[1]
    carpeta = str(entorno["tmp"] / "resultados" / "cons")
    assert "repite las SATURADO y las de falla técnica antes de juzgar" in siguiente
    assert f"python -m evaluacion.ejecutar --reanudar {carpeta} --repetir-saturadas" in siguiente
    assert "Si es la última repetición, comprueba que los datos de la API no cambiaron" in siguiente
    assert f".venv/bin/python -m evaluacion.verificar_copia --copia {entorno['copia']} --corrida {carpeta}" in siguiente
    assert f"\n     .venv/bin/python -m evaluacion.juez --judge {carpeta}\n" in siguiente
    assert "( ." not in siguiente and "~/" not in siguiente
    assert "corrida.json" not in siguiente


def test_rutas_para_mostrar_dentro_y_fuera_de_docker():
    from evaluacion.ejecutar import REPO, ruta_para_mostrar
    assert ruta_para_mostrar(REPO / "evaluacion" / "resultados" / "A0-r1") == "evaluacion/resultados/A0-r1"
    # la copia queda en evaluacion/datos/: la misma ruta dentro del contenedor (/app) y fuera
    assert ruta_para_mostrar("evaluacion/datos/copia_api.json") == "evaluacion/datos/copia_api.json"
    assert ruta_para_mostrar(REPO / "evaluacion" / "datos" / "copia_api.json") == "evaluacion/datos/copia_api.json"
    assert ruta_para_mostrar("/otra/carpeta") == "/otra/carpeta"


def test_salida_dentro_del_repositorio_o_id_invalido_no_corre(entorno, capsys):
    from evaluacion import ejecutar as modulo
    with pytest.raises(EntornoInvalido, match="--salida: la corrida no puede quedar dentro del repositorio"):
        ejecutar(Opciones(banco=entorno["tmp"] / "banco", salida=modulo.REPO / "evaluacion", corrida="x"),
                 dormir=lambda s: None, obtener_indice=_indice)
    with pytest.raises(EntornoInvalido, match="--corrida"):
        _correr(entorno, corrida="a b")
    assert ModeloFalso.vistos == []
    assert modulo.main(["--corrida", "a/b"]) == 2
    assert capsys.readouterr().err.startswith("No se pudo correr la evaluación: --corrida")


def test_ayuda_sin_marcas_y_con_la_ruta_de_la_copia(capsys):
    from evaluacion import ejecutar as modulo
    with pytest.raises(SystemExit):
        modulo._opciones(["--help"])
    ayuda = capsys.readouterr().out
    assert "``" not in ayuda and "::" not in ayuda
    assert "--banco evaluacion/banco/ \\\n        --copia-api evaluacion/datos/copia_api.json" in ayuda
    assert "--salida SALIDA" in ayuda and "carpeta donde se crea la carpeta de la corrida" in ayuda
    assert "falla técnica" in ayuda


@pytest.mark.parametrize("corrida", [".", "..", "-x", "_x", ".oculta", "a/b", "../fuera", "a b", ""])
def test_corrida_con_id_que_no_empieza_por_letra_o_numero_se_rechaza(entorno, corrida):
    with pytest.raises(EntornoInvalido, match="--corrida: el id debe empezar por una letra o un número"):
        ejecutar(_opciones(entorno, corrida=corrida or "-"), dormir=lambda s: None, obtener_indice=_indice)
    assert ModeloFalso.vistos == [] and not (entorno["tmp"] / "corrida.json").exists()
    assert not (entorno["tmp"] / "resultados").exists() or not any((entorno["tmp"] / "resultados").iterdir())


def test_corrida_que_resolveria_fuera_de_la_salida_se_rechaza(entorno, monkeypatch):
    from evaluacion import ejecutar as modulo
    # aunque el patrón dejara pasar un id, la carpeta resuelta debe quedar dentro de la salida
    monkeypatch.setattr(modulo, "ID_CORRIDA", re.compile(r".+"))
    with pytest.raises(EntornoInvalido, match="saldría de la carpeta de resultados"):
        _correr(entorno, corrida="..")
    # un enlace simbólico con el nombre de la corrida que apunta afuera tampoco sirve
    (entorno["tmp"] / "resultados").mkdir()
    (entorno["tmp"] / "afuera").mkdir()
    (entorno["tmp"] / "resultados" / "enlace").symlink_to(entorno["tmp"] / "afuera")
    with pytest.raises(EntornoInvalido, match="saldría de la carpeta de resultados"):
        _correr(entorno, corrida="enlace")
    assert ModeloFalso.vistos == [] and not any((entorno["tmp"] / "afuera").iterdir())


def test_ids_de_corrida_validos():
    from evaluacion.ejecutar import ID_CORRIDA
    for valido in ("A0-r1", "A0-2026-12-r1", "20261210-101500", "r1.b", "año_1"):
        assert ID_CORRIDA.fullmatch(valido)


def test_errores_del_so_en_espanol(entorno, tmp_path):
    carpeta = tmp_path / "es-carpeta"
    carpeta.mkdir()
    with pytest.raises(EntornoInvalido) as exc:
        _correr(entorno, prompt=carpeta)
    assert "--prompt: no se pudo leer" in str(exc.value) and "es una carpeta, no un archivo" in str(exc.value)
    with pytest.raises(EntornoInvalido) as exc:
        _correr(entorno, prompt=tmp_path / "no-hay.txt")
    assert "no existe" in str(exc.value) and "No such file" not in str(exc.value)
    with pytest.raises(EntornoInvalido) as exc:
        ejecutar(Opciones(banco=tmp_path / "no-hay-banco", salida=entorno["tmp"] / "resultados", corrida="x"),
                 dormir=lambda s: None, obtener_indice=_indice)
    assert "falta un banco válido" in str(exc.value) and "Errno" not in str(exc.value)


# ── servidor MCP caído (infraestructura, no el bot) ─────────────────────────

def _caida_mcp() -> ExceptionGroup:
    """Lo que lanza el cliente MCP cuando el servidor responde 500: el error HTTP dentro del
    ExceptionGroup del grupo de tareas de streamablehttp_client."""
    respuesta = httpx.Response(500, request=httpx.Request("POST", "http://mcp-en-proceso/mcp"))
    error = httpx.HTTPStatusError("Server error '500 Internal Server Error' for url 'http://mcp-en-proceso/mcp'",
                                  request=respuesta.request, response=respuesta)
    return ExceptionGroup("unhandled errors in a TaskGroup", [error])


class McpQueFalla(McpEnProceso):
    """Lista bien (el chequeo previo pasa), pero las llamadas cuyo número está en ``fallan``
    (contando desde 1, en toda la prueba) lanzan como el cliente real ante un 500."""
    fallan: set[int] | None = None  # None: todas fallan
    llamadas = 0

    def call_tool(self, name, arguments):
        McpQueFalla.llamadas += 1
        if McpQueFalla.fallan is None or McpQueFalla.llamadas in McpQueFalla.fallan:
            raise _caida_mcp()
        return super().call_tool(name, arguments)


@pytest.fixture
def mcp_que_falla(monkeypatch):
    McpQueFalla.fallan, McpQueFalla.llamadas = None, 0
    monkeypatch.setattr(c, "McpToolProvider", McpQueFalla)
    return McpQueFalla


MCP_SEGUIDAS = "".join(
    f"  - {{id: MS{n}, tipo: datos, texto: \"¿cuántos sitios hay en la zona {n}?\", respuesta_esperada: x, "
    "herramientas_aceptadas: [[listar_sitios]]}\n" for n in range(1, 5))


def _main(entorno, monkeypatch, corrida: str, solo: str) -> int:
    from evaluacion import ejecutar as modulo
    monkeypatch.setattr("evaluacion.entorno.obtener_indice_wiki", _indice)
    return modulo.main(["--banco", str(entorno["tmp"] / "banco"), "--copia-api", str(entorno["copia"]),
                        "--sesion", "simulada", "--pausa", "0", "--salida", str(entorno["tmp"] / "resultados"),
                        "--corrida", corrida, "--solo", solo])


def test_chequeo_previo_mcp_que_se_cae_tras_la_primera_sesion_no_empieza(entorno, monkeypatch, capsys):
    sesiones = []

    class McpUnaSesion(McpEnProceso):
        def __init__(self, url):
            sesiones.append(url)
            if len(sesiones) > 1:  # como mcp 1.9.0 con anyio 4.16: la segunda sesión ya da 500
                raise _caida_mcp()
            super().__init__(url)

    monkeypatch.setattr(c, "McpToolProvider", McpUnaSesion)
    assert _main(entorno, monkeypatch, "mcp", "B06,F01") == 2
    err = capsys.readouterr().err
    assert ("el servidor MCP «mcp-backend» (http://mcp-en-proceso) no responde después de la primera sesión "
            "(falló la sesión 2 de 3 seguidas): ExceptionGroup: HTTPStatusError: Server error '500") in err
    assert "Es infraestructura, no el bot, y no se gastó nada" in err and "logs mcp-backend" in err
    assert sesiones == ["http://mcp-en-proceso"] * 2  # se detuvo en la que falló
    assert ModeloFalso.vistos == []  # ni una llamada al modelo
    assert not (entorno["tmp"] / "resultados" / "mcp").exists()


def test_chequeo_previo_mcp_que_no_responde_desde_la_primera(entorno, monkeypatch):
    def caido(url):
        raise httpx.ConnectError("All connection attempts failed")

    monkeypatch.setattr(c, "McpToolProvider", caido)
    with pytest.raises(EntornoInvalido) as e:
        _correr(entorno, solo=["B06"])
    assert "el servidor MCP «mcp-backend» (http://mcp-en-proceso) no responde: ConnectError: All connection" in str(e.value)
    assert ModeloFalso.vistos == [] and not (entorno["tmp"] / "resultados" / "prueba").exists()


def test_herramienta_mcp_caida_es_falla_tecnica_y_se_repite(entorno, mcp_que_falla):
    doc = _correr(entorno, solo=["B01", "B06"])
    r = _por_id(doc)
    b06 = r["B06"]
    assert b06["error"] == ("herramienta MCP listar_sitios (mcp-backend) falló por infraestructura: ExceptionGroup: "
                            "HTTPStatusError: Server error '500 Internal Server Error' for url "
                            "'http://mcp-en-proceso/mcp'")
    assert b06["fallas_herramientas"] == [{"servidor": "mcp-backend", "herramienta": "listar_sitios",
                                           "causa": b06["error"].split("infraestructura: ", 1)[1]}]
    # no es falla del bot: fuera de la precisión, sin chequeos ni revisión a mano
    assert not b06["fallo_bot"] and not b06["saturado"] and b06["enrutamiento_ok"] is None
    assert b06["herramientas_ok"] is None and not b06["revisar_a_mano"]
    assert b06["herramientas_usadas"] == ["listar_sitios"] and b06["respuesta"]  # lo que vería la persona
    assert doc["errores"] == {"B06": b06["error"]} and doc["global"]["fallos_bot"] == 0
    assert not r["B01"]["error"] and r["B01"]["fallas_herramientas"] == []
    # el bot no cambia: el registro le entregó al modelo el mismo {"error"} que en producción
    assert "Hay None sitios" in b06["respuesta"]
    # con el servidor arriba, --repetir-saturadas la vuelve a preguntar
    mcp_que_falla.fallan = set()
    doc2 = ejecutar(Opciones(reanudar=Path(doc["_carpeta"]), pausa_s=0, repetir_saturadas=True),
                    dormir=lambda s: None, obtener_indice=_indice)
    b06 = _por_id(doc2)["B06"]
    assert b06["intento"] == 2 and not b06["error"] and b06["fallas_herramientas"] == []
    assert b06["valores"] == {"3": True} and doc2["errores"] == {}


def test_tres_preguntas_seguidas_con_el_mcp_caido_detienen_la_corrida(entorno, monkeypatch, capsys, mcp_que_falla):
    _agregar_preguntas(entorno, MCP_SEGUIDAS)
    # F01 no llama al MCP: no corta ni reinicia la cuenta
    assert _main(entorno, monkeypatch, "caida", "B06,F01,MS1,MS2,MS3") == 2
    err = capsys.readouterr().err
    assert ("No se pudo seguir con la evaluación: el servidor MCP «mcp-backend» falló por infraestructura en 3 "
            "preguntas seguidas (B06, MS1, MS2; la última: ExceptionGroup: HTTPStatusError") in err
    assert "Es infraestructura, no el bot" in err and "logs mcp-backend" in err
    assert "--reanudar" in err and "--repetir-saturadas" in err
    doc = leer_corrida(entorno["tmp"] / "resultados" / "caida")
    assert doc["corrida"]["estado"] == "detenida"
    det = doc["corrida"]["detencion"]
    assert det["causa"] == "infraestructura_mcp" and det["preguntas"] == ["B06", "MS1", "MS2"] and det["pregunta"] == "MS2"
    assert [x["id"] for x in doc["resultados"]] == ["B06", "F01", "MS1", "MS2"]  # MS3 no se preguntó
    assert set(doc["errores"]) == {"B06", "MS1", "MS2"} and doc["global"]["fallos_bot"] == 0


def test_una_llamada_mcp_que_responde_reinicia_la_cuenta(entorno, mcp_que_falla):
    _agregar_preguntas(entorno, MCP_SEGUIDAS)
    mcp_que_falla.fallan = {1, 2, 4, 5}  # B06, MS1 fallan; MS2 responde; MS3, MS4 fallan
    doc = _correr(entorno, solo=["B06", "MS1", "MS2", "MS3", "MS4"])
    assert doc["corrida"]["estado"] == "completa"
    assert set(doc["errores"]) == {"B06", "MS1", "MS3", "MS4"}


def test_respuestas_normales_de_las_herramientas_no_son_falla_tecnica(entorno, monkeypatch):
    class McpQueNoEncuentra(McpEnProceso):
        def call_tool(self, name, arguments):
            # Lo que dicen las herramientas cuando no hay datos: respuestas normales, no infraestructura.
            return {"error": "Hay demasiados sitios que coinciden; filtra por nombre.", "sin_datos": True,
                    "total_sitios": 0}

    monkeypatch.setattr(c, "McpToolProvider", McpQueNoEncuentra)
    _agregar_preguntas(entorno, MCP_SEGUIDAS)
    doc = _correr(entorno, solo=["B06", "MS1", "MS2", "MS3"])
    assert doc["corrida"]["estado"] == "completa" and doc["errores"] == {}
    assert all(x["fallas_herramientas"] == [] and not x["error"] for x in doc["resultados"])
    # y en la corrida normal, con las herramientas reales en el proceso, tampoco
    doc = _correr(entorno, corrida="normal")
    assert all(x["fallas_herramientas"] == [] for x in doc["resultados"])


def test_consola_separa_las_fallas_tecnicas_del_mcp(entorno, monkeypatch, capsys, mcp_que_falla):
    assert _main(entorno, monkeypatch, "cons", "B01,B06") == 0
    salida = capsys.readouterr().out
    assert "Falla técnica (la pregunta no terminó; fuera de la precisión): 1 pregunta — B06" in salida
    assert ("De ellas, 1 porque una herramienta MCP falló por infraestructura (no es el bot): B06. Revisa el "
            "servicio mcp-backend antes de repetirlas.") in salida


# ── arquitectura de la corrida ─────────────────────────────────────────────


class ModeloGroqFalso(ModeloFalso):
    """El mismo guion, como otro proveedor y con el modelo que le pida el perfil."""
    preguntas: list[str] = []

    def __init__(self, modelo: str | None = None) -> None:
        self.modelo = modelo or "modelo-groq-del-env"

    def _reply(self, texto="", llamadas=None) -> ModelReply:
        import time
        return ModelReply(text=texto, tool_calls=llamadas or [],
                          consumo=construir_consumo("groq", self.modelo, time.monotonic(), 1000, 100))

    def converse(self, messages, tools, system=None) -> ModelReply:
        ModeloGroqFalso.preguntas.append(_ultimo_usuario(messages)[0])
        return super().converse(messages, tools, system)


@pytest.fixture
def arquitecturas(entorno, monkeypatch):
    """Una carpeta de arquitecturas de prueba: «actual» (copia de la real), «otra» (otro prompt) y
    «dos» (un agente para los sitios con un perfil de groq, con respaldo). Un paso de prueba manda
    a la ruta «datos» las preguntas que dicen «sitios» o «satura»."""
    import shutil
    from functools import partial

    import yaml

    from app.adapters.arquitectura.cargador import CARPETA, cargar_arquitectura
    from app.domain.services import piezas
    from app.domain.services.piezas.turno import ElegirRuta

    carpeta = entorno["tmp"] / "arquitecturas"
    shutil.copytree(CARPETA, carpeta, ignore=shutil.ignore_patterns("*.py", "__pycache__"))
    base = yaml.safe_load((carpeta / "actual.yaml").read_text(encoding="utf-8"))

    def guardar(nombre, cambiar):
        datos = json.loads(json.dumps(base))
        datos["nombre"] = nombre
        cambiar(datos)
        datos = json.loads(json.dumps(datos))  # sin objetos repetidos: el cargador no admite alias
        (carpeta / f"{nombre}.yaml").write_text(yaml.safe_dump(datos, allow_unicode=True), encoding="utf-8")

    (carpeta / "prompts" / "otro.txt").write_text("Eres otro asistente.\n", encoding="utf-8")
    guardar("otra", lambda d: d["agentes"]["general"].update(prompt=["otro"]))

    def dos(d):
        d["modelos"] = {"rapido": {"proveedor": "groq", "modelo": "modelo-b", "respaldo": ["cerebras"]}}
        d["agentes"]["datos"] = {**d["agentes"]["general"], "modelo": "rapido", "prompt": ["otro"]}
        del d["entradas"]["texto"]["agente"]
        d["entradas"]["texto"]["rutas"] = {"por_defecto": {"agente": "general"}, "datos": {"agente": "datos"}}

    guardar("dos", dos)
    (carpeta / "rota.yaml").write_text("nombre: rota\n", encoding="utf-8")

    monkeypatch.setattr(c, "CARPETA", carpeta)
    monkeypatch.setattr(c, "cargar_arquitectura", partial(cargar_arquitectura, carpeta=carpeta))
    monkeypatch.setitem(c.PROVEEDORES_LLM, "groq", ModeloGroqFalso)
    monkeypatch.setattr(settings, "groq_api_key", "gsk-llave-de-prueba-0123456789")
    original = piezas.CONSTRUCTORES["respuestas_fijas"]

    class Clasificador:
        def __init__(self) -> None:
            self.fijas = original(None)

        def decidir(self, turno):
            if "sitios" in turno.texto or "SATURA" in turno.texto:
                return ElegirRuta("datos")
            return self.fijas.decidir(turno)

    monkeypatch.setitem(piezas.CONSTRUCTORES, "respuestas_fijas", lambda servicios: Clasificador())
    ModeloGroqFalso.preguntas = []
    _limpiar_caches()
    return carpeta


def _reanudar(e, doc, **extra):
    return ejecutar(Opciones(reanudar=Path(doc["_carpeta"]), pausa_s=0, **extra), dormir=lambda s: None,
                    obtener_indice=_indice)


def test_sin_arquitectura_se_mide_actual_con_el_prompt_y_las_herramientas_de_siempre(entorno, monkeypatch):
    import hashlib

    from app.domain.services.agent_orchestrator import SYSTEM_PROMPT

    # El ejecutor no hereda ARQUITECTURA del .env: sin --arquitectura mide «actual».
    monkeypatch.setattr(settings, "arquitectura", "una-que-no-existe")
    doc = _correr(entorno)
    conf, sha = doc["configuracion"], hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest()
    assert set(ModeloFalso.sistemas) == {SYSTEM_PROMPT}
    assert conf["arquitectura"] == "actual"
    assert conf["arquitectura_sha256"] == c.huella_arquitectura(c.get_arquitectura("actual"))
    assert conf["prompt_origen"] == "produccion" and conf["prompt_sha256"] == sha
    assert conf["agentes"] == {"general": {"prompt_sha256": sha, "proveedor": "cerebras", "modelo": "gpt-oss-120b"}}
    assert conf["respaldos_ignorados"] == {} and conf["modelo"] == "gpt-oss-120b"
    assert conf["herramientas_registro"] == sorted(t.name for t in c.armar_tool_registry().list_tools())
    assert doc["entorno"]["llm"] == {"proveedor": "cerebras", "modelo": "gpt-oss-120b", "respaldo": "",
                                     "llave": "presente"}
    assert all(x["modelo"] == "gpt-oss-120b" and x["proveedor"] == "cerebras"
               for r in doc["resultados"] for x in r["llamadas"])  # también las rechazadas


def test_otra_arquitectura_vale_solo_para_esa_corrida(entorno, arquitecturas):
    antes = c.get_llm_provider, c.get_llm_perfil, c.BackendUserDirectory, c.McpToolProvider, settings.arquitectura
    doc = _correr(entorno, arquitectura="otra")
    assert set(ModeloFalso.sistemas) == {"Eres otro asistente."}
    assert doc["configuracion"]["arquitectura"] == "otra"
    assert doc["configuracion"]["prompt_origen"] == "arquitectura"
    assert (c.get_llm_provider, c.get_llm_perfil, c.BackendUserDirectory, c.McpToolProvider,
            settings.arquitectura) == antes
    ModeloFalso.sistemas = []
    assert _correr(entorno, corrida="despues")["configuracion"]["arquitectura"] == "actual"
    assert "Eres otro asistente." not in ModeloFalso.sistemas


@pytest.mark.parametrize("extra,ajuste,mensaje", [
    ({"arquitectura": "no-existe"}, None, "no existe; arquitecturas disponibles"),
    ({"arquitectura": "../actual"}, None, "sin rutas ni extensión"),
    ({"arquitectura": "rota"}, None, "no es válida"),
    ({"arquitectura": "dos"}, "groq_api_key", "falta la llave GROQ_API_KEY"),
    ({"arquitectura": "dos"}, "cerebras_api_key", "falta la llave CEREBRAS_API_KEY"),
    ({"arquitectura": "dos", "modelo": "otro"}, None, "--modelo: solo vale cuando los agentes de chat usan"),
    ({"arquitectura": "dos", "prompt": "p.txt"}, None, "--prompt: solo vale cuando"),
])
def test_arquitectura_que_no_sirve_aborta_sin_gastar(entorno, arquitecturas, monkeypatch, extra, ajuste, mensaje):
    if ajuste:
        monkeypatch.setattr(settings, ajuste, "")
    if "prompt" in extra:
        (entorno["tmp"] / "p.txt").write_text("uno", encoding="utf-8")
        extra = {**extra, "prompt": entorno["tmp"] / "p.txt"}
    with pytest.raises(EntornoInvalido) as error:
        _correr(entorno, **extra)
    assert mensaje in str(error.value)
    assert ModeloFalso.vistos == [] and not (entorno["tmp"] / "resultados" / "prueba").exists()


def test_la_llave_del_env_no_se_pide_si_ningun_agente_de_chat_usa_env_texto(entorno, arquitecturas, monkeypatch):
    import yaml
    datos = yaml.safe_load((arquitecturas / "actual.yaml").read_text(encoding="utf-8"))
    datos.update(nombre="solo-groq", modelos={"rapido": {"proveedor": "groq", "modelo": "modelo-b"}})
    datos["agentes"]["general"]["modelo"] = "rapido"
    (arquitecturas / "solo-groq.yaml").write_text(yaml.safe_dump(datos), encoding="utf-8")
    monkeypatch.setattr(settings, "cerebras_api_key", "")
    monkeypatch.setattr(settings, "gemini_api_key", "")  # el agente de imágenes no se evalúa
    doc = _correr(entorno, arquitectura="solo-groq", solo=["B06"])
    assert doc["entorno"]["llm"]["proveedor"] == "groq" and doc["entorno"]["llm"]["modelo"] == "modelo-b"
    assert doc["modelos_observados"] == ["modelo-b"] and ModeloFalso.modelos_pedidos  # el del .env no se llama
    assert len(ModeloFalso.vistos) == len(ModeloGroqFalso.preguntas) == 2


def test_dos_modelos_quedan_separados_suman_y_sin_respaldos(entorno, arquitecturas):
    from evaluacion import informe

    doc = _correr(entorno, arquitectura="dos", solo=["B06", "B31", "SAT1"])
    filas = _por_id(doc)
    conf = doc["configuracion"]
    assert {a: (v["proveedor"], v["modelo"]) for a, v in conf["agentes"].items()} == {
        "datos": ("groq", "modelo-b"), "general": ("cerebras", "gpt-oss-120b")}
    assert conf["respaldos_ignorados"] == {"datos": ["cerebras"]}
    assert doc["entorno"]["llm"]["modelo"] == "gpt-oss-120b, modelo-b"
    # SAT1 fue por el perfil y no lo atendió: queda SATURADO, sin pasar al respaldo (cerebras).
    assert filas["SAT1"]["saturado"] and not any("SATURA" in v for v in ModeloFalso.vistos
                                                 if v not in ModeloGroqFalso.preguntas)
    assert len(ModeloFalso.vistos) == 4  # B31 (cerebras) 1 + B06 (groq) 2 + SAT1 (groq) 1: sin repetidas
    [rechazada] = filas["SAT1"]["llamadas"]
    assert (rechazada["proveedor"], rechazada["modelo"], rechazada["causa"]) == ("groq", "modelo-b", "HTTP 429")
    assert rechazada["latencia_s"] >= 0 and rechazada["saturado"]
    pagado = doc["totales_bot"]["pagado"]
    assert pagado["por_modelo"] == {"gpt-oss-120b": [120, 30], "modelo-b": [2000, 200]}
    assert (pagado["tokens_entrada"], pagado["tokens_salida"]) == (2120, 230)
    assert (pagado["llamadas_cobradas"], pagado["llamadas_rechazadas"]) == (3, 1)
    costo = informe.costo_tokens(pagado["por_modelo"], {"gpt-oss-120b": [10.0, 100.0], "modelo-b": [1.0, 2.0]})
    assert costo == pytest.approx((120 * 10 + 30 * 100 + 2000 * 1 + 200 * 2) / 1_000_000)


PREVIO_EN_OTRO_MODELO = """
  - id: DM1
    tipo: datos
    texto: ¿y la de metano?
    conversacion: ["¿cuántos sitios hay?", "Hay varios."]
    respuesta_esperada: metano
"""


@pytest.mark.parametrize("con_libro", [True, False])
def test_con_dos_modelos_el_informe_separa_el_consumo_en_las_respuestas(entorno, arquitecturas, con_libro):
    from evaluacion import informe
    from evaluacion.esquema import leer_libro

    precios = {"gpt-oss-120b": [10.0, 100.0], "modelo-b": [1.0, 2.0]}
    _agregar_preguntas(entorno, PREVIO_EN_OTRO_MODELO)
    doc = _correr(entorno, arquitectura="dos", solo=["B31", "DM1"])
    # El turno previo de DM1 va al perfil (dos llamadas) y el medido, al modelo del .env.
    assert _por_id(doc)["DM1"]["por_modelo_previos"] == {"modelo-b": [2000, 200]}
    rep = informe.Repeticion(leer_corrida(Path(doc["_carpeta"]) / ARCHIVO_CORRIDA), {})
    if con_libro:
        rep.libro_bot = leer_libro(Path(doc["_carpeta"]) / "consumo_bot.jsonl")
    esperado = {"gpt-oss-120b": [240, 60], "modelo-b": [2000, 200]}

    costo = informe.costo_repeticion(rep, precios)
    for consumo in (costo["en_respuestas"], costo["bot"]["en_respuestas"], costo["bot"]["pagado"]):
        assert consumo["por_modelo"] == esperado
        assert consumo["costo_usd"] == pytest.approx((240 * 10 + 60 * 100 + 2000 + 200 * 2) / 1_000_000)
    assert not any("," in m for m in informe.resumen_costo([costo], precios, None)["total"]["por_modelo"])

    por_pregunta, _ = informe.consumo_por_pregunta(rep)
    assert por_pregunta["DM1"]["bot"]["por_modelo"] == {"gpt-oss-120b": [120, 30], "modelo-b": [2000, 200]}
    assert por_pregunta["B31"]["bot"]["por_modelo"] == {"gpt-oss-120b": [120, 30]}

    # Sin el total registrado (se suma pregunta por pregunta, sin los turnos previos).
    del rep.corrida["totales_bot"]
    assert informe.consumo_bot(rep.corrida)["por_modelo"] == {"gpt-oss-120b": [240, 60]}


def test_reanudar_con_otra_arquitectura_u_otra_huella_se_rechaza(entorno, arquitecturas):
    doc = _correr(entorno, arquitectura="otra", max_preguntas=1)
    preguntadas = len(ModeloFalso.vistos)
    with pytest.raises(EntornoInvalido, match="se hizo con la arquitectura «otra»"):
        _reanudar(entorno, doc, arquitectura="actual")
    (arquitecturas / "prompts" / "otro.txt").write_text("Cambiado.\n", encoding="utf-8")
    _limpiar_caches()
    with pytest.raises(EntornoInvalido, match="configuracion.arquitectura_sha256"):
        _reanudar(entorno, doc)
    assert len(ModeloFalso.vistos) == preguntadas
    (arquitecturas / "prompts" / "otro.txt").write_text("Eres otro asistente.\n", encoding="utf-8")
    _limpiar_caches()
    seguida = _reanudar(entorno, doc)  # sin --arquitectura: la de la corrida
    assert seguida["configuracion"]["arquitectura"] == "otra" and seguida["corrida"]["estado"] == "completa"


def test_reanudar_una_corrida_anterior_a_las_arquitecturas_no_le_inventa_una(entorno, arquitecturas):
    doc = _correr(entorno, max_preguntas=1)
    ruta = Path(doc["_carpeta"]) / ARCHIVO_CORRIDA
    viejo = json.loads(ruta.read_text(encoding="utf-8"))
    nuevas = ("arquitectura", "arquitectura_sha256", "agentes", "respaldos_ignorados")
    for clave in nuevas:
        del viejo["configuracion"][clave]
    ruta.write_text(json.dumps(viejo), encoding="utf-8")
    with pytest.raises(EntornoInvalido, match="es anterior a las arquitecturas"):
        _reanudar(entorno, doc, arquitectura="otra")
    seguida = _reanudar(entorno, doc)
    assert seguida["corrida"]["estado"] == "completa"
    assert not set(nuevas) & set(leer_corrida(ruta)["configuracion"])


def test_linea_de_comandos_con_arquitectura(entorno, arquitecturas):
    from evaluacion.ejecutar import _opciones as opciones_cli

    assert opciones_cli(["--arquitectura", "otra"]).arquitectura == "otra"
    assert opciones_cli([]).arquitectura is None


# ── clasificador, agentes por intención y consumo por componente ──────────

INTENCION = """
  - {id: X01, tipo: datos, texto: "¿cuántos sitios de monitoreo hay?", respuesta_esperada: x}
  - {id: X02, tipo: proyecto, texto: "¿cuántos sitios hay y qué información de entrevistas tienes?",
     respuesta_esperada: x}
  - {id: X03, tipo: fuera_de_alcance, texto: "¿quién ganó el mundial de fútbol?", respuesta_esperada: x}
  - {id: X04, tipo: proyecto, texto: "¿qué quiere decir olor a huevo podrido? TARDA", respuesta_esperada: x}
  - {id: X05, tipo: proyecto, texto: "¿cuántos sitios hay y qué información de entrevistas RECHAZA400-DATOS?",
     respuesta_esperada: x}
  - {id: X06, tipo: proyecto, texto: "¿cuántos sitios hay y qué información de entrevistas CAE503-DATOS?",
     respuesta_esperada: x}
  - {id: J01, tipo: proyecto, texto: "¿qué es la turba? SIN-JEV", respuesta_esperada: x}
  - {id: J02, tipo: proyecto, texto: "¿qué es un páramo? SIN-JEV", respuesta_esperada: x}
  - {id: J03, tipo: proyecto, texto: "¿qué es un humedal? SIN-JEV", respuesta_esperada: x}
  - {id: J04, tipo: proyecto, texto: "¿qué es una sabana? JEV-401", respuesta_esperada: x}
"""


class ModeloPorParte(ModeloFalso):
    """El guion de siempre. Quien une redacta sin herramientas, y «…-DATOS» falla solo en el agente de datos."""

    def converse(self, messages, tools, system=None) -> ModelReply:
        from app.domain.services.piezas.varios_agentes import INDICACIONES_UNION
        pregunta = _ultimo_usuario(messages)[0]
        if INDICACIONES_UNION in (system or ""):
            return self._reply("Hay 3 sitios y una entrevista de ejemplo.")
        if "-DATOS" in pregunta and "consultar_mediciones" not in {t.name for t in tools}:
            messages = [m if m.role != "user" else type(m)(role="user", text=re.sub(r"\S+-DATOS", "tienes", m.text))
                        for m in messages]
        return super().converse(messages, tools, system)


class JevFalso:
    creados: list["JevFalso"] = []

    def __init__(self, llave, modelo) -> None:
        self.modelo, self.preguntas = modelo, []
        JevFalso.creados.append(self)

    def clasificar(self, pregunta, anterior=None):
        import time

        from app.domain.models import Consumo
        from app.domain.ports.clasificador_intencion import Clasificacion
        self.preguntas.append(pregunta)
        if "SIN-JEV" in pregunta:
            return Clasificacion(causa="tiempo agotado", consumo=Consumo("typesafe", self.modelo, 900, 5, latencia_s=3.0,
                                                                             estimado=True))
        if "JEV-401" in pregunta:
            return Clasificacion(causa="HTTP 401 UNAUTHORIZED",
                                 consumo=Consumo("typesafe", self.modelo, 0, 0, latencia_s=0.08))
        temas = {"datos": 0.9 if "sitio" in pregunta + (anterior or "") else 0.1, "documentos": 0.8 if "entrevistas" in pregunta else 0.1,
                 "campo": 0.7 if "huevo" in pregunta else 0.0, "carga": 0.0}
        return Clasificacion(es_del_tema=0.01 if "fútbol" in pregunta else 0.95, temas=temas,
                             consumo=construir_consumo("typesafe", self.modelo, time.monotonic(), 900, 5))


@pytest.fixture
def con_jev(entorno, monkeypatch):
    JevFalso.creados = []
    monkeypatch.setattr(c, "ClasificadorJev", JevFalso)
    monkeypatch.setitem(c.PROVEEDORES_LLM, "cerebras", ModeloPorParte)
    monkeypatch.setattr(settings, "typesafe_api_key", "ts-llave-de-prueba-0123456789")
    _agregar_preguntas(entorno, INTENCION)
    return entorno


def test_cada_pregunta_guarda_su_ruta_sus_agentes_y_el_consumo_de_cada_componente(con_jev):
    doc = _correr(con_jev, arquitectura="agentes-union", solo=["B01", "B52", "X01", "X02", "X03", "X04"])
    r = _por_id(leer_corrida(Path(doc["_carpeta"])))
    assert {i: (x["ruta"], x["agentes"], x["temas"], x["clasificada"]) for i, x in r.items()} == {
        "B01": (None, [], [], False),
        "B52": ("datos", ["datos"], ["datos"], True),
        "X01": ("datos", ["datos"], ["datos"], True),
        "X02": ("mixta", ["datos", "documentos", "union"], ["datos", "documentos"], True),
        "X03": ("fuera", [], [], True),
        "X04": ("campo", ["campo"], ["campo"], True)}
    assert r["X01"]["es_del_tema"] == 0.95 and r["X01"]["probabilidades"]["datos"] == 0.9
    assert list(r["X02"]["consumo_por_componente"])[0] == "clasificador"
    assert set(r["X02"]["consumo_por_componente"]) == {"clasificador", "agente:datos", "agente:documentos", "union"}
    assert set(r["X03"]["consumo_por_componente"]) == {"clasificador"} and r["X03"]["respuesta_fija"]
    assert r["B01"]["consumo_por_componente"] == {}
    for x in r.values():  # la suma de los componentes es el total de la pregunta
        partes = x["consumo_por_componente"].values()
        assert sum(p["llamadas"] for p in partes) == x["llamadas_llm"]
        assert sum(p["tokens_entrada"] for p in partes) == x["tokens_entrada"]
        assert sum(p["tokens_salida"] for p in partes) == x["tokens_salida"]
    libro = _libro(doc)
    assert {l["parte"] for l in libro if l["pregunta"] == "X02"} == set(r["X02"]["consumo_por_componente"])
    assert sum(l["tokens_entrada"] for l in libro) == doc["totales_bot"]["pagado"]["tokens_entrada"]
    assert doc["configuracion"]["clasificador"] == {
        "proveedor": "jev", "modelo": "jev-1.13.0",
        "umbrales": {"filtro_tema": 0.05, "clasificar_intencion": 0.35}}
    assert set(doc["configuracion"]["agentes"]) == {"datos", "documentos", "campo", "carga", "union", "general"}


PRIMERA_DATOS = {"listar_sitios", "buscar_documentos", "buscar_diccionario", "consultar_mediciones",
                 "consultar_ultima_medicion", "consultar_promedio", "consultar_datos_campo", "consultar_mediciones_chat"}


def test_un_agente_guarda_los_limites_y_lo_que_recibio_en_la_primera_vuelta(con_jev):
    """De punta a punta: motor real, corrida guardada, CSV, juicio sintético e informe."""
    import csv

    from evaluacion import informe
    ids = ["B01", "X01", "X02", "X03", "X04", "J01"]
    doc = _correr(con_jev, arquitectura="un-agente", sesion="ninguna", solo=ids)
    carpeta = Path(doc["_carpeta"])
    corrida = leer_corrida(carpeta)
    assert corrida["configuracion"]["clasificador"]["umbrales"] == {
        "filtro_tema": 0.05, "detectar_temas": 0.2, "detectar_temas.umbral_carga": 0.35}
    assert set(corrida["configuracion"]["agentes"]) == {"general", "carga"}
    r = _por_id(corrida)
    assert {i: (x["ruta"], x["agentes"], x["bloques_prompt"]) for i, x in r.items()} == {
        "B01": (None, [], []), "X03": ("fuera", [], []),
        "X01": ("por_defecto", ["general"], ["registro"]),
        "X02": ("por_defecto", ["general"], ["archivos", "grupos", "registro"]),
        "X04": ("por_defecto", ["general"], []),
        "J01": ("por_defecto", ["general"], ["archivos", "grupos", "registro", "excel"])}
    ofrecidas = {i: set(x["herramientas_ofrecidas"]) for i, x in r.items()}
    assert ofrecidas["X01"] == PRIMERA_DATOS and ofrecidas["B01"] == ofrecidas["X03"] == set()
    assert ofrecidas["X02"] == PRIMERA_DATOS | {"consultar_archivos_subidos", "consultar_observaciones_grupo"}
    assert ofrecidas["X04"] == {"listar_sitios", "buscar_documentos", "buscar_diccionario"}
    assert ofrecidas["J01"] > ofrecidas["X02"]
    # Lo que pidió el modelo queda aparte de lo que consultó el código, y nunca es más que lo usado.
    assert all(x["herramientas_pedidas"] is not None and set(x["herramientas_pedidas"]) <= set(x["herramientas_usadas"])
               for x in r.values())
    with (carpeta / ARCHIVO_PREGUNTAS_CSV).open(encoding="utf-8-sig", newline="") as f:
        filas = {x["id"]: x for x in csv.DictReader(f)}
    assert filas["X02"]["bloques_prompt"] == "archivos; grupos; registro"
    assert set(filas["X01"]["herramientas_ofrecidas"].split("; ")) == PRIMERA_DATOS

    juez = {"completa": True, "juez": {}, "resumen": {}, "resultados": [
        {"id": i, "tipo": "datos", "outcome": "JUZGADA", "resultado": "correcta", "criterios": {}} for i in ids]}
    rep = informe.Repeticion(corrida, juez)
    rep.banco_meta = {i: {"tipo": "datos", "intencion": x} for i, x in {
        "B01": "fija", "X01": "datos", "X02": "mixta", "X03": "fuera", "X04": "campo", "J01": "documentos"}.items()}
    inf = informe.construir_informe([rep])
    assert {k for k, x in inf["intencion"]["cifras"].items() if x} == {
        "rechazos_falsos", "rechazos_falsos_limite", "fuera_detectadas"}
    pagina = informe.html_informe(inf)
    assert "filtro_tema: 0,05 · detectar_temas: 0,20 · detectar_temas.umbral_carga: 0,35" in pagina
    assert "archivos, grupos, registro" in pagina and "no reparte la pregunta por temas" in pagina


def _libro(doc) -> list[dict]:
    from evaluacion.esquema import ARCHIVO_CONSUMO_BOT, leer_libro
    return leer_libro(Path(doc["_carpeta"]) / ARCHIVO_CONSUMO_BOT)


def test_sin_clasificador_la_configuracion_no_lo_nombra_y_el_agente_es_el_general(entorno):
    doc = _correr(entorno, solo=["B06"])
    r = _por_id(doc)["B06"]
    assert "clasificador" not in doc["configuracion"]
    assert (r["ruta"], r["agentes"], r["clasificada"], r["es_del_tema"]) == ("por_defecto", ["general"], False, None)
    assert list(r["consumo_por_componente"]) == ["agente:general"]


def test_dos_corridas_seguidas_no_comparten_clasificador(con_jev):
    antes = c.get_clasificador
    _correr(con_jev, arquitectura="agentes-union", solo=["X01"], corrida="una")
    _correr(con_jev, arquitectura="un-agente", solo=["X01"], corrida="dos")
    _correr(con_jev, arquitectura="agentes-union", solo=["X01"], corrida="tres")
    assert [len(j.preguntas) for j in JevFalso.creados] == [1, 1, 1]
    assert c.get_clasificador is antes and antes.cache_info().currsize == 0


@pytest.mark.parametrize("llave", ["", "COMPLETAR"])
def test_sin_la_llave_del_clasificador_no_arranca(con_jev, monkeypatch, llave):
    monkeypatch.setattr(settings, "typesafe_api_key", llave)
    with pytest.raises(EntornoInvalido, match="TYPESAFE_API_KEY"):
        _correr(con_jev, arquitectura="agentes-union", solo=["X01"])
    assert ModeloFalso.vistos == [] and not JevFalso.creados
    assert not (con_jev["tmp"] / "resultados").exists()
    _correr(con_jev, solo=["X01"])  # «actual» no clasifica: no la pide


def test_si_jev_no_responde_queda_anotado_y_se_repite(con_jev, monkeypatch):
    doc = _correr(con_jev, arquitectura="agentes-union", solo=["J01", "X01"])
    r = _por_id(doc)
    assert r["J01"]["fallas_clasificador"] == ["tiempo agotado"] and r["J01"]["agentes"] == ["general"]
    assert r["J01"]["clasificada"] and r["J01"]["es_del_tema"] is None and r["X01"]["fallas_clasificador"] == []
    # lo que pudo cobrar JEV es consumo desconocido, no tokens inventados
    assert r["J01"]["consumo_por_componente"]["clasificador"] | {"espera_s": 0, "por_modelo": {}} == {
        "llamadas": 1, "tokens_entrada": 0, "tokens_salida": 0, "por_modelo": {}, "espera_s": 0,
        "consumo_perdido": True}
    assert not r["J01"]["saturado"] and not r["J01"]["error"]
    assert any("J01" in a and "agente general" in a for a in doc["avisos"])
    monkeypatch.setattr(JevFalso, "clasificar", lambda self, p, anterior=None: _clasificacion_de_datos())
    otra = _reanudar(con_jev, doc, repetir_saturadas=True)
    assert _por_id(otra)["J01"]["fallas_clasificador"] == [] and _por_id(otra)["J01"]["intento"] == 2
    assert _por_id(otra)["X01"]["intento"] == 1 and otra["avisos"] == []


def _clasificacion_de_datos():
    from app.domain.ports.clasificador_intencion import Clasificacion
    return Clasificacion(es_del_tema=0.9, temas={"datos": 0.9, "documentos": 0, "campo": 0, "carga": 0})


def test_si_jev_falla_en_muchas_la_corrida_se_detiene(con_jev, monkeypatch, capsys):
    from evaluacion import ejecutar as modulo
    monkeypatch.setattr("evaluacion.entorno.obtener_indice_wiki", _indice)
    assert modulo.main(["--banco", str(con_jev["tmp"] / "banco"), "--copia-api", str(con_jev["copia"]), "--pausa", "0",
                        "--salida", str(con_jev["tmp"] / "resultados"), "--corrida", "jev",
                        "--arquitectura", "agentes-union", "--solo", "J01,J02,J03,J04"]) == 2
    error = capsys.readouterr().err
    assert "el clasificador de temas (JEV) no respondió en 3 de 3 preguntas (J01, J02, J03" in error
    assert "agente general" in error and "--repetir-saturadas" in error
    corrida = leer_corrida(con_jev["tmp"] / "resultados" / "jev")["corrida"]
    assert corrida["estado"] == "detenida" and corrida["detencion"]["causa"] == "clasificador"
    assert corrida["detencion"]["preguntas"] == ["J01", "J02", "J03"]


def test_jev_que_falla_a_ratos_tambien_la_detiene(con_jev, monkeypatch):
    from evaluacion.ejecutar import CorridaDetenida
    monkeypatch.setattr("evaluacion.ejecutar.CLASIFICADOR_MINIMO", 2)
    with pytest.raises(CorridaDetenida, match="no respondió en 2 de 7 preguntas"):
        _correr(con_jev, arquitectura="agentes-union", sesion="ninguna",
                solo=["B06", "X01", "X02", "X03", "X06", "J01", "J02"])


def test_un_401_de_jev_la_detiene_en_la_primera_y_nombra_su_llave(con_jev):
    from evaluacion.ejecutar import CorridaDetenida
    with pytest.raises(CorridaDetenida, match="TypeSafe.*TYPESAFE_API_KEY"):
        _correr(con_jev, arquitectura="agentes-union", solo=["J04"])


def test_en_una_mixta_un_agente_caido_no_borra_la_respuesta(con_jev):
    doc = _correr(con_jev, arquitectura="agentes-union", solo=["X05", "X06"])
    r = _por_id(doc)
    for x in r.values():
        assert x["agentes_fallaron"] == ["datos"] and x["respuesta"].startswith("Hay 3 sitios")
    # la petición del bot fue inválida: se juzga lo que respondió
    assert not r["X05"]["saturado"] and r["X05"]["fallo_bot"] is None
    # el proveedor no atendió: no muestra lo que el bot sabe hacer y se repite
    assert r["X06"]["saturado"] and r["X06"]["causa_saturado"] == "HTTP 503"


def test_consola_muestra_el_clasificador_y_los_tokens_por_componente(con_jev, monkeypatch, capsys):
    from evaluacion import ejecutar as modulo
    monkeypatch.setattr("evaluacion.entorno.obtener_indice_wiki", _indice)
    assert modulo.main(["--banco", str(con_jev["tmp"] / "banco"), "--copia-api", str(con_jev["copia"]), "--pausa", "0",
                        "--salida", str(con_jev["tmp"] / "resultados"), "--corrida", "cons",
                        "--arquitectura", "agentes-union", "--solo", "X01,J01"]) == 0
    salida = capsys.readouterr().out
    assert "Clasificador: jev-1.13.0 · umbrales: filtro_tema 0,05 · clasificar_intencion 0,35" in salida
    assert "Tokens por componente (sin turnos previos): clasificador 905 · datos 300 · general 150" in salida
    assert "y las que quedaron sin clasificador antes de juzgar" in salida


def test_consola_muestra_los_dos_limites_de_detectar_temas(con_jev, capsys):
    from evaluacion.ejecutar import imprimir_resumen
    imprimir_resumen(_correr(con_jev, arquitectura="un-agente", solo=["X01"]))
    assert ("umbrales: filtro_tema 0,05 · detectar_temas 0,20 · detectar_temas.umbral_carga 0,35"
            in capsys.readouterr().out)


def test_el_informe_lee_la_corrida_con_sus_rutas_y_componentes(con_jev):
    """De punta a punta: motor real, corrida guardada, juicio sintético e informe."""
    from evaluacion import informe
    ids = ["B01", "B06", "X01", "X02", "X03", "X04"]
    doc = _correr(con_jev, arquitectura="agentes-union", solo=ids)
    corrida = leer_corrida(Path(doc["_carpeta"]))
    juez = {"completa": True, "juez": {}, "resumen": {}, "resultados": [
        {"id": i, "tipo": "datos", "outcome": "JUZGADA", "resultado": "correcta", "criterios": {}} for i in ids]}
    rep = informe.Repeticion(corrida, juez)
    intenciones = {"B01": "fija", "B06": "datos", "X01": "datos", "X02": "mixta", "X03": "fuera", "X04": "campo"}
    rep.banco_meta = {i: {"tipo": "datos", "intencion": x} for i, x in intenciones.items()}
    inf = informe.construir_informe([rep], precios={"gpt-oss-120b": [1, 1], "jev-1.13.0": [1, 1]})
    exactitud = inf["intencion"]["cifras"]["exactitud"]
    assert (exactitud["parte"], exactitud["casos"]) == (5, 5)
    total = inf["consumo_componentes"]["total"]
    assert total["por_modelo"]["jev-1.13.0"] == [900 * 5, 5 * 5]
    assert informe._juntar_modelos([x["por_modelo"] for x in inf["consumo_componentes"]["componentes"].values()]) \
        == total["por_modelo"]
    assert "Agente documentos" in informe.html_informe(inf)
