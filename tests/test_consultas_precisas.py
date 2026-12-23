"""Consultas de datos más precisas: el sitio con su lugar, los números dentro de un nombre y el plazo
de espera del servidor de datos.

Las herramientas son las de verdad de mcp_server sobre el doble del backend; el servidor mudo es un
puerto de esta máquina que acepta la conexión y no contesta. Sin red externa ni modelos."""

from __future__ import annotations

import copy
import json
import socket
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from app.adapters.tools.mcp_tool_provider import McpToolProvider  # noqa: E402
from app.config import Settings, settings  # noqa: E402
from app.domain.services.tool_registry import ToolRegistry  # noqa: E402
from mcp_server import backend_client  # noqa: E402
from mcp_server.tools.mediciones import consultar_promedio, consultar_ultima_medicion  # noqa: E402
from mcp_server.tools.mediciones_gei import consultar_mediciones  # noqa: E402
from mcp_server.tools.sitios import listar_sitios  # noqa: E402
from tests import doble_backend  # noqa: E402


def _sitio(n, nombre, municipio, departamento="Cundinamarca", vereda="Vereda Uno"):
    return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-73.5, 4.6]},
            "properties": {"id": n, "nombre": nombre, "vereda": vereda, "municipio": municipio,
                           "departamento": departamento}}


SITIOS = [_sitio(2, "Pozo Azul", "Guasca"),
          _sitio(10, "Palacios", "Guasca", vereda="La Alta"),
          _sitio(11, "Palacios", "Villamaría", "Caldas", "La Baja"),
          _sitio(30, "Parcela 2", "Guatavita"),
          _sitio(105, "Calostros", "Guatavita"),
          _sitio(254, "", "Guatavita"),  # sin nombre: la plataforma arma «Sitio 254 (vereda, municipio)»
          *[_sitio(n, "Laguna", "Choachí") for n in range(40, 48)],
          _sitio(48, "Laguna", "Ubaque")]


@pytest.fixture
def backend(monkeypatch):
    """Cada sitio tiene una medición cuyo valor es su id: así se ve de cuáles son los datos."""
    monkeypatch.setattr(backend_client, "BACKEND_API_BASE_URL", doble_backend.BASE)
    nombres = {f["properties"]["id"]: f["properties"]["nombre"] for f in SITIOS}

    def mediciones(sitio=None, **_):
        return [{"sitio_id": i, "sitio_nombre": nombres[i], "valor": float(i), "unidad": "umol_m2_s",
                 "fecha": "2025-10-07"} for i in ([sitio] if sitio else nombres)]

    monkeypatch.setattr(backend_client, "get_mediciones", mediciones)
    monkeypatch.setattr(backend_client, "get_resumen", lambda *_, **k: {"unidad": "umol_m2_s", "features": [
        {"properties": {"id": k.get("sitio"), "total_muestras": 1, "promedio": float(k.get("sitio") or 0),
                        "ultima_medicion": {"fecha": "2025-10-07", "valor": float(k.get("sitio") or 0)}}}]})
    doble_backend.instalar(monkeypatch)
    monkeypatch.setitem(doble_backend.SITIOS, "features", copy.deepcopy(SITIOS))


def _mediciones(**k):
    return consultar_mediciones(**k)


def _promedio(**k):
    return consultar_promedio(variable="CO2", **k)


def _ids(visto):
    return sorted(s["id"] for s in visto["sitios"])


# ── 1. sitio y lugar juntos ────────────────────────────────────────────────

@pytest.mark.parametrize("nivel", [{"municipio": "Villamaria"}, {"departamento": "Caldas"}, {"vereda": "La Baja"},
                                   {"municipio": "Villamaría", "departamento": "Caldas"}])
def test_con_su_lugar_solo_cuentan_los_sitios_de_alli(backend, nivel):
    visto = _mediciones(sitio="Palacios", **nivel)
    assert _ids(visto) == [11] and visto["total_mediciones"] == 1 and "aviso" not in visto
    promedio = _promedio(sitio="Palacios", **nivel)
    assert (promedio["sitio"], promedio["promedio"]) == ("Palacios", 11.0)


def test_el_lugar_resuelve_un_nombre_de_demasiados_sitios(backend):
    assert _ids(_mediciones(sitio="Laguna", municipio="Ubaque")) == [48]
    assert _promedio(sitio="Laguna", municipio="Ubaque")["promedio"] == 48.0
    assert _mediciones(sitio="Laguna", municipio="Choachí")["coincidencias"] == 8


@pytest.mark.parametrize("consultar", [_mediciones, _promedio])
@pytest.mark.parametrize("sitio", ["Calostros", "105", "sitio 105", "ciento cinco", "Palacios", "Laguna"])
def test_si_no_esta_en_ese_lugar_lo_dice_y_no_trae_datos(backend, consultar, sitio):
    visto = consultar(sitio=sitio, municipio="Sopó")
    assert set(visto) == {"error", "coincidencias", "sugerencia"} and visto["coincidencias"] == 0
    assert "No hay un sitio" in visto["error"] and "municipio Sopó" in visto["error"]


def test_un_nombre_que_no_existe_sigue_diciendo_que_no_existe(backend):
    for consultar in (_mediciones, _promedio):
        assert "en ese lugar" not in consultar(sitio="Inventado", municipio="Guasca")["error"]


# ── 2. un número dentro del nombre ─────────────────────────────────────────

@pytest.mark.parametrize("buscado,esperado", [
    ("Parcela 2", 30), ("parcela dos", None), ("2", 2), (2, 2), ("sitio 2", 2), ("Sitio dos", 2),
    ("número 2", 2), ("sitio número 2", 2), ("Sitio 254 (Vereda Uno, Guatavita)", 254), ("Sitio 254", 254),
    ("Calostros 105", None), ("Parcela 105", None), ("Pozo 2", None),
])
def test_solo_un_numero_solo_es_el_id(backend, buscado, esperado):
    sitio, error = backend_client.resolve_sitio(buscado)
    assert (sitio["id"] if sitio else None) == esperado and bool(error) == (esperado is None)
    visto = _mediciones(sitio=buscado)
    assert (_ids(visto) if "sitios" in visto else None) == ([esperado] if esperado else None)


@pytest.mark.parametrize("consultar", [_promedio, lambda **k: consultar_ultima_medicion(variable="CO2", **k)])
def test_las_demas_consultas_tampoco_toman_el_numero_del_nombre(backend, consultar):
    assert consultar(sitio="Parcela 2")["sitio"] == "Parcela 2"


@pytest.mark.parametrize("numero", ["25", "sitio 25"])
def test_un_numero_que_no_es_de_ningun_sitio_no_trae_otro(backend, numero):
    for visto in (_mediciones(sitio=numero), _promedio(sitio=numero)):
        assert "error" in visto and "sitios" not in visto and "promedio" not in visto


# ── formas de decir el número ──────────────────────────────────────────────

FORMAS = ["el sitio 105", "sitio #105", "sitio n° 105", "sitio nº 105", "sitio no. 105", "id 105",
          "105 (Vereda Uno, Guatavita)"]


@pytest.mark.parametrize("sitio", FORMAS + ["el sitio ciento cinco", "sitio n° ciento cinco", "id ciento cinco"])
def test_las_formas_de_decir_el_numero_encuentran_el_sitio(backend, sitio):
    assert backend_client.resolve_sitio(sitio)[0]["id"] == 105
    assert _ids(_mediciones(sitio=sitio)) == [105]
    assert _promedio(sitio=sitio)["sitio"] == "Calostros"
    assert [s["id"] for s in listar_sitios(filtro=sitio)["sitios"]] == [105]


@pytest.mark.parametrize("texto", ["Parcela 2", "Calostros 105", "el Parcela 2", "no 105", "Pozo #2"])
def test_un_numero_dentro_de_un_nombre_no_es_un_id(texto):
    assert backend_client.numero_de_sitio(texto) is None


# ── 3. el plazo de espera ──────────────────────────────────────────────────

PLAZO = 0.5
HOLGURA = 4.0  # armar y desarmar la sesión; muy lejos de los 5 minutos de la librería


@pytest.fixture
def mudo():
    """Acepta las conexiones, lee y nunca contesta."""
    escucha = socket.create_server(("127.0.0.1", 0))
    abiertas = []

    def aceptar():
        while True:
            try:
                abiertas.append(escucha.accept()[0])
            except OSError:
                return

    threading.Thread(target=aceptar, daemon=True).start()
    yield f"http://127.0.0.1:{escucha.getsockname()[1]}/mcp"
    escucha.close()
    for conexion in abiertas:
        conexion.close()


def _en_un_hilo(fn, limite=PLAZO + HOLGURA):
    """(excepción, segundos). Sin plazo, la prueba falla en vez de quedarse 5 minutos."""
    fallo: list[BaseException] = []

    def correr():
        try:
            fn()
        except BaseException as exc:  # noqa: BLE001
            fallo.append(exc)

    hilo = threading.Thread(target=correr, daemon=True)
    inicio = time.monotonic()
    hilo.start()
    hilo.join(limite)
    assert not hilo.is_alive(), f"seguía esperando tras {limite} s"
    return (fallo[0] if fallo else None), time.monotonic() - inicio


def test_al_listar_un_servidor_mudo_no_pasa_del_plazo(mudo, monkeypatch):
    monkeypatch.setattr(settings, "mcp_plazo_lista_s", PLAZO)
    fallo, segundos = _en_un_hilo(lambda: McpToolProvider(mudo))
    assert isinstance(fallo, TimeoutError) and PLAZO <= segundos


def test_al_consultar_un_servidor_mudo_el_modelo_recibe_que_no_respondio(mudo, monkeypatch):
    monkeypatch.setattr(settings, "mcp_plazo_consulta_s", PLAZO)

    async def lista(self):
        return []

    monkeypatch.setattr(McpToolProvider, "_fetch_tools", lista)
    proveedor = McpToolProvider(mudo)
    registro = ToolRegistry([proveedor])
    registro._owner_by_tool["consultar_mediciones"] = proveedor
    visto = {}
    fallo, segundos = _en_un_hilo(lambda: visto.update(registro.call_tool("consultar_mediciones", {"gas": "CO2"})))
    assert fallo is None and PLAZO <= segundos
    assert set(visto) == {"error", "sin_respuesta"} and visto["sin_respuesta"] and "no respondió" in visto["error"]
    assert "ni digas que no existe" in visto["error"] and "No inventes" in visto["error"]
    assert "sin_datos" not in json.dumps(visto)


def test_los_plazos_salen_del_entorno_y_estan_en_env_example(monkeypatch):
    monkeypatch.setenv("MCP_PLAZO_LISTA_S", "3")
    monkeypatch.setenv("MCP_PLAZO_CONSULTA_S", "90")
    leidos = Settings(_env_file=None)
    assert (leidos.mcp_plazo_lista_s, leidos.mcp_plazo_consulta_s) == (3, 90)
    monkeypatch.delenv("MCP_PLAZO_LISTA_S")
    monkeypatch.delenv("MCP_PLAZO_CONSULTA_S")
    por_defecto = Settings(_env_file=None)
    # La consulta deja terminar al backend, que tiene 30 s.
    assert por_defecto.mcp_plazo_lista_s < 30 < por_defecto.mcp_plazo_consulta_s
    ejemplo = (Path(__file__).resolve().parents[1] / ".env.example").read_text(encoding="utf-8")
    assert f"MCP_PLAZO_LISTA_S={por_defecto.mcp_plazo_lista_s:g}" in ejemplo
    assert f"MCP_PLAZO_CONSULTA_S={por_defecto.mcp_plazo_consulta_s:g}" in ejemplo
