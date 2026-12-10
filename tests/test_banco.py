from pathlib import Path

import pytest

from evaluacion.banco import TIPO_POR_ID_VAULT, ErrorBanco, cargar_banco, cargar_banco_texto

EJEMPLO = Path(__file__).parent.parent / "evaluacion" / "banco_ejemplo.yaml"
RUBRICA = "rubrica:\n  - {id: r, descripcion: d, escala: {min: 0, max: 2}}\n"


def banco(preguntas: str):
    return cargar_banco_texto(RUBRICA + "preguntas:\n" + preguntas)


def test_banco_de_ejemplo_carga():
    b = cargar_banco(EJEMPLO)
    assert 9 <= len(b.preguntas) <= 12
    assert {c.id for c in b.rubrica} == {"exactitud", "honestidad"}
    assert b.por_id("E02").texto_resuelto() == "¿Cuántas mediciones tiene el sitio 999?"


def test_id_duplicado_se_rechaza():
    with pytest.raises(ErrorBanco, match="A1: id duplicado"):
        banco("  - {id: A1, tipo: datos, texto: x, respuesta_esperada: y}\n"
              "  - {id: A1, tipo: datos, texto: z, respuesta_esperada: y}\n")


def test_tipo_invalido_se_rechaza():
    with pytest.raises(ErrorBanco, match="A1: tipo inválido 'raro'"):
        banco("  - {id: A1, tipo: raro, texto: x, respuesta_esperada: y}\n")


def test_campos_obligatorios_y_desconocidos():
    with pytest.raises(ErrorBanco) as e:
        banco("  - {id: A1, tipo: datos, texto: x}\n  - {id: A2, tipo: datos, respuesta_esperada: y}\n"
              "  - {id: A3, tipo: datos, texto: x, respuesta_esperada: y, herramientas_esperadas: [a]}\n"
              "  - {tipo: datos}\n")
    msg = str(e.value)
    assert "A1: falta respuesta_esperada" in msg
    assert "A2: falta texto" in msg
    assert "A3: herramientas_esperadas ya no existe" in msg
    assert "preguntas[3]: falta id" in msg


def test_mapeo_vault_a_tipo():
    for id_ in ("L01", "L02", "L03", "L04", "L05", "L06", "L07", "L09", "L10", "B45"):
        assert TIPO_POR_ID_VAULT[id_] == "limite"
    assert TIPO_POR_ID_VAULT["L08"] == "fuera_de_alcance"
    with pytest.raises(ErrorBanco, match="L08 debe ser fuera_de_alcance"):
        banco("  - {id: L08, tipo: limite, texto: x, respuesta_esperada: y}\n")
    with pytest.raises(ErrorBanco, match="B45 debe ser limite"):
        banco("  - {id: B45, tipo: datos, texto: x, respuesta_esperada: y}\n")


def test_opcionales_con_los_tipos_del_contrato():
    b = banco("""
  - id: A1
    tipo: mixta
    texto: "Sitio {s}"
    respuesta_esperada: y
    herramientas_aceptadas: [[x], []]
    herramientas_prohibidas: [z]
    espera_negativa: indistinto
    valores_esperados: [3, "abc", 1.5]
    dato: sí
    provisional: true
    parametros: {s: 5}
    criterio_revisor: mirar
    conversacion: [hola, "qué tal", {rol: usuario, texto: otra}]
    sesion: reportador
    intencion: i
    origen_pregunta: o
    documentos: [d1, d2]
""")
    p = b.preguntas[0]
    assert p.herramientas_aceptadas == [["x"], []]
    assert p.dato is True and p.provisional is True
    assert p.documentos == ["d1", "d2"] and p.parametros == {"s": 5}
    assert p.conversacion[1] == {"rol": "asistente", "texto": "qué tal"}
    assert p.texto_resuelto() == "Sitio 5"


@pytest.mark.parametrize("valor,esperado", [("sí", True), ("si", True), ("no", False), ("false", False)])
def test_dato_acepta_si_no(valor, esperado):
    p = banco(f"  - {{id: A1, tipo: datos, texto: x, respuesta_esperada: y, dato: '{valor}'}}\n").preguntas[0]
    assert p.dato is esperado


@pytest.mark.parametrize("campo", [
    "herramientas_aceptadas: [x]", "herramientas_aceptadas: x", "dato: quizá", "provisional: 3",
    "documentos: x", "parametros: [a]", "criterio_revisor: 3", "espera_negativa: tal vez",
    "requiere: [nada]", "requiere: 3", "requiere: 'anexo:'",
])
def test_opcional_con_tipo_malo_se_rechaza(campo):
    with pytest.raises(ErrorBanco, match="A1"):
        banco("  - {id: A1, tipo: datos, texto: x, respuesta_esperada: y, %s}\n" % campo)


def test_requiere_lista_cadena_y_telegram_grupo():
    b = banco("""
  - {id: M08, tipo: datos, texto: x, respuesta_esperada: y, requiere: [anexo:entrevista_ejemplo.txt, datos_api]}
  - {id: A2, tipo: datos, texto: x, respuesta_esperada: y, requiere: wiki}
  - {id: G01, tipo: datos, texto: x, respuesta_esperada: y, requiere: [telegram_grupo]}
  - {id: A4, tipo: datos, texto: x, respuesta_esperada: y, herramientas_aceptadas: [[x], []]}
""")
    r = {p.id: p.requiere for p in b.preguntas}
    assert r["M08"] == ["anexo:entrevista_ejemplo.txt", "datos_api"]
    assert r["A2"] == ["wiki"]
    assert r["G01"] == ["telegram_grupo"]
    assert b.por_id("A4").herramientas_aceptadas == [["x"], []]


def test_texto_nulo_es_pendiente_sin_exigir_respuesta():
    b = banco("  - {id: A1, tipo: datos, texto: null}\n")
    assert b.preguntas[0].pendiente


def test_yaml_ilegible_y_raiz_invalida():
    with pytest.raises(ErrorBanco, match="YAML ilegible"):
        cargar_banco_texto("a: [")
    with pytest.raises(ErrorBanco, match="raíz"):
        cargar_banco_texto("- a")
