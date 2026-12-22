"""Caché y conexión de ``mcp_server/backend_client.py``, contra un servidor de prueba local."""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

httpx = pytest.importorskip("httpx")

from mcp_server import backend_client as bc  # noqa: E402

SITIOS = "/api/geo/sitios/"
RESUMEN = "/api/geo/resumen/"


def _geojson(**props) -> bytes:
    return json.dumps({"features": [{"geometry": {"coordinates": [-73.5, 4.6]}, "properties": {
        "id": 105, "nombre": "Calostros", "vereda": "Uno", **props}}]}).encode()


class Servidor(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Manejador)
        self.pedidas: list[tuple[str, dict, int, str | None]] = []  # ruta, params, puerto, cookie
        self.respuestas: list[tuple[int, bytes]] = []  # se gastan antes que la normal
        self.pausa = 0.0
        self.cerrar_sin_avisar = False  # cierra tras responder, sin «Connection: close»
        self.cortar_reutilizadas = False  # lee la petición en una conexión usada y cierra


class Manejador(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    atendidas = 0

    def do_GET(self):
        s: Servidor = self.server
        url = urlsplit(self.path)
        params = {k: v[0] for k, v in parse_qs(url.query).items()}
        s.pedidas.append((url.path, params, self.client_address[1], self.headers.get("cookie")))
        if s.cortar_reutilizadas and self.atendidas:
            self.close_connection = True
            return
        self.atendidas += 1
        time.sleep(s.pausa)
        estado, cuerpo = s.respuestas.pop(0) if s.respuestas else (200, _geojson(gas=params.get("gas")))
        self.send_response(estado)
        self.send_header("Content-Length", str(len(cuerpo)))
        self.send_header("Set-Cookie", "sessionid=ajena")
        self.end_headers()
        self.wfile.write(cuerpo)
        if s.cerrar_sin_avisar:
            self.close_connection = True

    def log_message(self, *_):
        pass


@pytest.fixture
def servidor(monkeypatch):
    s = Servidor()
    threading.Thread(target=s.serve_forever, daemon=True).start()
    monkeypatch.setattr(bc, "BACKEND_API_BASE_URL", f"http://127.0.0.1:{s.server_address[1]}")
    monkeypatch.setattr(bc, "MCP_CACHE_SEGUNDOS", 300)
    monkeypatch.setattr(bc, "_cliente", None)
    bc.limpiar_cache()
    yield s
    bc.limpiar_cache()
    s.shutdown()
    s.server_close()


def _rutas(s: Servidor) -> list[str]:
    return [p[0] for p in s.pedidas]


def test_dos_consultas_seguidas_descargan_una_vez(servidor):
    assert bc.get_sitios() == bc.get_sitios()
    bc.resolve_sitio("Calostros 105")
    bc.sitios_cerca(4.6, -73.5)
    assert _rutas(servidor) == [SITIOS]


def test_los_resumenes_se_guardan_por_sus_parametros(servidor):
    for _ in range(2):
        for gas in ("CO2", "CH4"):
            assert bc.get_resumen("sitio", gas=gas)["features"][0]["properties"]["gas"] == gas
        bc.get_geo_ids()
    assert _rutas(servidor) == [RESUMEN] * 3


def test_series_proyectos_y_datos_no_se_guardan(servidor):
    for _ in range(2):
        bc.get_series()
        bc.get_mediciones()
        bc.get_datos(3, "cos")
    assert len(servidor.pedidas) == 6


def test_vence_al_pasar_el_tiempo(servidor, monkeypatch):
    reloj = [1000.0]
    monkeypatch.setattr(bc.time, "monotonic", lambda: reloj[0])
    bc.get_sitios()
    reloj[0] += 299
    bc.get_sitios()
    assert len(servidor.pedidas) == 1
    reloj[0] += 1
    bc.get_sitios()
    assert len(servidor.pedidas) == 2


def test_con_cero_no_se_guarda(servidor, monkeypatch):
    monkeypatch.setattr(bc, "MCP_CACHE_SEGUNDOS", 0)
    for _ in range(2):
        bc.get_sitios()
        bc.get_geo_ids()
    assert len(servidor.pedidas) == 4 and not bc._guardadas


@pytest.mark.parametrize("estado,cuerpo", [
    (500, b"<h1>Server Error</h1>"), (404, _geojson()), (302, _geojson()),
    (200, b"<h1>mantenimiento</h1>"), (200, b'{"features": [{"properties'),
    (200, b'{"detail": "no"}'), (200, b"[]"), (200, b'{"features": [null]}'),
])
def test_un_error_o_una_respuesta_danada_no_se_guarda(servidor, estado, cuerpo):
    servidor.respuestas = [(estado, cuerpo)]
    try:
        bc.get_resumen("sitio")
    except Exception:
        pass
    assert not bc._guardadas
    assert bc.get_resumen("sitio")["features"][0]["properties"]["id"] == 105
    bc.get_resumen("sitio")
    assert len(servidor.pedidas) == 2


def test_varios_hilos_una_sola_descarga_sin_mezclar(servidor):
    servidor.pausa = 0.2
    gases = ["CO2", "CH4", "N2O"] * 8
    with ThreadPoolExecutor(len(gases)) as hilos:
        salidas = list(hilos.map(lambda g: bc.get_resumen("sitio", gas=g), gases))
    assert [s["features"][0]["properties"]["gas"] for s in salidas] == gases
    assert sorted(p[1]["gas"] for p in servidor.pedidas) == ["CH4", "CO2", "N2O"]


def test_con_varios_hilos_un_error_no_repite_descargas_ni_se_queda(servidor):
    servidor.pausa = 0.3
    servidor.respuestas = [(500, b"")]

    def pedir(_):
        try:
            bc.get_sitios()
        except httpx.HTTPStatusError:
            return "error"

    with ThreadPoolExecutor(8) as hilos:
        assert list(hilos.map(pedir, range(8))) == ["error"] * 8
    assert len(servidor.pedidas) == 1 and not bc._en_curso
    assert bc.get_sitios()


def test_quien_recibe_no_altera_lo_guardado(servidor):
    for _ in range(2):  # la recién descargada y la que sale de la caché
        resumen = bc.get_resumen("sitio")
        resumen["features"][0]["properties"]["id"] = 0
        resumen["features"].clear()
        sitios = bc.get_sitios()
        sitios[0]["nombre"] = "otro"
        sitios.clear()
    assert bc.get_resumen("sitio")["features"][0]["properties"]["id"] == 105
    assert bc.get_sitios()[0]["nombre"] == "Calostros"


def test_la_cache_tiene_tope(servidor, monkeypatch):
    monkeypatch.setattr(bc, "_MAX_ENTRADAS", 2)
    for sitio in (1, 2, 3):
        bc.get_resumen("sitio", sitio=sitio)
    assert len(bc._guardadas) == 2


def test_reutiliza_la_conexion_y_no_guarda_cookies(servidor):
    bc.get_sitios()
    bc.get_series()
    bc.get_datos(3, "cos")
    assert len({p[2] for p in servidor.pedidas}) == 1
    assert [p[3] for p in servidor.pedidas] == [None] * 3


@pytest.mark.parametrize("modo", ["cerrar_sin_avisar", "cortar_reutilizadas"])
def test_una_conexion_cerrada_por_el_servidor_no_hace_fallar(servidor, modo):
    setattr(servidor, modo, True)
    for _ in range(3):
        bc.get_series()
        time.sleep(0.05)
    assert len({p[2] for p in servidor.pedidas}) == 3


def test_si_el_servidor_corta_siempre_se_reintenta_una_sola_vez(servidor, monkeypatch):
    intentos = []

    def cortar(_, peticion):
        intentos.append(peticion)
        raise httpx.RemoteProtocolError("cortada")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", cortar)
    with pytest.raises(httpx.RemoteProtocolError):
        bc.get_sitios()
    assert len(intentos) == 2 and not bc._guardadas
