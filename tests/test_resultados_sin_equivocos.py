"""Lo que el modelo recibe de las herramientas de datos no debe prestarse a afirmar algo falso.

Las herramientas son las de verdad de mcp_server sobre el doble del backend. Sin red ni modelos."""

import json

import doble_backend
import pytest

pytest.importorskip("mcp")

from app.adapters.arquitectura.cargador import cargar_arquitectura
from app.domain.models import ToolSpec
from app.domain.services.piezas.declaraciones import declarar
from app.domain.services.piezas.resultados_compactos import compactar
from mcp_server import backend_client
from mcp_server.__main__ import app as servidor_mcp
from mcp_server.tools.mediciones import consultar_promedio, consultar_ultima_medicion
from mcp_server.tools.mediciones_gei import consultar_mediciones
from mcp_server.tools.sitios import listar_sitios


@pytest.fixture(autouse=True)
def backend(monkeypatch):
    monkeypatch.setattr(backend_client, "BACKEND_API_BASE_URL", doble_backend.BASE)
    backend_client.limpiar_cache()
    yield doble_backend.instalar(monkeypatch)
    backend_client.limpiar_cache()


def _series(monkeypatch, *unidades):
    filas = [{"fecha": f"2025-10-0{n}", "valor": float(n), "unidad": u, "sitio_id": 105,
              "sitio_nombre": "Calostros", "analizador": "Analizador"} for n, u in enumerate(unidades, 1)]
    for nombre in ("get_mediciones", "get_series"):
        monkeypatch.setattr(backend_client, nombre, lambda **_: filas)


def _consultas_de_flujos():
    """Cada camino que entrega mediciones de gases, con y sin sitio."""
    return {
        "mediciones": compactar("consultar_mediciones", consultar_mediciones(gas="CO2"), 8, 5),
        "promedio": consultar_promedio(variable="CO2"),
        "promedio_de_sitio": consultar_promedio(variable="CO2", sitio="Calostros"),
        "ultima": consultar_ultima_medicion(variable="CO2"),
    }


# ── 1. cuántos sitios hay ──────────────────────────────────────────────────

def test_cuantos_sitios_es_el_total_y_de_cuales_hay_datos_los_con_mediciones(monkeypatch):
    sitios = [{"id": n, "nombre": f"Sitio {n}", "vereda": "V", "municipio": "M", "departamento": "D"}
              for n in range(5)]
    monkeypatch.setattr(backend_client, "get_sitios", lambda filtro=None: sitios)
    monkeypatch.setattr(backend_client, "get_resumen", lambda *_, **__: {
        "features": [{"properties": {"id": n, "promedio": 1.0}} for n in range(2)]})
    visto = listar_sitios()
    assert (visto["total_sitios"], visto["total_con_mediciones"]) == (5, 2)
    nota = visto["nota_datos"]
    assert "Cuántos sitios hay es 'total_sitios'" in nota and "di aparte cuántos tienen mediciones" in nota
    assert "de qué sitios hay datos, responde con 'con_mediciones' y no con el total" in nota


# ── 2. la descripción corta no habla solo de gases ─────────────────────────

def test_la_descripcion_corta_dice_que_es_cos_y_que_no_solo_hay_gases():
    definidas = cargar_arquitectura("un-agente").agentes["general"].herramientas
    original = next(t for t in _originales() if t.name == "consultar_promedio")
    (corta,) = declarar([original], definidas)
    assert "cos (carbono orgánico del suelo)" in corta.description
    assert "no solo de gases" in corta.description


def _originales():
    import asyncio
    return [ToolSpec(t.name, t.description or "", t.inputSchema) for t in asyncio.run(servidor_mcp.list_tools())]


# ── 3. unidades distintas ──────────────────────────────────────────────────

def test_con_varias_unidades_el_resultado_dice_que_no_son_equivalentes(monkeypatch):
    _series(monkeypatch, "umol_m2_s", "nmol_m2_s")
    mediciones = compactar("consultar_mediciones", consultar_mediciones(gas="CO2"), 8, 1)
    assert "no son equivalentes: no compares" in mediciones["nota"]
    promedio = consultar_promedio(variable="CO2")
    assert "No son equivalentes" in promedio["nota"] and "compararlas" in promedio["nota"]


def test_con_una_sola_unidad_el_promedio_no_dice_que_hay_mezcla(monkeypatch):
    _series(monkeypatch, "umol_m2_s", "umol_m2_s")
    for visto in (consultar_promedio(variable="CO2"), consultar_promedio(variable="CO2", sitio="Calostros")):
        assert len(visto["por_unidad"]) == 1 and "mezcla" not in json.dumps(visto, ensure_ascii=False)


# ── 4. cámara o torre ──────────────────────────────────────────────────────

def test_las_mediciones_dicen_que_no_se_sabe_si_fue_camara_o_torre(monkeypatch):
    _series(monkeypatch, "umol_m2_s")
    monkeypatch.setattr(backend_client, "get_resumen", lambda *_, **__: {"unidad": "umol_m2_s", "features": [
        {"properties": {"id": 105, "promedio": 1.0, "ultima_medicion": {"fecha": "2025-10-01", "valor": 1.0}}}]})
    vistos = _consultas_de_flujos()
    vistos["ultima_de_sitio"] = consultar_ultima_medicion(variable="CO2", sitio="Calostros")
    for camino, visto in vistos.items():
        assert "no indican si se midió con cámara o torre" in visto["metodo"], camino


def test_lo_que_no_es_un_flujo_o_no_trae_datos_no_habla_de_camaras(monkeypatch):
    monkeypatch.setattr(backend_client, "get_resumen", lambda *_, **__: {"unidad": "tC/ha", "features": [
        {"properties": {"id": 105, "nombre": "D", "promedio": 1.0}}]})
    _series(monkeypatch)
    for visto in (consultar_promedio(categoria="cos"), consultar_promedio(categoria="cos", sitio="Calostros"),
                  consultar_mediciones(gas="CO2"), consultar_promedio(variable="CO2")):
        assert "metodo" not in visto
