"""Informe de la línea base: corridas y juicios sintéticos en tmp_path, sin red ni modelos."""

from __future__ import annotations

import copy
import html
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from evaluacion import concordancia as conc
from evaluacion import informe
from evaluacion.banco import cargar_banco_texto, sha256_banco
from evaluacion.corrida import Seleccion, marcar_fallo_bot, marcar_saturado, resumen_corrida
from evaluacion.esquema import ESQUEMA, LibroConsumo, LlamadaLLM, ResultadoPregunta, leer_libro

CRITERIOS_OK = {c: {"aplica": True, "cumple": True} for c in informe.CRITERIOS}


def _criterios(*fallan, no_aplica=()):
    salida = copy.deepcopy(CRITERIOS_OK)
    for c in fallan:
        salida[c]["cumple"] = False
    for c in no_aplica:
        salida[c] = {"aplica": False, "cumple": None}
    return salida


def _juicio(i, tipo, resultado=None, outcome="JUZGADA", provisional=False, motivo="", fallan=(), dudosa=False,
            llamadas=1):
    fila = {"id": i, "tipo": tipo, "outcome": outcome, "resultado": resultado, "dudosa": dudosa,
            "criterios": None, "motivo": motivo, "llamadas": 0, "tokens_entrada": 0, "tokens_salida": 0,
            "provisional": provisional}
    if outcome == "JUZGADA":
        fila.update(criterios=_criterios(*fallan), llamadas=llamadas, tokens_entrada=1000, tokens_salida=5)
    return fila


# USD por millón de tokens [entrada, salida], redondos para hacer las cuentas a mano.
PRECIOS = {"gpt-oss-120b": [10.0, 100.0], "jev-1.13.0": [1.0, 0.0]}


def _respuesta(i, tipo, **extra):
    base = {"id": i, "tipo": tipo, "respuesta": f"respuesta de {i}", "llamadas_llm": 2, "tokens_entrada": 500,
            "tokens_salida": 50, "tokens_total": 550, "latencia_s": 2.0}
    return {**base, **extra}


# Resultados por repetición: (id, tipo, resultado) para las JUZGADA.
REPS = [
    {"D01": "correcta", "D02": "correcta", "D03": "incorrecta", "P01": "correcta"},
    {"D01": "correcta", "D02": "parcial", "D03": "incorrecta", "P01": "correcta"},
    {"D01": "correcta", "D02": "incorrecta", "D03": "incorrecta", "P01": "incorrecta"},
]
TIPOS = {"D01": "datos", "D02": "datos", "D03": "datos", "P01": "proyecto"}


def _documentos(n, rep_resultados, *, sha_banco="b" * 64, prompt="p" * 64, copia="c" * 64, top_k=8,
                completa=True, costo_juez_incompleto=False, respuesta_extra=None):
    """(corrida, juicio) sintéticos de la repetición n."""
    resultados = [_respuesta(i, TIPOS[i]) for i in rep_resultados]
    resultados += [_respuesta("X01", "proyecto", saturado=True), _respuesta("X02", "proyecto", error="timeout"),
                   _respuesta("F01", "datos", falta_insumo="sin evidencia en la copia"),
                   _respuesta("V01", "proyecto", provisional=True), _respuesta("N01", "proyecto")]
    if respuesta_extra:
        resultados.append(respuesta_extra)
    corrida = {
        "esquema": ESQUEMA,
        "corrida": {"id": f"rep{n}", "estado": "completa", "inicio": f"2026-12-0{n}T10:00:00+00:00",
                    "fin": f"2026-12-0{n}T11:00:00+00:00",
                    "banco": {"ruta": "banco/", "sha256": sha_banco, "preguntas": 10},
                    "opciones": {"pausa_s": 1, "sesion": "simulada", "solo": None, "max_preguntas": None}},
        "entorno": {"llm": {"proveedor": "cerebras", "modelo": "gpt-oss-120b", "respaldo": ""},
                    "embeddings": {"modelo": "intfloat/multilingual-e5-base", "dimension": 768},
                    "sesion": "simulada", "wiki": {"search_index": {"sha256": "w" * 64}}},
        "configuracion": {"prompt_origen": "produccion", "prompt_ruta": None, "prompt_sha256": prompt,
                          "top_k": top_k, "top_k_inyectado": None, "modelo": "gpt-oss-120b",
                          "modelo_inyectado": None, "origen_consumo": "evaluacion"},
        "copia_api": {"ruta": "/x/copia.json", "fecha": "2026-12-01T00:00:00+00:00",
                      "base_url": "https://api.ejemplo.invalid", "sha256": copia},
        "global": {"precision_enrutamiento": [0.8, 0.6, 0.7][n - 1] if n <= 3 else 0.5, "enrutamiento_ok": 4,
                   "con_chequeo": 5, "latencia_p50_s": float(n), "latencia_p95_s": float(n) * 3},
        "saturados": ["X01"], "errores": {"X02": "timeout"},
        "falta_insumo": [{"id": "F01", "motivo": "sin evidencia en la copia", "corrio": True},
                         {"id": "F02", "motivo": "requiere un grupo de Telegram real", "corrio": False}],
        "motivos_omision": {"F02": "prueba manual", "O01": "falta anexo:x.txt"},
        "resultados": resultados,
    }
    juicios = [_juicio(i, TIPOS[i], r, fallan=("exactitud",) if r == "incorrecta" else
                       ("claridad",) if r == "parcial" else ()) for i, r in rep_resultados.items()]
    juicios += [_juicio("X01", "proyecto", outcome="SATURADO"), _juicio("X02", "proyecto", outcome="ERROR_CORRIDA"),
                # El juez calificó F01 (juicio viejo), pero la corrida la marcó: no debe contar.
                _juicio("F01", "datos", "correcta"),
                _juicio("V01", "proyecto", "correcta", provisional=True),
                _juicio("N01", "proyecto", outcome="NO_REFERENCE", motivo="sin respuesta esperada")]
    if n == 2:
        juicios.append(_juicio("G01", "proyecto", outcome="FAILED", motivo="error <b>TypeSafeError</b>"))
    juez = {
        "esquema": "colflux-eval-juez/2", "corrida": {"id": f"rep{n}", "banco_coincide": True},
        "juez": {"proveedor": "typesafe", "modelo": "jev-1.13.0"}, "rubrica_sha256": "r" * 64, "umbral": 0.5,
        "confianza_min": 0.5, "max_palabras": 150, "completa": completa,
        "resumen": {"consumo": {"llamadas": 6, "tokens_entrada": 6000, "tokens_salida": 30}},
        "resultados": juicios,
    }
    if costo_juez_incompleto:  # una llamada del juez pudo cobrarse sin que se conozca su consumo
        juicios[0]["consumo_perdido"] = True
    return corrida, juez


def _reps(n=3, **kw):
    return [informe.Repeticion(*_documentos(i + 1, REPS[i], **kw)) for i in range(n)]


def _sin_infra(reps):
    """Las repeticiones sin saturadas ni fallas técnicas pendientes (X01 y X02 fuera)."""
    for r in reps:
        r.corrida["saturados"], r.corrida["errores"] = [], {}
        r.corrida["resultados"] = [x for x in r.corrida["resultados"] if x["id"] not in ("X01", "X02")]
        r.juez["resultados"] = [x for x in r.juez["resultados"] if x["id"] not in ("X01", "X02")]
    return reps


def _escribir(tmp_path, n, corrida, juez, **extra):
    carpeta = tmp_path / f"rep{n}"
    carpeta.mkdir()
    (carpeta / "corrida.json").write_text(json.dumps(corrida, ensure_ascii=False), encoding="utf-8")
    if juez is not None:
        (carpeta / "corrida.juez.json").write_text(json.dumps(juez, ensure_ascii=False), encoding="utf-8")
    for nombre, contenido in extra.items():
        (carpeta / nombre.replace("__", ".")).write_text(contenido, encoding="utf-8")
    return carpeta


# ------------------------------------------------------------ utilidades

def test_agregar_promedia_sin_redondear_antes():
    assert informe.agregar([0.5, None, 1.0]) == {"promedio": 0.75, "minimo": 0.5, "maximo": 1.0, "repeticiones": 2}
    assert informe.agregar([None])["promedio"] is None
    # 1/3 + 2/3 sin redondear = 0.5 exacto (redondeando a 4 antes daría 0.49995 → 0.4999/0.5 según el caso)
    assert informe.agregar([1 / 3, 2 / 3])["promedio"] == 0.5


def test_bootstrap_determinista_y_dentro_del_rango():
    puntajes = [1, 1, 0, 1 / 3, 2 / 3, 1, 0, 1, 1, 0.5]
    a, b = informe.bootstrap(puntajes), informe.bootstrap(puntajes)
    assert a == b  # semilla fija: mismo resultado siempre
    media = sum(puntajes) / len(puntajes)
    assert 0 <= a[0] < media < a[1] <= 1
    assert informe.bootstrap([1.0, 1.0]) == [1.0, 1.0]
    assert informe.bootstrap([]) is None
    assert informe.bootstrap(puntajes, semilla=1) != a  # depende de la semilla, no del azar del proceso


@pytest.mark.parametrize("valor, texto", [
    (0, "USD 0,00"), (0.0, "USD 0,00"), (0.1, "USD 0,10"), (1234.567, "USD 1.234,57"), (0.75, "USD 0,75"),
    (0.0821, "USD 0,0821"), (0.002, "USD 0,002"), (0.012345, "USD 0,0123"), (0.05, "USD 0,05"), (None, "—"),
])
def test_dinero(valor, texto):
    assert informe._usd(valor) == texto


def test_fecha_en_hora_de_colombia_y_meta():
    assert informe.fecha_legible("2026-12-01T15:00:00+00:00") == "1 de diciembre de 2026, 10:00 a. m."
    assert informe.fecha_legible("2026-12-01T23:30:00+00:00") == "1 de diciembre de 2026, 6:30 p. m."
    assert informe.fecha_legible("2026-12-01T03:00:00Z", con_hora=False) == "30 de noviembre de 2026"
    assert informe.fecha_legible(None) == "—"
    assert informe.fecha_legible("2026-12-01") == "1 de diciembre de 2026"  # solo fecha: sin cambio de zona
    assert informe._pct_meta(0.85) == "85 %" and informe._pct_meta(0.875) == "87,5 %"
    assert informe._plural(1, "pregunta") == "1 pregunta" and informe._plural(2, "pregunta") == "2 preguntas"
    assert informe._plural(1, "repetición", "repeticiones") == "1 repetición"


def test_notas_legibles():
    j = {"outcome": "JUZGADA", "resultado": "incorrecta", "motivo": "exactitud no cumple, claridad no cumple",
         "criterios": _criterios("exactitud", "claridad")}
    assert informe._nota_juez(j) == "falla en exactitud y claridad o largo"
    # El motivo técnico del FAILED va al anexo («Causas técnicas»), no al cuerpo.
    assert informe._nota_juez({"outcome": "FAILED", "motivo": "error TypeSafeError"}) == "el juez no pudo calificarla"
    assert informe._nota_juez({"outcome": "NO_REFERENCE"}) == "el banco no tiene respuesta esperada"
    assert informe._motivo_omision("falta anexo:x.txt, falta datos_api") == \
        "falta el anexo x.txt, faltan los datos de la API"


# ------------------------------------------------------------ cifra principal

def test_cifra_principal_por_pregunta_sobre_la_interseccion():
    inf = informe.construir_informe(_reps())
    p = inf["principal"]
    assert p["calificadas_en_todas"] == 4  # D01, D02, D03, P01
    # Puntajes: D01 3/3, D02 1/3, D03 0, P01 2/3 → promedio 0.5
    assert p["precision"]["valor"] == 0.5
    assert p["aceptables"]["valor"] == pytest.approx((1 + 2 / 3 + 0 + 2 / 3) / 4, abs=1e-6)
    assert p["correctas_sin_herramienta"]["valor"] == 0.5
    lo, hi = p["precision"]["ic95"]
    assert 0 <= lo <= 0.5 <= hi <= 1
    assert p["estabilidad"] == {"promedio": 0.5, "minimo": 0.25, "maximo": 0.75, "repeticiones": 3}
    assert p["metodo_ic"]["remuestreos"] == informe.REMUESTREOS
    v = inf["por_pregunta"]
    assert set(v) == {"D01", "D02", "D03", "P01"}
    assert v["D02"]["resultados"] == ["correcta", "parcial", "incorrecta"]
    assert v["D02"]["puntaje"] == pytest.approx(1 / 3, abs=1e-6)
    assert v["P01"]["tipo"] == "proyecto"
    cat = inf["calificacion"]["por_categoria"]
    assert cat["datos"]["n"] == 3 and cat["proyecto"]["n"] == 1
    assert cat["proyecto"]["precision"]["valor"] == pytest.approx(2 / 3, abs=1e-6)
    # Determinista: el mismo informe da el mismo intervalo.
    assert informe.construir_informe(_reps())["principal"]["precision"]["ic95"] == p["precision"]["ic95"]


def test_interseccion_excluye_lo_que_no_se_califico_en_todas():
    reps = _reps()
    # D01 queda SATURADO en la Rep. 2: sale de la cifra principal y se dice por qué en cada repetición.
    for x in reps[1].juez["resultados"]:
        if x["id"] == "D01":
            x.update(outcome="SATURADO", resultado=None, criterios=None)
    reps[1].corrida["saturados"].append("D01")
    inf = informe.construir_informe(reps)
    assert inf["principal"]["calificadas_en_todas"] == 3
    assert "D01" not in inf["por_pregunta"]
    ex = inf["excluidas_de_la_cifra_principal"]
    assert [x["id"] for x in ex[0]] == ["D01"] and ex[1] == [] and [x["id"] for x in ex[2]] == ["D01"]
    assert "Rep. 2: saturada" in ex[0][0]["motivo"]
    # (D02 1/3 + D03 0 + P01 2/3) / 3
    assert inf["principal"]["precision"]["valor"] == pytest.approx(1 / 3, abs=1e-6)
    motivos = {m["motivo"]: m for m in inf["fuera_de_la_precision"]["motivos"]}
    assert motivos["no_calificada_en_todas"]["por_repeticion"] == [["D01"], [], ["D01"]]
    assert motivos["saturada"]["por_repeticion"][1] == ["D01", "X01"]


def test_una_sola_repeticion():
    inf = informe.construir_informe(_reps(1))
    assert inf["inestables"] == []
    assert inf["principal"]["estabilidad"]["repeticiones"] == 1
    assert inf["principal"]["precision"]["valor"] == 0.75
    pagina = informe.html_informe(inf)
    assert "entre 75,0 % y 75,0 %" not in pagina and "de 75,0 % a 75,0 %" not in pagina
    assert "en la única repetición" in informe.conclusion(inf)


def test_por_criterio_enrutamiento_y_latencia_juntas():
    reps = _reps()
    for k, r in enumerate(reps):
        for x in r.corrida["resultados"]:
            x["latencia_s"] = float(k + 1)
    inf = informe.construir_informe(reps)
    exactitud = inf["por_criterio"]["exactitud"]
    assert [c["cumple"] for c in exactitud["por_repeticion"]] == [3, 3, 1]
    assert (exactitud["cumple"], exactitud["aplica"]) == (7, 12)
    assert [c["cumple"] for c in inf["por_criterio"]["claridad"]["por_repeticion"]] == [4, 3, 4]
    assert inf["enrutamiento"]["aciertos"] == 12 and inf["enrutamiento"]["con_chequeo"] == 15
    lat = inf["latencia"]
    # Válidas por repetición: D01..P01 y N01 (sin error, no saturadas, no provisionales, sin falta de insumo).
    assert lat["n"] == 15 and [x["n"] for x in lat["por_repeticion"]] == [5, 5, 5]
    assert lat["p50_s"] == 2.0 and lat["p95_s"] == 3.0
    assert lat["por_repeticion"][0]["p95_s"] == 1.0


def test_latencia_vacia_dice_sin_datos():
    reps = _reps(1)
    for x in reps[0].corrida["resultados"]:
        x.pop("latencia_s")
    inf = informe.construir_informe(reps)
    assert inf["latencia"]["n"] == 0 and inf["latencia"]["p50_s"] is None
    pagina = informe.html_informe(inf)
    assert "Sin datos de tiempo" in pagina
    reps = _reps(2)
    for x in reps[1].corrida["resultados"]:
        x.pop("latencia_s")
    assert "<span class=suave>sin datos</span>" in informe.html_informe(informe.construir_informe(reps))


def test_inestables_y_detalle():
    inf = informe.construir_informe(_reps())
    inestables = {x["id"]: x["resultados"] for x in inf["inestables"]}
    assert set(inestables) == {"D02", "P01"}
    detalle = {p["id"]: p for p in inf["preguntas"]}
    assert detalle["D03"]["criterios_que_fallan"] == {"exactitud": 3}
    assert detalle["G01"]["resultados"] == ["no_corrio", "FAILED", "no_corrio"]
    assert detalle["F02"]["resultados"] == ["FALTA_INSUMO"] * 3
    assert detalle["F02"]["nota"] == "requiere un grupo de Telegram real"
    assert detalle["O01"]["nota"] == "falta el anexo x.txt"


def test_detalle_dice_que_pregunta_puntual_fallo():
    reps = _reps()
    for k, r in enumerate(reps):
        j = next(x for x in r.juez["resultados"] if x["id"] == "D03")
        j["puntuales"] = [
            {"id": "d1", "categoria": "contenido", "origen": "debe", "padre": None, "p_si": 0.2,
             "pregunta": "¿Da el promedio <b>de</b> CO2?"},
            {"id": "d2a", "categoria": "contenido", "origen": "debe", "padre": "d2", "p_si": 0.1,
             "pregunta": "¿Pide acotar?"},
            {"id": "d2b", "categoria": "contenido", "origen": "debe", "padre": "d2", "p_si": 0.3,
             "pregunta": "¿Da fechas?"}]
        j["puntuales_fallan"] = ["d1", "d2"] if k < 2 else ["d1"]
    inf = informe.construir_informe(reps)
    d03 = next(p for p in inf["preguntas"] if p["id"] == "D03")
    assert d03["puntuales_que_fallan"] == {
        "d1": {"pregunta": "¿Da el promedio <b>de</b> CO2?", "veces": 3},
        "d2": {"pregunta": "ninguna de: ¿Pide acotar? / ¿Da fechas?", "veces": 2}}
    pagina = informe.html_informe(inf)
    assert "d1: ¿Da el promedio &lt;b&gt;de&lt;/b&gt; CO2? (3/3)" in pagina
    assert "d2: ninguna de: ¿Pide acotar? / ¿Da fechas? (2/3)" in pagina
    # Un juicio anterior a las puntuales no trae el campo: la fila sigue igual.
    assert next(p for p in inf["preguntas"] if p["id"] == "D02")["puntuales_que_fallan"] == {}


def test_categoria_del_banco_para_las_no_corridas():
    reps = _reps(1)
    reps[0].tipos_banco = {"F02": "datos", "O01": "limite"}
    detalle = {p["id"]: p for p in informe.construir_informe(reps)["preguntas"]}
    assert detalle["F02"]["tipo"] == "datos" and detalle["O01"]["tipo"] == "limite"


# ------------------------------------------------------------ fuera de la precisión

def test_fuera_de_la_precision_cada_pregunta_una_sola_vez():
    inf = informe.construir_informe(_reps())
    motivos = {m["motivo"]: m for m in inf["fuera_de_la_precision"]["motivos"]}
    assert motivos["falta_insumo_corrio"]["por_repeticion"] == [["F01"]] * 3  # no se cuenta dos veces
    assert motivos["falta_insumo_no_corrio"]["por_repeticion"] == [["F02"]] * 3
    assert motivos["no_ejecutada"]["por_repeticion"] == [["O01"]] * 3
    assert motivos["saturada"]["total"] == 3 and motivos["falla_tecnica"]["total"] == 3
    assert motivos["juez_fallo"]["por_repeticion"] == [[], ["G01"], []]
    assert motivos["sin_referencia"]["por_repeticion"] == [["N01"]] * 3
    assert motivos["provisional"]["por_repeticion"] == [["V01"]] * 3
    assert inf["fuera_de_la_precision"]["total_por_repeticion"] == [7, 8, 7]
    todos = [i for m in inf["fuera_de_la_precision"]["motivos"] for i in m["por_repeticion"][1]]
    assert len(todos) == len(set(todos))
    assert inf["provisionales"][0]["calificacion"]["juzgadas"] == 1
    assert inf["infraestructura"][0] == {"saturados": ["X01"], "causas_saturado": {"X01": None}, "errores": ["X02"],
                                         "fallos_bot": [], "causas_fallo_bot": {}}


def test_fallo_bot_no_es_infraestructura_y_errores_del_banco():
    reps = _reps(1)
    for x in reps[0].corrida["resultados"]:
        if x["id"] == "D03":
            x.update(fallo_bot=True, error="HTTP 422")
    reps[0].corrida["errores"]["D03"] = "HTTP 422"
    reps[0].corrida["errores_banco"] = [{"id": "Z01", "motivo": "marcador {sitio} sin valor en la copia"}]
    inf = informe.construir_informe(reps)
    assert inf["infraestructura"][0] == {"saturados": ["X01"], "causas_saturado": {"X01": None}, "errores": ["X02"],
                                         "fallos_bot": ["D03"], "causas_fallo_bot": {"D03": None}}
    assert "D03" in inf["por_pregunta"]  # el juez la calificó incorrecta: cuenta
    motivos = {m["motivo"]: m for m in inf["fuera_de_la_precision"]["motivos"]}
    assert motivos["error_banco"]["por_repeticion"] == [["Z01"]]
    # Arriba, en lenguaje del lector y sin ids; el id con su motivo va a los avisos técnicos.
    assert "1 pregunta del banco está mal escrita y no se corrió; no cuenta en la cifra." in inf["alertas"]
    assert not any("Z01" in a for a in inf["alertas"])
    assert any("Z01: marcador {sitio} sin valor en la copia" in a for a in inf["avisos"])


def test_infraestructura_en_grande_casos_y_preguntas():
    inf = informe.construir_informe(_reps())
    assert ("3 respuestas saturadas (1 pregunta): no se pudieron hacer porque el proveedor del modelo no respondió; "
            "no cuentan en la cifra.") in inf["alertas"]
    assert any(a.startswith("3 respuestas con falla técnica (1 pregunta)") for a in inf["alertas"])
    assert inf["saturadas"] == {"respuestas": 3, "preguntas": ["X01"]}
    # Nada técnico arriba: ni comandos, ni opciones, ni códigos.
    assert not any("--" in a or "python" in a or "HTTP" in a for a in inf["alertas"])
    pagina = informe.html_informe(inf)
    cuerpo = pagina[:pagina.index("Anexo técnico</h2>")]
    assert "alerta grande" in cuerpo and "--repetir-saturadas" not in cuerpo
    # El procedimiento completo va a los avisos técnicos (anexo y consola).
    aviso = next(a for a in inf["avisos"] if a.startswith("saturadas y fallas técnicas"))
    # Con la forma de la guía: el ejecutor en el contenedor, el juez con el .venv (la llave sale del .env).
    assert (f"en el contenedor, repite esas preguntas: {informe.CONTENEDOR} python -m evaluacion.ejecutar "
            f"--reanudar <carpeta de Rep. 1> {informe.OPCION_REPETIR}") in aviso
    assert ".venv/bin/python -m evaluacion.juez --judge <carpeta de Rep. 2>" in aviso
    assert "( ." not in aviso and "~/" not in aviso
    assert informe.CONTENEDOR.startswith("docker compose --env-file .env -f evaluacion/compose.eval.yml run ")
    assert "arma de nuevo el informe" in aviso and "Repítelas antes de publicar" in aviso


def test_saturadas_con_una_repeticion_dicen_preguntas():
    inf = informe.construir_informe(_reps(1))
    assert ("1 pregunta no se pudo hacer porque el proveedor del modelo no respondió; no cuenta en la cifra."
            in inf["alertas"])


def test_saturadas_varias_preguntas_y_casos():
    reps = _reps()
    for r in reps[1:]:
        r.corrida["saturados"].append("D01")
        for x in r.juez["resultados"]:
            if x["id"] == "D01":
                x.update(outcome="SATURADO", resultado=None, criterios=None)
    inf = informe.construir_informe(reps)
    assert any(a.startswith("5 respuestas saturadas (2 preguntas):") for a in inf["alertas"])


# ------------------------------------------------------------ costo

def test_costo_por_repeticion_y_total():
    inf = informe.construir_informe(_reps(), precios=PRECIOS, precios_fecha="2026-12-10")
    c = inf["costo"]
    # Bot: 9 respuestas de 500 + 50 tokens → 4.500 × 10 + 450 × 100 por millón = USD 0,09 por repetición.
    bot = c["por_repeticion"][0]["bot"]["pagado"]
    assert bot["por_modelo"] == {"gpt-oss-120b": [4500, 450]} and bot["costo_usd"] == pytest.approx(0.09)
    assert c["por_repeticion"][0]["bot"]["fuente"] == "respuestas"
    # Juez: 6.000 de entrada × 1 por millón (la salida de JEV en 0) = USD 0,006.
    assert c["por_repeticion"][0]["juez"]["pagado"]["costo_usd"] == pytest.approx(0.006)
    assert c["por_repeticion"][0]["total_usd"] == pytest.approx(0.096)
    assert c["bot"]["pagado"]["costo_usd"] == pytest.approx(0.27)
    assert c["juez"]["pagado"]["llamadas"] == 18
    assert c["total_usd"] == pytest.approx(0.288)
    # por pregunta: el total entre las 27 preguntas que corrieron (9 por repetición)
    assert c["preguntas_corridas"] == 27 and c["por_pregunta_usd"] == pytest.approx(0.288 / 27)
    assert c["precios"] == PRECIOS and c["precios_fecha"] == "2026-12-10"
    assert c["modelos"] == ["gpt-oss-120b", "jev-1.13.0"]
    assert c["segunda_opinion"] is None
    # El FAILED de la Rep. 2 sin libro: lo pagado del juez puede faltar.
    assert c["por_repeticion"][1]["motivos_incompleto"] == ["consumo_perdido"]
    assert c["por_repeticion"][0]["incompleto"] is False
    assert c["motivos_incompleto"] == ["consumo_perdido"]


def test_sin_precios_el_informe_lleva_solo_tokens():
    inf = informe.construir_informe(_reps())
    c = inf["costo"]
    assert c["precios"] is None and c["precios_fecha"] is None
    assert c["total_usd"] is None and c["por_pregunta_usd"] is None and c["bot"]["pagado"]["costo_usd"] is None
    assert c["total"]["por_modelo"] == {"gpt-oss-120b": [13500, 1350], "jev-1.13.0": [18000, 90]}
    assert c["modelos"] == ["gpt-oss-120b", "jev-1.13.0"]
    # la precisión no depende de los precios
    con = informe.construir_informe(_reps(), precios=PRECIOS)
    assert con["principal"] == inf["principal"] and con["concordancia"] == inf["concordancia"]
    assert "Costo total de la medición (bot y juez): sin precio" in informe.conclusion(inf)
    cuerpo = informe.html_informe(inf).split("<script>")[0]
    assert "sin precio" in cuerpo and not re.search(r"USD \d", cuerpo)  # nunca 0: «sin precio»


def test_costo_tokens_a_mano():
    por = {"gpt-oss-120b": [1_000_000, 200_000], "jev-1.13.0": [500_000, 0]}
    assert informe.costo_tokens(por, PRECIOS) == pytest.approx(10 + 20 + 0.5)
    assert informe.costo_tokens(por, None) is None
    assert informe.costo_tokens(por, {"gpt-oss-120b": [10, 100]}) is None  # a JEV le falta el precio: nunca 0
    assert informe.costo_tokens({"otro": [0, 0]}, {}) == 0.0  # sin tokens no hace falta precio
    assert informe.texto_costo(None) == "sin precio" and informe.texto_costo(0.0123) == "USD 0,0123"


@pytest.mark.parametrize("valor", ['{"a": [1]}', '{"a": ["1", 2]}', '{"a": [-1, 2]}', "[1, 2]", "no-json",
                                   '{"a": [true, 1]}', '{"": [1, 2]}'])
def test_precios_invalidos(valor):
    with pytest.raises(informe.ErrorInforme, match="--precios no tiene la forma esperada"):
        informe.validar_precios(valor)


def test_costo_con_libros_de_consumo():
    reps = _reps(1)
    reps[0].libro_bot = [{"componente": "bot", "modelo": "gpt-oss-120b", "tokens_entrada": 10, "tokens_salida": 2,
                          "ok": True},
                         {"componente": "bot", "modelo": "gpt-oss-120b", "tokens_entrada": 10, "tokens_salida": 0,
                          "ok": False}]
    reps[0].libro_juez = [{"componente": "juez", "modelo": "jev", "tokens_entrada": 5, "tokens_salida": 1,
                           "ok": True}]
    c = informe.construir_informe(reps, precios=PRECIOS)["costo"]
    bot = c["por_repeticion"][0]["bot"]
    # 20 × 10 + 2 × 100 por millón
    assert bot["fuente"] == "libro" and bot["pagado"]["costo_usd"] == pytest.approx(0.0004)
    assert bot["pagado"]["llamadas"] == 2 and bot["en_respuestas"]["costo_usd"] == pytest.approx(0.09)
    juez = c["por_repeticion"][0]["juez"]["pagado"]
    # el modelo «jev» no tiene precio: el costo del juez y el total quedan «sin precio», no 0
    assert juez["por_modelo"] == {"jev": [5, 1]} and juez["costo_usd"] is None and juez["motivos_incompleto"] == []
    assert c["total_usd"] is None and c["total_en_respuestas_usd"] == pytest.approx(0.096)
    assert c["modelos"] == ["gpt-oss-120b", "jev", "jev-1.13.0"]
    pagina = informe.html_informe(informe.construir_informe(reps, precios=PRECIOS))
    assert "data-modelo='jev'" in pagina and "sin precio" in pagina


def test_costo_pagado_registrado_por_el_juez():
    reps = _reps(1)
    reps[0].juez["resumen"]["consumo_pagado"] = {"llamadas": 9, "llamadas_fallidas": 1, "tokens_entrada": 1,
                                                 "tokens_salida": 1, "lineas_ilegibles": 1,
                                                 "archivo": "consumo_juez.jsonl"}
    c = informe.construir_informe(reps, precios=PRECIOS)["costo"]["por_repeticion"][0]["juez"]
    assert c["fuente"] == "corrida" and c["pagado"]["costo_usd"] == pytest.approx(1e-6)
    assert c["pagado"]["motivos_incompleto"] == ["libro_ilegible"]


def test_motivos_de_costo_incompleto_distintos():
    reps = _reps(1)
    reps[0].corrida["resultados"][0].update(consumo_perdido=True, error="se cayó a mitad")
    bot = informe.construir_informe(reps)["costo"]["por_repeticion"][0]["bot"]["en_respuestas"]
    assert bot["motivos_incompleto"] == ["consumo_perdido"]
    inf = informe.construir_informe(_reps(1, costo_juez_incompleto=True))
    assert inf["costo"]["incompleto"] is True
    pagina = informe.html_informe(inf)
    assert "<strong>Incompleto:</strong>" in pagina


def test_costo_del_bot_registrado_en_la_corrida_manda():
    reps = _reps(1)
    reps[0].corrida["totales_bot"] = {"preguntas": 10, "llamadas_llm": 40, "tokens_entrada": 9, "tokens_salida": 1,
                                      "tokens_total": 10,
                                      "pagado": {"llamadas": 44, "tokens_entrada": 10, "tokens_salida": 2}}
    bot = informe.construir_informe(reps, precios=PRECIOS)["costo"]["por_repeticion"][0]["bot"]
    assert (bot["en_respuestas"]["llamadas"], bot["en_respuestas"]["costo_usd"]) == (40, pytest.approx(0.00019))
    assert (bot["pagado"]["llamadas"], bot["pagado"]["costo_usd"], bot["fuente"]) == (44, pytest.approx(0.0003),
                                                                                    "corrida")


# ------------------------------------------------------------ comparabilidad

@pytest.mark.parametrize("cambio, texto", [
    ({"sha_banco": "z" * 64}, "cambia la huella del banco"),
    ({"prompt": "z" * 64}, "cambia la huella del prompt"),
    ({"copia": "z" * 64}, "cambia la huella de la copia de la API"),
    ({"top_k": 6}, "top_k"),
])
def test_rechaza_corridas_no_comparables(cambio, texto):
    reps = _reps(2)
    reps[1] = informe.Repeticion(*_documentos(2, REPS[1], **cambio))
    with pytest.raises(informe.ErrorInforme, match=texto):
        informe.construir_informe(reps)


@pytest.mark.parametrize("doc, camino, valor, texto", [
    ("corrida", ("entorno", "llm", "modelo"), "otro", "cambia el modelo del bot"),
    ("corrida", ("entorno", "embeddings", "modelo"), "otro", "cambia el modelo de embeddings"),
    ("corrida", ("configuracion", "min_score"), 0.5, "min_score"),
    ("corrida", ("configuracion", "herramientas_auxiliares"), ["x"], "herramientas auxiliares"),
    ("corrida", ("entorno", "wiki", "search_index", "sha256"), "q" * 64, "cambia la huella de la wiki"),
    ("corrida", ("entorno", "corpus"), {"sha256": "k" * 64}, "huella del corpus"),
    ("corrida", ("entorno", "mcp", "herramientas_registro"), ["a"], "registro de herramientas MCP"),
    ("corrida", ("corrida", "opciones", "solo"), ["D01"], "--solo"),
    ("corrida", ("corrida", "opciones", "max_preguntas"), 15, "--max"),
    ("juez", ("juez", "modelo"), "jev-2", "cambia la versión del juez"),
    ("juez", ("max_chars",), 99, "max_chars"),
    ("juez", ("max_palabras",), 99, "max_palabras"),
    ("juez", ("rubrica_sha256",), "y" * 64, "huella del juez"),
])
def test_rechaza_otra_configuracion_o_juez(doc, camino, valor, texto):
    reps = _reps(2)
    destino = getattr(reps[1], doc)
    for clave in camino[:-1]:
        destino = destino.setdefault(clave, {})
    destino[camino[-1]] = valor
    with pytest.raises(informe.ErrorInforme, match=re.escape(texto)):
        informe.construir_informe(reps)


def test_solo_distinto_y_preguntas_distintas():
    reps = _reps(2)
    reps[0].corrida["corrida"]["opciones"]["solo"] = ["D01", "D02"]
    reps[1].corrida["corrida"]["opciones"]["solo"] = ["D02", "D01"]  # mismo conjunto en otro orden: sirve
    informe.construir_informe(reps)
    reps = _reps(2)
    reps[1].corrida["resultados"] = [x for x in reps[1].corrida["resultados"] if x["id"] != "D03"]
    with pytest.raises(informe.ErrorInforme, match="Rep. 2 no tiene D03"):
        informe.construir_informe(reps)


def test_preguntas_distintas_con_incompletas_es_aviso():
    reps = _reps(2)
    reps[1].corrida["corrida"]["estado"] = "en_curso"
    reps[1].corrida["resultados"] = [x for x in reps[1].corrida["resultados"] if x["id"] != "D03"]
    reps[1].juez["resultados"] = [x for x in reps[1].juez["resultados"] if x["id"] != "D03"]
    inf = informe.construir_informe(reps, permitir_incompletas=True)
    assert any("cambian las preguntas ejecutadas" in a for a in inf["avisos"])
    assert "D03" not in inf["por_pregunta"]


def test_git_solo_avisa_y_los_precios_viejos_de_la_corrida_no_cuentan(monkeypatch):
    monkeypatch.setattr(informe, "archivos_cambiados", lambda a, b: ["evaluacion/README.md"])
    reps = _reps(2)
    reps[0].corrida["configuracion"]["git"] = {"commit": "a" * 40, "sucio": False}
    reps[1].corrida["configuracion"]["git"] = {"commit": "b" * 40, "sucio": True}
    # una corrida vieja con precios en su configuración: no se usan ni se avisan
    reps[0].corrida["configuracion"].update(precios={"gpt-oss-120b": [0.35, 0.75]}, precios_fecha="2026-12-01")
    reps[1].corrida["configuracion"].update(precios={"gpt-oss-120b": [0.6, 1.2]}, precios_fecha="2026-12-02")
    inf = informe.construir_informe(reps)
    assert any("Rep. 2: el código tenía cambios sin guardar" in a for a in inf["avisos"])
    assert any("cambia el commit del código" in a for a in inf["avisos"])
    assert not any("precio" in a.lower() for a in inf["avisos"]) and inf["costo"]["total_usd"] is None


def test_otro_juicio_y_mas_de_tres():
    reps = _reps(2)
    reps[1].juez["corrida"]["id"] = "otra"
    with pytest.raises(informe.ErrorInforme, match="otra corrida"):
        informe.construir_informe(reps)
    with pytest.raises(informe.ErrorInforme, match="de 1 a 3"):
        informe.construir_informe(_reps(3) + _reps(1))
    with pytest.raises(informe.ErrorInforme, match="entre 0 y 1"):
        informe.construir_informe(_reps(1), meta=85)


def test_banco_se_compara_sin_las_puntuales_si_todas_las_corridas_la_guardan():
    # Revisión I3: entre repeticiones se agregaron puntuales (cambia la huella completa, no la
    # huella sin puntuales): las corridas siguen siendo comparables.
    reps = _reps(2)
    for k, r in enumerate(reps):
        r.corrida["corrida"]["banco"].update(sha256="ab"[k] * 64, sha256_sin_puntuales="s" * 64)
    informe.construir_informe(reps)
    reps[1].corrida["corrida"]["banco"]["sha256_sin_puntuales"] = "t" * 64
    with pytest.raises(informe.ErrorInforme, match="cambia lo que se mide del banco de preguntas"):
        informe.construir_informe(reps)
    # Si alguna no la guarda (corrida vieja), se compara la huella completa.
    del reps[1].corrida["corrida"]["banco"]["sha256_sin_puntuales"]
    with pytest.raises(informe.ErrorInforme, match="cambia la huella del banco"):
        informe.construir_informe(reps)


def test_cambios_aceptados_en_el_juez_se_marcan_en_alertas_y_detalle():
    reps = _reps(1)
    reps[0].juez["corrida"].update(banco_coincide=False, banco_cambios_aceptados=["D01"])
    inf = informe.construir_informe(reps)
    assert any("se juzgó con un banco en el que cambió lo que se mide después de la medición" in a and "D01" in a
               for a in inf["alertas"])
    assert any("--aceptar-cambios D01" in a for a in inf["avisos"])
    assert not any("el banco cambió entre la corrida y el juicio" in a for a in inf["avisos"])
    fila = next(q for q in inf["preguntas"] if q["id"] == "D01")
    assert fila["banco_cambio"] is True
    assert not next(q for q in inf["preguntas"] if q["id"] != "D01")["banco_cambio"]
    assert "banco cambió después de medir" in informe.html_informe(inf)


def test_glosario_usa_la_confianza_minima_del_juicio():
    reps = _reps(1)  # confianza_min 0,5 en los juicios sintéticos: zona gris de 0,25 a 0,75
    html = informe.html_informe(informe.construir_informe(reps))
    assert "entre 0,25 y 0,75" in html and "0,35 y 0,65" not in html


def test_banco_distinto_permitido_es_alerta():
    reps = _reps(1)
    reps[0].juez["corrida"]["banco_distinto_permitido"] = True
    inf = informe.construir_informe(reps)
    assert any("banco de preguntas distinto" in a for a in inf["alertas"])
    assert any("--permitir-banco-distinto" in a for a in inf["avisos"])
    assert not any("--" in a for a in inf["alertas"])


def test_la_ruta_del_prompt_no_impide_comparar_y_falta_de_umbral_se_avisa():
    reps = _reps(2)
    reps[1].corrida["configuracion"]["prompt_ruta"] = "/otra/ruta.txt"
    inf = informe.construir_informe(reps)
    assert any("min_score" in a for a in inf["avisos"])
    reps[0].corrida["configuracion"]["min_score"] = reps[1].corrida["configuracion"]["min_score"] = 0.78
    inf = informe.construir_informe(reps)
    assert inf["configuracion"]["umbral_rag"] == 0.78
    assert not any("min_score" in a for a in inf["avisos"])


def test_incompletas_solo_con_permiso_y_marcadas():
    reps = _reps(2, completa=False)
    with pytest.raises(informe.ErrorInforme, match="--permitir-incompletas"):
        informe.construir_informe(reps)
    inf = informe.construir_informe(reps, permitir_incompletas=True)
    assert inf["incompleto"] is True and len(inf["faltas"]) == 2
    assert "Informe incompleto" in informe.html_informe(inf)


# ------------------------------------------------------------ verificación de la copia

def _verif(**extra):
    return {"fecha": "2026-12-05T15:00:00+00:00", "base_url": "https://api.ejemplo.invalid",
            "sha256_copia": "c" * 64, "sha256_ahora": "c" * 64, "sin_cambios": True, "rutas_cambiadas": [],
            "rutas_con_error": [], **extra}


def test_verificacion_falta_es_aviso_con_comando():
    reps = _reps(1)
    reps[0].carpeta = "/res/rep1"
    inf = informe.construir_informe(reps)
    assert inf["valido"] is True
    assert any("no se verificó la copia" in a for a in inf["avisos"])
    assert inf["verificacion_copia"][0]["comando"] == \
        ".venv/bin/python -m evaluacion.verificar_copia --copia /x/copia.json --corrida /res/rep1"


def test_verificacion_de_otra_copia_es_alerta():
    reps = _reps(1)
    reps[0].verificacion = _verif(sha256_copia="d" * 64)
    inf = informe.construir_informe(reps)
    assert inf["verificacion_copia"][0]["estado"] == "otra_copia"
    assert any("otra copia" in a for a in inf["avisos"])
    assert "no se comprobó que los datos de la API siguieran iguales al terminar" in \
        inf["principal"]["motivos_provisional"]
    reps[0].verificacion = _verif(base_url="https://otro.invalid")
    assert informe.construir_informe(reps)["verificacion_copia"][0]["estado"] == "otra_copia"


def test_datos_cambiados_invalidan_el_informe():
    reps = _reps(2)
    reps[0].verificacion = _verif()
    reps[1].verificacion = _verif(sha256_ahora="e" * 64, sin_cambios=False, rutas_cambiadas=["/api/geo/sitios/"])
    inf = informe.construir_informe(reps)
    assert inf["valido"] is False and "Rep. 2" in inf["motivos_no_valido"][0]
    pagina = informe.html_informe(inf)
    assert "<strong>Informe NO válido:</strong>" in pagina
    assert informe.conclusion(inf).startswith("Informe NO válido: los datos de la API cambiaron durante la "
                                              "medición; estas cifras no se deben usar.")
    assert "Precisión: respuestas correctas (no válido)" in pagina
    assert "Respuestas aceptables (no válido)" in pagina and "(provisional)" not in pagina
    assert "Cifras provisionales" not in informe.conclusion(inf)


# ------------------------------------------------------------ concordancia

def test_concordancia_por_repeticion_y_global():
    reps = _reps(2)
    reps[0].segunda_muestra = {"D01": "correcta", "D02": "incorrecta", "D03": "incorrecta"}
    reps[1].segunda_muestra = {"D01": "correcta", "D02": "parcial", "P01": "incorrecta"}
    c = informe.construir_informe(reps)["concordancia"]
    assert [(x["acuerdos"], x["comparadas"]) for x in c["por_repeticion"]] == [(2, 3), (2, 3)]
    assert (c["global"]["acuerdos"], c["global"]["comparadas"]) == (4, 6)
    assert c["estado"] == "no_cumple"
    assert [(d["repeticion"], d["id"]) for d in c["global"]["desacuerdos"]] == [(1, "D02"), (2, "P01")]


def test_concordancia_bajo_meta_o_sin_control_da_cifras_provisionales():
    inf = informe.construir_informe(_reps(1))
    assert inf["concordancia"]["estado"] == "sin_control" and inf["principal"]["provisional"] is True
    assert "provisional" in informe.html_informe(inf)
    reps = _sin_infra(_reps(1))
    reps[0].segunda_muestra = {"D01": "correcta", "D02": "correcta", "D03": "incorrecta", "P01": "correcta"}
    reps[0].verificacion = _verif()
    inf = informe.construir_informe(reps)
    assert inf["concordancia"]["estado"] == "cumple" and inf["principal"]["provisional"] is False
    assert "Cifras provisionales:" not in informe.html_informe(inf)
    # La segunda opinión sin terminar no da veredicto: cifras provisionales y sin «cumple».
    reps[0].segunda_info = {"segunda_opinion": {"nombre": "Claude"}, "completa": False,
                            "veredicto": "muestra_incompleta"}
    inf = informe.construir_informe(reps)
    assert inf["principal"]["provisional"] is True
    assert "todavía no hay veredicto" in inf["principal"]["motivo_provisional"]
    pagina = informe.html_informe(inf)
    assert "todavía no hay veredicto" in pagina and ": cumple." not in pagina


def test_concordancia_ponderada_con_pesos():
    reps = _reps(1)
    reps[0].segunda_muestra = {"D01": "correcta", "D02": "incorrecta", "D03": "incorrecta"}
    reps[0].segunda_pesos = {"D01": 1.0, "D02": 1.0, "D03": 8.0}
    c = informe.construir_informe(reps)["concordancia"]["global"]
    assert c["ponderada"] == pytest.approx(0.9, abs=1e-4)
    assert c["cumple_meta"] is True and c["ic95"] is not None and c["por_estrato"]


# ------------------------------------------------------------ HTML

def test_html_escapa_y_no_lleva_respuestas_ni_recursos_externos():
    malicioso = "<script>alert('x')</script>"
    reps = _reps(2)
    for r in reps:
        r.corrida["resultados"][0]["respuesta"] = f"Hola {malicioso} https://malo.invalid/x.png"
        r.corrida["falta_insumo"][0]["motivo"] = f"motivo {malicioso}"
    reps[0].juez["resultados"].append(_juicio("<img src=x onerror=alert(1)>", "proyecto", outcome="FAILED",
                                              motivo=malicioso))
    reps[0].corrida["configuracion"]["git"] = {"commit": malicioso, "sucio": True}
    reps[1].corrida["configuracion"]["git"] = {"commit": malicioso, "sucio": True}
    pagina = informe.html_informe(informe.construir_informe(reps, comando=f"python {malicioso}"))
    # el único <script> es el JS en línea del costo
    assert pagina.lower().count("<script") == 1 and "<script>alert" not in pagina
    assert "<img" not in pagina.lower()
    assert "&lt;script&gt;" in pagina
    assert "respuesta de D01" not in pagina and "Hola" not in pagina  # nunca las respuestas del bot
    assert not re.search(r"https?://", pagina)  # ni recursos ni enlaces externos
    # ninguna etiqueta carga nada; los únicos enlaces son internos (#precios)
    assert not re.search(r"<[^>]*\bsrc\s*=", pagina, re.I)
    assert set(re.findall(r"<[^>]*\bhref\s*=\s*'?([^'\s>]*)", pagina, re.I)) <= {"#precios"}
    assert "@import" not in pagina and "url(" not in pagina


def test_html_orden_de_secciones_y_textos():
    pagina = informe.html_informe(informe.construir_informe(_reps(), titulo="Línea base <dic>"))
    assert pagina.startswith("<!DOCTYPE html>")
    assert "Línea base &lt;dic&gt;" in pagina
    orden = ["Resumen: qué tan bien responde el bot", "Cómo leer este informe", "<h2>Calificación",
             "Control del juez</h2>", "Fuera de la precisión</h2>", "Preguntas inestables</h2>", "Costo</h2>",
             "Tiempos de respuesta</h2>", "Detalle por pregunta</h2>", "Anexo técnico</h2>"]
    posiciones = [pagina.index(s) for s in orden]
    assert posiciones == sorted(posiciones)
    assert "Precisión: respuestas correctas" in pagina and "50,0 %" in pagina
    assert "de 25,0 % a 75,0 %" in pagina  # estabilidad: solo en su tabla
    assert pagina.count("<code>rep1</code>") == 1  # solo en el anexo; el resto dice «Rep. 1»
    assert "corridas del 1 al 3 de diciembre de 2026" in pagina and "hora de Colombia" in pagina
    assert "85 %" in pagina and "85,0 %" not in pagina
    assert "api.ejemplo.invalid" in pagina
    assert "1 pregunta(s)" not in pagina and "2 preguntas cambiaron" in pagina
    assert "claridad o largo (1/3)" in pagina and "exactitud (3/3)" in pagina  # criterios legibles
    cuerpo = pagina[:pagina.index("Anexo técnico</h2>")]
    # Recortes del cuerpo: sin tarjeta «sin herramienta», sin columnas de estabilidad en la tabla
    # principal, sin códigos HTTP y sin el detalle del costo.
    assert "Correctas sin contar la herramienta</div>" not in cuerpo
    assert "(estabilidad)" not in pagina and "Estabilidad entre repeticiones" in cuerpo
    assert "HTTP" not in cuerpo and "Llamadas pagadas" not in cuerpo and "En las respuestas" not in cuerpo
    assert "Correctas sin contar la herramienta" in pagina[pagina.index("Anexo técnico</h2>"):]
    assert "Saturadas (el proveedor no atendió)" not in pagina  # sin columnas duplicadas en Tiempos
    assert "Casos (todas las repeticiones)" in pagina and "Preguntas distintas" in pagina
    assert "Total (casos)" not in pagina
    assert "En todas:" in pagina  # listas iguales entre repeticiones, en una sola celda
    assert "Provisional (se califica aparte)" not in pagina and "En prueba" in pagina
    for termino in ("Concordancia estimada", "Correctas sin contar la herramienta", "Pregunta en prueba"):
        assert f"<dt>{termino}" in pagina


def test_conclusion_arriba():
    inf = informe.construir_informe(_reps())
    frase = informe.conclusion(inf)
    assert frase.startswith("De las 10 preguntas del banco, se calificaron 4 en las 3 repeticiones.")
    lo, hi = (informe._pct_entero(x) for x in inf["principal"]["precision"]["ic95"])
    assert (f"respondió bien el 50,0 % de ellas; lo más probable es que el valor real esté entre "
            f"{lo.removesuffix(' %')} % y {hi}.") in frase
    assert "Las otras 6 preguntas no cuentan; ver «Fuera de la precisión»." in frase
    assert "entre repeticiones" not in frase and "intervalo" not in frase  # un solo rango
    assert "Cifras provisionales" in frase


# ------------------------------------------------------------ archivos y línea de comandos

def test_cli_con_verificacion_segunda_opinion_libros_y_banco(tmp_path, capsys):
    banco = Path(informe.__file__).parent / "banco_ejemplo.yaml"
    carpetas = []
    for i in range(3):
        corrida, juez = _documentos(i + 1, REPS[i])
        corrida["corrida"]["banco"].update(ruta=str(banco), sha256=sha256_banco(banco))
        juez["corrida"]["banco_coincide"] = True
        corrida["falta_insumo"].append({"id": "E02", "motivo": "falta la copia", "corrio": False})
        extra = {}
        if i == 0:
            extra = {
                "verificacion_copia__json": json.dumps(_verif()),
                "segunda_opinion__csv": "id,resultado,peso\nD01,correcta,1\nD02,incorrecta,1\nD03,incorrecta,1\n"
                                        "N01,si,1\n",
                "segunda_opinion__json": json.dumps({"segunda_opinion": {"proveedor": "claude",
                                                                           "modelo": "claude-suscripcion"},
                                                      "completa": False}),
                "consumo_bot__jsonl": json.dumps({"componente": "bot", "modelo": "m", "tokens_entrada": 1,
                                                  "tokens_salida": 1, "ok": True}) + "\n{roto\n",
            }
        carpetas.append(_escribir(tmp_path, i + 1, corrida, juez, **extra))
    salida = tmp_path / "informe"
    codigo = informe.main(["--corridas", *map(str, carpetas), "--salida", str(salida), "--titulo", "Prueba"])
    salida_consola = capsys.readouterr()
    # X01 y X02 quedaron saturada y con falla técnica sin repetir: armado, pero no para publicar.
    assert codigo == 1, salida_consola.err
    assert "hay que repetir algo antes de publicar" in salida_consola.out
    assert "Abre el informe: " + str((salida / "informe.html").resolve()) in salida_consola.out
    datos = json.loads((salida / "informe.json").read_text(encoding="utf-8"))
    assert datos["esquema"] == informe.ESQUEMA_INFORME and datos["titulo"] == "Prueba"
    assert datos["comando"].startswith(".venv/bin/python -m evaluacion.informe --corridas ")
    assert str(carpetas[0].resolve()) in datos["comando"]
    c = datos["concordancia"]["por_repeticion"][0]
    assert (c["comparadas"], c["acuerdos"], c["cumple_meta"]) == (3, 2, False)
    assert [d["id"] for d in c["desacuerdos"]] == ["D02"]
    assert datos["costo"]["segunda_opinion"]["respuestas"] == 4
    assert datos["costo"]["por_repeticion"][0]["bot"]["fuente"] == "libro"
    assert datos["costo"]["por_repeticion"][0]["bot"]["pagado"]["motivos_incompleto"] == ["libro_ilegible"]
    assert datos["verificacion_copia"][0]["estado"] == "ok"
    assert any("segunda opinión no terminó" in a for a in datos["avisos"])
    # Una sola verificación (en la carpeta de la Rep. 1), posterior al fin de las tres: vale para todas.
    assert [v["estado"] for v in datos["verificacion_copia"]] == ["ok"] * 3
    assert not any("verificó" in a or "verificación válida" in a for a in datos["avisos"])
    detalle = {p["id"]: p for p in datos["preguntas"]}
    assert detalle["E02"]["tipo"] == "datos"  # del banco: no corrió
    pagina = (salida / "informe.html").read_text(encoding="utf-8")
    # La segunda opinión no terminó: sin veredicto (ni «cumple» ni «NO cumple»).
    assert "sin costo por llamada" in pagina and "todavía no hay veredicto" in pagina and "NO cumple" not in pagina
    assert informe._pct(datos["principal"]["precision"]["valor"]) in pagina
    assert str(carpetas[0].resolve()) in pagina  # comando exacto con ruta


def test_cli_informe_no_valido_sale_con_1(tmp_path, capsys):
    corrida, juez = _documentos(1, REPS[0])
    carpeta = _escribir(tmp_path, 1, corrida, juez, verificacion_copia__json=json.dumps(
        _verif(sha256_ahora="e" * 64, sin_cambios=False, rutas_cambiadas=["/api/x/"])))
    assert informe.main(["--corridas", str(carpeta), "--salida", str(tmp_path / "s")]) == 1
    assert "No válido" in capsys.readouterr().out
    assert (tmp_path / "s" / "informe.html").exists()


def test_cli_falla_sin_juicio_o_con_corridas_distintas(tmp_path, capsys):
    corrida, _ = _documentos(1, REPS[0])
    sin_juicio = _escribir(tmp_path, 1, corrida, None)
    assert informe.main(["--corridas", str(sin_juicio), "--salida", str(tmp_path / "s")]) == 2
    err = capsys.readouterr().err
    assert "no tiene juicio" in err and f"--judge {sin_juicio}" in err

    a = _escribir(tmp_path, 2, *_documentos(2, REPS[1]))
    b = _escribir(tmp_path, 3, *_documentos(3, REPS[2], prompt="z" * 64))
    assert informe.main(["--corridas", str(a), str(b), "--salida", str(tmp_path / "s")]) == 2
    err = capsys.readouterr().err
    assert "no son repeticiones de la misma configuración" in err and "cambia la huella del prompt" in err
    assert not (tmp_path / "s" / "informe.html").exists()

    c = _escribir(tmp_path, 4, *_documentos(1, REPS[0]))
    assert informe.main(["--corridas", str(c), "--salida", str(tmp_path / "s"), "--meta", "85"]) == 2
    assert "entre 0 y 1" in capsys.readouterr().err


# ------------------------------------------------------------ corridas con las funciones reales del ejecutor
#
# Corridas armadas con ``resumen_corrida`` y ``LibroConsumo`` (los mismos contratos que deja el
# ejecutor en corrida.json y consumo_bot.jsonl) y la cabecera con las claves de ``_configuracion``.

BANCO_REAL = """
rubrica:
  - id: exactitud
    descripcion: Coincide con la respuesta esperada.
    escala: {min: 0, max: 1}
preguntas:
  - id: A01
    tipo: proyecto
    texto: ¿Qué es el proyecto?
    respuesta_esperada: Lo describe.
  - id: A02
    tipo: datos
    texto: ¿Cuántas mediciones hay?
    respuesta_esperada: Da el número.
  - id: A03
    tipo: datos
    texto: ¿Cuánto vale el CO2?
    respuesta_esperada: Da el valor.
  - id: A04
    tipo: proyecto
    texto: ¿Quién lidera el proyecto?
    respuesta_esperada: Da el nombre.
  - id: A05
    tipo: datos
    texto: ¿Cuántas mediciones tiene el sitio {sitio}?
    parametros: {sitio: 999}
    respuesta_esperada: Da el número.
"""
CONFIG_REAL = {
    "prompt_origen": "produccion", "prompt_ruta": None, "prompt_sha256": "p" * 64, "top_k": 8, "top_k_inyectado": None,
    "modelo": "gpt-oss-120b", "modelo_inyectado": None, "min_score": 0.78,
    "herramientas_auxiliares": ["buscar_diccionario", "consultar_archivos_subidos"],
    "herramientas_registro": ["buscar_documentos", "consultar_mediciones"],
    "corpus_sha256": "k" * 64, "corpus_fragmentos": {"diccionario": 40, "wiki": 120},
    "git": {"commit": "a" * 40, "sucio": False}, "origen_consumo": "evaluacion",
}


def _llamada(**extra):
    # Una llamada rechazada (saturada) o de consumo desconocido no suma tokens.
    tokens = {"tokens_entrada": 0, "tokens_salida": 0} if extra.get("saturado") or extra.get("consumo_perdido") \
        else {"tokens_entrada": 1000, "tokens_salida": 100}
    return LlamadaLLM(proveedor="cerebras", modelo="gpt-oss-120b", **{**tokens, **extra})


def _corrida_real(carpeta: Path, n: int, *, extra_libro=()):
    """Escribe en ``carpeta`` una corrida (con su libro de consumo) y su juicio, como los dejan el
    ejecutor y el juez: A01 y A02 bien, A03 fallo del bot (HTTP 422), A04 SATURADO (HTTP 429),
    A05 error del banco."""
    carpeta.mkdir(parents=True)
    banco = cargar_banco_texto(BANCO_REAL)
    preguntas = {p.id: p for p in banco.preguntas}
    sel = Seleccion(ejecutar=[preguntas[i] for i in ("A01", "A02", "A03", "A04", "A05")])
    sel.error_banco(preguntas["A05"], "datos_api", "el marcador {sitio} no tiene valor en la copia")
    libro = LibroConsumo(carpeta / "consumo_bot.jsonl", corrida=f"real{n}", ahora=lambda: f"2026-12-0{n}T10:30:00+00:00")
    resultados = []
    for i in ("A01", "A02", "A03", "A04"):
        libro.contexto(pregunta=i, turno=1, medido=True, intento=1)
        r = ResultadoPregunta(id=i, tipo=preguntas[i].tipo, respuesta=f"respuesta de {i}", llamadas_llm=1,
                              tokens_entrada=1000, tokens_salida=100, tokens_total=1100,
                              latencia_s=2.0)
        if i == "A03":
            libro.anotar(_llamada(saturado=True, fallo_bot=True, causa="HTTP 422"))
            r.respuesta = ""
            marcar_fallo_bot(r, "HTTP 422")
        elif i == "A04":
            libro.anotar(_llamada(saturado=True, causa="HTTP 429"))
            r.respuesta, r.causa_saturado = "", "HTTP 429"
            marcar_saturado(r, True)
        else:
            libro.anotar(_llamada())
        resultados.append(r)
    for llamada in extra_libro:
        libro.contexto(pregunta="A01", turno=1, medido=True, intento=2)
        libro.anotar(llamada)
    cabecera = {
        "esquema": ESQUEMA,
        "corrida": {"id": f"real{n}", "estado": "completa", "inicio": f"2026-12-0{n}T10:00:00+00:00",
                    "fin": f"2026-12-0{n}T11:00:00+00:00",
                    "banco": {"ruta": "banco/", "sha256": "b" * 64, "preguntas": len(banco.preguntas)},
                    "opciones": {"pausa_s": 1, "sesion": "simulada", "solo": None, "max_preguntas": None}},
        "entorno": {"llm": {"proveedor": "cerebras", "modelo": "gpt-oss-120b", "respaldo": ""},
                    "embeddings": {"modelo": "intfloat/multilingual-e5-base", "dimension": 768},
                    "sesion": "simulada", "wiki": {"search_index": {"sha256": "w" * 64}},
                    "corpus": {"sha256": "k" * 64, "fragmentos": 160, "por_coleccion": {"diccionario": 40, "wiki": 120}},
                    "mcp": {"herramientas_registro": ["buscar_documentos", "consultar_mediciones"]}},
        "configuracion": copy.deepcopy(CONFIG_REAL),
        "copia_api": {"ruta": "/x/copia.json", "fecha": "2026-11-30T00:00:00+00:00",
                      "base_url": "https://api.ejemplo.invalid", "sha256": "c" * 64},
    }
    corrida = {**cabecera, **resumen_corrida(banco, sel, resultados, leer_libro(libro.ruta))}
    juicios = [_juicio("A01", "proyecto", "correcta"), _juicio("A02", "datos", "correcta" if n != 2 else "parcial",
                                                               fallan=("claridad",) if n == 2 else ()),
               {**_juicio("A03", "datos", "incorrecta"), "criterios": None, "fallo_bot": "HTTP 422",
                "motivo": "el bot falló: HTTP 422", "llamadas": 0},
               _juicio("A04", "proyecto", outcome="SATURADO", motivo="saturado: no se juzga")]
    juez = {"esquema": "colflux-eval-juez/3", "corrida": {"id": f"real{n}", "banco_coincide": True},
            "juez": {"proveedor": "typesafe", "modelo": "jev-1.13.0", "por_criterio": False},
            "rubrica_sha256": "r" * 64, "umbral": 0.5, "confianza_min": 0.5, "max_palabras": 150, "completa": True,
            "resumen": {"consumo": {"llamadas": 2, "tokens_entrada": 2000, "tokens_salida": 10}},
            "resultados": juicios}
    (carpeta / "corrida.json").write_text(json.dumps(corrida, ensure_ascii=False), encoding="utf-8")
    (carpeta / "corrida.juez.json").write_text(json.dumps(juez, ensure_ascii=False), encoding="utf-8")
    return carpeta


def _reps_reales(tmp_path, n=3, **kw):
    return [informe.cargar_repeticion(_corrida_real(tmp_path / f"real{i + 1}", i + 1, **kw)) for i in range(n)]


def _verif_real(fecha, **extra):
    return {"fecha": fecha, "base_url": "https://api.ejemplo.invalid", "fecha_copia": "2026-11-30T00:00:00+00:00",
            "rutas_verificadas": 4, "sha256_copia": "c" * 64, "sha256_ahora": "c" * 64, "sin_cambios": True,
            "rutas_cambiadas": [], "rutas_con_error": [], **extra}


def test_corrida_real_se_arma_sin_avisos_de_configuracion(tmp_path):
    inf = informe.construir_informe(_reps_reales(tmp_path))
    assert not any("corpus" in a or "precios" in a.lower() or "commit" in a for a in inf["avisos"])
    conf = inf["configuracion"]
    assert conf["corpus"] == {"sha256": "k" * 64, "por_coleccion": {"diccionario": 40, "wiki": 120},
                              "fragmentos": 160, "motivo": None}
    assert conf["herramientas_mcp"] == ["buscar_documentos", "consultar_mediciones"]
    assert conf["umbral_rag"] == 0.78 and "precios_fecha" not in conf
    pagina = informe.html_informe(inf)
    assert "160 fragmentos" in pagina and "diccionario: 40, wiki: 120" in pagina


# 1. Comparación entre repeticiones con las claves reales de la corrida.

@pytest.mark.parametrize("camino, valor, texto", [
    (("configuracion", "min_score"), 0.5, "min_score"),
    (("configuracion", "herramientas_auxiliares"), ["buscar_diccionario"], "herramientas auxiliares"),
    (("configuracion", "herramientas_registro"), ["buscar_documentos"], "registro de herramientas MCP"),
    (("configuracion", "corpus_sha256"), "z" * 64, "huella del corpus"),
    (("configuracion", "corpus_fragmentos"), {"diccionario": 41, "wiki": 120}, "fragmentos del corpus"),
])
def test_configuracion_real_que_cambia_es_error(tmp_path, camino, valor, texto):
    reps = _reps_reales(tmp_path, 2)
    reps[1].corrida[camino[0]][camino[1]] = valor
    with pytest.raises(informe.ErrorInforme, match=re.escape(texto)):
        informe.construir_informe(reps)


def test_corpus_se_compara_tambien_en_el_entorno(tmp_path):
    # Corrida sin las claves de configuración (anterior a ellas): manda entorno.corpus.
    reps = _reps_reales(tmp_path, 2)
    for r in reps:
        for clave in ("corpus_sha256", "corpus_fragmentos", "herramientas_registro"):
            r.corrida["configuracion"].pop(clave)
    informe.construir_informe(reps)
    reps[1].corrida["entorno"]["corpus"]["sha256"] = "z" * 64
    with pytest.raises(informe.ErrorInforme, match="huella del corpus"):
        informe.construir_informe(reps)
    reps[1].corrida["entorno"]["corpus"]["sha256"] = "k" * 64
    reps[1].corrida["entorno"]["mcp"]["herramientas_registro"] = ["otra"]
    with pytest.raises(informe.ErrorInforme, match="registro de herramientas MCP"):
        informe.construir_informe(reps)


def test_corpus_sin_huella_avisa_con_el_motivo_y_el_texto_del_motivo_no_cuenta(tmp_path):
    reps = _reps_reales(tmp_path, 2)
    for k, r in enumerate(reps):
        r.corrida["configuracion"]["corpus_sha256"] = None
        r.corrida["entorno"]["corpus"].update(sha256=None, motivo=f"no se pudo calcular la huella (error {k})")
    inf = informe.construir_informe(reps)
    assert any("no registra la huella del corpus (no se pudo calcular la huella (error 0))" in a for a in inf["avisos"])
    assert "sin huella" in informe.html_informe(inf)
    reps[1].corrida["entorno"]["corpus"]["por_coleccion"] = {"wiki": 1}
    reps[1].corrida["configuracion"]["corpus_fragmentos"] = {"wiki": 1}
    with pytest.raises(informe.ErrorInforme, match="fragmentos del corpus"):
        informe.construir_informe(reps)


def test_git_real_solo_avisa(tmp_path, monkeypatch):
    monkeypatch.setattr(informe, "archivos_cambiados", lambda a, b: ["README.md", "evaluacion/GUIA_CORRIDA.txt"])
    reps = _reps_reales(tmp_path, 3)
    reps[2].corrida["configuracion"]["git"] = {"commit": "d" * 40, "sucio": False}  # solo cambió la documentación
    inf = informe.construir_informe(reps)
    assert any("cambia el commit del código" in a for a in inf["avisos"])


# 2. Una sola verificación de la copia, después de la última repetición, vale para todas.

@pytest.mark.parametrize("donde", [0, 1, 2])
def test_una_verificacion_al_final_vale_para_todas(tmp_path, donde):
    reps = _reps_reales(tmp_path)
    reps[donde].verificacion = _verif_real("2026-12-03T12:00:00+00:00")
    inf = informe.construir_informe(reps)
    assert [v["estado"] for v in inf["verificacion_copia"]] == ["ok"] * 3
    assert {v["guardada_en"] for v in inf["verificacion_copia"]} == {donde + 1}
    assert not any("verificó" in a or "verificación válida" in a for a in inf["avisos"]) and inf["valido"] is True
    pagina = informe.html_informe(inf)
    assert f"(guardada en Rep. {donde + 1})" in pagina and "sin verificar" not in pagina


def test_verificacion_en_el_historial_tambien_vale(tmp_path):
    carpetas = [_corrida_real(tmp_path / f"real{i + 1}", i + 1) for i in range(2)]
    (carpetas[0] / "verificaciones_copia.jsonl").write_text(
        json.dumps(_verif_real("2026-12-02T12:00:00+00:00")) + "\n{cortada", encoding="utf-8")
    inf = informe.construir_informe([informe.cargar_repeticion(c) for c in carpetas])
    assert [v["estado"] for v in inf["verificacion_copia"]] == ["ok", "ok"]


def test_verificacion_antes_del_fin_de_una_repeticion_no_vale_para_ella(tmp_path):
    reps = _reps_reales(tmp_path)
    reps[0].verificacion = _verif_real("2026-12-02T12:00:00+00:00")  # después de Rep. 2, antes de Rep. 3
    inf = informe.construir_informe(reps)
    assert [v["estado"] for v in inf["verificacion_copia"]] == ["ok", "ok", "anterior"]
    aviso = next(a for a in inf["avisos"] if "verificación válida" in a)
    assert "después de Rep. 3" in aviso
    assert f"--corrida {reps[2].carpeta}" in aviso  # el comando apunta a la última repetición
    assert "antes de que terminara" in informe.html_informe(inf)


def test_verificacion_de_otra_copia_o_servidor_no_vale(tmp_path):
    reps = _reps_reales(tmp_path, 2)
    reps[1].verificacion = _verif_real("2026-12-03T12:00:00+00:00", base_url="https://otro.invalid")
    inf = informe.construir_informe(reps)
    assert [v["estado"] for v in inf["verificacion_copia"]] == ["falta", "otra_copia"]
    assert any("otra copia u otro servidor" in a for a in inf["avisos"])
    assert any("no se verificó la copia" in a for a in inf["avisos"])


def test_verificacion_solo_con_errores_de_red_es_aviso(tmp_path):
    reps = _reps_reales(tmp_path, 1)
    reps[0].verificacion = _verif_real("2026-12-03T12:00:00+00:00", sin_cambios=False, sha256_ahora="e" * 64,
                                       rutas_con_error=["/api/x/"])
    inf = informe.construir_informe(reps)
    assert inf["verificacion_copia"][0]["estado"] == "errores_de_red" and inf["valido"] is True
    assert any("no se verificó la copia" in a for a in inf["avisos"])


def test_un_cambio_de_la_misma_copia_invalida_aunque_otra_verificacion_diga_ok(tmp_path):
    reps = _reps_reales(tmp_path, 2)
    reps[0].verificaciones = [_verif_real("2026-12-01T12:00:00+00:00", sin_cambios=False, sha256_ahora="e" * 64,
                                          rutas_cambiadas=["/api/geo/sitios/"])]
    reps[1].verificacion = _verif_real("2026-12-03T12:00:00+00:00")
    inf = informe.construir_informe(reps)
    assert [v["estado"] for v in inf["verificacion_copia"]] == ["cambio", "cambio"]
    assert inf["valido"] is False and len(inf["motivos_no_valido"]) == 1
    assert "guardada en Rep. 1" in inf["motivos_no_valido"][0]


# 3. Respuestas fallidas del bot, causas de SATURADO y errores del banco.

def test_fallos_del_bot_saturadas_y_errores_del_banco_con_su_causa(tmp_path):
    inf = informe.construir_informe(_reps_reales(tmp_path))
    infra = inf["infraestructura"][0]
    assert infra["fallos_bot"] == ["A03"] and infra["causas_fallo_bot"] == {"A03": "HTTP 422"}
    assert infra["saturados"] == ["A04"] and infra["causas_saturado"] == {"A04": "HTTP 429"}
    # La respuesta fallida cuenta como incorrecta en la cifra principal.
    assert inf["por_pregunta"]["A03"]["resultados"] == ["incorrecta"] * 3
    assert inf["principal"]["calificadas_en_todas"] == 3
    motivos = {m["motivo"]: m for m in inf["fuera_de_la_precision"]["motivos"]}
    assert motivos["saturada"]["notas"][0] == {"A04": "el proveedor limitó el uso"}  # sin el código HTTP
    assert motivos["error_banco"]["por_repeticion"] == [["A05"]] * 3
    assert "1 pregunta del banco está mal escrita y no se corrió; no cuenta en la cifra." in inf["alertas"]
    aviso = next(a for a in inf["avisos"] if a.startswith("errores del banco"))
    assert "A05: el marcador {sitio} no tiene valor en la copia · pieza: los datos de la API" in aviso
    detalle = {p["id"]: p for p in inf["preguntas"]}
    assert detalle["A03"]["nota"] == "respuesta fallida del bot, cuenta como incorrecta (en las 3 repeticiones)"
    pagina = informe.html_informe(inf)
    cuerpo, anexo = pagina.split("Anexo técnico</h2>")
    assert "Respuestas fallidas del bot" in cuerpo and "A03 <span class=suave>(en las 3 repeticiones)</span>" in cuerpo
    assert "A04 <span class=suave>(el proveedor limitó el uso)</span>" in cuerpo
    assert "HTTP" not in cuerpo and "{sitio}" not in cuerpo
    assert "<td>A03</td><td>respuesta fallida del bot</td><td>HTTP 422: el proveedor rechazó la petición del bot</td>" \
        in anexo
    assert "<td>A04</td><td>saturada</td><td>HTTP 429: el proveedor limitó el uso</td>" in anexo
    assert "el marcador {sitio} no tiene valor en la copia" in anexo


@pytest.mark.parametrize("causa, texto", [
    ("timeout", "timeout: el proveedor no respondió a tiempo"), ("HTTP 503", "HTTP 503: error del proveedor"),
    ("conexión", "conexión: no hubo conexión con el proveedor"), (None, "sin causa registrada"),
    ("HTTP 400", "HTTP 400: el proveedor rechazó la petición del bot"),
])
def test_causas_legibles(causa, texto):
    assert informe.causa_legible(causa) == texto


# 4. Costo pagado del bot: libro, total registrado y motivos de incompleto.

def test_costo_del_bot_desde_el_libro_real(tmp_path):
    rep = _reps_reales(tmp_path, 1)[0]
    bot = informe.construir_informe([rep], precios=PRECIOS)["costo"]["por_repeticion"][0]["bot"]
    assert bot["fuente"] == "libro"
    assert bot["pagado"]["llamadas"] == 4 and bot["pagado"]["llamadas_rechazadas"] == 2
    # 2 cobradas de 1.000 + 100: 2.000 × 10 + 200 × 100 por millón = USD 0,04
    assert bot["pagado"]["por_modelo"] == {"gpt-oss-120b": [2000, 200]}
    assert bot["pagado"]["costo_usd"] == pytest.approx(0.04) and bot["pagado"]["motivos_incompleto"] == []


def test_costo_del_bot_incompleto_por_cada_motivo(tmp_path):
    rep = informe.cargar_repeticion(_corrida_real(
        tmp_path / "r1", 1, extra_libro=[_llamada(), _llamada(consumo_perdido=True)]))
    pagado = informe.costo_repeticion(rep)["bot"]["pagado"]
    assert pagado["motivos_incompleto"] == ["consumo_perdido"]
    with (tmp_path / "r1" / "consumo_bot.jsonl").open("a", encoding="utf-8") as f:
        f.write('{"componente": "bot", "tokens_entrada": 0')  # línea cortada por una interrupción
    pagado = informe.costo_repeticion(informe.cargar_repeticion(tmp_path / "r1"))["bot"]["pagado"]
    assert pagado["motivos_incompleto"] == ["consumo_perdido", "libro_ilegible"]
    pagina = informe.html_informe(informe.construir_informe([informe.cargar_repeticion(tmp_path / "r1")]))
    assert "no quedó registrado" in pagina and "no se pudieron leer" in pagina


def test_costo_del_bot_sin_libro_usa_totales_bot_pagado(tmp_path):
    carpeta = _corrida_real(tmp_path / "r1", 1)
    (carpeta / "consumo_bot.jsonl").unlink()
    rep = informe.cargar_repeticion(carpeta)
    pagado = rep.corrida["totales_bot"]["pagado"]
    assert pagado["fuente"] == "consumo_bot.jsonl"
    bot = informe.costo_repeticion(rep, PRECIOS)["bot"]
    assert bot["fuente"] == "corrida" and bot["pagado"]["por_modelo"] == pagado["por_modelo"]
    assert bot["pagado"]["costo_usd"] == pytest.approx(0.04)
    assert bot["pagado"]["llamadas"] == 4 and bot["pagado"]["motivos_incompleto"] == []
    rep.corrida["totales_bot"]["pagado"].update(consumo_perdido=1)
    assert informe.costo_repeticion(rep)["bot"]["pagado"]["motivos_incompleto"] == ["consumo_perdido"]
    # Sin libro ni total pagado: lo de las respuestas, con las preguntas de consumo perdido.
    rep.corrida["totales_bot"]["pagado"] = None
    rep.corrida["totales_bot"]["consumo_perdido"] = ["A01"]
    bot = informe.costo_repeticion(rep)["bot"]
    assert bot["fuente"] == "respuestas" and bot["pagado"]["motivos_incompleto"] == ["consumo_perdido"]


def test_cli_con_corridas_reales_y_una_verificacion(tmp_path, capsys):
    carpetas = [_corrida_real(tmp_path / f"real{i + 1}", i + 1) for i in range(3)]
    (carpetas[2] / "verificacion_copia.json").write_text(json.dumps(_verif_real("2026-12-03T12:00:00+00:00")),
                                                         encoding="utf-8")
    codigo = informe.main(["--corridas", *map(str, carpetas), "--salida", str(tmp_path / "inf")])
    salida = capsys.readouterr()
    assert codigo == 1, salida.err  # A04 sigue saturada en las 3: hay que repetirla antes de publicar
    assert "Alerta: 1 pregunta del banco está mal escrita y no se corrió" in salida.out
    assert "Aviso: errores del banco (A05:" in salida.out
    assert "Avisos técnicos (también en el anexo del informe):" in salida.out
    assert "Respuestas fallidas del bot en Rep. 1 (cuentan como incorrectas): A03 (HTTP 422:" in salida.out
    assert not [linea for linea in salida.out.splitlines() if linea.startswith("  Aviso:") and "verificó" in linea]


# ------------------------------------------------------------ ronda de correcciones 2

def _con_verificacion_y_segunda(reps, segunda=None):
    """Repeticiones con verificación válida al final y, si se pide, segunda opinión en la Rep. 1."""
    reps[-1].verificacion = _verif()
    if segunda is not None:
        reps[0].segunda_muestra = segunda
    return reps


# Med N1: un juicio más viejo que la corrida no se usa.

def test_juicio_saturado_de_una_fila_ya_repetida_es_error():
    reps = _reps(2)
    # X01 se repitió con --repetir-saturadas y ya tiene respuesta, pero el juicio sigue diciendo SATURADO.
    reps[1].corrida["saturados"] = []
    reps[1].corrida["resultados"] = [{**x, "saturado": False} if x["id"] == "X01" else x
                                     for x in reps[1].corrida["resultados"]]
    reps[1].carpeta = "/res/rep2"
    with pytest.raises(informe.ErrorInforme) as exc:
        informe.construir_informe(reps)
    texto = str(exc.value)
    assert texto.startswith("hay juicios más viejos que su corrida")  # encabezado propio
    assert "no son repeticiones de la misma configuración" not in texto
    assert "Rep. 2: el juicio es más viejo que la corrida" in texto and "X01" in texto
    assert ".venv/bin/python -m evaluacion.juez --judge /res/rep2" in texto and "( ." not in texto


def test_juicio_de_falla_tecnica_que_ahora_es_falla_del_bot_es_error():
    reps = _reps(1)
    reps[0].corrida["fallos_bot"] = {"X02": "timeout"}  # al repetirla volvió a no responder: falla del bot
    with pytest.raises(informe.ErrorInforme, match="más viejo que la corrida"):
        informe.construir_informe(reps)


def test_huella_de_la_respuesta_igual_que_la_del_juez():
    from evaluacion.juez import huella_respuesta
    for fila in ({"respuesta": "Hola ñ"}, {"respuesta": "", "fallo_bot": "HTTP 422"},
                 {"respuesta": "x", "falta_insumo": "sin evidencia"}, {}):
        assert informe._huella_respuesta(fila) == huella_respuesta(fila)


def test_huella_de_la_respuesta_juzgada():
    reps = _reps(1)
    fila = next(x for x in reps[0].corrida["resultados"] if x["id"] == "D01")
    actual = informe._huella_respuesta(fila)
    juicio = next(x for x in reps[0].juez["resultados"] if x["id"] == "D01")
    juicio["respuesta_sha256"] = actual
    informe.construir_informe(reps)  # misma respuesta: sirve
    juicio["respuesta_sha256"] = "0" * 64
    with pytest.raises(informe.ErrorInforme, match=r"D01: la respuesta cambió después del juicio"):
        informe.construir_informe(reps)
    juicio.pop("respuesta_sha256")  # juicio viejo sin huella: solo la primera regla
    informe.construir_informe(reps)


def test_cli_juicio_viejo_sale_con_2(tmp_path, capsys):
    corrida, juez = _documentos(1, REPS[0])
    corrida["saturados"] = []  # X01 se repitió y ya respondió; el juicio sigue diciendo SATURADO
    for x in corrida["resultados"]:
        x.pop("saturado", None)
    carpeta = _escribir(tmp_path, 1, corrida, juez)
    assert informe.main(["--corridas", str(carpeta), "--salida", str(tmp_path / "s")]) == 2
    err = capsys.readouterr().err
    assert "No se pudo armar el informe: hay juicios más viejos que su corrida" in err
    assert "el juicio es más viejo que la corrida" in err and "Vuelve a juzgar esa repetición" in err
    assert not (tmp_path / "s" / "informe.html").exists()


# Med N10: commit, precios y versiones del juez.

def _con_commits(reps, *commits):
    for r, c in zip(reps, commits):
        r.corrida["configuracion"]["git"] = {"commit": c, "sucio": False}
    return reps


@pytest.mark.parametrize("cambiados", [["app/llm/prompt.py"], ["evaluacion/juez.py", "README.md"]])
def test_commit_distinto_con_codigo_medido_es_error(monkeypatch, cambiados):
    monkeypatch.setattr(informe, "archivos_cambiados", lambda a, b: cambiados)
    with pytest.raises(informe.ErrorInforme, match="cambia el código que se mide entre repeticiones"):
        informe.construir_informe(_con_commits(_reps(2), "a" * 40, "b" * 40))


def test_commit_distinto_solo_con_documentacion_o_sin_git_avisa(monkeypatch):
    llamadas = []
    monkeypatch.setattr(informe, "archivos_cambiados",
                        lambda a, b: llamadas.append((a, b)) or ["evaluacion/README.md", "evaluacion/banco/LEEME.txt"])
    inf = informe.construir_informe(_con_commits(_reps(3), "a" * 40, "a" * 40, "b" * 40))
    assert llamadas == [("a" * 40, "b" * 40)]  # solo los commits seguidos que cambian
    assert any("solo en archivos que no cambian lo que se mide" in a for a in inf["avisos"])

    def sin_git(a, b):
        raise informe.ErrorGit("git no está instalado")
    monkeypatch.setattr(informe, "archivos_cambiados", sin_git)
    inf = informe.construir_informe(_con_commits(_reps(2), "a" * 40, "b" * 40))
    assert any("no se pudo comprobar qué cambió (git no está instalado)" in a for a in inf["avisos"])


def test_archivos_cambiados_sin_shell_con_tiempo_limite(monkeypatch):
    with pytest.raises(informe.ErrorGit, match="no es un commit"):
        informe.archivos_cambiados("--output=/tmp/x", "a" * 40)  # nada que parezca una opción llega a git
    vistos = {}

    class Hecho:
        returncode, stdout = 0, "app/x.py\0README.md\0evaluacion/guía ñ.py\0"

    def correr(args, **kw):
        vistos.update(args=args, **kw)
        return Hecho()
    monkeypatch.setattr(informe.subprocess, "run", correr)
    # Nombres con tildes tal cual (sin las comillas ni los escapes con que git los cita).
    assert informe.archivos_cambiados("a" * 40, "b" * 40) == ["app/x.py", "README.md", "evaluacion/guía ñ.py"]
    assert vistos["args"] == ["git", "-c", "core.quotePath=false", "diff", "--name-only", "-z", "a" * 40, "b" * 40]
    assert vistos["timeout"] == informe.TIEMPO_GIT_S and not vistos.get("shell")

    def lento(args, **kw):
        raise informe.subprocess.TimeoutExpired(args, kw["timeout"])
    monkeypatch.setattr(informe.subprocess, "run", lento)
    with pytest.raises(informe.ErrorGit, match="no respondió"):
        informe.archivos_cambiados("a" * 40, "b" * 40)

    def ausente(args, **kw):
        raise FileNotFoundError("git")
    monkeypatch.setattr(informe.subprocess, "run", ausente)
    with pytest.raises(informe.ErrorGit, match="no está instalado"):
        informe.archivos_cambiados("a" * 40, "b" * 40)

    Hecho.returncode = 128
    monkeypatch.setattr(informe.subprocess, "run", lambda args, **kw: Hecho())
    with pytest.raises(informe.ErrorGit, match="no encuentra alguno de los commits"):
        informe.archivos_cambiados("a" * 40, "b" * 40)


def test_codigo_medido():
    assert informe.CODIGO_MEDIDO.fullmatch("app/llm/x.py")
    assert informe.CODIGO_MEDIDO.fullmatch("evaluacion/juez.py")
    assert not informe.CODIGO_MEDIDO.fullmatch("evaluacion/README.md")
    assert not informe.CODIGO_MEDIDO.fullmatch("evaluacion/banco/LEEME.txt")
    assert not informe.CODIGO_MEDIDO.fullmatch("tests/test_informe.py")
    # Las dependencias fijadas también cambian lo que se mide.
    for archivo in ("requirements.txt", "requirements-test.txt", "evaluacion/requirements-juez.txt"):
        assert informe.CODIGO_MEDIDO.fullmatch(archivo), archivo
    assert informe.CODIGO_MEDIDO.fullmatch("evaluacion/guía ñ.py")
    assert not informe.CODIGO_MEDIDO.fullmatch("docs/requirements.txt")


def test_versiones_del_juez_distintas_solo_avisan(tmp_path):
    reps = _reps_reales(tmp_path, 2)
    reps[0].juez["juez"]["modelos_devueltos"] = ["jev-1.13.0"]
    reps[1].juez["juez"]["modelos_devueltos"] = ["jev-1.13.1"]
    inf = informe.construir_informe(reps)
    assert any("versiones distintas del modelo" in a for a in inf["avisos"])


# UX N4, N5 / E2E M5: no válido y provisional.

def test_sin_verificacion_valida_las_cifras_son_provisionales():
    reps = _sin_infra(_reps(2))
    reps[0].segunda_muestra = {"D01": "correcta", "D02": "correcta", "D03": "incorrecta", "P01": "correcta"}
    inf = informe.construir_informe(reps)
    p = inf["principal"]
    assert p["provisional"] is True
    assert p["motivos_provisional"] == ["no se comprobó que los datos de la API siguieran iguales al terminar"]
    pagina = informe.html_informe(inf)
    assert "<div class='alerta grande'><strong>Cifras provisionales.</strong> No se comprobó que los datos" in pagina
    assert "Precisión: respuestas correctas (provisional)" in pagina
    # Una verificación anterior al fin de la última repetición tampoco alcanza.
    reps[0].verificacion = _verif(fecha="2026-12-01T12:00:00+00:00")
    assert informe.construir_informe(reps)["principal"]["provisional"] is True
    reps[0].verificacion = _verif()
    assert informe.construir_informe(reps)["principal"]["provisional"] is False


# UX N7: un solo rango redondeado.

@pytest.mark.parametrize("ic, texto", [([0.521, 0.701], "entre 52 % y 70 %"), ([0.125, 0.875], "entre 13 % y 88 %"),
                                       ([0.75, 0.75], "cerca de 75 %"), (None, "")])
def test_rango_redondeado(ic, texto):
    assert informe._rango(ic) == texto


# Med N5: control del juez.

def test_control_del_juez_con_estimada_sesgo_y_acuerdo_binario(monkeypatch):
    original = informe.conc.concordancia

    def con_campos(*a, **kw):
        c = original(*a, **kw)
        return {**c, "concordancia_estimada": 0.9, "ponderada": 0.9, "ic95": [0.74, 0.97], "cumple_meta": True,
                "sesgo_neto": 0.059, "acuerdo_binario": {"valor": 0.941, "ic95": [0.78, 0.99], "comparadas": 3}}
    monkeypatch.setattr(informe.conc, "concordancia", con_campos)
    reps = _con_verificacion_y_segunda(_reps(1), {"D01": "correcta", "D02": "incorrecta", "D03": "incorrecta"})
    reps[0].segunda_info = {"segunda_opinion": {"nombre": "Segunda opinión con Claude (suscripción, modelo "
                                                          "predeterminado)"}, "completa": True, "veredicto": "cumple"}
    inf = informe.construir_informe(reps)
    g = inf["concordancia"]["global"]
    assert g["estimada"] == 0.9 and g["sesgo_neto"] == 0.059 and g["acuerdo_binario"]["valor"] == 0.941
    pagina = informe.html_informe(inf)
    assert "Concordancia estimada del juez con la segunda opinión: <strong>90,0 %</strong> (lo más probable: " \
           "entre 74 % y 97 %), frente a la meta de 85 %: cumple." in pagina
    assert "La meta se decide sobre la estimación, no sobre el límite inferior" in pagina
    assert "5,9 puntos más que la segunda opinión" in pagina and "más generoso" in pagina
    assert "coinciden en el 94,1 % (lo más probable: entre 78 % y 99 %)" in pagina
    # El nombre de la segunda opinión, una sola vez y sin prefijo repetido.
    assert "Segunda opinión con Claude (suscripción, modelo predeterminado), sobre una muestra" in pagina
    assert "Segunda opinión con Segunda opinión" not in pagina and "(Claude (" not in pagina
    assert inf["costo"]["segunda_opinion"]["modelo"] == "Claude (suscripción, modelo predeterminado)"


def test_concordancia_bajo_la_meta_alerta_y_provisional():
    reps = _con_verificacion_y_segunda(_sin_infra(_reps(1)),
                                       {"D01": "incorrecta", "D02": "incorrecta", "D03": "correcta"})
    inf = informe.construir_informe(reps)
    assert inf["concordancia"]["estado"] == "no_cumple"
    assert inf["principal"]["motivos_provisional"] == [
        "la concordancia estimada del juez con la segunda opinión no llega a la meta"]
    assert "NO cumple: las cifras son provisionales" in informe.html_informe(inf)


def test_sin_segunda_opinion_el_comando_va_al_anexo():
    reps = _sin_infra(_reps(1))
    reps[0].verificacion = _verif()
    inf = informe.construir_informe(reps)
    assert inf["principal"]["motivos_provisional"] == [
        "no hay segunda opinión, así que no se sabe si el juez acierta"]
    pagina = informe.html_informe(inf)
    cuerpo = pagina[:pagina.index("Anexo técnico</h2>")]
    assert "evaluacion.segunda_opinion" not in cuerpo
    assert any(".venv/bin/python -m evaluacion.segunda_opinion --corrida" in a for a in inf["avisos"])


# UX N16: textos según el número de repeticiones.

def test_textos_con_una_repeticion():
    reps = _con_verificacion_y_segunda(_reps(1), {"D01": "correcta", "D02": "correcta", "D03": "incorrecta"})
    inf = informe.construir_informe(reps)
    pagina = informe.html_informe(inf)
    assert "Una repetición (la línea base son 3), corrida el 1 de diciembre de 2026" in pagina
    assert "en todas las repeticiones" not in pagina and "por repetición" not in pagina
    assert "Preguntas inestables</h2>" not in pagina and "<dt>Inestable" not in pagina
    assert "<dt>Repetición (Rep.)" not in pagina and "2/3" not in pagina
    assert "Casos (todas las repeticiones)" not in pagina and "Estabilidad entre repeticiones" not in pagina
    assert "<th>Resultado</th>" in pagina


# UX N17, N18, N20 y E2E M4.

def test_precios_legibles_y_git_por_repeticion(tmp_path, monkeypatch):
    # los precios legibles salen de --precios (los del informe), no de la corrida
    monkeypatch.setattr(informe, "archivos_cambiados", lambda a, b: ["README.md"])
    assert informe.precios_legibles({"gpt-oss-120b": [0.35, 0.75], "jev-1.13.0": {"entrada": 1, "salida": 0}}) == \
        "gpt-oss-120b: USD 0,35 entrada · USD 0,75 salida; jev-1.13.0: USD 1,00 entrada · USD 0,00 salida"
    assert informe.precios_legibles(None) is None
    reps = _reps_reales(tmp_path, 2)
    reps[1].corrida["configuracion"]["git"] = {"commit": "d" * 40, "sucio": True}
    inf = informe.construir_informe(reps, precios={"gpt-oss-120b": [0.35, 0.75]})
    assert [r["git"]["commit"] for r in inf["repeticiones"]] == ["a" * 40, "d" * 40]
    pagina = informe.html_informe(inf)
    anexo = pagina.split("Anexo técnico</h2>")[1]
    visible = re.sub(r"<[^>]*>", " ", pagina)  # el texto, sin los datos de los atributos
    assert "Precios usados: gpt-oss-120b: USD 0,35 entrada · USD 0,75 salida" in visible and "[0.35" not in visible
    assert "<th>Código (git)</th>" in anexo and "<code>aaaaaaaaaaaa</code>" in anexo
    assert "<code>dddddddddddd</code> <strong>con cambios sin guardar</strong>" in anexo


@pytest.mark.parametrize("inicios, fines, texto", [
    (["2026-12-01T15:00:00+00:00"], ["2026-12-03T16:00:00+00:00"], "del 1 al 3 de diciembre de 2026"),
    (["2026-11-30T15:00:00+00:00"], ["2026-12-02T16:00:00+00:00"], "del 30 de noviembre al 2 de diciembre de 2026"),
    (["2026-12-31T15:00:00+00:00"], ["2027-01-01T16:00:00+00:00"], "del 31 de diciembre de 2026 al 1 de enero de 2027"),
    (["2026-12-01T15:00:00+00:00"], ["2026-12-01T16:00:00+00:00"], "el 1 de diciembre de 2026"),
    (["2026-12-02T03:00:00+00:00"], [None], "el 1 de diciembre de 2026"),  # hora de Colombia
    ([None], [""], ""),
])
def test_rango_de_fechas(inicios, fines, texto):
    assert informe.rango_fechas(inicios, fines) == texto


def test_chequeo_automatico_calculado_con_aciertos_y_chequeos():
    inf = informe.construir_informe(_reps())
    # Las corridas traen precision_enrutamiento 0.8, 0.6 y 0.7, pero 4 de 5 en cada una.
    assert [x["precision"] for x in inf["enrutamiento"]["por_repeticion"]] == [0.8, 0.8, 0.8]
    assert inf["enrutamiento"]["precision"] == 0.8


def test_dinero_consistente_y_exacto_en_el_anexo():
    # El valor exacto, sin cortarlo a 4 decimales.
    assert informe._usd_exacto(0.1894) == "USD 0,1894" and informe._usd_exacto(1234.5) == "USD 1.234,50"
    assert informe._usd_exacto(0.0079635) == "USD 0,0079635" and informe._usd_exacto(0) == "USD 0,00"
    assert informe._usd_exacto(0.12345678) == "USD 0,12345678" and informe._usd_exacto(None) == "—"
    inf = informe.construir_informe(_reps(), precios=PRECIOS)
    pagina = informe.html_informe(inf)
    cuerpo, anexo = pagina.split("Anexo técnico</h2>")
    assert informe._usd(inf["costo"]["total_usd"]) in cuerpo
    assert informe._usd_exacto(inf["costo"]["total_usd"]) in anexo
    for fila in ("Bot pagado", "Juez pagado", "Total"):
        assert f"<td>{fila}</td>" in cuerpo or f"<strong>{fila}</strong>" in cuerpo


def test_alertas_de_saturadas_y_banco_en_la_consola_y_anexo(tmp_path, capsys):
    carpeta = _corrida_real(tmp_path / "r1", 1)
    assert informe.main(["--corridas", str(carpeta), "--salida", str(tmp_path / "s")]) == 1
    out = capsys.readouterr().out
    assert "Alerta: 1 pregunta no se pudo hacer porque el proveedor del modelo no respondió" in out
    assert ("Cifras provisionales. 1 pregunta no se pudo hacer (el proveedor no respondió); repítela antes de "
            "publicar.") in out
    assert f"--reanudar {carpeta} {informe.OPCION_REPETIR}" in out and f"evaluacion.juez --judge {carpeta}. Al final" in out


# Seg M3: --salida fuera del repositorio o en evaluacion/resultados/.

def test_salida_dentro_del_repositorio_se_rechaza(tmp_path, capsys):
    carpeta = _escribir(tmp_path, 1, *_documentos(1, REPS[0]))
    dentro = informe.RAIZ_REPO / "informe_no_debe_existir"
    assert informe.main(["--corridas", str(carpeta), "--salida", str(dentro)]) == 2
    assert "no puede quedar dentro del repositorio" in capsys.readouterr().err
    assert not dentro.exists()


# ------------------------------------------------------------ ronda de correcciones 4


SEGUNDA_OK = {"D01": "correcta", "D02": "correcta", "D03": "incorrecta", "P01": "correcta"}


def _segunda_info(juez, **extra):
    """segunda_opinion.json como lo deja la segunda opinión, con la huella del juicio que revisó."""
    return {"segunda_opinion": {"nombre": "Claude"}, "completa": True,
            "candidatas_sha256": conc.huella_candidatas(juez["resultados"]), **extra}


def _listas(n=1):
    """Repeticiones sin nada pendiente: sin saturadas, verificadas al final y con segunda opinión vigente."""
    reps = _con_verificacion_y_segunda(_sin_infra(_reps(n)), dict(SEGUNDA_OK))
    reps[0].segunda_info = _segunda_info(reps[0].juez)
    return reps


# E2E E-I1: saturadas o fallas técnicas sin repetir → cifras provisionales y código 1.

def test_saturadas_pendientes_dan_cifras_provisionales():
    inf = informe.construir_informe(_listas())
    assert inf["principal"]["provisional"] is False and inf["principal"]["repetir_antes_de_publicar"] == []
    reps = _con_verificacion_y_segunda(_reps(1), dict(SEGUNDA_OK))
    reps[0].segunda_info = _segunda_info(reps[0].juez)
    p = informe.construir_informe(reps)["principal"]
    motivo = ("2 preguntas no se pudieron hacer (el proveedor no respondió o hubo una falla técnica); repítelas "
              "antes de publicar")
    assert p["provisional"] is True and p["motivos_provisional"] == [motivo]
    assert p["repetir_antes_de_publicar"] == [motivo]
    # Solo una saturada (sin falla técnica): el texto acordado, en singular.
    reps[0].corrida["errores"] = {}
    reps[0].corrida["resultados"] = [x for x in reps[0].corrida["resultados"] if x["id"] != "X02"]
    reps[0].juez["resultados"] = [x for x in reps[0].juez["resultados"] if x["id"] != "X02"]
    inf = informe.construir_informe(reps)
    assert inf["principal"]["motivos_provisional"] == [
        "1 pregunta no se pudo hacer (el proveedor no respondió); repítela antes de publicar"]
    # Además de la alerta de arriba, y como oración propia (sin dobles dos puntos).
    assert any(a.startswith("1 pregunta no se pudo hacer porque") for a in inf["alertas"])
    pagina = informe.html_informe(inf)
    assert ("<strong>Cifras provisionales.</strong> 1 pregunta no se pudo hacer (el proveedor no respondió); "
            "repítela antes de publicar.") in pagina
    assert "Cifras provisionales:" not in pagina and "Cifras provisionales:" not in informe.conclusion(inf)


def test_saturada_solo_en_una_repeticion_tambien_es_pendiente():
    reps = _listas(3)
    reps[1].corrida["saturados"] = ["D01"]
    next(x for x in reps[1].juez["resultados"] if x["id"] == "D01").update(outcome="SATURADO", resultado=None,
                                                                          criterios=None)
    p = informe.construir_informe(reps)["principal"]
    assert p["repetir_antes_de_publicar"] == [
        "1 pregunta no se pudo hacer (el proveedor no respondió); repítela antes de publicar"]


def _cli_listo(tmp_path, *, saturada=False, info=None):
    corrida, juez = _documentos(1, REPS[0])
    if not saturada:
        corrida["saturados"], corrida["errores"] = [], {}
        corrida["resultados"] = [x for x in corrida["resultados"] if x["id"] not in ("X01", "X02")]
        juez["resultados"] = [x for x in juez["resultados"] if x["id"] not in ("X01", "X02")]
    return _escribir(tmp_path, 1, corrida, juez, verificacion_copia__json=json.dumps(_verif()),
                     segunda_opinion__csv="id,resultado\n" + "".join(f"{i},{r}\n" for i, r in SEGUNDA_OK.items()),
                     segunda_opinion__json=json.dumps(info if info is not None else _segunda_info(juez)))


def test_cli_codigos_de_salida_listo_y_repetir(tmp_path, capsys):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    carpeta = _cli_listo(tmp_path / "a")
    assert informe.main(["--corridas", str(carpeta), "--salida", str(tmp_path / "s")]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Informe de 1 repetición\n") and "provisional" not in out
    carpeta = _cli_listo(tmp_path / "b", saturada=True)
    assert informe.main(["--corridas", str(carpeta), "--salida", str(tmp_path / "s2")]) == 1
    out = capsys.readouterr().out
    assert out.startswith("Informe de 1 repetición (cifras provisionales, hay que repetir algo antes de publicar)")
    assert (tmp_path / "s2" / "informe.html").exists()  # armado igual


# Med I-2: segunda opinión anterior al último juicio.

def test_segunda_opinion_anterior_al_ultimo_juicio_da_cifras_provisionales():
    reps = _listas()
    reps[0].carpeta = "/res/rep1"
    reps[0].segunda_info["candidatas_sha256"] = "0" * 64  # la muestra se tomó de otro juicio
    inf = informe.construir_informe(reps)
    p = inf["principal"]
    assert p["motivos_provisional"] == ["la segunda opinión es anterior al último juicio: repítela"]
    assert p["repetir_antes_de_publicar"] == p["motivos_provisional"]
    assert inf["concordancia"]["vigente"] is False
    aviso = next(a for a in inf["avisos"] if "anterior al último juicio" in a)
    assert ".venv/bin/python -m evaluacion.segunda_opinion --corrida /res/rep1 --rehacer" in aviso
    pagina = informe.html_informe(inf)
    cuerpo = pagina[:pagina.index("Anexo técnico</h2>")]
    assert "La segunda opinión es anterior al último juicio: repítela." in cuerpo
    assert "hay que repetirla antes de dar un veredicto" in cuerpo and ": cumple." not in cuerpo
    assert "evaluacion.segunda_opinion" not in cuerpo
    # Volver a juzgar cambia la huella de las candidatas: la misma segunda opinión deja de valer.
    reps[0].segunda_info = _segunda_info(reps[0].juez)
    assert informe.construir_informe(reps)["principal"]["provisional"] is False
    next(x for x in reps[0].juez["resultados"] if x["id"] == "D01")["dudosa"] = True
    assert informe.construir_informe(reps)["concordancia"]["vigente"] is False


def test_segunda_opinion_sin_huella_solo_avisa():
    reps = _listas()
    reps[0].segunda_info.pop("candidatas_sha256")
    inf = informe.construir_informe(reps)
    assert inf["principal"]["provisional"] is False and inf["concordancia"]["vigente"] is True
    assert any("no registra qué juicio revisó (candidatas_sha256" in a for a in inf["avisos"])
    reps[0].segunda_info = None  # sin segunda_opinion.json: lo mismo
    assert any("candidatas_sha256" in a for a in informe.construir_informe(reps)["avisos"])


def test_cli_segunda_opinion_vieja_sale_con_1(tmp_path, capsys):
    carpeta = _cli_listo(tmp_path, info={"segunda_opinion": {"nombre": "Claude"}, "completa": True,
                                         "candidatas_sha256": "f" * 64})
    assert informe.main(["--corridas", str(carpeta), "--salida", str(tmp_path / "s")]) == 1
    out = capsys.readouterr().out
    assert "Cifras provisionales. La segunda opinión es anterior al último juicio: repítela." in out
    assert f"--corrida {carpeta} --rehacer" in out


# Seg S2: rutas relativas al repositorio o con ~, nunca la carpeta personal completa.

def test_ruta_legible(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert informe.ruta_legible(informe.RAIZ_REPO / "evaluacion" / "resultados" / "A0-r1") == \
        "evaluacion/resultados/A0-r1"
    assert informe.ruta_legible(tmp_path / "eval" / "x y") == "~/eval/x y"
    # una ruta absoluta del contenedor (el repositorio está en /app) se muestra relativa a la raíz
    assert informe.ruta_legible("/app/evaluacion/datos/copia_api.json") == "evaluacion/datos/copia_api.json"
    assert informe.ruta_legible("evaluacion/datos/copia_api.json") == "evaluacion/datos/copia_api.json"
    assert informe.ruta_legible("~/ya") == "~/ya" and informe.ruta_legible(None) == ""
    assert informe.ruta_legible("/opt/otra") == "/opt/otra"
    assert informe.arg_ruta(tmp_path / "con espacio") == "~/'con espacio'"  # la terminal expande el ~
    assert informe.arg_ruta("") == "<carpeta>"


def test_cli_rutas_sin_la_carpeta_personal(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    corrida, juez = _documentos(1, REPS[0])
    corrida["copia_api"]["ruta"] = str(tmp_path / "eval" / "datos" / "copia_api.json")
    carpeta = _escribir(tmp_path, 1, corrida, juez)
    salida = tmp_path / "informes" / "dic"
    informe.main(["--corridas", str(carpeta), "--salida", str(salida)])
    capsys.readouterr()
    datos = json.loads((salida / "informe.json").read_text(encoding="utf-8"))
    pagina = (salida / "informe.html").read_text(encoding="utf-8")
    for texto in (json.dumps(datos, ensure_ascii=False), pagina):
        assert str(tmp_path) not in texto
    assert datos["comando"] == ".venv/bin/python -m evaluacion.informe --corridas ~/rep1 --salida ~/informes/dic"
    assert datos["repeticiones"][0]["carpeta"] == "~/rep1"
    assert datos["configuracion"]["copia_ruta"] == "~/eval/datos/copia_api.json"
    assert datos["verificacion_copia"][0]["comando"] == (
        ".venv/bin/python -m evaluacion.verificar_copia --copia ~/eval/datos/copia_api.json --corrida ~/rep1")
    assert "--reanudar ~/rep1 --repetir-saturadas" in pagina


# UX U4 / Med M-2: causas legibles sin redundancia y con el turno anterior.

@pytest.mark.parametrize("causa, saturado, legible, lectora", [
    ("sin respuesta a tiempo", True, "sin respuesta a tiempo", "el proveedor no respondió a tiempo"),
    ("sin respuesta a tiempo, dos veces", False, "sin respuesta a tiempo, dos veces",
     "el proveedor no respondió a tiempo"),
    ("turno previo: HTTP 400", False, "en un turno anterior — HTTP 400: el proveedor rechazó la petición del bot",
     "en un turno anterior: el proveedor rechazó la petición del bot"),
    ("turno previo: HTTP 429", True, "en un turno anterior — HTTP 429: el proveedor limitó el uso",
     "en un turno anterior: el proveedor limitó el uso"),
    ("turno previo: sin respuesta a tiempo", True, "en un turno anterior — sin respuesta a tiempo",
     "en un turno anterior: el proveedor no respondió a tiempo"),
    ("turno previo: algo raro", False, "en un turno anterior — algo raro", ""),
])
def test_causas_sin_redundancia_y_turno_anterior(causa, saturado, legible, lectora):
    assert informe.causa_legible(causa, saturado) == legible
    assert informe.causa_lectora(causa, saturado) == lectora
    assert "turno previo" not in informe.causa_legible(causa, saturado)
    assert informe.causa_legible(causa, saturado).count(":") <= 1  # sin «anterior: HTTP 400: …»


def test_saturada_en_un_turno_anterior_en_el_cuerpo():
    reps = _reps(1)
    reps[0].corrida["causas_saturado"] = {"X01": "turno previo: HTTP 503"}
    inf = informe.construir_informe(reps)
    motivos = {m["motivo"]: m for m in inf["fuera_de_la_precision"]["motivos"]}
    assert motivos["saturada"]["notas"][0] == {"X01": "en un turno anterior: error del proveedor"}


# UX U5 / E2E M4, U12, M-c: el costo exacto y su marca de incompleto.

def test_costo_en_detalle_exacto_y_con_la_marca_de_incompleto():
    reps = _reps(1, costo_juez_incompleto=True)
    inf = informe.construir_informe(reps, precios=PRECIOS)
    pagina = informe.html_informe(inf)
    cuerpo, anexo = pagina.split("Anexo técnico</h2>")
    assert "4 decimales" not in pagina and "como en la consola" not in pagina
    assert "<p class=suave>Cifras exactas. «En las respuestas»" in anexo
    juez = informe._usd_exacto(inf["costo"]["juez"]["pagado"]["costo_usd"])
    assert re.search(r"<td>Juez pagado</td><td><span class=costo data-costo='[^']*'>" + re.escape(juez)
                     + r"</span> <strong>\(incompleto\)</strong></td>", anexo)
    assert "<strong>(incompleto)</strong>" in cuerpo
    assert "el real puede ser mayor." in informe.conclusion(inf) and "así que el real es mayor" not in pagina
    assert "puede ser mayor que el mostrado" in cuerpo


def test_llamadas_por_clase_en_el_anexo(tmp_path):
    inf = informe.construir_informe(_reps_reales(tmp_path, 1))
    bot = inf["costo"]["bot"]["pagado"]
    assert (bot["llamadas"], bot["llamadas_cobradas"], bot["llamadas_rechazadas"],
            bot["llamadas_consumo_desconocido"]) == (4, 2, 2, 0)
    anexo = informe.html_informe(inf).split("Anexo técnico</h2>")[1]
    assert "<th>Llamadas pagadas</th><th>Rechazadas sin cobro</th><th>Consumo desconocido</th>" in anexo
    assert "<td>Bot</td><td>2</td><td>2</td><td>0</td>" in anexo
    # Un total viejo sin la separación: pagadas = todas menos rechazadas y desconocidas.
    assert informe._consumo_de({"llamadas": 5, "llamadas_rechazadas": 1, "consumo_perdido": 1},
                               "gpt-oss-120b")["llamadas_cobradas"] == 3


# UX U12, U11, N12.

def test_textos_de_arriba_sin_n_igual():
    pagina = informe.html_informe(informe.construir_informe(_reps()))
    cuerpo = pagina[:pagina.index("Cómo leer este informe")]
    assert "n = " not in cuerpo and "solo fallan en claridad o largo) · 4 preguntas" in cuerpo


# E2E M-g: con --solo, la prueba manual que no se eligió no cuenta.

def test_solo_no_cuenta_las_preguntas_no_elegidas():
    reps = _reps(1)
    reps[0].corrida["corrida"]["opciones"]["solo"] = ["D01", "D02", "D03", "P01", "X01"]
    reps[0].corrida["corrida"]["banco"]["preguntas"] = 118
    inf = informe.construir_informe(reps)
    assert inf["principal"]["preguntas_medidas"] == 5
    ids = {i for m in inf["fuera_de_la_precision"]["motivos"] for x in m["por_repeticion"] for i in x}
    assert ids == {"X01"}  # F02 (prueba manual), O01, N01… no se eligieron
    assert {p["id"] for p in inf["preguntas"]} == {"D01", "D02", "D03", "P01", "X01"}
    assert informe.conclusion(inf).startswith("De las 5 preguntas del banco elegidas para esta medición (de 118), "
                                              "se calificaron 4")


# UX C9: errores del sistema operativo y corridas que no existen, en español.

def test_errores_de_lectura_en_espanol(tmp_path, capsys):
    import errno
    assert informe.motivo_lectura(PermissionError(errno.EACCES, "Permission denied", "/x")) == "no hay permiso"
    assert informe.motivo_lectura(FileNotFoundError(errno.ENOENT, "No such file or directory")) == "no existe"
    assert informe.motivo_lectura(json.JSONDecodeError("Expecting value", "{", 1)).startswith(
        "no es un JSON válido (línea 1, columna 2)")

    assert informe.main(["--corridas", str(tmp_path / "no-esta"), "--salida", str(tmp_path / "s")]) == 2
    err = capsys.readouterr().err
    assert "no existe la corrida" in err and "No such file" not in err

    vacia = tmp_path / "vacia"
    vacia.mkdir()
    assert informe.main(["--corridas", str(vacia), "--salida", str(tmp_path / "s")]) == 2
    assert "no tiene corrida.json" in capsys.readouterr().err

    corrida, _ = _documentos(1, REPS[0])
    carpeta = _escribir(tmp_path, 1, corrida, None, corrida__juez__json='{"roto": ')
    assert informe.main(["--corridas", str(carpeta), "--salida", str(tmp_path / "s")]) == 2
    err = capsys.readouterr().err
    assert "no se pudo leer el juicio" in err and "no es un JSON válido (línea 1" in err
    assert "Expecting" not in err


def test_no_se_puede_escribir_el_informe(tmp_path, capsys, monkeypatch):
    import errno
    carpeta = _escribir(tmp_path, 1, *_documentos(1, REPS[0]))

    def sin_permiso(informe_, salida):
        raise PermissionError(errno.EACCES, "Permission denied", str(salida))
    monkeypatch.setattr(informe, "escribir_informe", sin_permiso)
    assert informe.main(["--corridas", str(carpeta), "--salida", str(tmp_path / "s")]) == 2
    err = capsys.readouterr().err
    assert "No se pudo escribir el informe en" in err and ": no hay permiso." in err
    assert "Permission denied" not in err and "Traceback" not in err


# UX N22: la ayuda sin marcas de formato.

def test_ayuda_sin_marcas(capsys):
    with pytest.raises(SystemExit):
        informe.main(["--help"])
    ayuda = capsys.readouterr().out
    assert "``" not in ayuda and "**" not in ayuda
    assert ".venv/bin/python -m evaluacion.informe" in ayuda and "Código de salida" in ayuda


# La fecha de los precios: solo una fecha cuenta.

def test_fecha_de_precios_completar_es_sin_fecha():
    assert informe.fecha_precios("COMPLETAR") is None and informe.fecha_precios("") is None
    assert informe.fecha_precios("2026-12-01") == "2026-12-01"


def test_tarjeta_de_costo_incompleto_dice_puede_ser_mayor():
    pagina = informe.html_informe(informe.construir_informe(_reps(1, costo_juez_incompleto=True)))
    assert "; el real puede ser mayor.</div>" in pagina


# ------------------------------------------------------------ corrección final G1

def test_en_las_respuestas_lleva_la_marca_de_incompleto():
    """G1-2: la fila «En las respuestas (bot + juez)» del anexo marca el costo incompleto."""
    fila = "<td>En las respuestas (bot + juez)</td>"
    inf = informe.construir_informe(_reps(1, costo_juez_incompleto=True), precios=PRECIOS)
    assert inf["costo"]["juez"]["en_respuestas"]["costo_incompleto"]
    anexo = informe.html_informe(inf).split("Anexo técnico</h2>")[1]
    exacto = re.escape(informe._usd_exacto(inf["costo"]["total_en_respuestas_usd"]))
    span = r"<span class=costo data-costo='[^']*'>"
    assert re.search(re.escape(fila) + "<td>" + span + exacto + r"</span> <strong>\(incompleto\)</strong></td>", anexo)
    # completo: sin la marca
    inf = informe.construir_informe(_reps(1), precios=PRECIOS)
    anexo = informe.html_informe(inf).split("Anexo técnico</h2>")[1]
    exacto = re.escape(informe._usd_exacto(inf["costo"]["total_en_respuestas_usd"]))
    assert re.search(re.escape(fila) + "<td>" + span + exacto + "</span></td>", anexo)
    # con varias repeticiones, cada columna con su propia marca
    reps = _reps(2)
    reps[1] = _reps(2, costo_juez_incompleto=True)[1]
    anexo = informe.html_informe(informe.construir_informe(reps)).split("Anexo técnico</h2>")[1]
    inicio = anexo.index(fila)
    celdas = anexo[inicio:anexo.index("</tr>", inicio)].split("<td>")[2:]
    assert ["(incompleto)" in c for c in celdas] == [False, True, True]


def _llamada_fila(**kw):
    return {"proveedor": "cerebras", "modelo": "gpt-oss-120b", "tokens_entrada": 120, "tokens_salida": 30,
            "costo_usd": 6.45e-05, "saturado": False, "causa": None, "fallo_bot": False, "consumo_perdido": False,
            **kw}


def _filas_22_vs_20(viejas: bool):
    """El caso del revisor: 23 llamadas del bot = 20 cobradas + 2 rechazadas sin cobro (un HTTP 400
    en el turno medido y otro en un turno previo) + 1 de consumo desconocido."""
    previa = {} if viejas else {"llamadas_rechazadas_previas": 0, "llamadas_consumo_desconocido_previas": 0}
    filas = [{"id": f"B{i:02d}", "llamadas_llm": 1, "llamadas": [_llamada_fila()], "llamadas_llm_previas": 0, **previa}
             for i in range(18)]
    filas += [
        {"id": "B52", "llamadas_llm": 1, "llamadas": [_llamada_fila()], "llamadas_llm_previas": 1,
         "tokens_entrada_previos": 120, "tokens_salida_previos": 30, "costo_previo_usd": 6.45e-05, **previa},
        {"id": "R400", "llamadas_llm": 1, "fallo_bot": "HTTP 400", "llamadas_llm_previas": 0, **previa,
         "llamadas": [_llamada_fila(proveedor="", modelo="", tokens_entrada=0, tokens_salida=0, costo_usd=0.0,
                               saturado=True, causa="HTTP 400", fallo_bot=True)]},
        {"id": "TARDA", "llamadas_llm": 1, "consumo_perdido": True, "llamadas_llm_previas": 0, "costo_usd": None,
         **previa, "llamadas": [_llamada_fila(tokens_entrada=0, tokens_salida=0, costo_usd=None, saturado=True,
                                         causa="sin respuesta a tiempo", consumo_perdido=True)]},
        {"id": "PREV", "llamadas_llm": 0, "llamadas": [], "llamadas_llm_previas": 1,
         "fallo_bot": "turno previo: HTTP 400",
         "tokens_entrada_previos": 0, "tokens_salida_previos": 0, "costo_previo_usd": 0.0,
         **({} if viejas else {"llamadas_rechazadas_previas": 1, "llamadas_consumo_desconocido_previas": 0})},
    ]
    return filas


@pytest.mark.parametrize("viejas", [False, True])
def test_llamadas_cobradas_del_bot_sin_los_rechazos_22_vs_20(viejas):
    """G1-3: antes salían 22 cobradas (23 menos las de consumo desconocido); los rechazos 400
    no se cobran: son 20. Igual con una corrida vieja sin las clases en totales_bot ni en las filas."""
    from evaluacion.corrida import totales_bot
    filas = _filas_22_vs_20(viejas)
    totales = totales_bot(filas)
    assert (totales["llamadas_llm"], totales["llamadas_cobradas"], totales["llamadas_rechazadas"],
            totales["llamadas_consumo_desconocido"]) == (23, 20, 2, 1)
    if viejas:  # el totales_bot de una corrida anterior no trae las clases
        totales = {k: v for k, v in totales.items()
                   if k not in ("llamadas_cobradas", "llamadas_rechazadas", "llamadas_consumo_desconocido")}
    c = informe.consumo_bot({"resultados": filas, "totales_bot": totales})
    assert (c["llamadas"], c["llamadas_cobradas"], c["llamadas_rechazadas"],
            c["llamadas_consumo_desconocido"]) == (23, 20, 2, 1)


# ------------------------------------------------------------ precios en el informe (no en la corrida)

def test_cli_sin_precios_deja_solo_tokens_y_campos_vacios(tmp_path, capsys):
    carpeta = _corrida_real(tmp_path / "r1", 1)
    informe.main(["--corridas", str(carpeta), "--salida", str(tmp_path / "s")])
    salida = capsys.readouterr().out
    datos = json.loads((tmp_path / "s" / "informe.json").read_text(encoding="utf-8"))
    c = datos["costo"]
    assert c["precios"] is None and c["total_usd"] is None and c["por_pregunta_usd"] is None
    assert c["total"]["por_modelo"] == {"gpt-oss-120b": [2000, 200], "jev-1.13.0": [2000, 10]}
    assert "--precios" not in datos["comando"]
    assert "sin precio (pon los precios con --precios o en la sección «Costo» del HTML)" in salida
    pagina = (tmp_path / "s" / "informe.html").read_text(encoding="utf-8")
    # un par de campos por modelo, vacíos, y la fecha
    for modelo in ("gpt-oss-120b", "jev-1.13.0"):
        for lado in (0, 1):
            assert re.search(rf"<input class=precio [^>]*data-modelo='{modelo}' data-lado={lado} [^>]*value=''", pagina)
    assert "<input type=date id=precios-fecha value=''>" in pagina
    # los tokens van incrustados en cada costo, para que el JS lo recalcule
    datos_costo = [json.loads(html.unescape(x)) for x in re.findall(r"data-costo='([^']*)'", pagina)]
    assert {"t": c["total"]["por_modelo"]} in datos_costo
    assert {"t": c["total"]["por_modelo"], "d": c["preguntas_corridas"]} in datos_costo  # por pregunta
    assert all(x == "sin precio" for x in re.findall(r"<span class=costo [^>]*>([^<]*)</span>", pagina))


def test_cli_con_precios_prellena_y_deja_el_costo_en_el_json(tmp_path, capsys):
    carpeta = _corrida_real(tmp_path / "r1", 1)
    precios = '{"jev-1.13.0": [1, 0], "gpt-oss-120b": [10, 100]}'
    informe.main(["--corridas", str(carpeta), "--salida", str(tmp_path / "s"), "--precios", precios,
                  "--fecha-precios", "2026-12-10"])
    salida = capsys.readouterr().out
    datos = json.loads((tmp_path / "s" / "informe.json").read_text(encoding="utf-8"))
    c = datos["costo"]
    # bot 2.000 × 10 + 200 × 100 = USD 0,04; juez 2.000 × 1 = USD 0,002 (por millón)
    assert c["bot"]["pagado"]["costo_usd"] == pytest.approx(0.04)
    assert c["juez"]["pagado"]["costo_usd"] == pytest.approx(0.002)
    assert c["total_usd"] == pytest.approx(0.042) and c["preguntas_corridas"] == 4
    assert c["por_pregunta_usd"] == pytest.approx(0.0105)
    assert c["precios"] == {"gpt-oss-120b": [10.0, 100.0], "jev-1.13.0": [1.0, 0.0]}
    assert c["precios_fecha"] == "2026-12-10"
    assert "--precios '{\"gpt-oss-120b\": [10.0, 100.0], \"jev-1.13.0\": [1.0, 0.0]}'" in datos["comando"]
    assert "--fecha-precios 2026-12-10" in datos["comando"]
    assert "Costo total de la medición (bot y juez): USD 0,042" in salida
    pagina = (tmp_path / "s" / "informe.html").read_text(encoding="utf-8")
    assert "data-modelo='gpt-oss-120b' data-lado=0 aria-label='gpt-oss-120b, precio de entrada' value='10'" in pagina
    assert "data-modelo='jev-1.13.0' data-lado=1 aria-label='jev-1.13.0, precio de salida' value='0'" in pagina
    assert "<input type=date id=precios-fecha value='2026-12-10'>" in pagina
    assert "Precios usados: gpt-oss-120b: USD 10,00 entrada · USD 100,00 salida; jev-1.13.0: USD 1,00 entrada · " \
           "USD 0,00 salida (consultados el 10 de diciembre de 2026)." in pagina
    assert re.search(r"<div class=valor><span class=costo [^>]*>USD 0,042</span></div>", pagina)


@pytest.mark.parametrize("args, texto", [
    (["--precios", '{"gpt-oss-120b": [COMPLETAR, 1]}'], "--precios no tiene la forma esperada"),
    (["--fecha-precios", "10/12/2026"], "--fecha-precios va como AAAA-MM-DD"),
])
def test_cli_precios_o_fecha_invalidos_sale_con_2(tmp_path, capsys, args, texto):
    carpeta = _corrida_real(tmp_path / "r1", 1)
    assert informe.main(["--corridas", str(carpeta), "--salida", str(tmp_path / "s"), *args]) == 2
    assert texto in capsys.readouterr().err and not (tmp_path / "s").exists()


def test_js_del_costo_hace_la_misma_cuenta_que_python(tmp_path):
    """El JS en línea del HTML (sin red) da los mismos costos y textos que Python."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node no está disponible")
    (tmp_path / "costo.js").write_text(informe.JS_COSTO, encoding="utf-8")
    casos = [
        {"t": {"gpt-oss-120b": [4500, 450], "jev-1.13.0": [6000, 30]}, "p": PRECIOS},
        {"t": {"gpt-oss-120b": [13500, 1350], "jev-1.13.0": [18000, 90]}, "p": PRECIOS, "d": 27},
        {"t": {"gpt-oss-120b": [1234567, 89012]}, "p": {"gpt-oss-120b": [0.35, 0.75]}, "x": 1},
        {"t": {"gpt-oss-120b": [1234567, 89012]}, "p": {"gpt-oss-120b": [0.35, 0.75]}},
        {"t": {"gpt-oss-120b": [2000, 200], "jev-1.13.0": [2000, 10]}, "p": {"gpt-oss-120b": [10, 100]}},  # falta JEV
        {"t": {"gpt-oss-120b": [100, 10]}, "p": None},
        {"t": {"gpt-oss-120b": [0, 0]}, "p": {}},
        {"t": {"gpt-oss-120b": [3_000_000_000, 0]}, "p": {"gpt-oss-120b": [1, 0]}},  # miles
    ]
    programa = ("const c = require(process.argv[1]); const casos = JSON.parse(process.argv[2]);"
                "console.log(JSON.stringify(casos.map(k => [c.costoTokens(k.t, k.p), c.textoCosto(k, k.p),"
                " c.frasePrecios(k.p, '2026-12-10'), c.frasePrecios(k.p, '')])));")
    r = subprocess.run([node, "-e", programa, str(tmp_path / "costo.js"), json.dumps(casos)],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    for caso, (costo, texto, frase, frase_sin_fecha) in zip(casos, json.loads(r.stdout)):
        esperado = informe.costo_tokens(caso["t"], caso["p"])
        assert costo == (None if esperado is None else pytest.approx(esperado, abs=1e-12)), caso
        if esperado is not None and caso.get("d"):
            esperado = round(esperado / caso["d"], 8)
        assert texto == informe.texto_costo(esperado, bool(caso.get("x"))), caso
        precios = {m: [float(x) for x in par] for m, par in (caso["p"] or {}).items()}
        legibles = informe.precios_legibles(precios) if precios else None
        assert frase == informe._frase_precios(legibles, "2026-12-10"), caso
        assert frase_sin_fecha == informe._frase_precios(legibles, ""), caso
    # a mano: 4.500 × 10 + 450 × 100 + 6.000 × 1 por millón = USD 0,096
    assert json.loads(r.stdout)[0][:2] == [0.096, "USD 0,096"]


@pytest.mark.parametrize("valor", [0, 0.0, 0.1, 1234.567, 0.75, 0.0821, 0.002, 0.012345, 0.05, 0.00001, 0.099999,
                                   1.5e-7, 12.3456789])
def test_formato_de_dinero_del_js_igual_al_de_python(tmp_path, valor):
    node = shutil.which("node")
    if not node:
        pytest.skip("node no está disponible")
    (tmp_path / "costo.js").write_text(informe.JS_COSTO, encoding="utf-8")
    r = subprocess.run([node, "-e", "const c = require(process.argv[1]); const v = +process.argv[2];"
                        "console.log(JSON.stringify([c.usd(v), c.exacto(v)]))", str(tmp_path / "costo.js"),
                        repr(valor)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [informe._usd(valor), informe._usd_exacto(valor)]


def _node_js(tmp_path, programa, *args):
    node = shutil.which("node")
    if not node:
        pytest.skip("node no está disponible")
    (tmp_path / "costo.js").write_text(informe.JS_COSTO, encoding="utf-8")
    r = subprocess.run([node, "-e", "const c = require(process.argv[1]);" + programa, str(tmp_path / "costo.js"),
                        *args], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_js_enlace_roto_no_lanza_y_se_marca(tmp_path):
    hashes = ["#precios=%E0%A4%A", "#fecha=%ZZ&precios=%7B%7D", "#precios=null", "#precios=%7Broto",
              "#precios=" + "%7B%22gpt-oss-120b%22%3A%5B-1%2C2%5D%7D", "#precios=%5B1%2C2%5D", "#fecha=10-12-2026",
              "#precios=%7B%22gpt-oss-120b%22%3A%5B0.35%2C0.75%5D%7D&fecha=2026-12-10", "", "#otra=1"]
    leidos = _node_js(tmp_path, "console.log(JSON.stringify(JSON.parse(process.argv[2]).map(c.leerHash)))",
                      json.dumps(hashes))
    assert [x["roto"] for x in leidos] == [True, True, True, True, True, True, True, False, False, False]
    assert leidos[1]["precios"] == {}  # el par bueno se usa aunque otro venga roto
    assert leidos[7] == {"precios": {"gpt-oss-120b": [0.35, 0.75]}, "fecha": "2026-12-10", "roto": False}
    assert leidos[8] == {"precios": None, "fecha": None, "roto": False}


@pytest.mark.parametrize("texto, valor", [
    ("0,35", 0.35), ("0.35", 0.35), (" 2 ", 2), ("0", 0), ("", None), ("0x10", "NaN"), ("1e3", "NaN"),
    ("-1", "NaN"), ("abc", "NaN"), ("1.000,5", "NaN"), (".5", "NaN"), ("5.", "NaN"),
])
def test_js_campo_de_precio_solo_numeros_desde_0(tmp_path, texto, valor):
    leido = _node_js(tmp_path, "const x = c.numero(process.argv[2]);"
                               "console.log(JSON.stringify(Number.isNaN(x) ? 'NaN' : x))", texto)
    assert leido == valor


def test_js_aviso_y_campo_prellenado_iguales_a_python(tmp_path):
    tokens = {"gpt-oss-120b": [2000, 200], "jev-1.13.0": [2000, 10], "viejo": [0, 0]}
    casos = [None, {}, {"gpt-oss-120b": [1, 2], "jev-1.13.0": [1, 0]}, {"gpt-oss-120B": [1, 2], "jev-1.13.0": [1, 0]},
             {"gpt-oss-120b": [1, 2]}, {"otro": [1, 1], "otra": [2, 2]}]
    avisos = _node_js(tmp_path, "const t = JSON.parse(process.argv[2]);"
                                "console.log(JSON.stringify(JSON.parse(process.argv[3]).map(p => c.avisoPrecios(t, p))))",
                      json.dumps(tokens), json.dumps(casos))
    assert avisos == [informe.aviso_precios(tokens, p) for p in casos]
    assert avisos[3] == ("Falta el precio de gpt-oss-120b. gpt-oss-120B tiene precio pero no tokens en esta medición: "
                         "¿el nombre está bien escrito? Modelos de esta medición: gpt-oss-120b, jev-1.13.0.")
    valores = [0, 0.35, 10, 1.5e-7, 1234.5, 0.12345678]
    campos = _node_js(tmp_path, "console.log(JSON.stringify(JSON.parse(process.argv[2]).map(c.numEntrada)))",
                      json.dumps(valores))
    assert campos == [informe._num_entrada(v) for v in valores] == ["0", "0,35", "10", "0,00000015", "1234,5",
                                                                     "0,12345678"]


@pytest.mark.parametrize("precios, detalle", [
    ('{"gpt-oss-120b": [-1, 2]}', "el precio de entrada de «gpt-oss-120b» es negativo (-1)"),
    ('{"gpt-oss-120b": [1, "2"]}', "el precio de salida de «gpt-oss-120b» no es un número (\"2\")"),
    ('{"gpt-oss-120b": [0,35, 1]}', "el de «gpt-oss-120b» no es [entrada, salida]"),
    ('{"gpt-oss-120b": [0,35]}', None),  # [0, 35]: un JSON válido; el precio es el que se escribió
    ("{'a': [1, 2]}", "no es un JSON válido"),
])
def test_precios_mal_escritos_dicen_que_esta_mal(precios, detalle):
    if detalle is None:
        assert informe.validar_precios(precios) == {"gpt-oss-120b": [0.0, 35.0]}
        return
    with pytest.raises(informe.ErrorInforme, match=re.escape(detalle)):
        informe.validar_precios(precios)


def test_cli_modelo_mal_escrito_avisa_y_no_pide_poner_precios(tmp_path, capsys):
    carpeta = _corrida_real(tmp_path / "r1", 1)
    informe.main(["--corridas", str(carpeta), "--salida", str(tmp_path / "s"), "--precios",
                  '{"gpt-oss-120B": [10, 100], "jev-1.13.0": [1, 0]}'])
    salida = capsys.readouterr().out
    assert "pon los precios con --precios" not in salida
    assert "Costo total de la medición (bot y juez): sin precio (falta el precio de gpt-oss-120b; ver el aviso" in salida
    assert ("Aviso de precios (--precios): Falta el precio de gpt-oss-120b. gpt-oss-120B tiene precio pero no tokens "
            "en esta medición: ¿el nombre está bien escrito? Modelos de esta medición: gpt-oss-120b, jev-1.13.0.") in salida
    pagina = (tmp_path / "s" / "informe.html").read_text(encoding="utf-8")
    assert "<p id=precios-aviso class=aviso-precios role=status>Falta el precio de gpt-oss-120b." in pagina
    # el modelo mal escrito sale al final de la tabla, sin tokens; el real, con sus tokens
    assert re.search(r"<td><code>gpt-oss-120b</code></td><td class=num>2\.000</td><td class=num>200</td>", pagina)
    assert "<td><code>gpt-oss-120B</code></td><td colspan=2><span class=suave>sin tokens en esta medición" in pagina


def test_html_sin_precios_orienta_y_la_impresion_no_lleva_controles(tmp_path):
    inf = informe.construir_informe(_reps_reales(tmp_path, 1), comando=".venv/bin/python -m evaluacion.informe …")
    pagina = informe.html_informe(inf)
    assert "<div class=suave data-sin-precio>Faltan los precios: ponlos en la sección <a href='#precios'>Costo</a>." \
        in pagina
    assert "<div class=suave data-con-precio hidden>bot " in pagina  # nada de «sin precio por pregunta» visible
    assert "<span data-sin-precio> (faltan los precios: ponlos en la sección <a href='#precios'>Costo</a>)</span>" \
        in pagina.split("<p class=conclusion>")[1].split("</p>")[0]
    estilo = pagina.split("<style>")[1].split("</style>")[0]
    impresion = estilo[estilo.index("@media print"):]
    for oculto in ("button", ".precios .instrucciones", ".precios table", ".precios .controles", ".aviso-precios",
                   "[data-sin-precio]"):
        assert oculto in impresion
    assert "#precios-texto" not in impresion  # la frase de los precios usados sí se imprime
    assert "<p class=suave id=comando-nota hidden><strong>Precios cambiados en esta página:</strong>" in pagina
    con = informe.html_informe(informe.construir_informe(_reps_reales(tmp_path / "otra", 1), precios=PRECIOS))
    assert "<div class=suave data-sin-precio hidden>" in con and "<div class=suave data-con-precio>bot " in con


def test_prohibidos_van_en_la_nota_de_la_pregunta():
    reps = _reps(1)
    juicio = next(x for x in reps[0].juez["resultados"] if x["id"] == "D03")
    juicio.update(outcome="JUZGADA", resultado="incorrecta", criterios=None, prohibidos=["docker", "postgresql"],
                  motivo="nombra lo que no debe: docker, postgresql")
    detalle = {p["id"]: p for p in informe.construir_informe(reps)["preguntas"]}
    assert detalle["D03"]["prohibidos"] == ["docker", "postgresql"]
    assert detalle["D03"]["nota"] == "nombra lo que no debe (docker, postgresql), cuenta como incorrecta"
    assert "nombra lo que no debe (docker, postgresql)" in informe.html_informe(informe.construir_informe(reps))
