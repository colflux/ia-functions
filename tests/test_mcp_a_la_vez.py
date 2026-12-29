"""El servidor MCP atiende varias consultas a la vez, sin cambiar lo que ve el modelo.

El servidor es el real (`python -m mcp_server`, por HTTP) y el cliente el de la app; el backend es un
doble HTTP en esta máquina. Sin red externa, base de datos ni modelos."""

import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

from app.adapters.tools.mcp_tool_provider import McpToolProvider, SIN_RESPUESTA
from app.config import settings
from mcp_server.__main__ import MAX_HERRAMIENTAS_A_LA_VEZ, ServidorEnHilos, app as servidor_mcp
from mcp_server.tools.datos import consultar_datos_campo
from mcp_server.tools.lugares import agrupar_sitios
from mcp_server.tools.mediciones import consultar_promedio, consultar_ultima_medicion
from mcp_server.tools.mediciones_gei import consultar_mediciones
from mcp_server.tools.sitios import listar_sitios

RAIZ = Path(__file__).resolve().parents[1]
HERRAMIENTAS = (listar_sitios, consultar_mediciones, consultar_datos_campo, consultar_promedio,
                consultar_ultima_medicion, agrupar_sitios)
DEMORA = 0.5
ESPERA_MAXIMA = 20


class BackendLento(ThreadingHTTPServer):
    """Responde series vacías tras `demora` segundos, o cuando se abra la compuerta."""

    daemon_threads = True
    request_queue_size = 64

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Peticion)
        self.candado = threading.Condition()
        self.compuerta = threading.Event()
        self.reiniciar()

    def reiniciar(self, demora=0.0, estado=200, cerrada=False):
        self.demora, self.estado = demora, estado
        self.activas = self.maximo = self.total = 0
        self.compuerta.clear() if cerrada else self.compuerta.set()


class _Peticion(BaseHTTPRequestHandler):
    def do_GET(self):
        s = self.server
        with s.candado:
            s.activas += 1
            s.total += 1
            s.maximo = max(s.maximo, s.activas)
            s.candado.notify_all()
        time.sleep(s.demora)
        s.compuerta.wait(ESPERA_MAXIMA)
        with s.candado:
            s.activas -= 1
        cuerpo = json.dumps({"resultados": []}).encode()
        self.send_response(s.estado)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def log_message(self, *args):
        pass


def _puerto_libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _esperar_puerto(puerto: int, proceso: subprocess.Popen) -> None:
    fin = time.monotonic() + ESPERA_MAXIMA
    while time.monotonic() < fin:
        assert proceso.poll() is None, "el servidor MCP no arrancó"
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", puerto)) == 0:
                return
        time.sleep(0.05)
    pytest.fail("el servidor MCP no abrió su puerto")


@pytest.fixture(scope="module")
def backend():
    servidor = BackendLento()
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    yield servidor
    servidor.compuerta.set()
    servidor.shutdown()
    servidor.server_close()


@pytest.fixture(scope="module")
def cliente(backend):
    puerto = _puerto_libre()
    entorno = {**os.environ, "MCP_PORT": str(puerto), "MCP_CACHE_SEGUNDOS": "0",
               "BACKEND_API_BASE_URL": f"http://127.0.0.1:{backend.server_port}"}
    proceso = subprocess.Popen([sys.executable, "-m", "mcp_server"], cwd=RAIZ, env=entorno,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        _esperar_puerto(puerto, proceso)
        yield McpToolProvider(f"http://127.0.0.1:{puerto}/mcp")
    finally:
        proceso.terminate()
        proceso.wait(ESPERA_MAXIMA)


def consultar(cliente, cuantas: int) -> tuple[list[dict], float]:
    """`cuantas` consultas a la vez, cada una con su sesión MCP, como dos personas distintas."""
    inicio = time.monotonic()
    with ThreadPoolExecutor(cuantas) as hilos:
        resultados = list(hilos.map(lambda _: cliente.call_tool("consultar_mediciones", {"gas": "CH4"}),
                                    range(cuantas)))
    return resultados, time.monotonic() - inicio


def test_tres_consultas_a_la_vez_tardan_como_una(cliente, backend):
    backend.reiniciar(demora=DEMORA)
    _, una = consultar(cliente, 1)
    peticiones = backend.total
    backend.reiniciar(demora=DEMORA)

    resultados, tres = consultar(cliente, 3)

    assert backend.total == 3 * peticiones and backend.maximo == 3
    assert not any("result" in r for r in resultados), resultados  # «result»: texto de un error
    # Una detrás de otra serían al menos dos demoras más que una sola.
    assert tres < una + DEMORA * peticiones, (una, tres)


def test_las_que_no_caben_esperan_su_turno(cliente, backend):
    backend.reiniciar(cerrada=True)
    cuantas = MAX_HERRAMIENTAS_A_LA_VEZ + 4
    with ThreadPoolExecutor(1) as aparte:
        todas = aparte.submit(consultar, cliente, cuantas)
        try:
            with backend.candado:
                assert backend.candado.wait_for(
                    lambda: backend.activas >= MAX_HERRAMIENTAS_A_LA_VEZ, ESPERA_MAXIMA / 2)
            time.sleep(DEMORA)  # margen para que entraran más, si el tope no las frenara
            assert backend.maximo == MAX_HERRAMIENTAS_A_LA_VEZ
        finally:
            backend.compuerta.set()
        resultados, _ = todas.result(ESPERA_MAXIMA)
    assert len(resultados) == cuantas and not any("result" in r for r in resultados), resultados
    assert backend.maximo == MAX_HERRAMIENTAS_A_LA_VEZ


def test_una_consulta_que_no_termina_vence_y_la_siguiente_funciona(cliente, backend, monkeypatch):
    backend.reiniciar(cerrada=True)
    monkeypatch.setattr(settings, "mcp_plazo_consulta_s", DEMORA * 2)
    inicio = time.monotonic()
    vencida = cliente.call_tool("consultar_mediciones", {"gas": "CH4"})
    assert vencida == {"error": SIN_RESPUESTA, "sin_respuesta": True}
    assert time.monotonic() - inicio < ESPERA_MAXIMA / 2
    backend.compuerta.set()
    monkeypatch.undo()
    assert "result" not in cliente.call_tool("consultar_mediciones", {"gas": "CH4"})


def antes() -> FastMCP:
    """El registro de antes: las mismas funciones en un FastMCP sin envolver."""
    servidor = FastMCP("antes")
    for fn in HERRAMIENTAS:
        servidor.add_tool(fn)
    return servidor


def declaraciones(servidor: FastMCP) -> list[dict]:
    return [t.model_dump() for t in asyncio.run(servidor.list_tools())]


def test_el_modelo_ve_lo_mismo_que_antes(cliente):
    esperadas = declaraciones(antes())
    assert [t["name"] for t in esperadas] == [fn.__name__ for fn in HERRAMIENTAS]
    assert declaraciones(servidor_mcp) == esperadas
    por_http = [(s.name, s.description, s.parameters) for s in cliente.list_tools()]
    assert por_http == [(t["name"], t["description"], t["inputSchema"]) for t in esperadas
                        if t["name"] not in cliente.ocultas]
    assert "agrupar_sitios" in [t["name"] for t in esperadas] and cliente.ocultas == ["agrupar_sitios"]


def test_un_error_de_la_herramienta_llega_igual(cliente, backend):
    def falla(motivo: str) -> dict:
        raise ValueError(motivo)

    def mensaje(clase, argumentos) -> str:
        servidor = clase("errores")
        servidor.add_tool(falla)
        with pytest.raises(ToolError) as error:
            asyncio.run(servidor.call_tool("falla", argumentos))
        return str(error.value)

    for argumentos in ({"motivo": "se rompió"}, {}):  # dentro de la función y al validar
        assert mensaje(ServidorEnHilos, argumentos) == mensaje(FastMCP, argumentos)

    backend.reiniciar(estado=500)
    respuesta = cliente.call_tool("consultar_mediciones", {"gas": "CH4"})
    assert respuesta["result"].startswith("Error executing tool consultar_mediciones: ")
    assert "500" in respuesta["result"]
