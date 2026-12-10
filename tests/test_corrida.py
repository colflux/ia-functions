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
