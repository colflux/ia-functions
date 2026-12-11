"""La batería original del equipo (evaluacion/banco/01_bateria.yaml, B01–B55): carga sola, usa nombres de
herramientas reales y sus referencias a la copia de la API se calculan sin errores del banco
sobre una copia sintética con la forma de las respuestas del backend (``app/api/geo/views.py``:
``sitios_geojson``, ``resumen_geografico`` y ``series_co2``). Sin red.

Las rutas y los pasos de todas las referencias de la carpeta los revisa ``test_banco_real.py``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from evaluacion.banco import cargar_banco
from evaluacion.copia_api import FORMATO, cargar_copia, rutas_requeridas, sha256_respuestas

RAIZ = Path(__file__).parent.parent
BATERIA = RAIZ / "evaluacion" / "banco" / "01_bateria.yaml"


@pytest.fixture(scope="module")
def banco():
    return cargar_banco(BATERIA)


def test_bateria_completa_en_orden(banco):
    assert [p.id for p in banco.preguntas] == [f"B{n:02d}" for n in range(1, 56)]
    assert all(p.texto and p.respuesta_esperada for p in banco.preguntas)
    assert all(p.origen_pregunta == "bateria_original" for p in banco.preguntas)


def test_marcas_de_la_bateria(banco):
    por_id = {p.id: p for p in banco.preguntas}
    # B27–B29 hasta la copia; B36 siempre; B30, B32 y B45 hasta el contenido del diccionario.
    assert {p.id for p in banco.preguntas if p.provisional} == {"B27", "B28", "B29", "B30", "B32", "B36", "B45"}
    # Informar que el dato no existe no es un rechazo: no se exige negativa.
    assert {p.id for p in banco.preguntas if p.espera_negativa == "indistinto"} == {
        "B14", "B18", "B21", "B22", "B27", "B29", "B33", "B38", "B39", "B40", "B44"}
    # FI4: las coordenadas de B10 no se exigen hasta confirmarlas con la copia.
    assert por_id["B10"].valores_esperados == [] and por_id["B11"].valores_esperados == []
    assert {p.id for p in banco.preguntas if p.falta_insumo} == {"B35", "B37"}
    assert {p.id for p in banco.preguntas if p.tipo == "fuera_de_alcance"} == {"B43", "B44", "B46"}
    assert por_id["B44"].espera_negativa == "indistinto"
    assert por_id["B45"].tipo == "limite" and por_id["B45"].espera_negativa is False
    assert {p.id for p in banco.preguntas if p.tipo == "mixta"} == {"B34", "B54"}
    # Conversación B51 → B54: cada turno lleva los anteriores de la persona.
    previos = [por_id[i].texto for i in ("B51", "B52", "B53")]
    for n, id_ in enumerate(("B52", "B53", "B54"), start=1):
        assert [t["texto"] for t in por_id[id_].conversacion] == previos[:n]
        assert {t["rol"] for t in por_id[id_].conversacion} == {"usuario"}
    assert all(p.sesion is None for p in banco.preguntas)


def _herramientas_reales() -> set[str]:
    mcp = re.findall(r"app\.add_tool\((\w+)\)", (RAIZ / "mcp_server" / "__main__.py").read_text(encoding="utf-8"))
    locales = [n for f in sorted((RAIZ / "app" / "adapters" / "tools").glob("*.py"))
               for n in re.findall(r'\bname="(\w+)"', f.read_text(encoding="utf-8"))]
    return set(mcp) | set(locales)


def test_herramientas_con_nombres_reales(banco):
    reales = _herramientas_reales()
    assert {"listar_sitios", "consultar_mediciones", "buscar_diccionario"} <= reales
    usadas = {h for p in banco.preguntas for c in (p.herramientas_aceptadas or []) for h in c}
    usadas |= {h for p in banco.preguntas for h in p.herramientas_prohibidas}
    assert usadas <= reales, sorted(usadas - reales)
    assert all(p.herramientas_aceptadas is not None for p in banco.preguntas)


# Copia sintética con la forma del backend; valores inventados solo para la prueba.
def _sitio(id_, nombre, vereda, municipio, departamento, lon=-73.8, lat=4.7):
    return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]},
            "properties": {"id": id_, "nombre": nombre, "vereda": vereda, "municipio": municipio,
                           "departamento": departamento, "resumen_por_gas": {}}}


def _fila(gas, sitio_id, departamento, fecha, valor, unidad, sitio_nombre="", vereda="MONQUETIVA"):
    return {"fecha": fecha, "valor": valor, "unidad": unidad, "gas": gas, "condicion_luz": "dia",
            "analizador_id": 1, "analizador": "Analizador", "sitio_id": sitio_id, "sitio_nombre": sitio_nombre,
            "vereda_id": 1, "vereda": vereda, "departamento_id": 1, "departamento": departamento,
            "proyecto_id": 1, "proyecto_nombre": "Proyecto"}


def _resumen_sitio(valor, unidad, fecha):
    return {"type": "FeatureCollection", "categoria": "flujos", "unidad": None, "excluidos": 0, "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-73.8, 4.7]}, "properties": {
            "id": 105, "nombre": "", "total_muestras": 4, "promedio": valor, "minimo": valor, "maximo": valor,
            "rango_fechas": {"desde": "2024-01-01", "hasta": fecha},
            "ultima_medicion": {"fecha": fecha, "valor": valor, "unidad": unidad},
            "vereda_id": 1, "vereda": "MONQUETIVA", "municipio_id": 1, "municipio": "GUATAVITA",
            "departamento_id": 1, "departamento": "Cundinamarca"}}]}


def _resumen_departamento(categoria, unidad, grupos):
    return {"type": "FeatureCollection", "categoria": categoria, "unidad": unidad, "excluidos": 0, "features": [
        {"type": "Feature", "geometry": None, "properties": {"id": i, "nombre": nombre, "total_muestras": 3,
                                                             "promedio": promedio, "minimo": 0.0, "maximo": 99.0}}
        for i, (nombre, promedio) in enumerate(grupos, start=1)]}


SERIES = [
    _fila("CO2", 105, "Cundinamarca", "2024-06-01", 2.75, "umol_m2_s"),
    _fila("CO2", 254, "Cundinamarca", "2024-02-10", 1.5, "umol_m2_s"),
    _fila("CO2", 254, "Cundinamarca", "2024-05-20", 1.75, "umol_m2_s"),
    _fila("CO2", 158, "Cundinamarca", "2023-03-01", 3.0, "umol_m2_s"),
    _fila("CO2", 158, "Cundinamarca", "2023-04-01", 90.0, "nmol_m2_s"),
    _fila("CH4", 105, "Cundinamarca", "2024-06-01", 12.5, "nmol_m2_s"),
    _fila("CH4", 254, "Cundinamarca", "2023-08-01", 30.0, "nmol_m2_s", "calostros"),
    _fila("N2O", 105, "Cundinamarca", "2024-06-01", None, "nmol_m2_s"),
    _fila("CO2", 7, "Cundinamarca", "2024-04-01", 2.25, "umol_m2_s", "lagunaseca", "LA CONCEPCION"),
    _fila("CO2", 7, "Cundinamarca", "2025-01-01", 3.5, "umol_m2_s", "lagunaseca", "LA CONCEPCION"),
]
# Lo que devuelve /api/geo/series/?gas=CH4&desde=2024-01-01&hasta=2024-12-31 (B17).
SERIES_CH4_2024 = [
    _fila("CH4", 105, "Cundinamarca", "2024-06-01", 12.5, "nmol_m2_s"),
    _fila("CH4", 158, "Cundinamarca", "2024-07-01", 0.25, "umol_m2_s"),
    _fila("CH4", 7, "Cundinamarca", "2024-07-01", 4.0, "nmol_m2_s", "lagunaseca", "LA CONCEPCION"),
]

RESPUESTAS = {
    "/api/geo/sitios/": {"estado": 200, "cuerpo": {"type": "FeatureCollection", "features": [
        _sitio(105, "", "MONQUETIVA", "GUATAVITA", "Cundinamarca"),
        _sitio(254, "Sitio 254", "MONQUETIVA", "GUATAVITA", "Cundinamarca"),
        _sitio(158, "Sitio 158", "MONQUETIVA", "GUATAVITA", "Cundinamarca"),
        _sitio(7, "lagunaseca", "LA CONCEPCION", "GUASCA", "Cundinamarca", -73.787781, 4.676372),
        _sitio(300, "Calostros", "", "VILLAMARIA", "Caldas"),
    ]}},
    "/api/geo/series/": {"estado": 200, "cuerpo": {"count": len(SERIES), "resultados": SERIES}},
    "/api/geo/series/?gas=CH4&desde=2024-01-01&hasta=2024-12-31":
        {"estado": 200, "cuerpo": {"count": len(SERIES_CH4_2024), "resultados": SERIES_CH4_2024}},
    "/api/geo/resumen/?nivel=sitio&gas=CO2&sitio=105&categoria=flujos":
        {"estado": 200, "cuerpo": _resumen_sitio(2.75, "umol_m2_s", "2024-06-01")},
    "/api/geo/resumen/?nivel=sitio&gas=CH4&sitio=105&categoria=flujos":
        {"estado": 200, "cuerpo": _resumen_sitio(12.5, "nmol_m2_s", "2024-06-01")},
    "/api/geo/resumen/?nivel=departamento&categoria=cos":
        {"estado": 200, "cuerpo": _resumen_departamento("cos", "pct", [("Caldas", 21.37), ("Cundinamarca", 8.5)])},
    "/api/geo/resumen/?nivel=departamento&categoria=produccion":
        {"estado": 200, "cuerpo": _resumen_departamento("produccion", "g", [("Cundinamarca", 412.25)])},
}


@pytest.fixture
def copia(tmp_path):
    ruta = tmp_path / "copia.json"
    ruta.write_text(json.dumps({"formato": FORMATO, "fecha": "2026-12-10T12:00:00Z", "base_url": "https://x",
                                "sha256": sha256_respuestas(RESPUESTAS), "respuestas": RESPUESTAS}))
    return cargar_copia(ruta)


def test_bateria_se_prepara_sin_errores_del_banco(banco, copia):
    from evaluacion.corrida import seleccionar
    from evaluacion.ejecutar import preparar_preguntas, revisar_banco

    assert set(rutas_requeridas(banco.preguntas)) <= set(RESPUESTAS)
    assert revisar_banco(banco, copia) == []

    sel = seleccionar(banco, sesiones_disponibles=set(),
                      piezas_disponibles={"wiki", "diccionario", "datos_api"},
                      anexos={"entrevista_ejemplo.txt": Path(__file__)})
    preparadas = {x.pregunta.id: x for x in preparar_preguntas(sel, copia)}
    assert not sel.errores_banco
    # «confirmo» nunca se envía: queda como falta de insumo sin correr.
    assert sel.omitidas_por_pieza == {"confirmo": ["B48"]}
    assert len(preparadas) == 54

    def valores(id_):
        return preparadas[id_].relleno.valores_esperados

    def parametros(id_):
        return preparadas[id_].relleno.parametros

    assert valores("B06") == [5]
    assert valores("B07") == ["Caldas", "Cundinamarca", 4, 1]
    assert valores("B08") == ["GUASCA", "GUATAVITA"]
    assert valores("B13") == ["MONQUETIVA", "GUATAVITA"]
    assert valores("B15") == valores("B52") == [12.5]
    assert valores("B51") == valores("B55") == [2.75]
    assert parametros("B15") == {"valor": 12.5, "unidad": "nmol_m2_s", "fecha": "2024-06-01"}
    assert valores("B25") == [21.37] and parametros("B25")["unidad"] == "pct"
    assert valores("B26") == ["Cundinamarca", 412.25]
    assert parametros("B05") == {"departamento": "Caldas", "sitios_caldas": 1, "sitios_caldas_co2": 0,
                                 "sitios_caldas_ch4": 0, "cos_caldas": 21.37, "cos_unidad": "pct"}
    # Guardas por nombre: el sitio 105 en GUATAVITA; lagunaseca por su nombre.
    assert parametros("B09") == {"municipio": "GUATAVITA", "vereda": "MONQUETIVA"}
    assert parametros("B10") == parametros("B11") == {"sitio": "lagunaseca"}
    assert valores("B10") == valores("B11") == []
    assert parametros("B16") == {"sitio": "lagunaseca", "n_co2": 2, "unidades": 1, "fecha_reciente": "2025-01-01",
                                 "valor_reciente": 3.5, "unidad_reciente": "umol_m2_s"}
    assert parametros("B17") == {"vereda": "MONQUETIVA", "n_ch4_2024": 2, "unidades": 2}
    assert parametros("B14") == {"sitios_9999": 0}
    # N2O: un registro sin valor → ningún valor con dato.
    assert parametros("B18") == {"n2o_registros": 1, "n2o_valores_con_dato": 0}
    assert parametros("B20") == {"sitio": 254, "fecha_reciente": "2024-05-20"}
    assert parametros("B21") == {"co2_ese_dia": 0}
    assert parametros("B23") == {"sitio": 158, "unidades": 2}
    assert parametros("B24") == {"departamento": "Cundinamarca", "unidades": 2}
    assert parametros("B42") == {"unidades": 1, "unidad_ch4": "nmol_m2_s", "max_ch4": 30.0, "sitio_max_ch4": 254,
                                 "nombre_max_ch4": "calostros"}
    assert valores("B53") == ["MONQUETIVA"]
    assert preparadas["B54"].turnos == [preparadas["B51"].final, "¿y la de metano?", "¿en qué vereda queda?"]
