"""Contrato del chat web con ia-functions (sin red ni BD): formas de las respuestas, lo que el
frontend envía y cómo se traducen los errores del backend.

El frontend vive en otro repositorio; su lado del contrato se fija aquí con las formas que
documentan el README y los esquemas (``CargaDocumentoResponse`` en el frontend == ``CargaResponse``
aquí; no se renombra código de producción).
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app.domain.models import ModelReply, ToolCall
from tests.doble_backend import BASE, ERRORES_JSON, ERRORES_NO_JSON, instalar

pytest.importorskip("fastapi")
pytest.importorskip("multipart")

SESION = {"Authorization": "Token sesion-de-prueba"}


@pytest.fixture
def cliente(rutas_falsas):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import routes
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app)


def _requeridos(modelo) -> set[str]:
    return set(modelo.model_json_schema().get("required", []))


def _campos(modelo) -> set[str]:
    return set(modelo.model_fields)


# ── formas de las respuestas ──────────────────────────────────────────────

def test_esquemas_obligatorios_y_opcionales():
    from app.api.schemas import CargaResponse, ChatRequest, ChatResponse, HistorialResponse
    assert _campos(ChatResponse) == {"answer", "sources", "herramientas", "pendiente_de_confirmacion", "descargas"}
    assert _requeridos(ChatResponse) == {"answer", "sources"}
    assert _campos(CargaResponse) == {"aceptado", "mensaje", "tipo", "fragmentos", "archivo", "pendiente",
                                      "faltantes", "reintentar", "lugar"}
    assert _requeridos(CargaResponse) == {"aceptado", "mensaje"}
    assert _requeridos(HistorialResponse) == {"messages"}
    assert _campos(ChatRequest) == {"message", "usuario", "token"} and _requeridos(ChatRequest) == {"message"}


def test_chat_con_herramientas_y_pendiente_de_confirmacion(cliente, rutas_falsas):
    rutas_falsas["get_orchestrator"].return_value.respond.return_value = {
        "answer": "Resumen listo.", "tools_used": ["registrar_medicion"],
        "sources": [{"source": "wiki", "content": "texto", "score": 0.9}],
        "pending_confirmation": {"sitio": 105, "gas": "CO2"},
        "descargas": [{"archivo": "excel/a.xlsx", "nombre": "colflux.xlsx", "filas": 3, "hojas": ["h"]}],
    }
    r = cliente.post("/chat", json={"message": "medí CO2"})
    assert r.status_code == 200
    assert r.json() == {
        "answer": "Resumen listo.", "herramientas": ["registrar_medicion"],
        "sources": [{"source": "wiki", "content": "texto", "score": 0.9}],
        "pendiente_de_confirmacion": {"sitio": 105, "gas": "CO2"},
        "descargas": [{"archivo": "excel/a.xlsx", "nombre": "colflux.xlsx", "filas": 3, "hojas": ["h"]}]}


def test_chat_sin_pendiente_ni_descargas_trae_los_valores_por_defecto(cliente, rutas_falsas):
    rutas_falsas["get_orchestrator"].return_value.respond.return_value = {
        "answer": "Hola", "sources": [], "tools_used": [], "pending_confirmation": None}
    assert cliente.post("/chat", json={"message": "hola"}).json() == {
        "answer": "Hola", "sources": [], "herramientas": [], "pendiente_de_confirmacion": None, "descargas": []}


def test_historial_bienvenida_y_enlaces(cliente, rutas_falsas):
    from app.domain.models import Message
    repo = rutas_falsas["get_conversation_repository"].return_value
    repo.recent_messages.return_value = [Message(role="user", text="hola"), Message(role="assistant", text="¡Hola!")]
    r = cliente.get("/chat/historial", params={"usuario": "ana", "limite": 500})
    assert r.json() == {"messages": [{"role": "user", "content": "hola"}, {"role": "assistant", "content": "¡Hola!"}]}
    assert repo.recent_messages.call_args.args[:2] == ("ana", 100)  # el límite se acota a 100

    b = cliente.get("/bienvenida")
    assert set(b.json()) == {"texto"} and isinstance(b.json()["texto"], str) and b.json()["texto"]

    carga = rutas_falsas["get_carga_documentos"].return_value
    carga.enlace_imagen.return_value = carga.enlace_descarga.return_value = "https://bucket.test/f?firma=1"
    assert cliente.get("/documentos/imagen", params={"archivo": "documentos/imagen/a.jpg"}).json() == {
        "url": "https://bucket.test/f?firma=1"}
    assert cliente.get("/documentos/descargar", params={"archivo": "documentos/a.pdf"}, headers=SESION).json() == {
        "url": "https://bucket.test/f?firma=1"}

    rutas_falsas["get_descargas"].return_value.enlace.return_value = "https://bucket.test/x.xlsx"
    assert cliente.get("/descargas/excel", params={"archivo": "excel/x.xlsx"}).json() == {
        "url": "https://bucket.test/x.xlsx"}
    rutas_falsas["get_descargas"].return_value.enlace.return_value = None
    nulo = cliente.get("/descargas/excel", params={"archivo": "excel/no.xlsx"})
    assert nulo.status_code == 404 and isinstance(nulo.json()["detail"], str)


# ── lo que el frontend ENVÍA ──────────────────────────────────────────────

def test_chat_envia_json_con_message_y_opcionales_usuario_y_token(cliente, rutas_falsas):
    respond = rutas_falsas["get_orchestrator"].return_value.respond
    respond.return_value = {"answer": "ok", "sources": [], "tools_used": [], "pending_confirmation": None}
    cliente.post("/chat", json={"message": "hola"})
    assert respond.call_args.args == ("hola", "anonimo", None)
    cliente.post("/chat", json={"message": "hola", "usuario": "ana", "token": "abc123"})
    assert respond.call_args.args == ("hola", "ana", "Token abc123")  # el token viaja como «Token …»
    falta = cliente.post("/chat", json={"usuario": "ana"})
    # Validación nativa de FastAPI: 422 con «detail» como LISTA (no como string); el frontend no puede
    # asumir string en este caso.
    assert falta.status_code == 422 and isinstance(falta.json()["detail"], list)


def test_documentos_multipart_con_todos_los_campos_y_cabecera(cliente, rutas_falsas):
    from app.domain.services.carga_documentos import ResultadoCarga
    carga = rutas_falsas["get_carga_documentos"].return_value
    carga.max_bytes = 1000
    carga.verificar_permiso.return_value = {"nivel": "reportador"}
    carga.subir.return_value = ResultadoCarga(True, "Guardado.", "datos", 2, "documentos/datos/a.csv", lugar="Vereda X")
    r = cliente.post(
        "/documentos", headers=SESION,
        files={"archivo": ("a.csv", b"x,y\n1,2\n", "text/csv")},
        data={"descripcion": "datos de CH4", "lugar": "Vereda X", "complementos": "uno\n\n  dos  \n",
              "latitud": "4.6", "longitud": "-73.5", "precision": "12.5"})
    assert r.status_code == 200
    assert r.json() == {"aceptado": True, "mensaje": "Guardado.", "tipo": "datos", "fragmentos": 2,
                        "archivo": "documentos/datos/a.csv", "pendiente": False, "faltantes": [],
                        "reintentar": False, "lugar": "Vereda X"}
    carga.verificar_permiso.assert_called_with("Token sesion-de-prueba")
    usuario, auth, nombre, contenido, tipo, desc, complementos, lugar, gps = carga.subir.call_args.args
    assert (auth, nombre, contenido, tipo, desc) == ("Token sesion-de-prueba", "a.csv", b"x,y\n1,2\n", "text/csv",
                                                     "datos de CH4")
    assert complementos == ["uno", "dos"]  # separados por saltos de línea, sin vacíos
    assert (lugar, gps) == ("Vereda X", (4.6, -73.5, 12.5))


def test_documentos_sin_gps_ni_complementos_y_archivo_obligatorio(cliente, rutas_falsas):
    from app.domain.services.carga_documentos import ResultadoCarga
    carga = rutas_falsas["get_carga_documentos"].return_value
    carga.max_bytes = 1000
    carga.subir.return_value = ResultadoCarga(False, "Falta algo.", pendiente=True, faltantes=["sitio"])
    r = cliente.post("/documentos", headers=SESION, files={"archivo": ("a.txt", b"hola", "text/plain")},
                     data={"descripcion": "d", "lugar": "l", "latitud": "4.6"})  # sin longitud: no hay GPS
    assert r.json()["pendiente"] is True and r.json()["faltantes"] == ["sitio"]
    assert carga.subir.call_args.args[6:] == ([], "l", None)
    sin_archivo = cliente.post("/documentos", headers=SESION, data={"descripcion": "d", "lugar": "l"})
    assert sin_archivo.status_code == 422 and isinstance(sin_archivo.json()["detail"], list)


def test_descripcion_y_lugar_envian_json_con_una_clave_y_authorization(cliente, rutas_falsas):
    from app.domain.services.carga_documentos import ResultadoCarga
    carga = rutas_falsas["get_carga_documentos"].return_value
    carga.revisar_descripcion.return_value = ResultadoCarga(True, "")
    r = cliente.post("/documentos/descripcion", json={"descripcion": "entrevista a don Ejemplo"}, headers=SESION)
    assert r.json()["aceptado"] is True and r.json()["mensaje"] == ""
    carga.verificar_permiso.assert_called_with("Token sesion-de-prueba")
    carga.revisar_descripcion.assert_called_with("entrevista a don Ejemplo")

    lugar = MagicMock(sitio_cercano=None, avisos=[])
    lugar.resumen.return_value = "Vereda X, Municipio"
    carga.revisar_lugar.return_value = lugar
    r = cliente.post("/documentos/lugar", json={"lugar": "Vereda X"}, headers=SESION)
    assert r.json()["aceptado"] is True and r.json()["lugar"] == "Vereda X, Municipio"
    assert r.json()["mensaje"] == "Lugar: Vereda X, Municipio."
    carga.revisar_lugar.assert_called_with("Vereda X")
    for ruta, mal in (("/documentos/descripcion", {"lugar": "x"}), ("/documentos/lugar", {"descripcion": "x"})):
        assert cliente.post(ruta, json=mal, headers=SESION).status_code == 422


# ── errores: la ruta responde {detail: string} con los mismos códigos ──────

class _Usuarios:
    """UserDirectory real del backend sobre el doble HTTP."""

    @staticmethod
    def real():
        from app.adapters.auth.backend_user_directory import BackendUserDirectory
        return BackendUserDirectory(BASE)


def _carga_real(usuarios, almacen="bucket", llm=None):
    from app.adapters.backend.data_model import BackendDataModel
    from app.domain.services.carga_documentos import CargaDocumentos
    llm = llm or MagicMock(converse=MagicMock(return_value=ModelReply(text='{"relacionado": true, "motivo": ""}')))
    return CargaDocumentos(usuarios, MagicMock() if almacen == "bucket" else almacen, llm, MagicMock(), MagicMock(),
                           None, 1000, BackendDataModel(BASE))


def _detail_string(r, estado):
    assert r.status_code == estado, r.text
    assert set(r.json()) == {"detail"} and isinstance(r.json()["detail"], str) and r.json()["detail"]


@pytest.fixture
def con_carga_real(rutas_falsas, monkeypatch):
    def armar(errores=None, nivel="reportador", **kw):
        doble = instalar(monkeypatch, errores, nivel)
        rutas_falsas["get_carga_documentos"].return_value = _carga_real(_Usuarios.real(), **kw)
        return doble
    return armar


@pytest.mark.parametrize("ruta", ["/documentos/descripcion", "/documentos/lugar"])
def test_sin_cabecera_authorization_es_401_detail(cliente, con_carga_real, ruta):
    doble = con_carga_real()
    cuerpo = {"descripcion": "entrevista de campo sobre el páramo"} if "descripcion" in ruta else {"lugar": "Vereda X"}
    _detail_string(cliente.post(ruta, json=cuerpo), 401)
    assert doble.peticiones == []  # ni siquiera se consulta al backend


def test_documentos_y_descargar_sin_authorization_son_401(cliente, con_carga_real):
    con_carga_real()
    r = cliente.post("/documentos", files={"archivo": ("a.txt", b"x", "text/plain")}, data={"lugar": "x"})
    _detail_string(r, 401)
    _detail_string(cliente.get("/documentos/descargar", params={"archivo": "documentos/a.pdf"}), 401)


def test_backend_401_detail_en_auth_me_es_sin_sesion_401(cliente, con_carga_real):
    doble = con_carga_real({r"/api/auth/me/": "401_detail"})
    r = cliente.post("/documentos/descripcion", json={"descripcion": "entrevista de campo sobre el páramo"},
                     headers=SESION)
    _detail_string(r, 401)
    assert ("GET", "/api/auth/me/") in {(m, p) for m, p, _ in doble.peticiones}
    assert doble.peticiones[0][2]["authorization"] == "Token sesion-de-prueba"


def test_backend_403_en_auth_me_tambien_es_sin_sesion(cliente, con_carga_real):
    con_carga_real({r"/api/auth/me/": "403_detail"})
    _detail_string(cliente.get("/documentos/descargar", params={"archivo": "documentos/a.pdf"}, headers=SESION), 401)


def test_backend_404_error_en_auth_me_es_usuario_sin_nivel_403(cliente, con_carga_real):
    con_carga_real({r"/api/auth/me/": "404_error"})
    r = cliente.post("/documentos/descripcion", json={"descripcion": "entrevista de campo sobre el páramo"},
                     headers=SESION)
    _detail_string(r, 403)
    assert "reportador" in r.json()["detail"]


def test_nivel_insuficiente_403_y_reportador_pasa(cliente, con_carga_real):
    con_carga_real(nivel="investigador")
    cuerpo = {"descripcion": "entrevista de campo sobre el páramo"}
    _detail_string(cliente.post("/documentos/descripcion", json=cuerpo, headers=SESION), 403)
    con_carga_real(nivel="reportador")
    assert cliente.post("/documentos/descripcion", json=cuerpo, headers=SESION).json()["aceptado"] is True


def test_authorization_que_no_es_token_es_401_sin_llamar_al_backend(cliente, con_carga_real):
    doble = con_carga_real()
    r = cliente.post("/documentos/descripcion", json={"descripcion": "entrevista de campo sobre el páramo"},
                     headers={"Authorization": "Bearer otro"})
    _detail_string(r, 401)
    assert doble.peticiones == []


@pytest.mark.parametrize("error", [e for e in ERRORES_JSON + ERRORES_NO_JSON if e not in ("401_detail", "403_detail", "404_error", "404_html")])
def test_405_y_500_del_backend_en_auth_me_son_502_generico(cliente, con_carga_real, error):
    """405 (cuerpo vacío, {"error"} o {"detail"}) y 500 en HTML: error genérico, sin traza ni excepción."""
    con_carga_real({r"/api/auth/me/": error})
    for r in (cliente.post("/documentos/descripcion", json={"descripcion": "entrevista de campo sobre el páramo"},
                           headers=SESION),
              cliente.get("/documentos/descargar", params={"archivo": "documentos/a.pdf"}, headers=SESION)):
        _detail_string(r, 502)
        assert "Intenta de nuevo" in r.json()["detail"] and "405" not in r.text and "500" not in r.text


def test_404_en_html_de_auth_me_se_lee_hoy_como_usuario_sin_nivel(cliente, con_carga_real):
    """Comportamiento ACTUAL, documentado: BackendUserDirectory trata todo 404 como «cuenta sin usuario
    de dominio», aunque el cuerpo sea HTML (ruta inexistente o proxy caído). Resulta en 403, no en 502."""
    con_carga_real({r"/api/auth/me/": "404_html"})
    r = cliente.post("/documentos/descripcion", json={"descripcion": "entrevista de campo sobre el páramo"},
                     headers=SESION)
    _detail_string(r, 403)


def test_bucket_no_disponible_es_503_y_enlaces_inexistentes_404(cliente, con_carga_real):
    con_carga_real(almacen=None)
    _detail_string(cliente.post("/documentos/descripcion", json={"descripcion": "entrevista de campo sobre el páramo"},
                                headers=SESION), 503)
    con_carga_real()
    _detail_string(cliente.get("/documentos/imagen", params={"archivo": "../etc/passwd"}), 404)
    _detail_string(cliente.get("/documentos/descargar", params={"archivo": "documentos/_huellas/x"}, headers=SESION), 404)


def test_imagen_sin_bucket_503_y_con_fallo_del_bucket_502(cliente, con_carga_real):
    con_carga_real(almacen=None)
    _detail_string(cliente.get("/documentos/imagen", params={"archivo": "documentos/imagen/a.jpg"}), 503)
    carga = _carga_real(_Usuarios.real())
    carga._almacen.enlace_descarga.side_effect = RuntimeError("bucket caído")
    with pytest.raises(Exception):  # sin la ruta: el servicio traduce a ErrorDeCarga
        carga.enlace_descarga("documentos/a.pdf")
    from app.domain.services.carga_documentos import ErrorDeCarga
    with pytest.raises(ErrorDeCarga) as exc:
        carga.enlace_imagen("documentos/imagen/a.jpg")
    assert exc.value.estado == 502


@pytest.mark.parametrize("error", ERRORES_JSON + ERRORES_NO_JSON)
def test_lugar_sigue_funcionando_si_los_sitios_del_backend_fallan(cliente, con_carga_real, error):
    """/api/geo/sitios/ en error (405 vacío, JSON o HTML): no hay excepción y el paso de lugar responde."""
    con_carga_real({r"/api/geo/sitios/": error})
    r = cliente.post("/documentos/lugar", json={"lugar": "Vereda La Esperanza, Cundinamarca"}, headers=SESION)
    assert r.status_code == 200 and r.json()["aceptado"] in (True, False) and isinstance(r.json()["mensaje"], str)


def test_lugar_invalido_es_200_con_aceptado_false_no_error(cliente, con_carga_real):
    con_carga_real()
    r = cliente.post("/documentos/lugar", json={"lugar": "x"}, headers=SESION)
    assert r.status_code == 200 and r.json()["aceptado"] is False and r.json()["mensaje"]


# ── el agente sigue respondiendo cuando el backend falla ──────────────────

class _LLMGuion:
    """Pide una herramienta y luego responde con lo que vea en su resultado."""

    def __init__(self, herramienta: str, argumentos: dict) -> None:
        self.herramienta, self.argumentos, self.resultados = herramienta, argumentos, []

    def converse(self, messages, tools, system=None):
        vistos = [m for m in messages if m.role == "tool"]
        if not vistos:
            return ModelReply(tool_calls=[ToolCall(self.herramienta, self.argumentos)])
        self.resultados = [m.tool_result for m in vistos]
        return ModelReply(text="No pude consultar el backend ahora; intenta más tarde.")


class _Repo:
    def __init__(self):
        self.turnos = []

    def recent_messages(self, *a):
        return []

    def save_turn(self, usuario, pregunta, respuesta, herramientas, pendiente):
        self.turnos.append((pregunta, respuesta, herramientas))

    def latest_pending(self, *a):
        return None

    def resolve_pending(self, *a):
        pass


class _HerramientasMcp:
    """Las herramientas de mcp_server en el mismo proceso, sobre el backend doble."""

    def __init__(self):
        from mcp_server.tools.datos import consultar_datos_campo
        from mcp_server.tools.mediciones import consultar_promedio, consultar_ultima_medicion
        from mcp_server.tools.mediciones_gei import consultar_mediciones
        from mcp_server.tools.sitios import listar_sitios
        self._f = {f.__name__: f for f in (listar_sitios, consultar_mediciones, consultar_datos_campo,
                                           consultar_promedio, consultar_ultima_medicion)}

    def list_tools(self):
        from app.domain.models import ToolSpec
        return [ToolSpec(n, n, {"type": "object", "properties": {}}) for n in self._f]

    def call_tool(self, name, arguments):
        return self._f[name](**arguments)


@pytest.mark.parametrize("error", ERRORES_JSON + ERRORES_NO_JSON)
@pytest.mark.parametrize("herramienta,argumentos,ruta", [
    ("listar_sitios", {"filtro": "Calostros"}, r"/api/geo/sitios/"),
    ("consultar_promedio", {"gas": "CH4", "sitio": "105"}, r"/api/geo/resumen/"),
    ("consultar_datos_campo", {"tipo": "clima", "proyecto": "Proyecto"}, r"/api/proyectos/"),
])
def test_el_agente_responde_aunque_el_backend_falle(monkeypatch, herramienta, argumentos, ruta, error):
    from app.domain.services.agent_orchestrator import AgentOrchestrator
    from app.domain.services.tool_registry import ToolRegistry
    from mcp_server import backend_client
    monkeypatch.setattr(backend_client, "BACKEND_API_BASE_URL", BASE)
    instalar(monkeypatch, {ruta: error})
    llm = _LLMGuion(herramienta, argumentos)
    repo = _Repo()
    resultado = AgentOrchestrator(llm, ToolRegistry([_HerramientasMcp()]), repo).respond("pregunta de prueba", "ana")
    assert resultado["answer"] and resultado["tools_used"] == [herramienta]
    # el modelo recibió un resultado de error genérico, no una excepción ni un cuerpo HTML
    assert llm.resultados and "error" in llm.resultados[0] and "<h1>" not in str(llm.resultados[0])
    assert repo.turnos


def test_herramientas_de_sesion_ante_errores_del_backend(monkeypatch):
    from app.adapters.backend.data_model import BackendDataModel
    from app.adapters.tools.mediciones_chat_tool_provider import MedicionesChatToolProvider
    from app.adapters.tools.observaciones_grupo_tool_provider import ObservacionesGrupoToolProvider
    from app.domain.services.contexto import autorizacion_actual
    usuarios = _Usuarios.real()
    marca = autorizacion_actual.set("Token abc")
    try:
        for error in ERRORES_JSON + ERRORES_NO_JSON:
            instalar(monkeypatch, {r"/api/auth/me/": error})
            mediciones = MedicionesChatToolProvider(usuarios, BackendDataModel(BASE))
            usuario, problema = mediciones._usuario()
            assert (usuario, bool(problema)) == (None, True) or (usuario == {} and error in ("404_error", "404_html"))
            assert isinstance(problema, str) and "Traceback" not in problema
            grupo = ObservacionesGrupoToolProvider(MagicMock(), usuarios)
            # sin sesión válida (o sin poder verificarla) no se muestran las observaciones de grupos
            assert grupo._con_sesion() is (error == "404_error" or error == "404_html")  # {} es «cuenta sin nivel»: hay sesión
    finally:
        autorizacion_actual.reset(marca)
