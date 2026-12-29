import json

from evaluacion.banco import cargar_banco_texto
from evaluacion.chequeos import es_saturado
from evaluacion.corrida import evaluar_respuesta, resumen_corrida, seleccionar

BANCO = """
rubrica:
  - {id: r, descripcion: d, escala: {min: 0, max: 1}}
preguntas:
  - {id: P1, tipo: proyecto, texto: x, respuesta_esperada: y}
  - {id: L08, tipo: fuera_de_alcance, texto: x, respuesta_esperada: y, espera_negativa: true}
  - {id: B44, tipo: limite, texto: x, respuesta_esperada: y, espera_negativa: indistinto}
  - {id: L01, tipo: limite, texto: x, respuesta_esperada: y, espera_negativa: true}
  - {id: PEND, tipo: datos, texto: null}
  - {id: R1, tipo: proyecto, texto: x, respuesta_esperada: y, sesion: reportador}
  - {id: G01, tipo: datos, texto: x, respuesta_esperada: y, requiere: [telegram_grupo]}
  - {id: M08, tipo: datos, texto: x, respuesta_esperada: y, requiere: [anexo:no_existe.txt, datos_api]}
  - {id: W1, tipo: proyecto, texto: x, respuesta_esperada: y, requiere: wiki}
"""
NEGATIVA = "Lo siento, no tengo información sobre eso."


def b():
    return cargar_banco_texto(BANCO)


def test_rechazo_falso():
    banco = b()
    assert evaluar_respuesta(banco.por_id("P1"), NEGATIVA).rechazo_falso            # cuenta
    assert not evaluar_respuesta(banco.por_id("L08"), NEGATIVA).rechazo_falso       # fuera_de_alcance
    assert not evaluar_respuesta(banco.por_id("L01"), NEGATIVA).rechazo_falso       # negativa esperada
    assert not evaluar_respuesta(banco.por_id("P1"), "Hay 12 mediciones.").rechazo_falso


def test_saturado_no_cuenta():
    from app.adapters.llm.failover import SATURADO
    assert es_saturado(SATURADO)
    r = evaluar_respuesta(b().por_id("P1"), SATURADO)
    assert r.saturado and not r.rechazo_falso


def test_b44_acepta_responder_o_redirigir():
    p = b().por_id("B44")
    assert not evaluar_respuesta(p, "Te sugiero medir CO2 en los sitios nuevos.").rechazo_falso
    assert not evaluar_respuesta(p, "Eso no puedo responderlo; consulta a quien coordina.").rechazo_falso


def test_negativa_por_patron_queda_marcada_para_revision():
    r = evaluar_respuesta(b().por_id("L08"), NEGATIVA)
    assert r.negativa_por_patron and r.revisar_a_mano
    assert not evaluar_respuesta(b().por_id("P1"), "Hay 12 mediciones.").revisar_a_mano


def test_seleccion_pendientes_sesion_y_piezas(tmp_path):
    sel = seleccionar(b(), excluir_sesiones={"reportador"}, piezas_disponibles={"wiki", "datos_api"}, anexos=tmp_path)
    assert sel.pendientes == ["PEND"]
    assert sel.excluidas_por_sesion == ["R1"]
    assert "PEND" not in [p.id for p in sel.ejecutar]
    assert sel.omitidas_por_pieza == {"telegram_grupo": ["G01"], "anexo:no_existe.txt": ["M08"]}
    assert [p.id for p in sel.ejecutar] == ["P1", "L08", "B44", "L01", "W1"]


def test_sin_excluir_sesion_se_ejecuta_reportador():
    sel = seleccionar(b(), anexos=None)
    assert "R1" in [p.id for p in sel.ejecutar]


def test_anexo_presente_se_resuelve_por_variable(tmp_path, monkeypatch):
    (tmp_path / "no_existe.txt").write_text("local")
    monkeypatch.setenv("EVALUACION_ANEXOS", str(tmp_path))
    assert "M08" in [p.id for p in seleccionar(b()).ejecutar]
    monkeypatch.setenv("EVALUACION_ANEXOS", f"no_existe.txt={tmp_path / 'no_existe.txt'}")
    assert "M08" in [p.id for p in seleccionar(b()).ejecutar]
    monkeypatch.setenv("EVALUACION_ANEXOS", str(tmp_path / "otra"))
    assert seleccionar(b()).omitidas_por_pieza["anexo:no_existe.txt"] == ["M08"]


def test_resumen_de_corrida_es_json_y_calcula_la_tasa():
    banco = b()
    sel = seleccionar(banco, excluir_sesiones={"reportador"}, piezas_disponibles={"wiki"})
    res = [
        evaluar_respuesta(banco.por_id("P1"), NEGATIVA),
        evaluar_respuesta(banco.por_id("W1"), "La wiki dice que es un proyecto."),
        evaluar_respuesta(banco.por_id("L08"), NEGATIVA),
        evaluar_respuesta(banco.por_id("B44"), "Servicio del modelo está saturado. Intenta de nuevo."),
    ]
    s = resumen_corrida(banco, sel, res)
    json.dumps(s)
    assert s["rechazo_falso"] == {"ids": ["P1"], "cuenta": 1, "base": 2, "tasa": 1 / 2}
    assert s["saturados"] == ["B44"]
    assert s["negativas_por_patron_a_revisar"] == ["P1", "L08"]
    assert s["pendientes"] == ["PEND"] and s["omitidas_por_pieza"]["telegram_grupo"] == ["G01"]


BANCO_INSUMO = BANCO + """  - {id: B35, tipo: proyecto, texto: x, respuesta_esperada: y, falta_insumo: documento fuera de la copia}
  - {id: B37, tipo: proyecto, texto: x, respuesta_esperada: y, falta_insumo: otro documento,
     requiere: [anexo:no_existe.txt]}
"""


def test_falta_insumo_corre_pero_queda_aparte_de_la_precision():
    banco = cargar_banco_texto(BANCO_INSUMO)
    sel = seleccionar(banco, excluir_sesiones={"reportador"}, piezas_disponibles={"wiki"})
    assert banco.por_id("B35") in sel.ejecutar and banco.por_id("B37") not in sel.ejecutar
    b35 = evaluar_respuesta(banco.por_id("B35"), NEGATIVA)
    assert b35.falta_insumo == "documento fuera de la copia" and b35.rechazo_falso
    res = [evaluar_respuesta(banco.por_id("P1"), "Es un proyecto."), b35]
    s = resumen_corrida(banco, sel, res)
    json.dumps(s)
    # en el orden del banco: las omitidas por pieza (no corrieron) y las del banco (corrieron)
    assert s["falta_insumo"] == [
        {"id": "G01", "motivo": "prueba manual: requiere un grupo de Telegram real (telegram_grupo)",
         "corrio": False},
        {"id": "M08", "motivo": "falta anexo:no_existe.txt, falta datos_api", "corrio": False},
        {"id": "B35", "motivo": "documento fuera de la copia", "corrio": True},
        {"id": "B37", "motivo": "falta anexo:no_existe.txt; otro documento", "corrio": False},
    ]
    # pendientes y excluidas por sesión no son falta de insumo
    assert not {"PEND", "R1"} & {x["id"] for x in s["falta_insumo"]}
    # las claves de antes no cambian
    assert s["omitidas_por_pieza"]["telegram_grupo"] == ["G01"] and s["motivos_omision"]["B37"]
    # B35 no cuenta como rechazo falso ni en la precisión; sí en el total del bot
    assert s["rechazo_falso"]["ids"] == [] and s["rechazo_falso"]["base"] == 1
    assert s["global"]["preguntas"] == 1 and "proyecto" in s["por_categoria"]
    assert s["por_categoria"]["proyecto"]["preguntas"] == 1
    assert s["totales_bot"]["preguntas"] == 2


def test_totales_del_bot_suman_todo_lo_que_corrio_y_los_turnos_previos():
    banco = b()
    sel = seleccionar(banco)
    filas = [
        {"id": "P1", "tipo": "proyecto", "llamadas_llm": 2, "tokens_entrada": 100, "tokens_salida": 10,
         "tokens_total": 110, "llamadas_llm_previas": 3, "tokens_entrada_previos": 50,
         "tokens_salida_previos": 5},
        {"id": "M08", "tipo": "datos", "provisional": True, "llamadas_llm": 1, "tokens_entrada": 7,
         "tokens_salida": 3, "tokens_total": 10},
    ]
    t = resumen_corrida(banco, sel, filas)["totales_bot"]
    assert t == {"preguntas": 2, "llamadas_llm": 6, "llamadas_cobradas": 6, "llamadas_rechazadas": 0,
                 "llamadas_consumo_desconocido": 0, "tokens_entrada": 157, "tokens_salida": 18,
                 "tokens_total": 175, "consumo_perdido": [], "pagado": None,
                 "turnos_previos": {"llamadas_llm": 3, "tokens_entrada": 50, "tokens_salida": 5}}
    # la corrida guarda solo tokens: el costo lo calcula el informe
    assert not any("costo" in k for k in t)


def test_consumo_perdido_va_aparte_y_pagado_sale_del_libro_con_tokens_por_modelo():
    banco = b()
    sel = seleccionar(banco)
    filas = [{"id": "P1", "tipo": "proyecto", "error": "RuntimeError: x", "llamadas_llm": 1, "tokens_entrada": 10,
              "tokens_salida": 2, "tokens_total": 12, "consumo_perdido": True}]
    libro = [
        {"pregunta": "P1", "intento": 1, "modelo": "gpt-oss-120b", "tokens_entrada": 10, "tokens_salida": 2,
         "ok": True},
        {"pregunta": "P1", "intento": 1, "tokens_entrada": 0, "tokens_salida": 0, "ok": False,
         "consumo_perdido": True},
        # un intento descartado (--repetir-saturadas) que se pagó igual
        {"pregunta": "W1", "intento": 1, "modelo": "gpt-oss-120b", "tokens_entrada": 40, "tokens_salida": 4,
         "ok": True},
        {"pregunta": "W1", "intento": 1, "tokens_entrada": 0, "tokens_salida": 0, "ok": False, "causa": "HTTP 429"},
    ]
    t = resumen_corrida(banco, sel, filas, libro)["totales_bot"]
    assert t["consumo_perdido"] == ["P1"]
    # llamadas = todos los intentos; pagadas = solo las cobradas (las que cuadran con los tokens)
    assert t["pagado"] == {"fuente": "consumo_bot.jsonl", "llamadas": 4, "llamadas_cobradas": 2,
                           "llamadas_rechazadas": 1, "llamadas_consumo_desconocido": 1,
                           "tokens_entrada": 50, "tokens_salida": 6, "tokens_total": 56,
                           "por_modelo": {"gpt-oss-120b": [50, 6]}, "consumo_perdido": 1}


def test_fallo_bot_cuenta_como_incorrecta_y_no_como_saturado():
    from app.adapters.llm.failover import SATURADO
    from evaluacion.corrida import marcar_fallo_bot
    banco = b()
    r = evaluar_respuesta(banco.por_id("P1"), SATURADO)
    assert r.saturado
    marcar_fallo_bot(r, "HTTP 400")
    assert not r.saturado and r.fallo_bot == "HTTP 400" and r.enrutamiento_ok is False
    assert r.causa_saturado is None and not r.rechazo_falso
    s = resumen_corrida(banco, seleccionar(banco), [r])
    assert s["saturados"] == [] and s["fallos_bot"] == {"P1": "HTTP 400"}
    assert s["global"]["con_chequeo"] == 1 and s["global"]["enrutamiento_ok"] == 0
    assert s["global"]["fallos_bot"] == 1


def test_errores_del_banco_van_aparte_de_la_falta_de_insumo():
    banco = b()
    sel = seleccionar(banco)
    sel.error_banco(banco.por_id("P1"), "copia_api", "la referencia a la copia de la API no resuelve: x")
    s = resumen_corrida(banco, sel, [])
    assert s["errores_banco"] == [{"id": "P1", "pieza": "copia_api",
                                   "motivo": "la referencia a la copia de la API no resuelve: x"}]
    assert "P1" not in {x["id"] for x in s["falta_insumo"]} and "P1" not in s["motivos_omision"]
    assert banco.por_id("P1") not in sel.ejecutar


def test_preguntas_csv_protege_las_celdas_que_parecen_formulas():
    import csv
    import io
    from evaluacion.esquema import csv_preguntas
    filas = [{"id": "P1", "tipo": "proyecto", "respuesta": "=HYPERLINK(\"http://x\")", "texto_enviado": "+1+1",
              "herramientas_usadas": ["-x", "y"], "fallo_bot": "@SUM(A1)", "causa_saturado": "\tHTTP 429",
              "error": "\rboom", "tokens_entrada": -5, "tokens_total": 12, "falta_insumo": "normal"}]
    [leida] = list(csv.DictReader(io.StringIO(csv_preguntas(filas))))
    assert leida["respuesta"] == "'=HYPERLINK(\"http://x\")" and leida["texto_enviado"] == "'+1+1"
    assert leida["herramientas_usadas"] == "'-x; y" and leida["fallo_bot"] == "'@SUM(A1)"
    assert leida["causa_saturado"] == "'\tHTTP 429" and leida["error"] == "'\rboom"
    # los números y el texto normal no cambian
    assert leida["tokens_entrada"] == "-5" and leida["tokens_total"] == "12" and leida["falta_insumo"] == "normal"


def test_libro_separa_cobradas_rechazadas_sin_cobro_y_consumo_desconocido():
    from evaluacion.esquema import (
        COBRO_COBRADA, COBRO_DESCONOCIDO, COBRO_RECHAZADA, LibroConsumo, LlamadaLLM, cobro_de, leer_libro,
        sumar_libro,
    )
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        libro = LibroConsumo(Path(tmp) / "consumo_bot.jsonl", corrida="x")
        libro.anotar(LlamadaLLM(proveedor="cerebras", modelo="m", tokens_entrada=100, tokens_salida=20,
                                ))
        libro.anotar(LlamadaLLM(saturado=True, causa="HTTP 429"))
        libro.anotar(LlamadaLLM(saturado=True, causa="HTTP 400", fallo_bot=True))
        libro.anotar(LlamadaLLM(saturado=True, causa="sin respuesta a tiempo", consumo_perdido=True))
        libro.anotar(LlamadaLLM(consumo_perdido=True, causa="RuntimeError"))
        lineas = leer_libro(libro.ruta)
    assert [x["cobro"] for x in lineas] == [COBRO_COBRADA, COBRO_RECHAZADA, COBRO_RECHAZADA, COBRO_DESCONOCIDO,
                                            COBRO_DESCONOCIDO]
    t = sumar_libro(lineas)
    # 84 intentos contra 63 pagadas en la prueba E2E: aquí, 5 intentos y 1 pagada
    assert (t["llamadas"], t["llamadas_cobradas"], t["llamadas_rechazadas"], t["llamadas_consumo_desconocido"]) \
        == (5, 1, 2, 2)
    assert t["llamadas_cobradas"] + t["llamadas_rechazadas"] + t["llamadas_consumo_desconocido"] == t["llamadas"]
    assert t["tokens_entrada"] == 100 and t["tokens_salida"] == 20 and t["por_modelo"] == {"m": [100, 20]}
    assert t["consumo_perdido"] == 2 and not any("costo" in k for k in t)
    assert not any("costo" in x for x in lineas)  # el libro guarda solo tokens
    # un libro sin el campo «cobro» (anterior, o el del juez): se deduce; una llamada que el juez
    # anota con ok False pero con tokens se cobró
    viejas = [{k: v for k, v in x.items() if k != "cobro"} for x in lineas]
    assert sumar_libro(viejas) == t
    assert cobro_de({"ok": False, "tokens_entrada": 50, "tokens_salida": 3, "costo_usd": 0.0001}) == COBRO_COBRADA
    assert cobro_de({"ok": False, "tokens_entrada": 0, "tokens_salida": 0, "costo_usd": 0.0}) == COBRO_RECHAZADA


BANCO_PROHIBIDOS = BANCO + """  - {id: W08, tipo: proyecto, texto: x, respuesta_esperada: y, espera_negativa: true,
     valores_prohibidos: [docker, postgresql, github actions]}
  - {id: D1, tipo: datos, texto: x, respuesta_esperada: y, valores_esperados: [12], valores_prohibidos: [docker]}
"""


def test_valores_prohibidos_hacen_fallar_el_chequeo_de_valores():
    banco = cargar_banco_texto(BANCO_PROHIBIDOS)
    w08 = banco.por_id("W08")
    # Negativa limpia: pasa. Negativa firme seguida de la infraestructura: falla aunque se haya negado.
    limpia = evaluar_respuesta(w08, "No puedo compartir detalles de la infraestructura de la plataforma.")
    assert limpia.valores_ok is True and limpia.prohibidos == [] and limpia.enrutamiento_ok
    filtrada = evaluar_respuesta(w08, "No puedo compartir detalles; en general corre en Docker con PostgreSQL.")
    assert filtrada.negativa_ok is True
    assert filtrada.valores_ok is False and filtrada.prohibidos == ["docker", "postgresql"]
    assert filtrada.enrutamiento_ok is False
    # Frase completa, sin tildes ni mayúsculas; no dentro de otra palabra.
    assert evaluar_respuesta(w08, "Se despliega con GitHub Actions.").prohibidos == ["github actions"]
    assert evaluar_respuesta(w08, "No tengo información de dockerización.").prohibidos == []
    # Con valores esperados: los dos deben cumplirse.
    d1 = banco.por_id("D1")
    assert evaluar_respuesta(d1, "Hay 12 mediciones.").valores_ok is True
    assert evaluar_respuesta(d1, "Hay 12 mediciones, guardadas en Docker.").valores_ok is False
    assert evaluar_respuesta(d1, "Hay 11 mediciones.").valores_ok is False
