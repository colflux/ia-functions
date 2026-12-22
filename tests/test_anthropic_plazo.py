"""El plazo del cliente de Anthropic: cuando no contesta a tiempo, la pregunta sigue con el respaldo.

Sin modelos: HTTP simulado o un servidor mudo en esta máquina, y llave falsa."""

import socket
import time

import httpx
import pytest

from app.adapters.llm import anthropic as adaptador
from app.adapters.llm.anthropic import AnthropicProvider
from app.adapters.llm.errores import ErrorProveedor
from app.adapters.llm.failover import FailoverProvider
from app.adapters.llm.openai_compatible import PAUSA_CUOTA, TIEMPO_MAXIMO
from app.config import settings
from app.domain.models import Message, ModelReply
from app.domain.ports.llm_provider import LLMProvider, ProveedorNoDisponible

MENSAJES = [Message(role="user", text="hola")]


class Respaldo(LLMProvider):
    def converse(self, messages, tools, system=None):
        return ModelReply(text="contesta el respaldo")


@pytest.fixture(autouse=True)
def llave(monkeypatch):
    monkeypatch.setattr(settings, "anthropic_api_key", "clave-falsa")


@pytest.fixture
def envios(monkeypatch):
    """Lo que se le envió a Anthropic; `envios.contesta` dice qué pasa con cada envío."""
    class Envios(list):
        contesta = None
        cabeceras = {"retry-after-ms": "1"}

    vistos = Envios()

    def send(self, peticion, **kwargs):
        vistos.append(peticion)
        if isinstance(vistos.contesta, int):
            return httpx.Response(vistos.contesta, json={}, headers=vistos.cabeceras, request=peticion)
        raise vistos.contesta("sin respuesta", request=peticion)

    monkeypatch.setattr(httpx.Client, "send", send)
    return vistos


def test_el_plazo_es_el_de_los_demas_proveedores(envios):
    envios.contesta = httpx.ReadTimeout
    with pytest.raises(ErrorProveedor, match="^anthropic: APITimeoutError$"):
        AnthropicProvider().converse(MENSAJES, [])
    (peticion,) = envios  # un solo intento: reintentar multiplicaría el plazo
    assert set(peticion.extensions["timeout"].values()) == {TIEMPO_MAXIMO}


def test_un_servidor_que_no_contesta_se_deja_al_vencer_el_plazo(monkeypatch):
    with socket.create_server(("127.0.0.1", 0)) as mudo:
        monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{mudo.getsockname()[1]}")
        monkeypatch.setattr(adaptador, "TIEMPO_MAXIMO", 0.3)
        inicio = time.monotonic()
        reply = FailoverProvider([AnthropicProvider(), Respaldo()]).converse(MENSAJES, [])
        assert reply.text == "contesta el respaldo" and 0.2 < time.monotonic() - inicio < 3


@pytest.mark.parametrize("contesta", [httpx.ReadTimeout, httpx.ConnectError, 402, 429, 500, 529])
def test_si_no_puede_atender_actua_el_respaldo(envios, contesta):
    envios.contesta = contesta
    assert FailoverProvider([AnthropicProvider(), Respaldo()]).converse(MENSAJES, []).text == "contesta el respaldo"
    assert len(envios) == 1


@pytest.mark.parametrize("estado", [400, 401, 404])
def test_una_peticion_rechazada_no_pasa_al_respaldo(envios, estado):
    envios.contesta = estado
    with pytest.raises(ErrorProveedor) as e:
        FailoverProvider([AnthropicProvider(), Respaldo()]).converse(MENSAJES, [])
    assert not isinstance(e.value, ProveedorNoDisponible) and str(e.value) == f"anthropic: HTTP {estado}"


@pytest.mark.parametrize("cabeceras, espera", [
    ({"retry-after": "7"}, 7), ({"retry-after": "1.5"}, 1.5), ({}, PAUSA_CUOTA),
    ({"retry-after": "Wed, 09 Dec 2026 10:00:00 GMT"}, PAUSA_CUOTA), ({"retry-after": "nan"}, PAUSA_CUOTA),
    ({"retry-after": "inf"}, PAUSA_CUOTA), ({"retry-after": "-5"}, PAUSA_CUOTA)])
def test_tras_un_429_descansa_lo_que_pide_y_va_directo_al_respaldo(envios, monkeypatch, cabeceras, espera):
    envios.contesta, envios.cabeceras = 429, cabeceras
    reloj = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: reloj[0])
    cadena = FailoverProvider([AnthropicProvider(), Respaldo()])
    for pasado, enviados in ((0, 1), (espera - 0.1, 1), (espera + 0.1, 2)):
        reloj[0] = 1000.0 + pasado
        assert cadena.converse(MENSAJES, []).text == "contesta el respaldo"
        assert len(envios) == enviados
