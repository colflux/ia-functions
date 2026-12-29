"""Fallas de infraestructura de los servidores MCP (evaluacion/infra_mcp.py), sin red."""

from __future__ import annotations

import pytest

from evaluacion.entorno import EntornoInvalido
from evaluacion.infra_mcp import VigiaMcp, chequear_servidores, describir, falla_en_resultado


class _Proveedor:
    def __init__(self, resultado=None, error: Exception | None = None) -> None:
        self.resultado, self.error = resultado, error
        self.ocultas = ["guardar"]

    def list_tools(self):
        return ["listar_sitios"]

    def call_tool(self, name, arguments):
        if self.error:
            raise self.error
        return self.resultado


@pytest.mark.parametrize("resultado", [
    {"error": "Hay demasiados sitios que coinciden; filtra por nombre."},
    {"sin_datos": True, "mensaje": "No hay mediciones de CO2 en ese sitio."},
    {"error": "No hay ningún sitio cuyo nombre contenga 'x'."},
    {"result": "texto plano de la herramienta"},
    {"result": "Error executing tool listar_sitios: 1 validation error for listar_sitiosArguments"},
    {},
    None,
])
def test_respuestas_normales_no_son_infraestructura(resultado):
    assert falla_en_resultado(resultado) is None


@pytest.mark.parametrize("texto", [
    "Error executing tool listar_sitios: Server error '503 Service Unavailable' for url 'https://api/x'",
    "Error executing tool consultar_mediciones: [Errno 111] Connection refused",
    "Error executing tool consultar_mediciones: All connection attempts failed",
    "Error executing tool consultar_promedio: timed out",
])
def test_error_de_transporte_dentro_del_servidor_es_infraestructura(texto):
    assert falla_en_resultado({"result": texto}) == texto


def test_un_4xx_de_la_api_dentro_del_servidor_no_es_infraestructura():
    assert falla_en_resultado({"result": "Error executing tool listar_sitios: Client error '404 Not Found'"}) is None


def test_describir_abre_el_exception_group():
    grupo = ExceptionGroup("unhandled errors in a TaskGroup", [ConnectionError("Connection refused")])
    assert describir(grupo) == "ExceptionGroup: ConnectionError: Connection refused"
    assert describir(TimeoutError()) == "TimeoutError"


def test_vigia_anota_sin_cambiar_lo_que_ve_el_registro():
    vigia = VigiaMcp({"colflux-backend": "http://mcp/mcp"})
    normal = vigia.fabrica(lambda url: _Proveedor({"error": "demasiados sitios"}))("http://mcp/mcp")
    assert normal.call_tool("listar_sitios", {}) == {"error": "demasiados sitios"}
    assert normal.list_tools() == ["listar_sitios"] and normal.ocultas == ["guardar"]
    caido = vigia.fabrica(lambda url: _Proveedor(error=RuntimeError("500")))("http://mcp/mcp")
    with pytest.raises(RuntimeError):  # se vuelve a lanzar: el ToolRegistry hace lo de producción
        caido.call_tool("consultar_mediciones", {"gas": "CO2"})
    marca = 0
    assert [(l.servidor, l.herramienta, l.ok, l.causa) for l in vigia.desde(marca)] == [
        ("colflux-backend", "listar_sitios", True, None),
        ("colflux-backend", "consultar_mediciones", False, "RuntimeError: 500")]


def test_chequeo_abre_varias_sesiones_por_servidor_y_para_en_la_que_falla():
    abiertas = []

    def abrir(url):
        abiertas.append(url)
        if url == "http://b/mcp" and abiertas.count(url) == 3:
            raise ExceptionGroup("unhandled errors in a TaskGroup", [RuntimeError("HTTP 500")])
        return _Proveedor()

    with pytest.raises(EntornoInvalido) as e:
        chequear_servidores({"a": "http://a/mcp", "b": "http://b/mcp"}, abrir)
    assert abiertas == ["http://a/mcp"] * 3 + ["http://b/mcp"] * 3
    assert "el servidor MCP «b» (http://b/mcp) no responde después de la primera sesión (falló la sesión 3 de 3" in str(e.value)
    chequear_servidores({}, abrir)  # sin servidores no hay nada que chequear


def test_chequeo_servidor_sin_herramientas():
    class Vacio(_Proveedor):
        def list_tools(self):
            return []

    with pytest.raises(EntornoInvalido, match="no ofrece ninguna herramienta en la sesión 1 de 3"):
        chequear_servidores({"a": "http://a/mcp"}, lambda url: Vacio())
