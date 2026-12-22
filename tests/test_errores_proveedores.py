"""Formato único de errores de los proveedores y de los servidores de herramientas.

HTTP simulado y llave falsa: sin red ni modelos reales.
"""

from __future__ import annotations

import logging

import httpx
import pytest
import requests

from app.adapters.llm.anthropic import AnthropicProvider
from app.adapters.llm.cerebras import CerebrasProvider
from app.adapters.llm.gemini import GeminiProvider
from app.adapters.llm.groq import GroqProvider
from app.adapters.llm.ollama import OllamaProvider
from app.adapters.vision.gemini_imagenes import GeminiImagenes
from app.bootstrap import container as c
from app.config import settings
from app.domain.models import Message
from app.domain.ports.llm_provider import ProveedorNoDisponible
from evaluacion.medicion import CAUSA_CONEXION, CAUSA_SIN_TIEMPO, clasificar_rechazo

LLAVE = "clave-falsa-0123456789"
TEXTO = "texto-libre-del-proveedor"
CUERPO = {"error": {"code": 400, "status": "INVALID_ARGUMENT", "type": "TIPO", "message": f"{TEXTO} {LLAVE}"}}
MENSAJES = [Message(role="user", text="hola")]
COMPATIBLES = [("groq", GroqProvider), ("cerebras", CerebrasProvider), ("gemini", GeminiProvider)]


@pytest.fixture(autouse=True)
def llaves(monkeypatch):
    for campo in ("groq_api_key", "cerebras_api_key", "gemini_api_key", "anthropic_api_key"):
        monkeypatch.setattr(settings, campo, LLAVE)
    monkeypatch.setattr(settings, "ollama_base_url", f"http://usuario:{LLAVE}@ollama.invalid")


def _httpx_responde(monkeypatch, estado=None, error=None, cabeceras=None):
    def send(self, peticion, **kwargs):
        if error:
            raise error(f"{TEXTO} {LLAVE}", request=peticion)
        # Los reintentos de las librerías no esperan.
        return httpx.Response(estado, json=CUERPO, headers={"retry-after-ms": "1", **(cabeceras or {})},
                              request=peticion)

    monkeypatch.setattr(httpx.Client, "send", send)


def _requests_responde(monkeypatch, estado=None, error=None):
    def send(self, peticion, **kwargs):
        if error:
            raise error(f"{TEXTO} {peticion.url}")
        respuesta = requests.Response()
        respuesta.status_code, respuesta.url, respuesta.reason = estado, peticion.url, TEXTO
        respuesta.request = peticion
        return respuesta

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)


def _fallar_y_registrar(llamar, caplog, nivel) -> Exception:
    """La llamada falla y quien la usa la registra con su traza, como hacen los servicios."""
    with caplog.at_level(nivel):
        try:
            llamar()
        except Exception as exc:
            logging.getLogger("uvicorn.error").warning("no se pudo: %s", exc, exc_info=True)
            return exc
    pytest.fail("la llamada debía fallar")


def _solo_formato_unico(caplog, esperado: str, registros=None) -> None:
    """`registros`: cuáles revisar; sin ellos, todos, también los de las librerías."""
    registros = caplog.records if registros is None else registros
    escrito = "".join(caplog.handler.format(r) + str(vars(r)) for r in registros)
    assert esperado in escrito
    assert TEXTO not in escrito and LLAVE not in escrito


NIVELES = pytest.mark.parametrize("nivel", [logging.INFO, logging.DEBUG], ids=["info", "debug"])


@NIVELES
@pytest.mark.parametrize("nombre, clase", COMPATIBLES)
@pytest.mark.parametrize("estado", [400, 429, 500])
def test_compatibles_con_openai(monkeypatch, caplog, nivel, nombre, clase, estado):
    _httpx_responde(monkeypatch, estado)
    exc = _fallar_y_registrar(lambda: clase().converse(MENSAJES, []), caplog, nivel)
    assert isinstance(exc, ProveedorNoDisponible)
    assert str(exc) == f"{nombre}: HTTP {estado} INVALID_ARGUMENT"
    _solo_formato_unico(caplog, str(exc))


@NIVELES
@pytest.mark.parametrize("error, tipo", [(httpx.ConnectError, "APIConnectionError"),
                                         (httpx.ReadTimeout, "APITimeoutError")])
def test_compatibles_sin_respuesta(monkeypatch, caplog, nivel, error, tipo):
    _httpx_responde(monkeypatch, error=error)
    exc = _fallar_y_registrar(lambda: GroqProvider().converse(MENSAJES, []), caplog, nivel)
    assert str(exc) == f"groq: {tipo}"
    # Sin respuesta no hay texto del proveedor: en DEBUG la librería anota el error de red local
    # antes de que llegue al adaptador, así que aquí se revisa lo que escribe la app.
    _solo_formato_unico(caplog, str(exc), [r for r in caplog.records if r.name == "uvicorn.error"])


@NIVELES
def test_imagenes(monkeypatch, caplog, nivel):
    _httpx_responde(monkeypatch, 400)
    modelo = GeminiImagenes(LLAVE, "modelo-de-prueba")
    exc = _fallar_y_registrar(lambda: modelo.preguntar(b"x", "image/png", "mira"), caplog, nivel)
    assert str(exc) == "gemini: HTTP 400 INVALID_ARGUMENT"
    _solo_formato_unico(caplog, str(exc))


@NIVELES
def test_anthropic(monkeypatch, caplog, nivel):
    _httpx_responde(monkeypatch, 400)
    exc = _fallar_y_registrar(lambda: AnthropicProvider().converse(MENSAJES, []), caplog, nivel)
    # No pasa al respaldo: eso no cambia.
    assert not isinstance(exc, ProveedorNoDisponible)
    assert str(exc) == "anthropic: HTTP 400 INVALID_ARGUMENT"
    _solo_formato_unico(caplog, str(exc))


@NIVELES
@pytest.mark.parametrize("fallo, esperado", [({"estado": 500}, "ollama: HTTP 500"),
                                             ({"error": requests.ConnectionError}, "ollama: ConnectionError")])
def test_ollama(monkeypatch, caplog, nivel, fallo, esperado):
    _requests_responde(monkeypatch, **fallo)
    exc = _fallar_y_registrar(lambda: OllamaProvider().converse(MENSAJES, []), caplog, nivel)
    assert not isinstance(exc, ProveedorNoDisponible)
    assert str(exc) == esperado
    _solo_formato_unico(caplog, esperado)


@pytest.mark.parametrize("fallo, clasificacion", [
    ({"estado": 429}, ("HTTP 429", False)),
    ({"estado": 500}, ("HTTP 500", False)),
    ({"estado": 503}, ("HTTP 503", False)),
    ({"estado": 400}, ("HTTP 400", True)),
    ({"error": httpx.ReadTimeout}, (CAUSA_SIN_TIEMPO, False)),
    ({"error": httpx.ConnectError}, (CAUSA_CONEXION, False)),
])
def test_la_clasificacion_de_rechazos_no_cambia(monkeypatch, fallo, clasificacion):
    _httpx_responde(monkeypatch, **fallo)
    with pytest.raises(ProveedorNoDisponible) as e:
        CerebrasProvider().converse(MENSAJES, [])
    assert clasificar_rechazo(e.value) == clasificacion


@pytest.mark.parametrize("cabeceras, espera", [({"retry-after": "7"}, 7.0), ({}, 20), ({"retry-after": "x"}, 20)])
def test_la_espera_por_cuota_no_cambia(monkeypatch, cabeceras, espera):
    _httpx_responde(monkeypatch, 429, cabeceras=cabeceras)
    with pytest.raises(ProveedorNoDisponible) as e:
        GroqProvider().converse(MENSAJES, [])
    assert e.value.espera == espera


def test_servidor_de_herramientas_sin_respuesta(monkeypatch, caplog, capsys):
    def caido(url):
        raise ConnectionError(f"{TEXTO} {url}")

    for get in ("get_rag_service", "get_depurador", "get_wiki", "get_observaciones_grupo"):
        monkeypatch.setattr(c, get, lambda: None)
    monkeypatch.setattr(c, "PgVectorStore", lambda: None)
    monkeypatch.setattr(c, "McpToolProvider", caido)
    monkeypatch.setattr(settings, "mcp_servers", f"datos=http://usuario:{LLAVE}@mcp.invalid/mcp")
    with caplog.at_level(logging.DEBUG):
        registro = c.armar_tool_registry()
    assert "MCP el servidor «datos» no responde (ConnectionError)" in caplog.text
    escrito = caplog.text + "".join(capsys.readouterr())
    assert TEXTO not in escrito and LLAVE not in escrito and "mcp.invalid" not in escrito
    assert registro.list_tools()  # el chat sigue con las herramientas locales
