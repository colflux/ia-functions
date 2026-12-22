"""El ajuste `lugar_consultado`: qué sitio se consultó y cuándo se pregunta cuál.

Sin red, base de datos ni modelos. Los resultados salen de las herramientas de verdad de mcp_server
sobre un backend de mentira, con nombres inventados."""

import copy

import pytest
import test_motor_arquitectura as motor
import test_orquestador_caracterizacion as car
from test_avisos_de_lugar import sitio

from app.adapters.arquitectura.cargador import cargar_arquitectura
from app.domain.services.piezas.lugar_consultado import LugarConsultado
from app.domain.services.piezas.resultados_compactos import compactar

dice, pide = car.dice, car.pide


def _herramientas():
    from mcp_server.tools.datos import consultar_datos_campo
    from mcp_server.tools.mediciones import consultar_promedio, consultar_ultima_medicion
    from mcp_server.tools.mediciones_gei import consultar_mediciones
    from mcp_server.tools.sitios import listar_sitios
    return {f.__name__: f for f in (consultar_datos_campo, consultar_promedio, consultar_ultima_medicion,
                                    consultar_mediciones, listar_sitios)}


class Tools:
    def call_tool(self, nombre, argumentos):
        return _herramientas()[nombre](**argumentos)


pieza = LugarConsultado(Tools(), 5)


@pytest.fixture
def backend(monkeypatch):
    """(sitios, mediciones): lo que haya en esas listas es lo que tiene la plataforma."""
    from mcp_server import backend_client, geografia
    sitios, mediciones = [], []

    def get_sitios(filtro=None):
        return [s for s in sitios if not filtro or geografia.normalizar(filtro) in geografia.normalizar(
            f"{s['nombre']} {s['vereda'] or ''} {s['municipio'] or ''}")]

    def get_mediciones(sitio=None, **_):
        return [m for m in mediciones if sitio is None or m["sitio_id"] == sitio]

    def features(*_, **__):
        return {"features": [{"properties": {
            **s, "promedio": 1.0, **{f"{n}_id": s[n] for n in ("vereda", "municipio", "departamento")}}}
            for s in sitios]}

    monkeypatch.setattr(backend_client, "get_sitios", get_sitios)
    monkeypatch.setattr(backend_client, "get_mediciones", get_mediciones)
    monkeypatch.setattr(backend_client, "get_resumen", features)
    monkeypatch.setattr(backend_client, "get_geo_ids",
                        lambda: [f["properties"] for f in features()["features"]])
    return sitios, mediciones


def medicion(n):
    return {"sitio_id": n, "sitio_nombre": f"s{n}", "valor": 1.0, "unidad": "u", "fecha": "2023-01-01"}


def consultar(herramienta, **argumentos):
    resultado = _herramientas()[herramienta](**argumentos)
    intacto = copy.deepcopy(resultado)
    ajustado = pieza.ajustar(herramienta, resultado, argumentos)
    assert resultado == intacto  # el que recibe no se modifica
    return resultado, ajustado


def lagunas(cuantas):
    return [sitio(n, f"Laguna {n}", f"Muni {n % 3}", "Depto A", f"V{n}") for n in range(1, cuantas + 1)]


@pytest.mark.parametrize("herramienta", ["consultar_mediciones", "consultar_datos_campo",
                                         "consultar_promedio", "consultar_ultima_medicion"])
def test_varios_sin_datos_se_pregunta_cual(backend, monkeypatch, herramienta):
    from mcp_server import backend_client
    monkeypatch.setattr(backend_client, "get_proyectos", lambda: [{"id": 3, "nombre": "SWAMP"}])
    monkeypatch.setattr(backend_client, "get_datos", lambda *_, **__: {"total": 0 if "sitio" in __ else 1})
    backend[0].extend(lagunas(12))
    argumentos = {"sitio": "Laguna"}
    argumentos.update({"tipo": "clima"} if herramienta == "consultar_datos_campo" else
                      {"gas" if herramienta == "consultar_mediciones" else "variable": "CO2"})
    _, visto = consultar(herramienta, **argumentos)
    assert (visto["sitio_encontrado"], visto["total_coincidencias"]) == (None, 12)
    opciones = visto["preguntar_cual"]["opciones"]
    assert len(opciones) == 5 and len({o["numero"] for o in opciones}) == 5
    assert len({o["municipio"] for o in opciones}) == 3 and all(o["vereda"] for o in opciones)
    assert "5 opciones de 12" in visto["preguntar_cual"]["nota"]


def por_municipio():
    return [sitio(n, f"Laguna {n}", f"Muni {n}", "Depto A", f"V{n}") for n in range(1, 9)]


@pytest.mark.parametrize("herramienta, argumentos", [("consultar_mediciones", {"gas": "CO2"}),
                                                     ("consultar_promedio", {"variable": "CO2"})])
@pytest.mark.parametrize("nivel", [{"municipio": "Muni 3"}, {"vereda": "V3"}])
def test_con_el_municipio_queda_un_sitio_y_no_se_vuelve_a_preguntar(backend, herramienta, argumentos, nivel):
    backend[0].extend(por_municipio())
    _, visto = consultar(herramienta, sitio="Laguna", **argumentos, **nivel)
    assert (visto["sitio_encontrado"], visto["total_coincidencias"]) == ("Laguna 3", 1)
    assert "preguntar_cual" not in visto and "sitio=3" in visto["repetir_con_numero"]
    _, repetida = consultar(herramienta, sitio="3", **argumentos)
    assert repetida["total_coincidencias"] == 1 and "repetir_con_numero" not in repetida


@pytest.mark.parametrize("herramienta, argumentos", [("consultar_mediciones", {"gas": "CO2"}),
                                                     ("consultar_promedio", {"variable": "CO2"})])
def test_con_el_municipio_quedan_varios_y_solo_se_ofrecen_esos(backend, herramienta, argumentos):
    backend[0].extend(lagunas(12))
    _, visto = consultar(herramienta, sitio="Laguna", municipio="Muni 1", **argumentos)
    assert visto["total_coincidencias"] == 4 and "repetir_con_numero" not in visto
    assert [o["numero"] for o in visto["preguntar_cual"]["opciones"]] == [1, 4, 7, 10]


def test_un_municipio_sin_ese_sitio_ofrece_los_demas_y_lo_dice(backend):
    backend[0].extend(lagunas(3))
    _, visto = consultar("consultar_promedio", sitio="Laguna", municipio="Otro", variable="CO2")
    assert visto["total_coincidencias"] == 3 and len(visto["preguntar_cual"]["opciones"]) == 3
    assert "municipio='Otro'" in visto["preguntar_cual"]["nota"]


def test_con_datos_se_cuentan_los_sitios_que_se_sumaron(backend):
    backend[0].extend(lagunas(3))
    backend[1].extend(medicion(n) for n in (1, 2, 3))
    _, visto = consultar("consultar_mediciones", sitio="Laguna", municipio="Muni 1")
    assert visto["total_coincidencias"] == 3 and visto["sitio_encontrado"] == "Laguna 1, Laguna 2, Laguna 3"
    assert not {"preguntar_cual", "repetir_con_numero"} & set(visto)


def test_sin_datos_en_los_registros_sumados_se_pregunta(backend):
    backend[0].extend(lagunas(3))
    _, visto = consultar("consultar_mediciones", sitio="Laguna")
    assert visto["sin_datos"] and len(visto["preguntar_cual"]["opciones"]) == 3


def test_sumados_con_su_aviso_no_se_pide_elegir(backend):
    backend[0].extend(lagunas(3))
    backend[1].extend(medicion(n) for n in (1, 2, 3))
    resultado, visto = consultar("consultar_mediciones", sitio="Laguna")
    assert "se sumaron" in resultado["aviso"] and "preguntar_cual" not in visto
    assert visto["total_coincidencias"] == 3 and visto["sitio_encontrado"] == "Laguna 1, Laguna 2, Laguna 3"
    assert visto["aviso"] == resultado["aviso"]


@pytest.mark.parametrize("buscado", ["105", 105, "sitio 105", "Sitio 105 (V, M)"])
@pytest.mark.parametrize("herramienta", ["consultar_mediciones", "consultar_ultima_medicion"])
def test_el_numero_y_el_nombre_puesto_son_el_mismo_lugar(backend, herramienta, buscado):
    backend[0].extend([sitio(105, "Sitio 105 (V, M)", "M", "D", "V"), sitio(1050, "Sitio 1050 (V, M)", "M", "D", "V")])
    _, visto = consultar(herramienta, sitio=buscado, **({"gas": "CO2"} if herramienta == "consultar_mediciones"
                                                        else {"variable": "CO2"}))
    assert (visto["sitio_encontrado"], visto["total_coincidencias"]) == ("Sitio 105 (V, M)", 1)
    assert "preguntar_cual" not in visto


@pytest.mark.parametrize("argumentos", [{"municipio": "Villa"}, {"vereda": "Alta"}, {"departamento": "Depto A"},
                                        {"sitio": "villa"}, {"sitio": "Alta"}, {"sitio": "Depto A"}])
def test_un_lugar_se_responde_completo(backend, argumentos):
    backend[0].extend(sitio(n, f"Pozo {n} Depto A", "Villa", "Depto A", "Alta") for n in (1, 2))
    _, visto = consultar("consultar_mediciones", **argumentos)
    assert not {"preguntar_cual", "sitio_encontrado", "lugar_no_es_sitio"} & set(visto)


def test_un_lugar_tomado_por_sitio_no_pide_elegir(backend):
    backend[0].extend(sitio(n, f"Pozo {n}", "Villa", "Depto A", "Alta") for n in (1, 2))
    _, visto = consultar("consultar_ultima_medicion", variable="CO2", sitio="Villa")
    assert "preguntar_cual" not in visto and "municipio='Villa'" in visto["lugar_no_es_sitio"]


def test_un_error_que_no_es_del_nombre_no_pregunta(backend):
    backend[0].extend(lagunas(3))
    _, visto = consultar("consultar_mediciones", sitio="Laguna", gas="O2")
    assert "preguntar_cual" not in visto


def test_listar_sitios_cuenta_sin_preguntar_y_el_recorte_lo_conserva(backend):
    backend[0].extend(lagunas(12))
    _, visto = consultar("listar_sitios", filtro="Laguna")
    assert visto["total_coincidencias"] == 12 and "preguntar_cual" not in visto
    assert compactar("listar_sitios", visto, 3, 3)["total_coincidencias"] == 12


def test_solo_lo_trae_el_general_de_un_agente():
    con_el = {(nombre, agente) for nombre in ("actual", "actual-mejorada", "un-agente", "agentes",
                                              "agentes-busqueda", "agentes-union")
              for agente, definicion in cargar_arquitectura(nombre).agentes.items()
              if any(a.nombre == "lugar_consultado" for a in definicion.ajustes)}
    assert con_el == {("un-agente", "general")}


def test_en_el_motor_el_modelo_lo_recibe(backend):
    backend[0].extend(lagunas(12))
    argumentos = {"sitio": "Laguna", "gas": "CO2"}
    listado = _herramientas()["listar_sitios"](filtro="Laguna", limite=50)

    def cambio(d):
        d["agentes"]["general"]["ajustes"] = [{"lugar_consultado": {"max_opciones": 5}}]
    modelo = motor.Modelo(pide(("consultar_mediciones", argumentos)), dice("¿Cuál?"))
    bot, _, _ = motor.armar(motor.definir(cambio), modelo, {
        "consultar_mediciones": _herramientas()["consultar_mediciones"](**argumentos), "listar_sitios": listado})
    bot.respond("CO2 en Laguna", "ana")
    visto = next(m.tool_result for m in modelo.llamadas[1]["mensajes"] if m.tool_name == "consultar_mediciones"
                 and m.role == "tool")
    assert visto["total_coincidencias"] == 12 and len(visto["preguntar_cual"]["opciones"]) == 5
