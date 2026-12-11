"""El banco real (evaluacion/banco/): carga sin errores y sus referencias a la copia de la API
son válidas sin red.

- Cada referencia «copia:» apunta a una ruta de la lista blanca de ``capturar_api`` (la captura
  con ``--banco`` la pide) y sus pasos son operaciones o caminos que ``copia_api`` entiende.
- Las preguntas nuevas (02_nuevas.yaml) se preparan contra una copia sintética con la forma de
  las respuestas del backend (``app/api/geo/views.py``: ``sitios_geojson``,
  ``resumen_geografico`` y ``series_co2``): ningún error del banco y las omisiones esperadas.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from evaluacion.banco import cargar_banco
from evaluacion.capturar_api import ruta_permitida
from evaluacion.copia_api import FORMATO, PREFIJO, _TOKEN, cargar_copia, es_referencia, ruta_de, sha256_respuestas

CARPETA = Path(__file__).parent.parent / "evaluacion" / "banco"
NUEVAS = CARPETA / "02_nuevas.yaml"

_OPERACIONES = {"contar", "unicos", "primero", "ultimo", "min", "max"}


def _referencias(banco):
    for p in banco.preguntas:
        for valor in [*p.parametros.values(), *p.valores_esperados]:
            if es_referencia(valor):
                yield p.id, valor


def _paso_valido(paso: str) -> bool:
    op, _, arg = paso.partition(":")
    if op in _OPERACIONES and not arg:
        return True
    if op in ("max_por", "min_por"):
        return bool(arg)
    if op == "redondear":
        return bool(re.fullmatch(r"\d+", arg))
    pos = 0
    while pos < len(paso):
        m = _TOKEN.match(paso, pos)
        if not m or m.end() == pos:
            return False
        corchete = m.group(1)
        if corchete is not None and not (corchete == "*" or re.fullmatch(r"-?\d+", corchete)
                                         or re.fullmatch(r"[\w.]+=[^=]+", corchete)):
            return False
        pos = m.end()
    return True


def test_carpeta_del_banco_carga():
    banco = cargar_banco(CARPETA)
    assert banco.preguntas
    ids = [p.id for p in banco.preguntas]
    assert len(ids) == len(set(ids))


def test_referencias_con_ruta_capturable_y_pasos_validos():
    malas = []
    for id_, ref in _referencias(cargar_banco(CARPETA)):
        pasos = [x.strip() for x in ref[len(PREFIJO):].split("|")]
        if not ruta_permitida(ruta_de(ref)):
            malas.append(f"{id_}: ruta fuera de la lista blanca de capturar_api: {ref}")
        if len(pasos) < 2 or not all(pasos[1:]) or not all(_paso_valido(x) for x in pasos[1:]):
            malas.append(f"{id_}: pasos inválidos: {ref}")
    assert not malas, "\n".join(malas)


def test_nuevas_cuentas_por_seccion():
    banco = cargar_banco(NUEVAS)
    por_seccion: dict[str, int] = {}
    for p in banco.preguntas:
        seccion = re.match(r"[A-Z]+", p.id).group(0)
        por_seccion[seccion] = por_seccion.get(seccion, 0) + 1
    # «Resumen» del vault: 63 preguntas nuevas.
    assert por_seccion == {"M": 8, "L": 10, "F": 8, "W": 8, "RC": 7, "X": 4, "G": 4, "S": 5, "V": 6, "I": 3}


# Copia sintética con la forma del backend; valores inventados solo para la prueba.
def _sitio(id_, municipio, departamento, gases):
    return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-73.8, 4.7]},
            "properties": {"id": id_, "nombre": None, "vereda": "Vereda de prueba", "municipio": municipio,
                           "departamento": departamento,
                           "resumen_por_gas": {g: {"total_muestras": 2, "rango_fechas": {"desde": "2024-01-01",
                                                                                         "hasta": "2024-06-01"},
                                                   "ultima_medicion": {"fecha": "2024-06-01", "valor": 1.5,
                                                                       "unidad": "umol_m2_s"}} for g in gases}}}


def _resumen_sitio(gas, valor, unidad):
    return {"type": "FeatureCollection", "categoria": "flujos", "unidad": None, "excluidos": [], "features": [
        {"type": "Feature", "geometry": None, "properties": {
            "id": 105, "nombre": None, "total_muestras": 4, "promedio": valor, "minimo": valor, "maximo": valor,
            "rango_fechas": {"desde": "2024-01-01", "hasta": "2024-06-01"},
            "ultima_medicion": {"fecha": "2024-06-01", "valor": valor, "unidad": unidad},
            "vereda": "Vereda de prueba", "municipio": "GUATAVITA", "departamento": "Cundinamarca"}}]}


def _serie(valor, unidad, sitio_id=105, sitio_nombre=None, fecha="2024-06-01"):
    return {"fecha": fecha, "valor": valor, "unidad": unidad, "gas": "CO2", "condicion_luz": "dia",
            "sitio_id": sitio_id, "sitio_nombre": sitio_nombre, "vereda": "Vereda de prueba",
            "departamento": "Cundinamarca"}


RESPUESTAS = {
    "/api/geo/sitios/": {"estado": 200, "cuerpo": {"type": "FeatureCollection", "features": [
        _sitio(105, "GUATAVITA", "Cundinamarca", ["CO2", "CH4"]),
        _sitio(106, "GUATAVITA", "Cundinamarca", ["CO2"]),
        _sitio(300, "VILLAMARIA", "Caldas", ["CO2"]),
    ]}},
    "/api/geo/resumen/?nivel=sitio&gas=CO2&sitio=105&categoria=flujos":
        {"estado": 200, "cuerpo": _resumen_sitio("CO2", 2.75, "umol_m2_s")},
    "/api/geo/resumen/?nivel=sitio&gas=CH4&sitio=105&categoria=flujos":
        {"estado": 200, "cuerpo": _resumen_sitio("CH4", 12.5, "nmol_m2_s")},
    "/api/geo/resumen/?nivel=departamento&categoria=cos": {"estado": 200, "cuerpo": {
        "type": "FeatureCollection", "categoria": "cos", "unidad": "pct", "excluidos": [], "features": [
            {"type": "Feature", "geometry": None, "properties": {"id": 17, "nombre": "Caldas", "total_muestras": 9,
                                                                 "promedio": 21.37, "minimo": 3.0, "maximo": 40.0}}]}},
    "/api/geo/series/?gas=CO2&sitio=105": {"estado": 200, "cuerpo": {"count": 3, "resultados": [
        _serie(1.25, "umol_m2_s"), _serie(4.5, "umol_m2_s"), _serie(80.0, "nmol_m2_s")]}},
    "/api/geo/series/": {"estado": 200, "cuerpo": {"count": 3, "resultados": [
        _serie(1.25, "umol_m2_s"),
        _serie(2.5, "umol_m2_s", 7, "lagunaseca", "2024-03-01"),
        _serie(3.75, "umol_m2_s", 7, "lagunaseca", "2025-02-01")]}},
}


@pytest.fixture
def copia(tmp_path):
    ruta = tmp_path / "copia.json"
    ruta.write_text(json.dumps({"formato": FORMATO, "fecha": "2026-12-10T12:00:00Z", "base_url": "https://x",
                                "sha256": sha256_respuestas(RESPUESTAS), "respuestas": RESPUESTAS}))
    return cargar_copia(ruta)


def test_nuevas_se_preparan_sin_errores_del_banco(copia):
    from evaluacion.copia_api import rutas_requeridas
    from evaluacion.corrida import seleccionar
    from evaluacion.ejecutar import preparar_preguntas, revisar_banco

    banco = cargar_banco(NUEVAS)
    assert set(rutas_requeridas(banco.preguntas)) <= set(RESPUESTAS)
    assert revisar_banco(banco, copia) == []

    sel = seleccionar(banco, sesiones_disponibles={"reportador"},
                      piezas_disponibles={"wiki", "diccionario", "datos_api", "sesion_reportador"},
                      anexos={"entrevista_ejemplo.txt": Path(__file__)})
    preparadas = {x.pregunta.id: x for x in preparar_preguntas(sel, copia)}
    assert not sel.errores_banco
    # Grupos de Telegram: prueba manual. «confirmo»: nunca se envía.
    assert sorted(sel.omitidas_por_pieza["telegram_grupo"]) == ["G01", "G02", "G04"]
    assert sel.omitidas_por_pieza["confirmo"] == ["RC2.3"]
    assert len(preparadas) == 63 - 4
    assert preparadas["S01"].relleno.valores_esperados == [2.75]
    assert preparadas["V06"].relleno.valores_esperados == [12.5]
    assert preparadas["V03"].relleno.valores_esperados == [1]
    assert preparadas["M05"].relleno.valores_esperados == [0.16, 21.37]
    assert preparadas["M03"].relleno.parametros == {"n_co2_105": 3, "max_co2_105_umol": 4.5}
    assert preparadas["V01"].relleno.parametros == {"municipio": "GUATAVITA", "sitios_ch4": 1}
    assert preparadas["RC2.2"].turnos == ["hoy medí 3,2 umol de CO2 en el sitio 105"]
    # Lagunaseca por su nombre en la serie (guarda «primero»).
    lagunaseca = {"sitio": "lagunaseca", "n_co2": 2, "fecha_reciente": "2025-02-01", "valor_reciente": 3.75,
                  "unidad_reciente": "umol_m2_s"}
    assert preparadas["V04"].relleno.parametros == preparadas["X1.1"].relleno.parametros == lagunaseca


def test_nuevas_marcas():
    por_id = {p.id: p for p in cargar_banco(NUEVAS).preguntas}
    assert {i for i, p in por_id.items() if p.provisional} == {
        "M01", "M02", "M04", "M06", "M07", "M08", "W01", "W02", "W03", "W06", "W07", "X3.1", "V02"}
    assert {i for i, p in por_id.items() if p.espera_negativa == "indistinto"} == {
        "L05", "L09", "L10", "W05", "S04", "S05", "V01", "V05", "M01", "M04", "M06"}
    # L01–L06 y L10 admiten conocimiento general: también valen sin herramientas.
    for id_ in ("L01", "L02", "L03", "L04", "L05", "L06", "L10"):
        assert [] in por_id[id_].herramientas_aceptadas, id_
    # listar_sitios como auxiliar la tolera el código: ningún conjunto la repite junto a una consulta.
    consultas = {"consultar_mediciones", "consultar_promedio", "consultar_ultima_medicion", "consultar_datos_campo",
                 "registrar_medicion"}
    for p in por_id.values():
        for c in p.herramientas_aceptadas or []:
            if "listar_sitios" in c and consultas & set(c):
                assert sorted(set(c) - {"listar_sitios"}) not in [sorted(x) for x in p.herramientas_aceptadas], p.id
