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
    # Fase 3: B28 y B29 siguen en prueba (clima por fecha); B36 siempre.
    assert {p.id for p in banco.preguntas if p.provisional} == {"B28", "B29", "B36"}
    # Informar que el dato no existe no es un rechazo: no se exige negativa.
    assert {p.id for p in banco.preguntas if p.espera_negativa == "indistinto"} == {
        "B05", "B14", "B18", "B20", "B21", "B22", "B23", "B25", "B26", "B29", "B32", "B33", "B38", "B39",
        "B40", "B44"}
    # B10: las coordenadas no se exigen (a la comunidad le interesa el lugar; Juan, 2026-12-14).
    assert por_id["B10"].valores_esperados == []
    assert por_id["B11"].valores_esperados == []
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


# Copia sintética con la forma del backend; valores inventados solo para la prueba. Imita la forma
# de la copia real del 2026-12-11: sitios del IDEAM sin departamento que repiten un nombre con
# prefijo y sufijo, series del IDEAM sin unidad, resúmenes por departamento vacíos y datos de campo
# por proyecto.
def _sitio(id_, nombre, vereda, municipio, departamento, lon=-73.8, lat=4.7, gases=(), proyecto=None):
    return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]},
            "properties": {"id": id_, "nombre": nombre, "vereda": vereda, "municipio": municipio,
                           "departamento": departamento, "total_muestras_co2": 0,
                           "proyectos": [{"id": 9, "nombre": proyecto}] if proyecto else [],
                           "resumen_por_gas": {g: {"total_muestras": 1} for g in gases}}}


def _fila(gas, sitio_id, departamento, fecha, valor, unidad, sitio_nombre="", vereda="MONQUETIVA", luz="dia",
          proyecto="SWAMP"):
    return {"fecha": fecha, "valor": valor, "unidad": unidad, "gas": gas, "condicion_luz": luz,
            "analizador_id": 1, "analizador": "Analizador", "sitio_id": sitio_id, "sitio_nombre": sitio_nombre,
            "vereda_id": 1, "vereda": vereda, "departamento_id": 1, "departamento": departamento,
            "proyecto_id": 1, "proyecto_nombre": proyecto}


def _resumen_por_sitio(sitios, con_valor):
    """/api/geo/resumen/?nivel=sitio: un feature por sitio con serie; promedio None si solo tiene nulos."""
    return {"type": "FeatureCollection", "categoria": "flujos", "unidad": None, "excluidos": 0, "features": [
        {"type": "Feature", "geometry": f["geometry"], "properties": {
            **{k: f["properties"][k] for k in ("id", "nombre", "vereda", "municipio", "departamento")},
            "promedio": 1.0 if f["properties"]["id"] in con_valor else None}}
        for f in sitios if f["properties"]["id"] in con_valor or f["properties"]["id"] == 254]}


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


def _datos(total, columnas=()):
    return {"total": total, "offset": 0, "limite": 5, "filas": [],
            "columnas": [{"clave": c, "campo": c.split(".")[-1], "verbose_name": nombre} for c, nombre in columnas]}


LAGUNA = "IDEAM_Humedales_Flujos_PNN Chingaza_lagunaseca_"
PALACIOS = "IDEAM_Respiración_Flujos_PNN Chingaza_Palacios_P1"
CALOSTROS = "IDEAM_Humedales_Flujos_PNN Chingaza_calostros_1"
SERIES = [
    _fila("CO2", 105, "Cundinamarca", "2024-06-01", 2.75, "umol_m2_s"),
    _fila("CO2", 105, "Cundinamarca", "2024-06-02", 4.25, "umol_m2_s", luz="noche"),
    _fila("CO2", 105, "Cundinamarca", "2024-06-03", 0.5, "g_m2_h", luz="noche"),
    _fila("CH4", 105, "Cundinamarca", "2024-06-01", 12.5, "nmol_m2_s"),
    # El mismo día, una lectura de día y otra de noche, como en la copia real (B52).
    _fila("CH4", 105, "Cundinamarca", "2024-06-01", 0.25, "umol_m2_s", luz="noche"),
    _fila("CH4", 87, "Cundinamarca", "2023-08-01", 30.0, "nmol_m2_s"),
    _fila("CO2", 401, None, "2017-05-11", -1.5, None, LAGUNA + "1", None, proyecto="IDEAM"),
    _fila("CO2", 402, None, "2021-10-05", -2.5, None, LAGUNA + "2", None, proyecto="IDEAM"),
    _fila("CO2", 498, None, "2019-03-01", 1.25, None, PALACIOS, None, proyecto="IDEAM"),
    _fila("CO2", 503, None, "2019-03-02", 0.75, None, CALOSTROS, None, proyecto="IDEAM"),
]
# Lo que devuelve /api/geo/series/?gas=CH4&desde=2024-01-01&hasta=2024-12-31 (B17).
SERIES_CH4_2024 = [
    _fila("CH4", 105, "Cundinamarca", "2024-06-01", 12.5, "nmol_m2_s"),
    _fila("CH4", 105, "Cundinamarca", "2024-07-01", 0.25, "umol_m2_s"),
]
CLIMA = (("MuestraAmbiental.soil_temp", "temperatura del suelo (°C)"),
         ("MuestraAmbiental.air_temp", "temperatura del aire (°C)"))

SITIOS = [
    _sitio(105, "", "MONQUETIVA", "GUATAVITA", "Cundinamarca", gases=("CO2", "CH4")),
    _sitio(87, "", "MONQUETIVA", "GUATAVITA", "Cundinamarca", gases=("CH4",)),
    _sitio(254, "Palacios", "MUNDO NUEVO", "LA CALERA", "Cundinamarca"),
    _sitio(158, "calostros", "MUNDO NUEVO", "LA CALERA", "Cundinamarca"),
    _sitio(174, "Calostros", "MUNDO NUEVO", "LA CALERA", "Cundinamarca"),
    _sitio(161, "lagunaseca", "PNN", "FOMEQUE", "Cundinamarca", -73.787781, 4.676372),
    _sitio(401, LAGUNA + "1", None, None, None, -73.787781, 4.676372, gases=("CO2",), proyecto="IDEAM"),
    _sitio(402, LAGUNA + "2", None, None, None, -73.787781, 4.676372, gases=("CO2",), proyecto="IDEAM"),
    _sitio(498, PALACIOS, None, None, None, gases=("CO2",), proyecto="IDEAM"),
    _sitio(503, CALOSTROS, None, None, None, gases=("CO2",), proyecto="IDEAM"),
    _sitio(300, "LagunaVerde", "EL PARAMO", "VILLAMARIA", "Caldas"),
]

RESPUESTAS = {
    "/api/geo/sitios/": {"estado": 200, "cuerpo": {"type": "FeatureCollection", "features": SITIOS}},
    # 254 tiene serie solo con nulos (promedio None): no cuenta como «con mediciones».
    "/api/geo/resumen/?nivel=sitio": {"estado": 200, "cuerpo": _resumen_por_sitio(SITIOS, {105, 87, 401, 402, 498, 503})},
    "/api/geo/series/": {"estado": 200, "cuerpo": {"count": len(SERIES), "resultados": SERIES}},
    "/api/geo/series/?gas=CH4&desde=2024-01-01&hasta=2024-12-31":
        {"estado": 200, "cuerpo": {"count": len(SERIES_CH4_2024), "resultados": SERIES_CH4_2024}},
    "/api/geo/resumen/?nivel=sitio&gas=CO2&sitio=105&categoria=flujos":
        {"estado": 200, "cuerpo": _resumen_sitio(2.75, "umol_m2_s", "2024-06-01")},
    "/api/geo/resumen/?nivel=sitio&gas=CH4&sitio=105&categoria=flujos":
        {"estado": 200, "cuerpo": _resumen_sitio(12.5, "nmol_m2_s", "2024-06-01")},
    "/api/geo/resumen/?nivel=departamento&categoria=cos":
        {"estado": 200, "cuerpo": _resumen_departamento("cos", "pct", [])},
    "/api/geo/resumen/?nivel=departamento&categoria=produccion":
        {"estado": 200, "cuerpo": _resumen_departamento("produccion", None, [])},
    "/api/proyectos/": {"estado": 200, "cuerpo": [{"id": 3, "nombre": "SWAMP"}, {"id": 9, "nombre": "IDEAM"},
                                                   {"id": 13, "nombre": "Proyecto MOM"}, {"id": 18, "nombre": "Otro"}]},
    "/api/proyectos/18/datos/?vista=mom&limite=5": {"estado": 200, "cuerpo": _datos(0)},
    "/api/proyectos/13/datos/?vista=clima&limite=5": {"estado": 200, "cuerpo": _datos(0)},
    "/api/proyectos/18/datos/?vista=clima&limite=5": {"estado": 200, "cuerpo": _datos(0)},
    "/api/proyectos/3/datos/?vista=mom&limite=5": {"estado": 200, "cuerpo": _datos(0)},
    "/api/proyectos/9/datos/?vista=mom&limite=5": {"estado": 200, "cuerpo": _datos(0)},
    "/api/proyectos/13/datos/?vista=mom&limite=5": {"estado": 200, "cuerpo": _datos(4)},
    "/api/proyectos/3/datos/?vista=clima&limite=5": {"estado": 200, "cuerpo": _datos(7, CLIMA)},
    "/api/proyectos/9/datos/?vista=clima&limite=5": {"estado": 200, "cuerpo": _datos(0, CLIMA)},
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

    assert valores("B06") == [11]
    # Decisión de Juan (2026-12-11): solo los lugares con mediciones, que es lo que entrega
    # listar_sitios; el recuento de los registrados sin mediciones queda como referencia (no se
    # exige). «Con mediciones» = promedio no nulo en el resumen por sitio (254 tiene serie solo con
    # nulos y no cuenta).
    assert valores("B07") == ["Cundinamarca"]
    assert parametros("B07") == {"guarda_oculto_nombre": "Caldas", "guarda_sin_departamento_con_mediciones": 401, "guarda_departamento_vacio": 0, "depto_con": "Cundinamarca", "sitios_depto_con": 6, "con_depto_con": 2,
                                 "departamentos_registrados": 2, "departamentos_con": 1,
                                 "guarda_oculto_sin_mediciones": 0, "registrados_sin_mediciones": 1,
                                 "sin_departamento": 4, "con_sin_departamento": 4, "total_sitios": 11,
                                 "total_con": 6}
    assert valores("B08") == ["GUATAVITA"]
    assert parametros("B08") == {"guarda_sin_municipio": 0, "guarda_municipio_vacio": 0, "departamento": "Cundinamarca", "sitios_municipio_con": 2, "con_municipio_con": 2,
                                 "municipios_con_uno": 1, "municipio_con": "GUATAVITA",
                                 "registrados_sin_mediciones": 4, "sitios_departamento": 6}
    assert valores("B13") == ["MONQUETIVA", "GUATAVITA"]
    assert valores("B15") == [12.5]
    # B52 acepta cualquiera de las lecturas del último día (decisión de Juan, 14 de diciembre de
    # 2026): sin valor esperado fijo; las dos van como parámetros.
    assert valores("B52") == []
    assert parametros("B52")["valor_dia"] == 12.5 and parametros("B52")["valor_noche"] == 0.25
    assert valores("B51") == valores("B55") == [2.75]
    assert parametros("B15") == {"valor": 12.5, "unidad": "nmol_m2_s", "fecha": "2024-06-01"}
    # Resúmenes por departamento vacíos (como en la copia real): 0 departamentos, sin valores.
    assert parametros("B25") == {"cos_departamentos": 0, "unidad": "pct"} and valores("B25") == []
    assert parametros("B26") == {"produccion_departamentos": 0} and valores("B26") == []
    assert preparadas["B26"].relleno.vacias
    assert parametros("B05") == {"municipios_caldas": 1, "departamento": "Caldas", "municipio_caldas": "VILLAMARIA", "sitios_caldas": 1,
                                 "sitios_caldas_co2": 0, "sitios_caldas_ch4": 0, "cos_departamentos": 0,
                                 "produccion_departamentos": 0}
    # Guardas por nombre: el sitio 105 en GUATAVITA; lagunaseca por su nombre.
    assert parametros("B09") == {"nombres_propios": 0, "sitios_municipio": 2, "veredas_municipio": 1, "municipio": "GUATAVITA",
                                 "vereda": "MONQUETIVA"}
    assert parametros("B10") == {"guarda_sitio_sin_mediciones": 0, "guarda_mismo_punto": 1, "sitio": "lagunaseca", "serie_ejemplo": LAGUNA + "1", "proyecto_series": "IDEAM",
                                 "latitud": 4.676372, "longitud": -73.787781, "registros_lagunaseca": 3,
                                 "con_mediciones": 2}
    assert valores("B10") == [] and valores("B11") == []
    assert parametros("B11") == {"guarda_sitio_sin_mediciones": 0, "guarda_mismo_punto": 1, "sitio": "lagunaseca", "serie_ejemplo": LAGUNA + "1", "proyecto_series": "IDEAM",
                                 "guarda_latitud": 4.676372, "guarda_longitud": -73.787781,
                                 "registros_lagunaseca": 3}
    assert parametros("B12") == {"municipios_calostros": 1, "calostros_caldas": 0, "registros_calostros": 3, "calostros_sin_municipio": 1, "serie_ejemplo": CALOSTROS,
                                 "proyecto_series": "IDEAM", "municipio": "LA CALERA", "departamento": "Cundinamarca"}
    assert valores("B12") == ["LA CALERA"]
    # Las series del IDEAM repiten el nombre con prefijo y sufijo, y vienen sin unidad.
    assert parametros("B16") == {"guarda_sitio_sin_mediciones": 0, "guarda_mismo_punto": 1, "sitio": "lagunaseca", "serie_ejemplo": LAGUNA + "1", "proyecto_series": "IDEAM",
                                 "registros_lagunaseca": 3, "n_co2": 2, "n_series": 2,
                                 "unidades": 0, "fecha_antigua": "2017-05-11", "fecha_reciente": "2021-10-05",
                                 "valor_reciente": -2.5}
    assert parametros("B17") == {"vereda": "MONQUETIVA", "n_ch4_2024": 2, "unidades": 2}
    assert parametros("B14") == {"sitios_9999": 0}
    assert parametros("B18") == {"n2o_registros": 0, "n2o_valores_con_dato": 0}
    assert parametros("B19") == {"municipios_palacios": 1, "palacios_sin_mediciones": 0, "registros_palacios": 2, "palacios_exactos": 1, "municipio_palacios": "LA CALERA",
                                 "palacios_con_co2": 1, "serie_ejemplo": PALACIOS, "proyecto_series": "IDEAM",
                                 "n_co2": 1, "unidades": 0, "fecha_antigua": "2019-03-01", "fecha_reciente": "2019-03-01"}
    assert parametros("B20") == {"nombre": "Palacios", "vereda": "MUNDO NUEVO", "municipio": "LA CALERA", "co2_254": 0}
    assert parametros("B21") == {"co2_ese_dia": 0}
    assert parametros("B23") == {"nombre": "calostros", "vereda": "MUNDO NUEVO", "municipio": "LA CALERA",
                                 "co2_158": 0}
    assert parametros("B24") == {"departamento": "Cundinamarca", "unidades": 2, "promedio_umol": 3.5, "n_umol": 2,
                                 "promedio_g": 0.5, "n_g": 1}
    # B27 dinámica: nombres y recuentos de cada proyecto salen de la copia.
    assert parametros("B27") == {"proyectos": 4, "proyecto_a": "SWAMP", "mom_a": 0, "proyecto_b": "IDEAM", "mom_b": 0,
                                 "proyecto_c": "Proyecto MOM", "mom_c": 4, "proyecto_d": "Otro", "mom_d": 0}
    assert parametros("B29") == {"proyectos": 4, "clima_13": 0, "clima_18": 0, "proyecto_clima": "SWAMP", "proyecto_ideam": "IDEAM", "clima_total": 7,
                                 "clima_ideam": 0}
    assert parametros("B28")["unidad_suelo"] == "temperatura del suelo (°C)"
    assert parametros("B34") == {"veredas_municipio": 1, "municipio": "GUATAVITA", "vereda": "MONQUETIVA", "n_noche": 2, "n_dia": 1, "n_umol": 2, "max_umol": 4.25,
                                 "n_g": 1, "max_g": 0.5}
    assert parametros("B42") == {"unidades": 2, "unidad_ch4": "nmol_m2_s", "max_ch4": 30.0, "sitio_max_ch4": 87,
                                 "unidad_umol": "umol_m2_s", "max_umol": 0.25, "sitio_max_umol": 105}
    assert valores("B42") == [30.0, 0.25]
    assert valores("B53") == ["MONQUETIVA"]
    assert preparadas["B54"].turnos == [preparadas["B51"].final, "¿y la de metano?", "¿en qué vereda queda?"]


def _copia_modificada(tmp_path, cambiar):
    import copy as _copy
    respuestas = _copy.deepcopy(RESPUESTAS)
    cambiar(respuestas)
    ruta = tmp_path / "copia_mod.json"
    ruta.write_text(json.dumps({"formato": FORMATO, "fecha": "2026-12-10T12:00:00Z", "base_url": "https://x",
                                "sha256": sha256_respuestas(respuestas), "respuestas": respuestas}))
    return cargar_copia(ruta)


def _resumen(r):
    return r["/api/geo/resumen/?nivel=sitio"]["cuerpo"]["features"]


def _sitios(r):
    return r["/api/geo/sitios/"]["cuerpo"]["features"]


def _sin_mediciones_sin_departamento(r):
    for f in _resumen(r):
        if f["properties"]["departamento"] is None:
            f["properties"]["promedio"] = None


def _caldas_con_mediciones(r):
    _resumen(r).append({"type": "Feature", "geometry": None, "properties": {
        "id": 300, "nombre": "LagunaVerde", "vereda": "EL PARAMO", "municipio": "VILLAMARIA",
        "departamento": "Caldas", "promedio": 1.0}})


def _cundinamarca_en_mayusculas(r):
    for f in [*_sitios(r), *_resumen(r)]:
        if f["properties"]["departamento"] == "Cundinamarca":
            f["properties"]["departamento"] = "CUNDINAMARCA"


def _sitio_sin_municipio(r):
    _sitios(r).append(_sitio(999, "", None, None, "Cundinamarca"))


def _departamento_vacio(r):
    _sitios(r).append(_sitio(998, "", None, None, ""))


def _orden_invertido(r):
    _resumen(r).reverse()


@pytest.mark.parametrize("cambiar,fallan", [
    # Si «sin dato» se queda sin mediciones, la herramienta lo suma a los ocultos: el 18 ya no vale.
    (_sin_mediciones_sin_departamento, {"B07"}),
    (_caldas_con_mediciones, {"B07"}),
    (_cundinamarca_en_mayusculas, {"B07", "B08"}),
    (_sitio_sin_municipio, {"B08"}),
    (_departamento_vacio, {"B07"}),
    # El orden de la API no importa.
    (_orden_invertido, set()),
])
def test_guardas_de_b07_y_b08(tmp_path, banco, cambiar, fallan):
    from evaluacion.ejecutar import revisar_banco

    errores = revisar_banco(banco, _copia_modificada(tmp_path, cambiar), solo=["B07", "B08"])
    assert {e["id"] for e in errores} == fallan


def _hay_n2o(r):
    r["/api/geo/series/"]["cuerpo"]["resultados"].append(
        _fila("N2O", 105, "Cundinamarca", "2024-06-01", 0.5, "nmol_m2_s"))


def _lagunaseca_con_mediciones(r):
    _resumen(r).append({"type": "Feature", "geometry": None, "properties": {
        "id": 161, "nombre": "lagunaseca", "vereda": "PNN", "municipio": "FOMEQUE",
        "departamento": "Cundinamarca", "promedio": 2.0}})


def _laguna_movida(r):
    next(f for f in _sitios(r) if f["properties"]["id"] == 401)["geometry"]["coordinates"] = [-74.0, 4.0]


@pytest.mark.parametrize("cambiar,fallan", [
    (_hay_n2o, {"B18"}),
    # «el sitio lagunaseca, sin mediciones» deja de ser cierto (y FOMEQUE pasa a tener mediciones:
    # B08 ya no tiene un solo municipio con datos); y «todos en el mismo punto».
    (_lagunaseca_con_mediciones, {"B08", "B10", "B11", "B16"}),
    (_laguna_movida, {"B10", "B11", "B16"}),
])
def test_guardas_de_premisas(tmp_path, banco, cambiar, fallan):
    from evaluacion.ejecutar import revisar_banco

    errores = revisar_banco(banco, _copia_modificada(tmp_path, cambiar))
    assert {e["id"] for e in errores} == fallan
