"""Conexiones reutilizadas con JEV: un servidor HTTP local de verdad, sin red ni proveedores.

Cada petición se identifica por el puerto de origen: dos peticiones con el mismo puerto usaron la
misma conexión. El servidor puede cerrar las conexiones ociosas por su cuenta, como lo hace un
proveedor real, para probar que una conexión muerta no hace fallar la pregunta.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.adapters.clasificacion import jev
from app.adapters.clasificacion.jev import ClasificadorJev
from app.domain.ports.llm_provider import ProveedorNoDisponible

LLAVE = "clave-falsa-0123456789"
MODELO = "jev-1.13.0"
PREGUNTA = "cuanto metano marco la turbera de prueba"
PROBABILIDADES = {"es_del_tema": 0.97, "datos": 0.91, "documentos": 0.08, "campo": 0.62, "carga": 0.03}


class _Manejador(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # conexiones persistentes, como las de los proveedores reales
    server_version = "servidor-local"

    def do_POST(self) -> None:
        servidor = self.server
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        with servidor.candado:
            servidor.puertos.append(self.client_address[1])
            estado = servidor.estado
        if estado == 200 and self.path.endswith("/chat/completions"):
            cuerpo = json.dumps({
                "id": "prueba", "object": "chat.completion", "created": 0, "model": "modelo-de-prueba",
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": "respuesta de prueba"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}}).encode()
        elif estado == 200:
            cuerpo = json.dumps({"model": MODELO, "usage": {"input_tokens": 10, "output_tokens": 2},
                                 "answers": {n: {"type": "noul", "noul": p}
                                             for n, p in PROBABILIDADES.items()}}).encode()
        else:
            cuerpo = b'{"error": {"message": "fallo de prueba"}}'
        self.send_response(estado)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def log_message(self, *_args) -> None:  # sin ruido en la salida de pytest
        pass


class Servidor(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, ociosa_s: float | None = None) -> None:
        manejador = type("Manejador", (_Manejador,), {"timeout": ociosa_s})  # cierra la conexión ociosa
        super().__init__(("127.0.0.1", 0), manejador)
        self.candado = threading.Lock()
        self.puertos: list[int] = []
        self.estado = 200
        self.hilo = threading.Thread(target=self.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    def __enter__(self) -> "Servidor":
        self.hilo.start()
        return self

    def __exit__(self, *_args) -> None:
        self.shutdown()
        self.server_close()


@pytest.fixture
def sin_proxy(monkeypatch):
    """El sandbox pasa todo por su proxy; el servidor de prueba es local y va directo."""
    for variable in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")


def _clasificador_contra(url: str, monkeypatch, **opciones) -> ClasificadorJev:
    monkeypatch.setenv("TYPESAFE_BASE_URL", url)
    return ClasificadorJev(LLAVE, MODELO, **opciones)


# ── JEV: la conexión sobrevive a una pausa de varios segundos ─────────────

def test_jev_dos_preguntas_separadas_mas_de_5_segundos_usan_la_misma_conexion(sin_proxy, monkeypatch):
    with Servidor() as servidor:
        clasificador = _clasificador_contra(servidor.url, monkeypatch)
        assert clasificador.clasificar(PREGUNTA).disponible
        time.sleep(6)  # más que los 5 s de la librería por defecto
        assert clasificador.clasificar(PREGUNTA).disponible
    assert len(servidor.puertos) == 2
    assert servidor.puertos[0] == servidor.puertos[1], "la segunda pregunta abrió otra conexión"


def test_jev_mantiene_los_plazos_y_no_reintenta(sin_proxy, monkeypatch):
    with Servidor() as servidor:
        clasificador = _clasificador_contra(servidor.url, monkeypatch)
        assert clasificador._plazo_s == jev.PLAZO_S
        assert clasificador._cliente._http_client.timeout.read == jev.PLAZO_S
        servidor.estado = 500
        r = clasificador.clasificar(PREGUNTA)
    assert not r.disponible
    assert len(servidor.puertos) == 1, "una falla del proveedor no debe reintentar"


def test_jev_una_conexion_que_el_servidor_ya_cerro_no_hace_fallar_la_pregunta(sin_proxy, monkeypatch):
    # El servidor cierra la conexión ociosa a los 1 s; la pausa de 3 s supera ese plazo pero no
    # los 30 s del cliente, así que el cliente cree que sigue viva.
    with Servidor(ociosa_s=1) as servidor:
        clasificador = _clasificador_contra(servidor.url, monkeypatch)
        assert clasificador.clasificar(PREGUNTA).disponible
        time.sleep(3)
        r = clasificador.clasificar(PREGUNTA)
    assert r.disponible and r.causa == ""
    assert len(servidor.puertos) == 2


# ── Proveedor de modelos (API compatible con OpenAI) ──────────────────────

def _proveedor_contra(url: str):
    from app.adapters.llm.openai_compatible import OpenAICompatibleProvider
    return OpenAICompatibleProvider(api_key=LLAVE, base_url=f"{url}/v1", model="modelo-de-prueba")


def _conversar(proveedor) -> object:
    from app.domain.models import Message
    return proveedor.converse([Message(role="user", text=PREGUNTA)], tools=[])


def test_proveedor_dos_llamadas_separadas_mas_de_5_segundos_usan_la_misma_conexion(sin_proxy):
    with Servidor() as servidor:
        proveedor = _proveedor_contra(servidor.url)
        assert _conversar(proveedor).text == "respuesta de prueba"
        time.sleep(6)
        assert _conversar(proveedor).text == "respuesta de prueba"
    assert len(servidor.puertos) == 2
    assert servidor.puertos[0] == servidor.puertos[1], "la segunda llamada abrió otra conexión"


def test_proveedor_mantiene_los_plazos_y_no_reintenta(sin_proxy):
    with Servidor() as servidor:
        proveedor = _proveedor_contra(servidor.url)
        assert proveedor._client.timeout == 45  # TIEMPO_MAXIMO, igual que antes
        assert proveedor._client.max_retries == 0
        servidor.estado = 500
        with pytest.raises(ProveedorNoDisponible):
            _conversar(proveedor)
    assert len(servidor.puertos) == 1, "una falla del proveedor no debe reintentar"


def test_proveedor_una_conexion_que_el_servidor_ya_cerro_no_hace_fallar_la_llamada(sin_proxy):
    with Servidor(ociosa_s=1) as servidor:
        proveedor = _proveedor_contra(servidor.url)
        assert _conversar(proveedor).text == "respuesta de prueba"
        time.sleep(3)
        assert _conversar(proveedor).text == "respuesta de prueba"
    assert len(servidor.puertos) == 2
