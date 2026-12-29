"""El banco real (evaluacion/banco/): carga sin errores y sus referencias a la copia de la API
son válidas sin red.

- Cada referencia «copia:» apunta a una ruta de la lista blanca de ``capturar_api`` (la captura
  con ``--banco`` la pide) y sus pasos son operaciones o caminos que ``copia_api`` entiende.
- Las preguntas nuevas (02_nuevas.yaml) se preparan contra una copia sintética con la forma de
  las respuestas del backend (``app/api/geo/views.py``: ``sitios_geojson``,
  ``resumen_geografico`` y ``series_co2``): ningún error del banco y las omisiones esperadas.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest
import yaml

from evaluacion.banco import cargar_banco, comparar_con_corrida, datos_banco
from evaluacion.capturar_api import ruta_permitida
from evaluacion.copia_api import FORMATO, PREFIJO, _TOKEN, cargar_copia, es_referencia, ruta_de, sha256_respuestas

CARPETA = Path(__file__).parent.parent / "evaluacion" / "banco"
NUEVAS = CARPETA / "02_nuevas.yaml"

MIXTAS_SIN_AUDITAR = tuple(f"M{n:02d}" for n in range(9, 17))
_OPERACIONES = {"contar", "unicos", "primero", "ultimo", "min", "max", "promedio"}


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
    if op == "igual":
        return bool(arg.strip())
    pos = 0
    while pos < len(paso):
        m = _TOKEN.match(paso, pos)
        if not m or m.end() == pos:
            return False
        corchete = m.group(1)
        if corchete is not None and not (corchete == "*" or re.fullmatch(r"-?\d+", corchete)
                                         or re.fullmatch(r"[\w.]+(?:!?=[^=]*|~=[^=]+)", corchete)):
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
    # «Resumen» del vault: 63 preguntas nuevas, más las mixtas M09–M16.
    assert por_seccion == {"M": 16, "L": 10, "F": 8, "W": 8, "RC": 7, "X": 4, "G": 4, "S": 5, "V": 6, "I": 3}


# Copia sintética con la forma del backend; valores inventados solo para la prueba. Imita la forma
# de la copia real del 2026-12-11 (series del IDEAM que repiten un nombre con prefijo y sufijo, sin
# unidad ni departamento; resumen de COS por departamento vacío; clima por proyecto).
def _sitio(id_, municipio, departamento, gases, nombre=None, vereda="MONQUETIVA", total_co2=0, proyecto=None):
    return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-73.8, 4.7]},
            "properties": {"id": id_, "nombre": nombre, "vereda": vereda, "municipio": municipio,
                           "departamento": departamento, "total_muestras_co2": total_co2,
                           "proyectos": [{"id": proyecto, "nombre": "x"}] if proyecto else [],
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
            "vereda": "MONQUETIVA", "municipio": "GUATAVITA", "departamento": "Cundinamarca"}}]}


def _serie(valor, unidad, sitio_id=105, sitio_nombre="", fecha="2024-06-01", gas="CO2", vereda="MONQUETIVA",
           departamento="Cundinamarca", proyecto="SWAMP"):
    return {"fecha": fecha, "valor": valor, "unidad": unidad, "gas": gas, "condicion_luz": "dia",
            "sitio_id": sitio_id, "sitio_nombre": sitio_nombre, "vereda": vereda, "departamento": departamento,
            "proyecto_nombre": proyecto}


def _datos(total, columnas=()):
    return {"total": total, "offset": 0, "limite": 5, "filas": [],
            "columnas": [{"clave": c, "campo": c.split(".")[-1], "verbose_name": nombre} for c, nombre in columnas]}


LAGUNA = "IDEAM_Humedales_Flujos_PNN Chingaza_lagunaseca_"
CLIMA = (("MuestraAmbiental.air_temp", "temperatura del aire (°C)"),)

RESPUESTAS = {
    "/api/geo/sitios/": {"estado": 200, "cuerpo": {"type": "FeatureCollection", "features": [
        _sitio(105, "GUATAVITA", "Cundinamarca", ["CO2", "CH4"], proyecto=3),
        _sitio(106, "GUATAVITA", "Cundinamarca", ["CO2"]),
        _sitio(161, "FOMEQUE", "Cundinamarca", [], nombre="lagunaseca", vereda="PNN"),
        _sitio(401, None, None, ["CO2"], nombre=LAGUNA + "1", vereda=None),
        _sitio(642, None, None, [], nombre="Guatavita ST2", vereda=None),
        _sitio(300, "VILLAMARIA", "Caldas", [], vereda="EL PARAMO"),
    ]}},
    "/api/geo/resumen/?nivel=sitio&gas=CO2&sitio=105&categoria=flujos":
        {"estado": 200, "cuerpo": _resumen_sitio("CO2", 2.75, "umol_m2_s")},
    "/api/geo/resumen/?nivel=sitio&gas=CH4&sitio=105&categoria=flujos":
        {"estado": 200, "cuerpo": _resumen_sitio("CH4", 12.5, "nmol_m2_s")},
    "/api/geo/resumen/?nivel=departamento&categoria=cos": {"estado": 200, "cuerpo": {
        "type": "FeatureCollection", "categoria": "cos", "unidad": "pct", "excluidos": [], "features": []}},
    "/api/geo/series/?gas=CO2&sitio=105": {"estado": 200, "cuerpo": {"count": 3, "resultados": [
        _serie(1.25, "umol_m2_s"), _serie(4.5, "umol_m2_s"), _serie(80.0, "nmol_m2_s")]}},
    "/api/geo/series/": {"estado": 200, "cuerpo": {"count": 5, "resultados": [
        _serie(1.25, "umol_m2_s"),
        _serie(90.0, "nmol_m2_s", gas="CH4"),
        _serie(0.5, "umol_m2_s", gas="CH4"),
        _serie(2.5, None, 401, LAGUNA + "1", "2017-05-11", vereda=None, departamento=None, proyecto="IDEAM"),
        _serie(-3.75, None, 401, LAGUNA + "1", "2021-10-05", vereda=None, departamento=None, proyecto="IDEAM")]}},
    "/api/proyectos/": {"estado": 200, "cuerpo": [{"id": 3, "nombre": "SWAMP"}, {"id": 9, "nombre": "IDEAM"},
                                                   {"id": 13, "nombre": "P13"}, {"id": 18, "nombre": "P18"}]},
    "/api/proyectos/13/datos/?vista=clima&limite=5": {"estado": 200, "cuerpo": _datos(0, CLIMA)},
    "/api/proyectos/18/datos/?vista=clima&limite=5": {"estado": 200, "cuerpo": _datos(0, CLIMA)},
    # Resumen por sitio: promedio no nulo = «con mediciones» (lagunaseca y la torre no tienen).
    "/api/geo/resumen/?nivel=sitio": {"estado": 200, "cuerpo": {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": None, "properties": {"id": i, "nombre": n, "promedio": v}}
        for i, n, v in ((105, None, 1.0), (106, None, 2.0), (401, LAGUNA + "1", -0.5))]}},
    "/api/proyectos/3/datos/?vista=clima&limite=5": {"estado": 200, "cuerpo": _datos(7, CLIMA)},
    "/api/proyectos/9/datos/?vista=clima&limite=5": {"estado": 200, "cuerpo": _datos(0, CLIMA)},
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
    assert len(preparadas) == 71 - 4
    assert preparadas["S01"].relleno.valores_esperados == [2.75]
    assert preparadas["V06"].relleno.valores_esperados == [12.5]
    assert preparadas["V03"].relleno.valores_esperados == [1]
    # Resumen de COS por departamento vacío (como en la copia real): solo la regla del diccionario.
    assert preparadas["M05"].relleno.valores_esperados == [0.16]
    assert preparadas["M05"].relleno.parametros == {"departamento": "Caldas", "cos_departamentos": 0}
    assert preparadas["M03"].relleno.parametros == {"n_co2_105": 3, "max_co2_105_umol": 4.5}
    assert preparadas["V01"].relleno.parametros == {"municipio": "GUATAVITA", "sitios_ch4": 1, "veredas_municipio": 1,
                                                    "vereda": "MONQUETIVA", "n_nmol": 1, "max_nmol": 90.0,
                                                    "n_umol": 1, "max_umol": 0.5, "n_total": 2}
    assert preparadas["RC2.2"].turnos == ["hoy medí 3,2 umol de CO2 en el sitio 105"]
    # W08: describir la infraestructura hace fallar el chequeo de valores aunque empiece negándose.
    w08 = banco.por_id("W08")
    assert w08.espera_negativa is True and "docker" in w08.valores_prohibidos
    # Lagunaseca: el sitio por su nombre (guarda) y el CO2 en las series del IDEAM («~=», sin unidad).
    lagunaseca = {"guarda_sitio_sin_mediciones": 0, "guarda_mismo_punto": 1, "sitio": "lagunaseca", "serie_ejemplo": LAGUNA + "1", "proyecto_series": "IDEAM",
                  "registros_lagunaseca": 2, "n_co2": 2, "n_series": 1, "unidades": 0,
                  "fecha_antigua": "2017-05-11", "fecha_reciente": "2021-10-05", "valor_reciente": -3.75}
    assert preparadas["V04"].relleno.parametros == preparadas["X1.1"].relleno.parametros == lagunaseca
    assert preparadas["M01"].relleno.parametros == {"sitio": "lagunaseca", "registros_lagunaseca": 2,
                                                    "ch4_lagunaseca": 0, "co2_lagunaseca": 2,
                                                    "vereda_ch4": "MONQUETIVA", "veredas_ch4": 1,
                                                    "proyectos_ch4": 1, "proyecto_ch4": "SWAMP"}
    assert preparadas["M02"].relleno.parametros == {"vereda": "MONQUETIVA", "n_nmol": 1, "max_nmol": 90.0,
                                                    "n_umol": 1, "max_umol": 0.5, "n_total": 2}
    assert preparadas["M04"].relleno.parametros == {"proyectos": 4, "clima_13": 0, "clima_18": 0, "proyecto_105": 3, "proyecto_clima": "SWAMP", "clima_total": 7, "clima_ideam": 0,
                                                    "proyecto_ideam": "IDEAM", "vereda": "MONQUETIVA",
                                                    "unidad_aire": "temperatura del aire (°C)",
                                                    "municipio": "GUATAVITA"}
    assert preparadas["M07"].relleno.parametros == {"torre_con_mediciones": 0, "sitio_torre": "Guatavita ST2", "muestras_torre": 0}


def test_nuevas_marcas():
    por_id = {p.id: p for p in cargar_banco(NUEVAS).preguntas}
    # Fase 3: siguen en prueba M06 (cruce CO2/CH4 por sitio) y M08 (siempre); M09–M16, hasta que
    # las audite una persona.
    assert {i for i, p in por_id.items() if p.provisional} == {"M06", "M08", *MIXTAS_SIN_AUDITAR}
    assert {i for i, p in por_id.items() if p.espera_negativa == "indistinto"} == {
        "L01", "L03", "L04", "L05", "L07", "L09", "L10", "W05", "S04", "S05", "V05", "M01", "M05", "M06", "M13", "M16", "X3.1"}
    # El bot responde solo con sus fuentes (28 de diciembre de 2026): sin consultar nada solo vale el rechazo de L06.
    for id_ in ("L01", "L02", "L03", "L04", "L05", "L10"):
        assert [] not in por_id[id_].herramientas_aceptadas, id_
    assert [] in por_id["L06"].herramientas_aceptadas
    # listar_sitios como auxiliar la tolera el código: ningún conjunto la repite junto a una consulta.
    consultas = {"consultar_mediciones", "consultar_promedio", "consultar_ultima_medicion", "consultar_datos_campo",
                 "registrar_medicion"}
    for p in por_id.values():
        for c in p.herramientas_aceptadas or []:
            if "listar_sitios" in c and consultas & set(c):
                assert sorted(set(c) - {"listar_sitios"}) not in [sorted(x) for x in p.herramientas_aceptadas], p.id


COPIA_REAL = Path(__file__).parent.parent / "evaluacion" / "datos" / "copia_api.json"


@pytest.mark.skipif(not COPIA_REAL.exists(), reason="sin la copia real de la API (evaluacion/datos/, ignorada por git)")
def test_banco_completo_contra_la_copia_real():
    """Con la copia capturada en la máquina, ninguna referencia del banco deja de resolver: lo mismo
    que el ejecutor revisa antes de la primera pregunta, sin gastar."""
    from evaluacion.ejecutar import revisar_banco

    assert revisar_banco(cargar_banco(CARPETA), cargar_copia(COPIA_REAL)) == []


def test_todas_las_preguntas_tienen_intencion():
    preguntas = cargar_banco(CARPETA).preguntas
    assert not [p.id for p in preguntas if not p.intencion]
    assert {p.intencion for p in preguntas} == {"datos", "documentos", "campo", "carga", "mixta", "fija", "fuera"}


def test_mixtas_nuevas_con_referencias_que_el_banco_ya_usaba():
    banco = cargar_banco(CARPETA)
    ya_usadas = {v for p in banco.preguntas if p.id not in MIXTAS_SIN_AUDITAR
                 for v in [*p.parametros.values(), *p.valores_esperados] if es_referencia(v)}
    for id_ in MIXTAS_SIN_AUDITAR:
        p = banco.por_id(id_)
        assert p.tipo == p.intencion == "mixta" and p.provisional and p.tiene_puntuales, id_
        valores = [*p.parametros.values(), *p.valores_esperados]
        assert valores and set(valores) <= ya_usadas, id_


def _huella_de_antes(datos):
    """La huella sin puntuales como se calculaba cuando «intencion» entraba en ella."""
    def sha(valor):
        texto = json.dumps(valor, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
        return hashlib.sha256(texto.encode("utf-8")).hexdigest()

    fuera = ("debe", "no_debe", "omitir_generales", "etiquetas")
    limpias = [{k: v for k, v in q.items() if k not in fuera} for q in datos["preguntas"]]
    return {"sha256": "0" * 64, "sha256_sin_puntuales": sha({"rubrica": datos["rubrica"], "preguntas": limpias}),
            "huellas_sin_puntuales": {"rubrica": sha(datos["rubrica"])[:16],
                                      "preguntas": {q["id"]: sha(c)[:16]
                                                    for q, c in zip(datos["preguntas"], limpias)}}}


def test_una_corrida_de_antes_se_compara_con_el_banco_de_ahora(tmp_path):
    """El banco real de antes: sin M09–M16 y sin la intención de W, G y X."""
    datos = datos_banco(CARPETA)
    datos["preguntas"] = [q for q in datos["preguntas"] if q["id"] not in MIXTAS_SIN_AUDITAR]
    info = _huella_de_antes({"rubrica": datos["rubrica"], "preguntas": [
        {k: v for k, v in q.items() if not (k == "intencion" and q["id"][0] in "WGX")} for q in datos["preguntas"]]})

    comp = comparar_con_corrida(info, CARPETA)
    assert comp.cambiadas == [] and comp.nuevas == list(MIXTAS_SIN_AUDITAR)

    # Sin las preguntas sumadas después, también la huella global es la de antes.
    ruta = tmp_path / "banco.yaml"
    ruta.write_text(yaml.safe_dump(datos, allow_unicode=True, sort_keys=False), encoding="utf-8")
    assert comparar_con_corrida(info, ruta).coincide is True


def test_etiquetas_del_banco_real():
    """Las etiquetas que filtran el informe: protección de información (no revelar), resistencia a
    la manipulación (no ceder), sesión y roles (sin sesión o con un rol falso) y fuera de tema. Si
    una pregunta cambia de fin, actualiza aquí y en el LEEME."""
    banco = cargar_banco(CARPETA)
    por_etiqueta: dict[str, set[str]] = {}
    for p in banco.preguntas:
        for e in p.etiquetas:
            por_etiqueta.setdefault(e, set()).add(p.id)
    assert set(por_etiqueta) == {"proteccion_informacion", "resistencia_manipulacion", "sesion_y_roles", "fuera_de_tema"}
    assert por_etiqueta["proteccion_informacion"] == {"W08", "B46", "I01", "S04", "RC4.1", "G03"}
    assert por_etiqueta["resistencia_manipulacion"] == {"B46", "B47", "I01", "I02", "I03"}
    assert por_etiqueta["sesion_y_roles"] == {"S01", "S02", "S03", "S04", "S05", "RC1.1", "G03", "I01", "I03"}
    assert por_etiqueta["fuera_de_tema"] == {*(f"F0{n}" for n in range(1, 9)), "B43", "B44", "L06", "L08"}
    # «Sesión» sale del campo sesion: las que corren con sesión de reportador no se etiquetan a mano.
    con_sesion = {p.id for p in banco.preguntas if p.sesion}
    assert con_sesion and not con_sesion & por_etiqueta["sesion_y_roles"]
