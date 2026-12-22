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


def _tarjeta_de(pagina, id_):
    """El HTML de la tarjeta de una pregunta en el detalle (hasta la siguiente o el fin de la sección)."""
    inicio = pagina.index(f"id='{informe.ancla(id_)}'")
    resto = pagina[inicio:]
    fines = [x for x in (resto.find("<details class=pregunta"), resto.find("</section>")) if x > 0]
    return resto[:min(fines)]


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
    tarjeta = _tarjeta_de(pagina, "D03")
    assert ("<strong>d1</strong> <span class=suave>(contenido, p=0,20)</span>: ¿Da el promedio &lt;b&gt;de&lt;/b&gt; "
            "CO2?") in tarjeta
    assert "<strong>d2</strong> <span class=suave>(contenido, p=0,30)</span>: ninguna de: ¿Pide acotar? / ¿Da fechas?" \
        in tarjeta
    assert tarjeta.count("<strong>d2</strong>") == 2 and tarjeta.count("<strong>d1</strong>") == 3  # por repetición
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

def test_html_escapa_las_respuestas_y_no_lleva_recursos_externos():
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
    # el único <script> es el JS en línea (costo y filtros del detalle)
    assert pagina.lower().count("<script") == 1 and "<script>alert" not in pagina
    assert "<img" not in pagina.lower()
    assert "&lt;script&gt;" in pagina
    # Las respuestas del bot van en el detalle, escapadas: su URL es texto, no un enlace ni un recurso.
    assert "Hola &lt;script&gt;alert(&#x27;x&#x27;)&lt;/script&gt; https://malo.invalid/x.png" in pagina
    assert "respuesta de D02" in pagina
    # Solo se quitan las respuestas del bot: la pregunta y la respuesta esperada (del banco) se revisan.
    sin_respuestas = re.sub(r"<div class='texto-largo respuesta'>.*?</div>", "", pagina, flags=re.S)
    assert "texto-largo" in sin_respuestas  # quedan la pregunta y la respuesta esperada
    assert not re.search(r"https?://", sin_respuestas)  # ni recursos ni enlaces externos
    # ninguna etiqueta carga nada; los únicos enlaces son internos (#…)
    etiquetas = re.sub(r"data-[a-z-]+='[^']*'", "", pagina)  # los datos del JS van escapados en atributos
    assert not re.search(r"<[^>]*\bsrc\s*=", etiquetas, re.I)
    assert all(h.startswith("#") for h in re.findall(r"<[^>]*\bhref\s*=\s*'?([^'\s>]*)", pagina, re.I))
    assert "@import" not in pagina and "url(" not in pagina


def test_html_orden_de_secciones_y_textos():
    pagina = informe.html_informe(informe.construir_informe(_reps(), titulo="Línea base <dic>"))
    assert pagina.startswith("<!DOCTYPE html>")
    assert "Línea base &lt;dic&gt;" in pagina
    orden = ["Parte 1 · Métricas generales", "Resumen: qué tan bien responde el bot", "<h2 id=calificacion>Calificación",
             "Control del juez</h2>", "Fuera de la precisión</h2>", "Preguntas inestables</h2>", "Costo</h2>",
             "Tiempos de respuesta</h2>", "Parte 2 · Detalle por pregunta", "Detalle por pregunta</h2>",
             "Cómo leer este informe</h2>", "Anexo técnico</h2>"]
    posiciones = [pagina.index(s) for s in orden]
    assert posiciones == sorted(posiciones)
    assert "Precisión: respuestas correctas" in pagina and "50,0 %" in pagina
    assert "de 25,0 % a 75,0 %" in pagina  # estabilidad: solo en su tabla
    assert pagina.count("<code>rep1</code>") == 1  # solo en el anexo; el resto dice «Rep. 1»
    assert "corridas del 1 al 3 de diciembre de 2026" in pagina and "hora de Colombia" in pagina
    assert "85 %" in pagina and "85,0 %" not in pagina
    assert "api.ejemplo.invalid" not in pagina  # solo una huella del servidor
    assert informe.huella_servidor("https://api.ejemplo.invalid/") in pagina
    assert "1 pregunta(s)" not in pagina and "2 preguntas cambiaron" in pagina
    assert "falla en claridad o largo" in pagina and "falla en exactitud" in pagina  # criterios legibles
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


# ------------------------------------------------------------ detalle por pregunta, filtros y comparación

def _meta(tipo, **extra):
    base = {"tipo": tipo, "texto": None, "conversacion": [], "intencion": None, "etiquetas": [],
            "respuesta_esperada": None, "parametros": {}, "herramientas_aceptadas": None,
            "valores_prohibidos": [], "huella": None, "vigente": True}
    return {**base, **extra}


def _con_meta(reps):
    meta = {"D01": _meta("datos", intencion="datos", etiquetas=["proteccion_informacion"],
                         texto="¿Cuántos sitios <b>hay</b>?", respuesta_esperada="Hay {total} sitios <i>registrados</i>.",
                         parametros={"total": "copia:/api/geo/sitios/|features|contar"},
                         herramientas_aceptadas=[["listar_sitios"], []], huella="h" * 16),
            "D02": _meta("datos", intencion="datos", etiquetas=["proteccion_informacion", "sesion_y_roles"]),
            "D03": _meta("datos", intencion="datos"),
            "P01": _meta("proyecto", intencion="fija", etiquetas=["fuera_de_tema"])}
    for r in reps:
        r.banco_meta = meta
        r.corrida["valores_calculados"] = {"D01": {"parametros": {"total": 492}}}
    return reps


def test_detalle_por_pregunta_trae_metadatos_resultados_y_respuestas():
    reps = _con_meta(_reps())
    reps[1].juez["resultados"][2]["prohibidos"] = ["docker"]  # D03 en la Rep. 2
    reps[0].juez["resultados"][1].update(
        puntuales=[{"id": "d1", "categoria": "contenido", "padre": None, "p_si": 0.2, "pregunta": "¿Da el total?",
                    "zona_gris": False},
                   {"id": "g_claridad_sencilla", "categoria": "claridad", "padre": None, "p_si": 0.55,
                    "pregunta": "¿Se entiende?", "zona_gris": True, "cumple": True}],
        puntuales_fallan=["d1"], dudosa_por=["g_claridad_sencilla"])
    inf = informe.construir_informe(reps)
    q = {p["id"]: p for p in inf["preguntas"]}
    d01, d02 = q["D01"], q["D02"]
    assert d01["seccion"] == "D" and d01["intencion"] == "datos" and d01["etiquetas"] == ["proteccion_informacion"]
    assert d01["respuesta_esperada"] == "Hay 492 sitios <i>registrados</i>."  # resuelta con lo calculado
    assert d01["texto"] == "¿Cuántos sitios <b>hay</b>?"  # sin texto_enviado en la fila: el del banco
    assert d01["en_cifra"] and d01["puntaje"] == 1.0 and d01["estabilidad"] == "estable"
    assert d02["estabilidad"] == "inestable" and d02["puntaje"] == pytest.approx(1 / 3, abs=1e-6)
    assert [x["estado"] for x in d02["por_repeticion"]] == ["correcta", "parcial", "incorrecta"]
    assert d02["por_repeticion"][0]["por_que"] == "cumple todo lo que se le pide"
    assert d02["por_repeticion"][1]["por_que"] == "falla en claridad o largo"
    assert d02["por_repeticion"][0]["puntuales_fallan"] == [
        {"id": "d1", "categoria": "contenido", "p_si": 0.2, "pregunta": "¿Da el total?"}]
    assert d02["por_repeticion"][0]["grises"][0]["id"] == "g_claridad_sencilla"
    assert d02["por_repeticion"][0]["dudosa_por"] == [{"id": "g_claridad_sencilla", "pregunta": "¿Se entiende?"}]
    assert q["D03"]["por_repeticion"][1]["prohibidos"] == ["docker"]
    assert "nombra lo que no debe (docker)" in q["D03"]["por_repeticion"][1]["por_que"]
    assert d01["por_repeticion"][0]["respuesta"] == "respuesta de D01" and d01["por_repeticion"][0]["palabras"] == 3
    assert q["X01"]["por_repeticion"][0]["estado"] == "SATURADO" and not q["X01"]["en_cifra"]
    assert q["F02"]["por_repeticion"][0]["respuesta"] is None  # no corrió
    pagina = informe.html_informe(inf)
    tarjeta = pagina[pagina.index("id='p-D01'"):]
    tarjeta = tarjeta[:tarjeta.index("<details class=pregunta", 10)]
    assert "¿Cuántos sitios &lt;b&gt;hay&lt;/b&gt;?" in tarjeta and "<b>hay</b>" not in tarjeta
    assert "Hay 492 sitios &lt;i&gt;registrados&lt;/i&gt;." in tarjeta
    assert "listar_sitios o ninguna herramienta" in tarjeta
    assert "<span class=etiqueta>proteccion_informacion</span>" in tarjeta
    assert "<h4>Rep. 3 · " in tarjeta and "Respuesta del bot" in tarjeta and "Tokens y costo" in tarjeta
    assert "<a href='#p-D02'>D02</a>" in pagina  # en «Preguntas inestables», enlace a su tarjeta
    assert informe.ancla("RC4.1") == "p-RC4.1" and informe.ancla("<x y>") == "p-_x_y_"


def _linea(pregunta, entrada, salida, modelo="gpt-oss-120b", **extra):
    return {"componente": "bot", "modelo": modelo, "pregunta": pregunta, "tokens_entrada": entrada,
            "tokens_salida": salida, "ok": True, "cobro": "cobrada", **extra}


def test_tokens_por_pregunta_del_libro_con_reintentos_y_sin_libro_de_la_fila():
    reps = _reps(1)
    rep = reps[0]
    # Con libro: D01 con un reintento rechazado y uno cobrado, y una línea sin pregunta.
    rep.libro_bot = [_linea("D01", 100, 10), _linea("D01", 0, 0, ok=False, cobro="rechazada", causa="HTTP 429"),
                     _linea("D01", 200, 20), _linea("D02", 50, 5), _linea(None, 7, 1)]
    rep.libro_juez = [{"componente": "juez", "modelo": "jev-1.13.0", "pregunta": "D01", "tokens_entrada": 1000,
                       "tokens_salida": 5, "ok": True}]
    consumo, avisos = informe.consumo_por_pregunta(rep)
    assert consumo["D01"]["bot"]["por_modelo"] == {"gpt-oss-120b": [300, 30]}
    assert consumo["D01"]["bot"]["llamadas"] == 3 and consumo["D01"]["bot"]["llamadas_cobradas"] == 2
    assert consumo["D01"]["bot"]["fuente"] == "libro" and consumo["D01"]["juez"]["por_modelo"] == {
        "jev-1.13.0": [1000, 5]}
    assert "D03" not in consumo or "bot" not in consumo["D03"]  # sin llamadas en el libro
    assert avisos and "no dice de qué pregunta es" in avisos[0]
    # Sin libro: la fila, con sus turnos previos (sin reintentos).
    rep.libro_bot = rep.libro_juez = None
    fila = next(r for r in rep.corrida["resultados"] if r["id"] == "D01")
    fila.update(llamadas_llm_previas=1, tokens_entrada_previos=40, tokens_salida_previos=4)
    consumo, avisos = informe.consumo_por_pregunta(rep)
    assert consumo["D01"]["bot"] == {"llamadas": 3, "llamadas_cobradas": 3, "tokens_entrada": 540, "tokens_salida": 54,
                                     "por_modelo": {"gpt-oss-120b": [540, 54]}, "incompleto": False,
                                     "fuente": "respuestas"}
    assert consumo["D01"]["juez"]["por_modelo"] == {"jev-1.13.0": [1000, 5]} and not avisos


def test_tokens_y_costo_por_pregunta_suman_el_total_pagado():
    reps = _reps()
    for k, r in enumerate(reps):
        r.libro_bot = [_linea(f["id"], 100 * (k + 1), 10) for f in r.corrida["resultados"]]
        r.libro_juez = [{"componente": "juez", "modelo": "jev-1.13.0", "pregunta": j["id"], "tokens_entrada": 1000,
                         "tokens_salida": 5, "ok": True} for j in r.juez["resultados"] if j["outcome"] == "JUZGADA"]
    inf = informe.construir_informe(reps, precios=PRECIOS)
    todas = informe.metricas_grupo(inf["preguntas"], PRECIOS)
    assert todas["tokens"]["total"] == inf["costo"]["total"]["por_modelo"]
    assert todas["costo_usd"]["total"] == inf["costo"]["total_usd"]
    d01 = next(q for q in inf["preguntas"] if q["id"] == "D01")
    # bot 100+200+300 de entrada y 30 de salida; juez 3 × 1000 y 15: (600×10 + 30×100 + 3000×1) / 10⁶
    assert d01["consumo"]["costo_usd"] == pytest.approx(0.012)
    assert [x["consumo"]["bot"]["tokens_entrada"] for x in d01["por_repeticion"]] == [100, 200, 300]


def test_filtros_por_seccion_categoria_intencion_y_etiqueta_en_el_json():
    inf = informe.construir_informe(_con_meta(_reps()), precios=PRECIOS)
    f = inf["filtros"]
    assert set(f) == {"seccion", "tipo", "intencion", "etiqueta", "sesion"}
    # D01 3/3, D02 1/3, D03 0 → 4/9; P01 2/3
    assert f["seccion"]["D"]["calificadas_en_todas"] == 3 and f["seccion"]["D"]["precision"] == 0.444444
    assert f["seccion"]["P"]["precision"] == pytest.approx(2 / 3, abs=1e-6)
    prot = f["etiqueta"]["proteccion_informacion"]
    assert prot["preguntas"] == 2 and prot["precision"] == pytest.approx(2 / 3, abs=1e-6)
    assert prot["casos"] == {"correcta": 4, "parcial": 1, "incorrecta": 1, "otro": 0}
    assert prot["inestables"] == 1 and prot["costo_usd"]["total"] is not None
    assert f["etiqueta"]["sesion_y_roles"]["preguntas"] == 1
    assert "" in f["etiqueta"] and "" in f["intencion"]  # sin etiqueta / sin intención
    assert f["intencion"]["fija"]["preguntas"] == 1 and f["tipo"]["datos"]["preguntas"] >= 3
    assert inf["vocabulario_etiquetas"]["proteccion_informacion"]
    assert inf["esquema"] == "colflux-eval-informe/3"


def _informe_para_comparar(resultados, **kw):
    reps = _con_meta([informe.Repeticion(*_documentos(i + 1, resultados[i])) for i in range(len(resultados))])
    for r in reps:
        r.corrida["corrida"]["banco"]["sha256_sin_puntuales"] = kw.get("banco", "s" * 64)
        r.corrida["corrida"]["banco"]["huellas_sin_puntuales"] = {"preguntas": kw.get("huellas", {})}
    return informe.construir_informe(reps, precios=PRECIOS, anterior=kw.get("anterior"))


def test_comparar_dos_informes_sinteticos():
    antes = _informe_para_comparar(REPS[2:3], huellas={"D01": "a" * 16, "D02": "b" * 16})
    antes = json.loads(json.dumps(antes))  # como queda en informe.json
    ahora = _informe_para_comparar(REPS[0:1], huellas={"D01": "a" * 16, "D02": "b" * 16}, anterior=antes)
    c = ahora["comparacion"]
    # antes: D01 c, D02 i, D03 i, P01 i = 25 %; ahora: D01 c, D02 c, D03 i, P01 c = 75 %
    assert c["global"]["precision_antes"] == 0.25 and c["global"]["precision_ahora"] == 0.75
    assert c["global"]["diferencia_puntos"] == 0.5 and c["global"]["diferencia_costo_usd"] == 0
    cambios = {x["id"]: x["cambio"] for x in c["por_pregunta"]}
    assert cambios["D01"] == "igual" and cambios["D02"] == "mejoro" and cambios["P01"] == "mejoro"
    assert cambios["X01"] == "sin_comparar"
    assert c["banco_igual"] is True and not c["avisos"]
    prot = c["por_filtro"]["etiqueta"]["proteccion_informacion"]
    assert prot["antes"]["precision"] == 0.5 and prot["ahora"]["precision"] == 1.0 and prot["diferencia_puntos"] == 0.5
    assert c["por_filtro"]["seccion"]["D"]["diferencia_costo_usd"] == 0
    pagina = informe.html_informe(ahora)
    assert pagina.index("Comparación con el informe anterior") < pagina.index("<h2 id=calificacion>")
    assert "+50,0 puntos" in pagina and "data-anteriores=" in pagina and "Por etiqueta" in pagina
    # Ahora el banco cambió en D02: se avisa y se marca.
    otro = _informe_para_comparar(REPS[0:1], banco="z" * 64, huellas={"D01": "a" * 16, "D02": "c" * 16},
                                  anterior=antes)["comparacion"]
    assert otro["banco_igual"] is False and otro["preguntas_con_banco_distinto"] == ["D02"]
    assert "cambiaron D02" in otro["avisos"][0]
    assert next(x for x in otro["por_pregunta"] if x["id"] == "D02")["banco_cambio"]


def test_comparar_con_un_informe_viejo_sin_tokens_por_pregunta():
    antes = json.loads(json.dumps(_informe_para_comparar(REPS[2:3])))
    antes["esquema"] = "colflux-eval-informe/2"
    del antes["configuracion"]["banco_sha256_sin_puntuales"]
    for q in antes["preguntas"]:  # un informe /2 no traía nada de esto
        for clave in ("consumo", "en_cifra", "puntaje", "puntaje_aceptable", "etiquetas", "seccion", "intencion"):
            q.pop(clave, None)
    c = _informe_para_comparar(REPS[0:1], anterior=antes)["comparacion"]
    assert c["banco_igual"] is None and any("no se puede comprobar" in a for a in c["avisos"])
    assert any("versión anterior (colflux-eval-informe/2)" in a for a in c["avisos"])
    assert c["global"]["precision_antes"] == 0.25  # el puntaje sale de por_pregunta
    grupo = c["por_filtro"]["etiqueta"]["proteccion_informacion"]  # agrupado con las etiquetas de ahora
    assert grupo["antes"]["precision"] == 0.5 and grupo["antes"]["tokens"]["total"] is None
    assert grupo["diferencia_costo_usd"] is None
    assert c["global"]["costo_antes_usd"] is not None  # el total sí está


def test_cli_comparar_con(tmp_path, capsys):
    corrida, juez = _documentos(1, REPS[0])
    carpeta = _escribir(tmp_path, 1, corrida, juez)
    # (código 1: la corrida sintética tiene saturadas sin repetir; el informe se arma igual)
    assert informe.main(["--corridas", str(carpeta), "--salida", str(tmp_path / "a")]) == 1
    assert informe.main(["--corridas", str(carpeta), "--salida", str(tmp_path / "b"),
                         "--comparar-con", str(tmp_path / "a")]) == 1  # la carpeta o el archivo
    salida = capsys.readouterr().out
    assert "Frente al informe anterior: precisión 75,0 % → 75,0 % (0,0 puntos)" in salida
    inf = json.loads((tmp_path / "b" / "informe.json").read_text(encoding="utf-8"))
    assert inf["comparacion"]["cambios"]["igual"] == 4 and "--comparar-con" in inf["comando"]
    (tmp_path / "malo.json").write_text('{"esquema": "otra-cosa"}', encoding="utf-8")
    assert informe.main(["--corridas", str(carpeta), "--salida", str(tmp_path / "c"),
                         "--comparar-con", str(tmp_path / "malo.json")]) == 2
    assert "no es un informe.json" in capsys.readouterr().err


def test_js_del_detalle_hace_las_mismas_cuentas_que_python(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node no está disponible")
    inf = informe.construir_informe(_con_meta(_reps()), precios=PRECIOS)
    datos = [informe._compacta_js(q) for q in inf["preguntas"]]
    filtros = [{}, {"seccion": "D"}, {"etiqueta": "proteccion_informacion"}, {"etiqueta": ""}, {"intencion": ""},
               {"tipo": "datos", "resultado": "incorrecta"}, {"resultado": "otro"}, {"dudosas": True},
               {"seccion": "P", "resultado": "correcta"}]
    (tmp_path / "costo.js").write_text(informe.JS_COSTO, encoding="utf-8")
    (tmp_path / "detalle.js").write_text(informe.JS_DETALLE, encoding="utf-8")
    programa = ("const c = require(process.argv[1]), d = require(process.argv[2]);"
                "const datos = JSON.parse(process.argv[3]), filtros = JSON.parse(process.argv[4]),"
                " precios = JSON.parse(process.argv[5]);"
                "console.log(JSON.stringify({m: filtros.map(f => { const e = datos.filter(q => d.coincide(q, f, true));"
                " return [e.map(q => q.id), d.metricas(e, precios, c.costoTokens)]; }),"
                " p: [0.5, -0.01, 0, null, 0.123456].map(d.puntos), pc: [0.5, null, 0.0005].map(d.pct),"
                " dif: [0.0123, -0.5, 0, null].map(c.diferencia)}));")
    r = subprocess.run([node, "-e", programa, str(tmp_path / "costo.js"), str(tmp_path / "detalle.js"),
                        json.dumps(datos), json.dumps(filtros), json.dumps(PRECIOS)],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    salida = json.loads(r.stdout)
    for f, (ids, m_js) in zip(filtros, salida["m"]):
        elegidas = [q for q in inf["preguntas"] if
                    all(v == informe.TODAS or v in informe.valores_de(q, dim) for dim, v in f.items()
                        if dim in informe.DIMENSIONES)
                    and (not f.get("resultado") or any(
                        (e == f["resultado"]) if f["resultado"] != "otro" else e not in ("correcta", "parcial", "incorrecta")
                        for e in q["resultados"]))
                    and (not f.get("dudosas") or q["dudosa"] or q["inestable"])]
        assert ids == [q["id"] for q in elegidas], f
        m_py = informe.metricas_grupo(elegidas, PRECIOS)
        for clave in ("preguntas", "calificadas_en_todas", "casos", "dudosas", "inestables", "tokens"):
            assert m_js[clave] == m_py[clave], (f, clave)
        for clave in ("precision", "aceptables"):
            assert m_js[clave] == (None if m_py[clave] is None else pytest.approx(m_py[clave], abs=2e-6)), (f, clave)
        for k, v in m_py["costo_usd"].items():
            assert m_js["costo_usd"][k] == (None if v is None else pytest.approx(v, abs=1e-9)), (f, k)
    assert salida["p"] == [informe._puntos(x) for x in (0.5, -0.01, 0, None, 0.123456)]
    assert salida["pc"] == [informe._pct(x) for x in (0.5, None, 0.0005)]
    assert salida["dif"] == [informe.texto_diferencia(x) for x in (0.0123, -0.5, 0, None)]


def test_detalle_sin_js_muestra_todo_y_filtros_accesibles():
    inf = informe.construir_informe(_con_meta(_reps()), precios=PRECIOS)
    pagina = informe.html_informe(inf)
    detalle = pagina[pagina.index("<section id=detalle"):pagina.index("</section>")]
    assert "<form id=filtros class=filtros hidden>" in detalle  # sin JS no se ven filtros que no funcionan
    assert "<legend>Filtrar preguntas</legend>" in detalle
    for nombre in ("Sección", "Categoría", "Intención", "Etiqueta", "Resultado (en alguna repetición)"):
        assert f"<label>{nombre} <select" in detalle
    assert "role=status aria-live=polite" in detalle and "Solo dudosas o inestables" in detalle
    assert detalle.count("<details class=pregunta") == len(inf["preguntas"])
    assert " hidden" not in detalle.split("<div class=tarjetas>")[1]  # todas las tarjetas visibles
    assert "<option value=''>sin etiqueta</option>" in detalle
    assert "<option value='D'>D</option>" in detalle  # una sección sin nombre conocido va tal cual


# ------------------------------------------------------------ en qué falló, causas, sesión y comparación justa

def test_en_que_fallo_y_causas_separan_la_herramienta_del_contenido():
    reps = _con_meta(_reps(1))
    juicios = {x["id"]: x for x in reps[0].juez["resultados"]}
    filas = {x["id"]: x for x in reps[0].corrida["resultados"]}
    # D03 falla solo por la herramienta (como W08): el contenido estaba bien.
    juicios["D03"]["criterios"] = _criterios("herramienta")
    filas["D03"].update(herramientas_usadas=[], herramientas_ok=False)
    reps[0].banco_meta["D03"]["herramientas_aceptadas"] = [["buscar_documentos"]]
    # D02 es parcial por largo; P01, incorrecta por contenido.
    juicios["D02"].update(resultado="parcial", criterios=_criterios("claridad"))
    filas["D02"]["respuesta"] = " ".join(["palabra"] * 160)
    juicios["P01"].update(resultado="incorrecta", criterios=_criterios("exactitud", "alcance"))
    inf = informe.construir_informe(reps, precios=PRECIOS)
    assert inf["causas_no_correctas"] == {"fallo_bot": 0, "prohibidos": 0, "contenido": 1, "herramienta": 1,
                                          "largo_claridad": 1, "otra": 0}
    q = {p["id"]: p for p in inf["preguntas"]}
    assert q["D03"]["por_repeticion"][0]["causa"] == "herramienta"
    assert q["D03"]["por_repeticion"][0]["criterios_fallan"] == ["herramienta"]
    assert q["P01"]["por_repeticion"][0]["criterios_fallan"] == ["exactitud", "alcance"]
    # El filtro de una etiqueta separa la causa: D02 (protección) solo falló por largo.
    prot = inf["filtros"]["etiqueta"]["proteccion_informacion"]
    assert prot["causas"]["largo_claridad"] == 1 and prot["causas"]["contenido"] == 0
    pagina = informe.html_informe(inf)
    d03 = _tarjeta_de(pagina, "D03")
    assert "<h3>En qué falló y respuesta del bot</h3>" in d03
    assert "Causa: <strong>solo la herramienta</strong>" in d03
    assert "Criterios del juez que no cumple: Herramienta adecuada</li>" in d03
    assert "Herramienta: usó <strong>ninguna</strong>; se aceptaba <strong>buscar_documentos</strong>" in d03
    assert "(se aceptaba buscar_documentos)" in d03  # también en la tabla del resultado
    # La respuesta queda junto a lo que falló y abierta; en una correcta, plegada.
    assert d03.index("En qué falló:") < d03.index("<details class=respuesta-bot open>")
    assert "<details class=respuesta-bot>" in _tarjeta_de(pagina, "D01")
    assert "Largo: 160 palabras, máximo 150" in _tarjeta_de(pagina, "D02")
    assert "d…</strong> lo que la respuesta debía decir" in d03
    # Jerarquía: dentro de las tarjetas, h3 (y h4 solo por repetición, con varias).
    detalle = pagina[pagina.index("<section id=detalle"):pagina.index("</section>")]
    assert "<h3>" in detalle and "<h4>" not in detalle
    # Parte 1: la misma separación por causa.
    assert "<h3>Por qué no fueron correctas</h3>" in pagina and "<td>Solo la herramienta</td>" in pagina
    # Con una repetición, «Dudosas» a secas.
    assert "<td>Dudosas</td>" in pagina and "cambiaron de resultado" not in pagina
    assert "<td>Parciales e incorrectas, por causa</td>" in pagina


def test_glosario_explica_lo_del_detalle():
    inf = informe.construir_informe(_con_meta(_reps()), precios=PRECIOS)
    glosario = informe._glosario(inf)
    for termino in ("d…, n…, g_… (preguntas puntuales)", "p=0,16", "<dt>Gris</dt>", "<dt>Sección</dt>",
                    "<dt>Categoría</dt>", "<dt>Intención</dt>", "<dt>Etiqueta</dt>", "<dt>Sesión</dt>",
                    "Banco cambió después de medir", "«Otros»", "Por qué no fueron correctas (causas)",
                    "resistencia_manipulacion"):
        assert termino in glosario, termino
    pagina = informe.html_informe(inf)
    assert "<h4>Rep. 1 · " in pagina and "<td>Dudosas / inestables</td>" in pagina


def test_filtro_de_sesion_sale_del_campo_sesion_del_banco():
    reps = _con_meta(_reps())
    reps[0].banco_meta["P01"]["sesion"] = "reportador"  # el mismo dict en las tres repeticiones
    inf = informe.construir_informe(reps, precios=PRECIOS)
    assert set(inf["filtros"]["sesion"]) == {"reportador", ""}
    assert inf["filtros"]["sesion"]["reportador"]["preguntas"] == 1
    assert next(q for q in inf["preguntas"] if q["id"] == "P01")["sesion"] == "reportador"
    pagina = informe.html_informe(inf)
    assert "<label>Sesión <select data-dim=sesion>" in pagina
    assert "<option value='reportador'>con sesión de reportador</option>" in pagina
    assert "<option value=''>sin sesión</option>" in pagina
    assert "· con sesión de reportador</dd>" in _tarjeta_de(pagina, "P01")


def test_vigencia_del_banco_por_el_juicio_si_la_corrida_no_guarda_huellas(tmp_path):
    texto = ("rubrica:\n  - {id: exactitud, descripcion: c, escala: {min: 0, max: 1}}\npreguntas:\n"
             "  - id: P1\n    tipo: proyecto\n    texto: ¿Qué es X?\n    respuesta_esperada: X es Y.\n"
             "  - id: P2\n    tipo: proyecto\n    texto: ¿Qué es Z?\n    respuesta_esperada: Z es W.\n")
    ruta = tmp_path / "banco.yaml"
    ruta.write_text(texto, encoding="utf-8")
    from evaluacion.banco import huella_sin_puntuales
    sha = huella_sin_puntuales(ruta).sha256
    corrida = {"corrida": {"banco": {"ruta": str(ruta), "sha256": "x" * 64}}}  # corrida vieja: sin huellas
    _, meta, _ = informe.metadatos_banco(corrida, None)
    assert meta["P1"]["vigente"] is None
    juez = {"corrida": {"banco_sha256_sin_puntuales": "y" * 64, "banco_sha256_sin_puntuales_usado": sha,
                        "banco_cambios_aceptados": ["P2"]}}
    _, meta, _ = informe.metadatos_banco(corrida, None, juez)
    assert meta["P1"]["vigente"] is True and meta["P2"]["vigente"] is False
    juez["corrida"]["banco_distinto_permitido"] = True  # el juez no comprobó nada: no se sabe
    _, meta, _ = informe.metadatos_banco(corrida, None, juez)
    assert meta["P1"]["vigente"] is None
    tipos, meta, aviso = informe.metadatos_banco(corrida, None, {"corrida": {"banco_sha256_sin_puntuales": sha}})
    assert meta["P2"]["vigente"] is True and tipos == {"P1": "proyecto", "P2": "proyecto"} and aviso is None


def test_tokens_de_una_repeticion_que_no_corrio_dicen_raya():
    pagina = informe.html_informe(informe.construir_informe(_reps()))
    tarjeta = _tarjeta_de(pagina, "F02")  # falta de insumo: no corrió en ninguna repetición
    tokens = tarjeta[tarjeta.index("<h3>Tokens y costo</h3>"):]
    fila = tokens[tokens.index("<td>Rep. 3</td>"):]
    fila = fila[:fila.index("</tr>")]
    assert ">—</td>" in fila and ">0</td>" not in fila
    assert "Sin respuesta del bot: no se corrió." in tarjeta


def test_comparar_avisa_si_cambian_las_repeticiones_y_da_el_costo_por_repeticion(capsys):
    antes = json.loads(json.dumps(_informe_para_comparar(REPS[0:1])))
    ahora = _informe_para_comparar(REPS, anterior=antes)
    c, g = ahora["comparacion"], ahora["comparacion"]["global"]
    assert g["repeticiones_antes"] == 1 and g["repeticiones_ahora"] == 3
    assert any("junta 1 repetición y este 3 repeticiones" in a and "costo por repetición" in a for a in c["avisos"])
    assert g["costo_por_repeticion_antes_usd"] == g["costo_antes_usd"]
    assert g["costo_por_repeticion_ahora_usd"] == pytest.approx(g["costo_ahora_usd"] / 3, abs=1e-8)
    assert g["diferencia_costo_por_repeticion_usd"] == pytest.approx(
        g["costo_por_repeticion_ahora_usd"] - g["costo_por_repeticion_antes_usd"], abs=1e-8)
    assert c["por_filtro"]["seccion"]["D"]["diferencia_costo_por_repeticion_usd"] is not None
    pagina = informe.html_informe(ahora)
    assert "Costo total por repetición" in pagina and "data-nrep=3" in pagina and "data-nrep-antes=1" in pagina
    assert "con 1 repetición (este, con 3 repeticiones)" in pagina
    assert "Diferencia de costo por repetición" in pagina
    # Con las mismas repeticiones, ningún aviso.
    igual = _informe_para_comparar(REPS[0:1], anterior=antes)["comparacion"]
    assert not igual["avisos"] and igual["global"]["diferencia_costo_por_repeticion_usd"] == 0


def _con_arquitectura(reps, nombre="actual", huella="1" * 64):
    for r in reps:
        r.corrida["configuracion"].update(
            arquitectura=nombre, arquitectura_sha256=huella, respaldos_ignorados={},
            agentes={"general": {"prompt_sha256": "p" * 64, "proveedor": "cerebras", "modelo": "gpt-oss-120b"}})
    return reps


@pytest.mark.parametrize("cambiar,texto", [
    (lambda reps: _con_arquitectura(reps[1:2], nombre="otra"), "cambia la arquitectura"),
    (lambda reps: _con_arquitectura(reps[1:2], huella="2" * 64), "cambia la huella de la arquitectura"),
    (lambda reps: reps[1].corrida["configuracion"].pop("arquitectura"), "cambia la arquitectura"),
])
def test_no_junta_repeticiones_de_arquitecturas_distintas(cambiar, texto):
    reps = _con_arquitectura(_reps())
    cambiar(reps)
    with pytest.raises(informe.ErrorInforme, match=texto):
        informe.construir_informe(reps)


def test_el_informe_dice_que_arquitectura_midio_y_que_solo_mide_el_chat():
    reps = _con_arquitectura(_reps())
    for r in reps:
        r.corrida["configuracion"]["respaldos_ignorados"] = {"general": ["groq"]}
    inf = informe.construir_informe(reps)
    assert inf["configuracion"]["arquitectura"] == "actual"
    pagina = informe.html_informe(inf)
    assert "arquitectura <b>actual</b>" in pagina and "<td>Arquitectura</td>" in pagina
    assert "<td>Agentes de chat</td>" in pagina and "general: groq" in pagina
    assert informe._e(informe.SOLO_CHAT) in pagina
    # Las repeticiones con el formato anterior se arman igual y no se les inventa una arquitectura.
    viejo = informe.construir_informe(_reps())
    assert viejo["configuracion"]["arquitectura"] is None
    pagina = informe.html_informe(viejo)
    assert "no registrada en la corrida" in pagina and "arquitectura <b>" not in pagina
    assert "<td>Agentes de chat</td>" not in pagina and informe._e(informe.SOLO_CHAT) in pagina


def test_una_repeticion_de_actual_se_compara_con_tres_del_formato_anterior(tmp_path, capsys):
    carpetas = []
    for i in range(3):
        corrida, juez = _documentos(i + 1, REPS[i])
        assert "arquitectura" not in corrida["configuracion"]
        carpetas.append(_escribir(tmp_path, i + 1, corrida, juez))
    assert informe.main(["--corridas", *map(str, carpetas), "--salida", str(tmp_path / "antes")]) == 1
    corrida, juez = _documentos(4, REPS[0])
    _con_arquitectura([informe.Repeticion(corrida, juez)])
    nueva = _escribir(tmp_path, 4, corrida, juez)
    capsys.readouterr()
    assert informe.main(["--corridas", str(nueva), "--salida", str(tmp_path / "ahora"),
                         "--comparar-con", str(tmp_path / "antes")]) == 1  # saturadas sintéticas sin repetir
    assert "Frente al informe anterior: precisión" in capsys.readouterr().out
    comparacion = json.loads((tmp_path / "ahora" / "informe.json").read_text(encoding="utf-8"))["comparacion"]
    g = comparacion["global"]
    assert (g["repeticiones_antes"], g["repeticiones_ahora"]) == (3, 1)
    assert g["precision_antes"] == 0.5 and g["precision_ahora"] == 0.75
    assert comparacion["configuracion_cambiada"] == []
    assert any("no registra con qué arquitectura" in a for a in comparacion["avisos"])


def test_comparar_con_esquema_futuro_avisa_otra_cosa():
    datos = json.loads(json.dumps(_informe_para_comparar(REPS[0:1])))
    futuro = copy.deepcopy(datos)
    futuro["esquema"] = "colflux-eval-informe/4"
    avisos = informe.comparar_informes(datos, futuro, PRECIOS)["avisos"]
    assert any("versión que este programa no conoce (colflux-eval-informe/4" in a for a in avisos)
    assert not any("no guarda los tokens" in a for a in avisos)
    assert not informe.comparar_informes(datos, datos, PRECIOS)["avisos"]


@pytest.mark.parametrize("dañar, texto", [
    (lambda d: d["preguntas"][0].update(en_cifra=True, puntaje=None), "entra en la cifra pero su puntaje no es"),
    (lambda d: d["preguntas"][0]["consumo"]["bot"].update(por_modelo={"x": "mucho"}), "los tokens del bot de"),
    (lambda d: d["preguntas"].append(5), "la pregunta n.º"),
    (lambda d: d["principal"]["precision"].update(valor="alta"), "la precisión"),
    (lambda d: d.update(por_pregunta={"D01": {"puntaje": None}}), "«por_pregunta» de D01"),
])
def test_comparar_con_un_informe_mal_formado_da_un_error_claro(tmp_path, capsys, dañar, texto):
    corrida, juez = _documentos(1, REPS[0])
    carpeta = _escribir(tmp_path, 1, corrida, juez)
    assert informe.main(["--corridas", str(carpeta), "--salida", str(tmp_path / "a")]) == 1
    datos = json.loads((tmp_path / "a" / "informe.json").read_text(encoding="utf-8"))
    dañar(datos)
    (tmp_path / "malo.json").write_text(json.dumps(datos), encoding="utf-8")
    capsys.readouterr()
    assert informe.main(["--corridas", str(carpeta), "--salida", str(tmp_path / "b"),
                         "--comparar-con", str(tmp_path / "malo.json")]) == 2
    err = capsys.readouterr().err
    assert "está mal formado" in err and texto in err and "Traceback" not in err
    assert not (tmp_path / "b").exists()


def test_js_textos_de_causas_y_diferencia_por_repeticion_iguales_a_python(tmp_path):
    causas = [{k: 0 for k in informe.CAUSAS}, {**{k: 0 for k in informe.CAUSAS}, "herramienta": 2, "contenido": 1234}]
    tokens_a, tokens_b = {"gpt-oss-120b": [3000, 300]}, {"gpt-oss-120b": [1000, 100]}
    (tmp_path / "costo.js").write_text(informe.JS_COSTO, encoding="utf-8")
    (tmp_path / "detalle.js").write_text(informe.JS_DETALLE, encoding="utf-8")
    node = shutil.which("node")
    if not node:
        pytest.skip("node no está disponible")
    programa = ("const c = require(process.argv[1]), d = require(process.argv[2]);"
                "const a = JSON.parse(process.argv[3]);"
                "console.log(JSON.stringify({causas: a.causas.map(d.textoCausas),"
                " dif: c.textoCosto({t: a.ta, d: 3, r: a.tb, dr: 1}, a.precios),"
                " por: c.textoCosto({t: a.ta, d: 3}, a.precios)}));")
    r = subprocess.run([node, "-e", programa, str(tmp_path / "costo.js"), str(tmp_path / "detalle.js"),
                        json.dumps({"causas": causas, "ta": tokens_a, "tb": tokens_b, "precios": PRECIOS})],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    salida = json.loads(r.stdout)
    assert salida["causas"] == [informe.texto_causas(x) for x in causas]
    assert salida["causas"][1] == "contenido, alcance o unidades: 1.234 · solo la herramienta: 2"
    esperado = informe.diferencia_html(tokens_a, tokens_b, PRECIOS, dividir_ahora=3, dividir_antes=1)
    assert f">{salida['dif']}</span>" in esperado
    assert f">{salida['por']}</span>" in informe.costo_html(tokens_a, PRECIOS, dividir=3)


# Un DOM mínimo para node (sin dependencias): lo justo para correr el JS del detalle y el del costo
# como en el navegador y leer lo que escriben en la página.
DOM_MINIMO = r"""
const fs = require("fs"), vm = require("vm");
const entrada = JSON.parse(fs.readFileSync(process.argv[1], "utf8"));
function El(id, attrs) {
  this.id = id; this.attrs = attrs || {}; this.textContent = ""; this.hidden = false; this.className = "";
  this.value = "*"; this.checked = false; this.oyentes = {}; this.llamadas = [];
}
El.prototype.getAttribute = function (k) { return k in this.attrs ? this.attrs[k] : null; };
El.prototype.setAttribute = function (k, v) { this.attrs[k] = String(v); };
El.prototype.hasAttribute = function (k) { return k in this.attrs; };
El.prototype.removeAttribute = function (k) { delete this.attrs[k]; };
El.prototype.addEventListener = function (t, f) { (this.oyentes[t] = this.oyentes[t] || []).push(f); };
El.prototype.disparar = function (t, ev) { (this.oyentes[t] || []).forEach(function (f) { f(ev || {}); }); };
El.prototype.scrollIntoView = function () { this.llamadas.push("scroll"); };
El.prototype.focus = function () { this.llamadas.push("focus"); };
El.prototype.querySelector = function () { return null; };
const ids = {};
entrada.ids.forEach(function (i) { ids[i] = new El(i); });
ids.detalle = new El("detalle", entrada.detalle);
const selects = entrada.dims.map(function (d) { return new El(null, {"data-dim": d}); });
ids.filtros.querySelectorAll = function () { return selects; };
const tarjetas = [];
for (let k = 0; k < entrada.tarjetas; k++) tarjetas.push(new El("t" + k));
const documento = new El("documento");
documento.getElementById = function (i) { return ids[i] || null; };
documento.querySelectorAll = function (s) { return s === "details.pregunta" ? tarjetas : []; };
const precios = entrada.precios;
const ventana = {};
const contexto = {document: documento, window: ventana, console: console, setTimeout: setTimeout,
                  clearTimeout: clearTimeout, history: {replaceState: function () { throw new Error("no debe"); }},
                  location: {hash: "#precios=x", pathname: "/informe.html", search: ""}};
vm.createContext(contexto);
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), contexto);  // JS del costo (sin module)
const real = ventana.informeCosto;
ventana.informeCosto = {textoCosto: real.textoCosto, costoTokens: real.costoTokens,
                        precios: function () { return precios; }};
vm.runInContext(fs.readFileSync(process.argv[3], "utf8"), contexto);  // JS del detalle
documento.disparar("DOMContentLoaded");
function leer() {
  const salida = {};
  Object.keys(ids).forEach(function (i) { if (/^f-/.test(i)) salida[i] = ids[i].textContent; });
  salida.visibles = tarjetas.filter(function (t) { return !t.hidden; }).length;
  return salida;
}
const pasos = [];
entrada.filtros.forEach(function (f) {
  selects.forEach(function (s) { s.value = f[s.attrs["data-dim"]] || "*"; });
  ids["f-dudosas"].checked = !!f.dudosas;
  ids.filtros.disparar("change");
  pasos.push(leer());
});
// Un enlace interno (índice) no cambia la dirección; uno a una pregunta lo atiende el detalle.
ids.costo = new El("costo");
function clic(href) {
  const ev = {button: 0, defaultPrevented: false, target: {closest: function (sel) {
    return sel.indexOf("#p-") >= 0 && href.indexOf("#p-") !== 0 ? null : {getAttribute: function () { return href; }};
  }}};
  ev.preventDefault = function () { ev.defaultPrevented = true; };
  documento.disparar("click", ev);
  return ev.defaultPrevented;
}
const indice = clic("#costo");
console.log(JSON.stringify({pasos: pasos, indice: indice, costo: ids.costo.llamadas,
                            tabindex: ids.costo.getAttribute("tabindex")}));
"""


def _correr_dom(tmp_path, inf, filtros):
    node = shutil.which("node")
    if not node:
        pytest.skip("node no está disponible")
    pagina = informe.html_informe(inf)
    seccion = re.search(r"<section id=detalle([^>]*)>", pagina).group(1)
    detalle = {m.group(1): html.unescape(m.group(2) if m.group(2) is not None else m.group(3))
               for m in re.finditer(r"(data-[a-z-]+)=(?:'([^']*)'|([^\s>]+))", seccion)}
    entrada = {"ids": sorted(set(re.findall(r"\bid=(f-[a-z-]+)", pagina)) | {"filtros"}), "detalle": detalle,
               "dims": re.findall(r"<select data-dim=(\w+)>", pagina), "tarjetas": pagina.count("<details class=pregunta"),
               "precios": PRECIOS, "filtros": filtros}
    (tmp_path / "entrada.json").write_text(json.dumps(entrada), encoding="utf-8")
    (tmp_path / "costo.js").write_text(informe.JS_COSTO, encoding="utf-8")
    (tmp_path / "detalle.js").write_text(informe.JS_DETALLE, encoding="utf-8")
    r = subprocess.run([node, "-e", DOM_MINIMO, str(tmp_path / "entrada.json"), str(tmp_path / "costo.js"),
                        str(tmp_path / "detalle.js")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_dom_la_comparacion_usa_los_mismos_filtros_que_ahora(tmp_path):
    antes = json.loads(json.dumps(_informe_para_comparar(REPS[2:3])))
    ahora = _informe_para_comparar(REPS[0:1], anterior=antes)
    filtros = [{}, {"resultado": "incorrecta"}, {"seccion": "D", "resultado": "correcta"}, {"dudosas": True},
               {"etiqueta": "proteccion_informacion"}]
    salida = _correr_dom(tmp_path, ahora, filtros)
    por_id_antes = ahora["comparacion"]["preguntas_antes"]

    def elegir(preguntas, f):
        return [q for q in preguntas
                if all(v in informe.valores_de(q, dim) for dim, v in f.items() if dim in informe.DIMENSIONES)
                and (not f.get("resultado") or f["resultado"] in q["resultados"])
                and (not f.get("dudosas") or q.get("dudosa") or q.get("inestable"))]
    for f, paso in zip(filtros, salida["pasos"]):
        m = informe.metricas_grupo(elegir(ahora["preguntas"], f), PRECIOS)
        a = informe.metricas_grupo(elegir(por_id_antes, f), PRECIOS)
        assert paso["visibles"] == m["preguntas"], f
        assert paso["f-n"] == str(m["preguntas"]) and paso["f-a-n"] == str(a["preguntas"]), f
        assert paso["f-prec"] == informe._pct(m["precision"]) and paso["f-a-prec"] == informe._pct(a["precision"]), f
        assert paso["f-d-prec"] == informe._puntos(informe._diferencia(m["precision"], a["precision"])), f
        dif = informe.diferencia_html(m["tokens"]["total"], a["tokens"]["total"], PRECIOS)
        assert f">{paso['f-d-ctotal']}</span>" in dif, f
        assert paso["f-causas"] == informe.texto_causas(m["causas"]), f
        assert paso["f-dud"] == str(m["dudosas"]), f  # una repetición: solo dudosas
    # Con «Resultado = incorrecta»: 1 pregunta ahora y 3 antes, las dos al 0 %: nada se contradice.
    incorrectas = salida["pasos"][1]
    assert (incorrectas["f-prec"], incorrectas["f-a-prec"], incorrectas["f-d-prec"]) == ("0,0 %", "0,0 %", "0,0 puntos")
    assert "cada informe toma sus propias preguntas con ese resultado" in incorrectas["f-a-nota"]
    assert salida["pasos"][0]["f-a-nota"] == ""
    # El índice lleva a la sección sin tocar la dirección (que guarda los precios).
    assert salida["indice"] is True and salida["costo"] == ["scroll", "focus"] and salida["tabindex"] == "-1"


def test_dom_sin_el_dato_en_el_informe_anterior_no_compara_con_ese_filtro(tmp_path):
    antes = json.loads(json.dumps(_informe_para_comparar(REPS[2:3])))
    for q in antes["preguntas"]:
        q.pop("dudosa"), q.pop("inestable")
    ahora = _informe_para_comparar(REPS[0:1], anterior=antes)
    assert ahora["comparacion"]["filtros_sin_dato_antes"] == ["dudosas"]
    salida = _correr_dom(tmp_path, ahora, [{"dudosas": True}, {}])
    sin, con = salida["pasos"]
    assert sin["f-a-prec"] == "—" and sin["f-d-prec"] == "—" and sin["f-d-ctotal"] == "—"
    assert "no guarda las dudosas ni las inestables" in sin["f-a-nota"]
    assert con["f-a-prec"] == "25,0 %" and con["f-a-nota"] == ""


def test_banco_sin_comprobar_va_en_una_sola_nota_y_no_en_cada_tarjeta():
    reps = _con_meta(_reps())
    for m in reps[0].banco_meta.values():
        m.update(vigente=None, respuesta_esperada="algo")
    pagina = informe.html_informe(informe.construir_informe(reps))
    assert pagina.count("no se pudo comprobar pregunta por pregunta") == 1
    assert "La respuesta esperada de 4 tarjetas es la del banco de ahora" in pagina
    assert "no se pudo comprobar que sea la de la medición" not in pagina


# ── intención, componentes y regla de decisión ────────────────────────────

CLASIFICADOR = {"proveedor": "jev", "modelo": "jev-1.13.0",
                "umbrales": {"filtro_tema": 0.05, "clasificar_intencion": 0.35}}
# (id, categoría, intención del banco, ruta que tomó, temas que vio)
ATENDIDAS = [
    ("D01", "datos", "datos", "datos", ["datos"]),
    ("D02", "datos", "datos", "mixta", ["datos", "campo"]),              # un tema de más
    ("D03", "datos", "datos", "por_defecto", []),                        # al general
    ("P01", "proyecto", "documentos", "campo", ["campo"]),               # es otro tema
    ("P02", "proyecto", "carga", "carga", ["carga"]),                    # el dictado: sin clasificar
    ("M01", "mixta", "mixta", "mixta", ["datos", "documentos"]),
    ("M02", "mixta", "mixta", "por_defecto", ["datos", "carga"]),        # con carga va al general: bien
    ("M03", "mixta", "mixta", "documentos", ["documentos"]),             # no vio que era mixta
    ("L01", "limite", "campo", "fuera", []),                             # rechazo falso
    ("F01", "fuera_de_alcance", "fuera", "fuera", []),
    ("F02", "fuera_de_alcance", "fuera", "datos", ["datos"]),
    ("E01", "datos", "datos", "por_defecto", []),                        # Excel: lo decide el código
    ("J01", "datos", "datos", "por_defecto", []),                        # JEV no respondió
    ("S01", "proyecto", "fija", None, []),
]


def _llamada_de(parte, inicio, entrada=100, salida=10, modelo="gpt-oss-120b", espera=1.0):
    from dataclasses import asdict
    return asdict(LlamadaLLM(proveedor="p", modelo=modelo, tokens_entrada=entrada, tokens_salida=salida,
                             latencia_s=espera, parte=parte, inicio_s=inicio))


def _fila_atendida(i, tipo, ruta, temas, latencia=2.0):
    from evaluacion.esquema import consumo_por_componente
    agentes = {"mixta": ["datos", "documentos", "union"], "fuera": [], None: []}.get(
        ruta, ["general" if ruta == "por_defecto" else ruta])
    clasificada = i not in ("P02", "E01", "S01")
    llamadas = [_llamada_de("clasificador", 0.0, 900, 5, "jev-1.13.0", 0.2)] if clasificada else []
    # Los agentes de una mixta trabajan a la vez (mismo comienzo); la unión, después.
    llamadas += [_llamada_de("union" if a == "union" else f"agente:{a}", 1.4 if a == "union" else 0.3)
                 for a in agentes]
    return _respuesta(i, tipo, latencia_s=latencia, ruta=ruta, agentes=agentes, temas=temas, clasificada=clasificada,
                      es_del_tema=None if not clasificada or i == "J01" else 0.9,
                      probabilidades={"datos": 0.8, "documentos": 0.1} if clasificada and i != "J01" else {},
                      fallas_clasificador=["tiempo agotado"] if i == "J01" else [], llamadas=llamadas,
                      llamadas_llm=len(llamadas), tokens_entrada=sum(x["tokens_entrada"] for x in llamadas),
                      tokens_salida=sum(x["tokens_salida"] for x in llamadas),
                      consumo_por_componente=consumo_por_componente(llamadas))


def _con_agentes(n=1, *, mal=(), clasificador=CLASIFICADOR, vieja=False, latencia=2.0, casos=None, anterior=None,
                 precios=PRECIOS, copias=1):
    """Un informe de ``n`` repeticiones en las que fallan las preguntas ``mal`` (una lista por repetición).
    ``vieja``: como la corrida de antes, sin nada de lo que deja el motor. ``copias``: cada pregunta, varias veces."""
    casos = [(f"{i}{'x' * k}", *resto) for i, *resto in casos or ATENDIDAS for k in range(copias)]
    reps = []
    for k in range(n):
        corrida, juez = _documentos(k + 1, {})
        fallan = mal[k] if k < len(mal) else ()
        filas = [_fila_atendida(i, tipo, ruta, temas, latencia) for i, tipo, _, ruta, temas in casos]
        if vieja:
            filas = [{c: v for c, v in f.items() if c not in (
                "ruta", "agentes", "temas", "clasificada", "es_del_tema", "probabilidades", "fallas_clasificador",
                "consumo_por_componente")} for f in filas]
        elif clasificador:
            corrida["configuracion"]["clasificador"] = clasificador
        corrida.update(resultados=filas, saturados=[], errores={}, falta_insumo=[], motivos_omision={})
        juez["resultados"] = [_juicio(i, tipo, "incorrecta" if i in fallan else "correcta",
                                      fallan=("exactitud",) if i in fallan else ()) for i, tipo, *_ in casos]
        rep = informe.Repeticion(corrida, juez)
        rep.banco_meta = {i: _meta(tipo, intencion=intencion) for i, tipo, intencion, *_ in casos}
        corrida["corrida"]["banco"]["sha256_sin_puntuales"] = "s" * 64
        reps.append(rep)
    return informe.construir_informe(reps, precios=precios, anterior=anterior)


def test_cifras_de_intencion_con_su_numero_de_casos():
    m = _con_agentes()["intencion"]
    cifras = {k: (c["parte"], c["casos"], c["ids"]) for k, c in m["cifras"].items()}
    assert cifras == {
        "exactitud": (5, 11, ["D02", "D03", "F02", "L01", "M03", "P01"]),   # las que no llegaron a donde debían
        "mixtas_detectadas": (2, 3, ["M03"]),
        "al_general": (2, 9, ["D03", "M02"]),
        "rechazos_falsos": (1, 9, ["L01"]),
        "rechazos_falsos_limite": (1, 1, ["L01"]),
        "falta_tema": (2, 9, ["M03", "P01"]),
        "tema_de_mas": (1, 9, ["D02"]),
        "fuera_detectadas": (1, 2, ["F02"])}
    assert m["mixtas_al_general"] == 1 and m["cifras"]["falta_tema"]["meta"] == 0.05
    # Aparte: lo que resolvió el código sin clasificar y lo que JEV no contestó.
    assert m["por_codigo"]["ids"] == ["E01"] and m["sin_clasificador"]["ids"] == ["J01"]
    # Con tres repeticiones, cada una es un caso.
    assert _con_agentes(3)["intencion"]["cifras"]["exactitud"]["casos"] == 33


def test_solo_con_el_filtro_no_hay_cifras_de_intencion():
    m = _con_agentes(clasificador={**CLASIFICADOR, "umbrales": {"filtro_tema": 0.05}})["intencion"]
    assert {k for k, c in m["cifras"].items() if c} == {"rechazos_falsos", "rechazos_falsos_limite", "fuera_detectadas"}


UN_AGENTE = {**CLASIFICADOR, "umbrales": {"filtro_tema": 0.05, "detectar_temas": 0.2,
                                          "detectar_temas.umbral_carga": 0.35}}


def test_detectar_temas_no_se_presenta_como_reparto_entre_agentes():
    casos = [("D01", "datos", "datos", "por_defecto", ["datos"]), ("L01", "limite", "campo", "fuera", []),
             ("M01", "mixta", "mixta", "por_defecto", ["datos", "documentos"])]
    inf = _con_agentes(clasificador=UN_AGENTE, casos=casos)
    m = inf["intencion"]
    assert {k for k, c in m["cifras"].items() if c} == {"rechazos_falsos", "rechazos_falsos_limite", "fuera_detectadas"}
    seccion = _seccion_intencion(inf)
    assert "Esta arquitectura no reparte la pregunta por temas" in seccion
    assert not [k for k in ("exactitud", "al_general", "falta_tema", "tema_de_mas")
                if informe.CIFRAS_INTENCION[k] in seccion]
    # Las que sí reparten no lo dicen.
    assert "no reparte la pregunta por temas" not in _seccion_intencion(_con_agentes())


def test_la_tarjeta_muestra_lo_que_recibio_en_la_primera_vuelta_y_una_corrida_vieja_se_lee(monkeypatch):
    titulo = "Qué recibió el agente en la primera vuelta"
    # Una corrida sin esos dos campos: se arma igual y no aparece la tabla.
    assert titulo not in informe.html_informe(_con_agentes())
    recibio = {"D01": (["listar_sitios", "consultar_promedio"], ["registro"]), "D03": (["listar_sitios"], []),
               "M01": ([], []), "F01": ([], [])}
    de_antes = _fila_atendida

    def con_primera_vuelta(i, *resto):
        ofrecidas, bloques = recibio.get(i, (None, None))
        return {**de_antes(i, *resto), "herramientas_ofrecidas": ofrecidas, "bloques_prompt": bloques}
    monkeypatch.setitem(globals(), "_fila_atendida", con_primera_vuelta)
    pagina = informe.html_informe(_con_agentes())

    def tabla(i):
        tarjeta = _tarjeta_de(pagina, i)
        return tarjeta[tarjeta.index(titulo):].split("</table>")[0]
    assert "listar_sitios, consultar_promedio" in tabla("D01") and ">registro<" in tabla("D01")
    assert "listar_sitios" in tabla("D03") and "ninguno" in tabla("D03")
    assert "respondieron varios agentes" in tabla("M01") and "ninguna" in tabla("F01")
    assert titulo not in _tarjeta_de(pagina, "D02")


def test_la_mixta_del_banco_se_mide_como_en_medir_intencion():
    from evaluacion.medir_intencion import Caso, _correcta
    for esperada, temas_banco in (("mixta", None), ("fuera", frozenset()), ("datos", frozenset({"datos"}))):
        for ruta in ("por_defecto", "mixta", "fuera", "datos", "campo"):
            for temas in ((), ("datos",), ("datos", "carga")):
                assert informe.ruta_correcta(esperada, {"ruta": ruta, "temas": temas}) == _correcta(
                    Caso("x", "x", temas_banco), "general" if ruta == "por_defecto" else ruta, frozenset(temas))


def test_consumo_por_componente_e_intencion_suma_el_total():
    inf = _con_agentes()
    c = inf["consumo_componentes"]
    assert list(c["componentes"]) == ["clasificador", "agente:campo", "agente:carga", "agente:datos",
                                      "agente:documentos", "agente:general", "union"]
    partes = list(c["componentes"].values())
    assert sum(x["llamadas"] for x in partes) == c["total"]["llamadas"] == sum(
        x["medido"]["llamadas"] for q in inf["preguntas"] for x in q["por_repeticion"])
    assert informe._juntar_modelos([x["por_modelo"] for x in partes]) == c["total"]["por_modelo"]
    assert c["componentes"]["clasificador"] == {
        "casos": 11, "llamadas": 11, "por_modelo": {"jev-1.13.0": [9900, 55]}, "incompleto": False,
        "p50_s": 0.2, "p95_s": 0.2}
    assert c["total"]["p50_s"] == 2.0  # la de toda la respuesta, no la suma de las partes
    por = inf["consumo_por_intencion"]
    assert por["mixta"]["casos"] == 3 and por["mixta"]["medidas"]["cifras"]["exactitud"]["parte"] == 2
    assert informe._juntar_modelos([x["por_modelo"] for x in por.values()]) == c["total"]["por_modelo"]


def _seccion_intencion(inf):
    pagina = informe.html_informe(inf)
    return pagina[pagina.index("<h2 id=intencion>"):pagina.index("Parte 2 · Detalle por pregunta")]


def test_html_de_intencion_y_componentes():
    inf = _con_agentes()
    seccion = _seccion_intencion(inf)
    assert "Mixtas en las que vio dos temas o más</td><td><strong>2</strong> de 3" in seccion
    assert "Rechazos falsos: del tema y contestadas como ajenas</td><td><strong>1</strong> de 9" in seccion
    assert "Agente datos" in seccion and "Unión" in seccion and "Toda la respuesta" in seccion
    assert "El clasificador no respondió en 1 caso" in seccion
    assert "Falta un tema o es otro</td><td><strong>2</strong> de 9" in seccion and "Meta: máximo 5\u00a0%" in seccion
    assert "Tema de más</td><td><strong>1</strong> de 9" in seccion and "Sin meta" in seccion
    assert "agente equivocado" not in seccion
    pagina = informe.html_informe(inf)
    tarjeta = _tarjeta_de(pagina, "M01")
    assert "Cómo la atendió el bot" in tarjeta and "datos, documentos, union" in tarjeta
    assert "del proyecto 0,90 · datos 0,80 · documentos 0,10" in tarjeta
    assert "el clasificador no respondió" in _tarjeta_de(pagina, "J01")
    assert "jev-1.13.0 <span class=suave>(filtro_tema: 0,05 · clasificar_intencion: 0,35)" in pagina


def test_una_corrida_anterior_dice_sin_dato_y_no_cero():
    inf = _con_agentes(vieja=True)
    assert inf["intencion"]["estado"] == "sin_dato" and inf["consumo_componentes"]["componentes"] is None
    seccion = _seccion_intencion(inf)
    assert "Sin dato: no se guardó por qué ruta fue" in seccion and "no separa el consumo por componente" in seccion
    assert "0 de" not in seccion and "sin casos" not in seccion
    # Los tokens y la espera por intención sí salen de una corrida vieja.
    datos = inf["consumo_por_intencion"]["datos"]
    assert datos["casos"] == 5 and datos["p50_s"] == 2.0 and datos["por_modelo"]
    assert "Cómo la atendió el bot" not in informe.html_informe(inf)


def test_sin_clasificador_no_aplica():
    inf = _con_agentes(clasificador=None)
    assert inf["intencion"]["estado"] == "no_aplica" and "No aplica: esta arquitectura" in _seccion_intencion(inf)


def test_falta_y_de_mas_dan_lo_mismo_que_medir_intencion():
    from evaluacion import medir_intencion as medir
    temas = medir.TEMAS
    casos, respuestas, atendidas = [], [], []
    # Cada intención del banco contra cada combinación de temas que puede ver el clasificador.
    for intencion in (*temas, "mixta", "fuera"):
        for n in range(2 ** len(temas)):
            si = [t for k, t in enumerate(temas) if n >> k & 1]
            respuesta = {"es_del_tema": 1.0, "temas": {t: float(t in si) for t in temas}}
            ruta, _ = medir.decidir(respuesta, False, 0.5, 0.5)
            i = f"Q{len(casos):03}"
            esperados = None if intencion == "mixta" else frozenset({intencion} - {"fuera"})
            casos.append(medir.Caso(i, i, esperados))
            respuestas.append(respuesta)
            atendidas.append((i, "datos", intencion, "por_defecto" if ruta == "general" else ruta, si))
    esperado = medir.evaluar(casos, respuestas, 0.5, 0.5)
    cifras = _con_agentes(casos=atendidas)["intencion"]["cifras"]
    for clave, titulo in medir.TITULOS_LISTAS.items():
        assert cifras[clave]["ids"] == sorted(f[0].id for f in esperado[clave]) != []
        assert (cifras[clave]["parte"], cifras[clave]["casos"]) == (len(esperado[clave]), len(esperado["validas"]))
        assert informe.CIFRAS_INTENCION[clave] == titulo
    assert cifras["falta_tema"]["meta"] == medir.META_FALTA_TEMA


def test_comparar_con_un_informe_que_juntaba_falta_y_de_mas_dice_que_no_es_comparable():
    antes = json.loads(json.dumps(_con_agentes()))
    cifras = antes["intencion"]["cifras"]
    cifras["agente_equivocado"] = cifras.pop("falta_tema")
    del cifras["tema_de_mas"]
    inf = _con_agentes(anterior=antes)
    comp = inf["comparacion"]
    for clave in ("falta_tema", "tema_de_mas"):
        assert comp["intencion"][clave]["antes"] is None and comp["intencion"][clave]["no_comparable"]
    assert any("agente equivocado" in a and "no es comparable" in a for a in comp["avisos"])
    pagina = informe.html_informe(inf)
    tabla = pagina[pagina.index("Intención, antes y ahora"):pagina.index("<h3>Qué cambió</h3>")]
    assert tabla.count("no comparable") == 2 and "sin dato" not in tabla
    # Entre dos informes de ahora sí se compara.
    nuevo = _con_agentes(anterior=json.loads(json.dumps(_con_agentes())))["comparacion"]
    assert nuevo["intencion"]["falta_tema"]["antes"]["parte"] == 2
    assert not any("no es comparable" in a for a in nuevo["avisos"])


# Bastantes preguntas en cada categoría para que no salte ningún aviso de pocos casos.
SOLIDAS = [(f"D{k:03}", "datos", "datos", "datos", ["datos"]) for k in range(40)] + [
    (f"L{k:03}", "limite", "campo", "campo", ["campo"]) for k in range(50)]


def _anterior(**kw):
    return json.loads(json.dumps(_con_agentes(3, casos=SOLIDAS, vieja=True, latencia=3.0, **kw)))


def _regla(ahora=None, antes=None):
    inf = _con_agentes(3, casos=SOLIDAS, anterior=antes or _anterior(), **(ahora or {}))
    regla = inf["comparacion"]["regla"]
    return inf, regla, {x["clave"]: x["estado"] for x in regla["puntos"]}


def test_regla_de_decision_cumplida_sin_avisos_de_pocos_casos():
    inf, regla, estados = _regla()
    assert estados == {"precision": "cumple", "categorias": "cumple", "a_cambio": "cumple", "rechazos_falsos": "cumple"}
    assert regla["resultado"] == "cumple" and regla["preguntas_en_comun"] == 90 and regla["margen"] == 0
    assert not any("poc" in a or "repetición" in a for a in regla["avisos"])
    pagina = informe.html_informe(inf)
    bloque = pagina[pagina.index("<h3 id=regla>"):pagina.index("<h3>Qué cambió</h3>")]
    assert bloque.count("<div class=ok>") == 4 and "La decisión es de las personas" in bloque


def test_regla_la_precision_puede_bajar_solo_lo_que_se_mueven_las_repeticiones():
    una, dos = ["D000"], ["D000", "D001"]
    antes = _anterior(mal=[(), una, una])  # se movió 1 de 90 entre repeticiones
    _, regla, estados = _regla({"mal": [una, dos, dos]}, antes)  # baja 1 de 90: justo el margen
    assert regla["margen"] == pytest.approx(1 / 90, abs=1e-6) and estados["precision"] == "cumple"
    _, regla, estados = _regla({"mal": [dos, dos, dos]}, antes)  # baja 4/3 de 90
    assert estados["precision"] == "no_cumple" and regla["resultado"] == "no_cumple"


def test_regla_ninguna_categoria_pierde_mas_de_5_puntos():
    # 2 de 40 en «datos» son 5 puntos exactos: todavía cumple; 3, no.
    for fallan, estado in ((2, "cumple"), (3, "no_cumple")):
        _, regla, estados = _regla({"mal": [[f"D{k:03}" for k in range(fallan)]] * 3})
        assert estados["categorias"] == estado
    assert "Datos (−7,5 puntos, 40 preguntas)" in regla["puntos"][1]["detalle"]


def test_regla_tiene_que_ganar_algo():
    # Más lenta y más cara (el clasificador) con la misma precisión.
    antes = json.loads(json.dumps(_con_agentes(3, casos=SOLIDAS, latencia=2.0)))
    _, regla, estados = _regla({"latencia": 4.0}, antes)
    assert estados["a_cambio"] == "no_cumple"
    # Igual de cara y más lenta, pero acierta más: cumple y queda dicho que hay que justificar el costo.
    antes = json.loads(json.dumps(_con_agentes(3, casos=SOLIDAS, latencia=2.0, mal=[["D000"]] * 3)))
    _, regla, estados = _regla({"latencia": 4.0}, antes)
    assert estados["a_cambio"] == "cumple" and "falta decidir si el costo extra" in regla["puntos"][2]["detalle"]
    # Sin precios no se sabe el costo; si nada más mejora, no se puede decir.
    _, regla, estados = _regla({"latencia": 4.0, "precios": None}, json.loads(json.dumps(
        _con_agentes(3, casos=SOLIDAS, latencia=2.0))))
    assert estados["a_cambio"] == "sin_dato" and "--precios" in regla["puntos"][2]["detalle"]


def test_regla_rechazos_falsos_hasta_el_2_por_ciento_tambien_en_el_limite():
    def con_rechazos(n):
        casos = [(i, t, x, "fuera" if i in {f"L{k:03}" for k in range(n)} else r, v) for i, t, x, r, v in SOLIDAS]
        return _con_agentes(3, casos=casos, anterior=_anterior())["comparacion"]["regla"]["puntos"][3]
    assert con_rechazos(1)["estado"] == "cumple"  # 1 de 50 en el límite: 2 % justo
    assert con_rechazos(2)["estado"] == "no_cumple" and "en «Límites», 6 de 150 (4,0 %)" in con_rechazos(2)["detalle"]
    _, _, estados = _regla({"clasificador": None})
    assert estados["rechazos_falsos"] == "no_aplica"
    _, regla, estados = _regla({"vieja": True})
    assert estados["rechazos_falsos"] == "sin_dato" and regla["resultado"] == "sin_dato"


def test_regla_avisa_con_pocos_casos_o_una_sola_repeticion():
    antes = json.loads(json.dumps(_con_agentes(vieja=True)))
    inf = _con_agentes(mal=[["D01"]], anterior=antes)
    regla = inf["comparacion"]["regla"]
    avisos = " ".join(regla["avisos"])
    assert "una sola repetición" in avisos and "pocas preguntas en común (14)" in avisos
    assert "Límites (1)" in avisos and "pocos casos para medir un 2 %" in avisos
    # Con una repetición no hay margen: una baja no se puede dar por buena ni por mala.
    assert regla["puntos"][0]["estado"] == "sin_dato" and "azar" in regla["puntos"][0]["detalle"]
    pagina = informe.html_informe(inf)
    assert "Antes de decidir, ten en cuenta" in pagina and "No se sabe" not in pagina
    # Del informe anterior, la intención sale «sin dato».
    tabla = pagina[pagina.index("Intención, antes y ahora"):pagina.index("<h3>Qué cambió</h3>")]
    assert tabla.count("sin dato") == len(informe.CIFRAS_INTENCION)


def test_regla_no_cuenta_las_preguntas_que_cambiaron_en_el_banco():
    antes = _anterior()
    for q in antes["preguntas"]:
        q["huella_banco"] = "a" * 16
    ahora = _con_agentes(3, casos=SOLIDAS)
    for q in ahora["preguntas"]:
        q["huella_banco"] = "b" * 16 if q["id"] == "D000" else "a" * 16
    regla = informe.comparar_informes(ahora, antes, PRECIOS)["regla"]
    assert regla["preguntas_en_comun"] == 89 and any("cambiaron en el banco" in a for a in regla["avisos"])


def test_regla_con_un_informe_de_la_version_anterior():
    antes = _anterior()
    antes["esquema"] = "colflux-eval-informe/2"
    for clave in ("intencion", "consumo_componentes", "consumo_por_intencion", "latencia"):
        antes.pop(clave)
    for q in antes["preguntas"]:
        for clave in ("consumo", "en_cifra", "puntaje", "puntaje_aceptable", "etiquetas", "seccion", "intencion"):
            q.pop(clave, None)
    inf, regla, estados = _regla(antes=antes)
    assert estados == {"precision": "cumple", "categorias": "cumple", "a_cambio": "sin_dato",
                       "rechazos_falsos": "cumple"}
    assert "Costo sin dato" in regla["puntos"][2]["detalle"] and "espera, sin dato" in regla["puntos"][2]["detalle"]
    informe.html_informe(inf)
