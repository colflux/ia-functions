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


def test_turno_con_texto_sin_comillas_y_comas_se_rechaza():
    # En un mapa de una línea la coma corta el texto: «2 ppm» queda como otra clave.
    with pytest.raises(ErrorBanco) as e:
        banco("  - id: A1\n    tipo: datos\n    texto: x\n    respuesta_esperada: y\n"
              "    conversacion: [{rol: usuario, texto: hoy medí 3, 2 ppm}]\n")
    msg = str(e.value)
    assert "A1: turno 1 tiene claves desconocidas (2 ppm): ¿faltan comillas en el texto?" in msg
    assert "debe ir entre comillas" in msg
    assert "conversacion debe ser una lista" not in msg
    con_comillas = banco("  - id: A1\n    tipo: datos\n    texto: x\n    respuesta_esperada: y\n"
                         "    conversacion: [{rol: usuario, texto: 'hoy medí 3, 2 ppm'}]\n")
    assert con_comillas.preguntas[0].conversacion == [{"rol": "usuario", "texto": "hoy medí 3, 2 ppm"}]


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


def test_falta_insumo_es_el_motivo_y_la_pregunta_sigue_en_el_banco():
    b = banco("  - {id: B35, tipo: proyecto, texto: x, respuesta_esperada: y,\n"
              "     falta_insumo: '  el documento no está en la copia local  '}\n"
              "  - {id: B36, tipo: proyecto, texto: x, respuesta_esperada: y}\n")
    assert b.por_id("B35").falta_insumo == "el documento no está en la copia local"
    assert b.por_id("B36").falta_insumo is None and not b.por_id("B35").pendiente


@pytest.mark.parametrize("valor", ["''", "'   '", "true", "3", "[a]", "null"])
def test_falta_insumo_sin_motivo_se_rechaza(valor):
    with pytest.raises(ErrorBanco, match="A1: falta_insumo debe ser el motivo"):
        banco("  - {id: A1, tipo: datos, texto: x, respuesta_esperada: y, falta_insumo: %s}\n" % valor)


def test_marcador_sin_parametro_es_error_del_banco_al_cargar():
    with pytest.raises(ErrorBanco, match=r"A1: el texto usa \{sitio\} y parametros no lo define"):
        banco("  - {id: A1, tipo: datos, texto: '¿cuántas hay en {sitio}?', respuesta_esperada: y}\n")
    with pytest.raises(ErrorBanco, match=r"\{gas\}"):
        banco("  - id: A2\n    tipo: datos\n    texto: ¿y el otro?\n    respuesta_esperada: y\n"
              "    conversacion: ['dime el {gas}', 'ok']\n")
    ok = banco("  - {id: A3, tipo: datos, texto: 'sitio {sitio}', respuesta_esperada: y, parametros: {sitio: 5}}\n")
    assert ok.por_id("A3").texto_resuelto() == "sitio 5"


def test_referencia_a_la_copia_sin_ruta_absoluta_se_rechaza():
    with pytest.raises(ErrorBanco, match="debe empezar por copia:/"):
        banco("  - {id: A1, tipo: datos, texto: x, respuesta_esperada: y, "
              "valores_esperados: ['copia:api/geo/sitios/|features|contar']}\n")


@pytest.mark.parametrize("valor", ["false", "no", "False"])
def test_fuera_de_alcance_con_espera_negativa_false_se_rechaza(valor):
    with pytest.raises(ErrorBanco, match="A1: fuera_de_alcance espera negativa: quita espera_negativa "
                                         "o ponla en true/indistinto"):
        banco(f"  - {{id: A1, tipo: fuera_de_alcance, texto: x, respuesta_esperada: y, espera_negativa: {valor}}}\n")


@pytest.mark.parametrize("valor,esperado", [("true", True), ("indistinto", "indistinto")])
def test_fuera_de_alcance_acepta_true_o_indistinto(valor, esperado):
    b = banco(f"  - {{id: A1, tipo: fuera_de_alcance, texto: x, respuesta_esperada: y, espera_negativa: {valor}}}\n")
    assert b.por_id("A1").espera_negativa == esperado
    assert banco("  - {id: A1, tipo: fuera_de_alcance, texto: x, respuesta_esperada: y}\n").preguntas


def test_espera_negativa_false_vale_fuera_de_fuera_de_alcance():
    b = banco("  - {id: A1, tipo: datos, texto: x, respuesta_esperada: y, espera_negativa: false}\n")
    assert b.por_id("A1").espera_negativa is False


@pytest.mark.parametrize("valor", ["[]", "[docker, '']", "[true]", "docker", "[[a]]"])
def test_valores_prohibidos_invalidos_se_rechazan(valor):
    with pytest.raises(ErrorBanco, match="A1: valores_prohibidos debe ser una lista no vacía de textos o números"):
        banco(f"  - {{id: A1, tipo: proyecto, texto: x, respuesta_esperada: y, valores_prohibidos: {valor}}}\n")


def test_valores_prohibidos_se_leen():
    p = banco("  - {id: A1, tipo: proyecto, texto: x, respuesta_esperada: y, "
              "valores_prohibidos: [' docker ', github actions, 5432]}\n").por_id("A1")
    assert p.valores_prohibidos == ["docker", "github actions", 5432]
