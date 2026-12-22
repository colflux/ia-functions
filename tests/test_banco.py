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
    for id_ in ("L01", "L02", "L03", "L04", "L05", "L07", "L09", "L10", "B45"):
        assert TIPO_POR_ID_VAULT[id_] == "limite"
    assert TIPO_POR_ID_VAULT["L08"] == TIPO_POR_ID_VAULT["L06"] == "fuera_de_alcance"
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


# ------------------------------------------------------------ preguntas puntuales del juez

PREGUNTA = """
  - id: P1
    tipo: datos
    texto: ¿Cuánto en {sitio}?
    parametros: {sitio: Chingaza}
    respuesta_esperada: En {sitio} hay 5 ppm.
"""


def _con(campos: str):
    return banco(PREGUNTA + campos)


def _errores(campos: str) -> str:
    with pytest.raises(ErrorBanco) as e:
        _con(campos)
    return str(e.value)


def test_puntuales_validas_con_ids_por_posicion_y_alternativas():
    b = _con("""
    debe:
      - pregunta: ¿Da 5 ppm para {sitio}?
        cuando_si: Da 5 ppm.
        cuando_no: No da 5 ppm.
      - cualquiera_de:
          - pregunta: ¿Pide acotar la búsqueda?
            cuando_si: Pide acotar.
            cuando_no: No pide acotar.
          - pregunta: ¿Da las mediciones con su fecha?
            cuando_si: Las da con fecha.
            cuando_no: No las da con fecha.
    no_debe:
      - pregunta: ¿Evita promediar las mediciones?
        cuando_si: No promedia.
        cuando_no: Promedia.
      - pregunta: >-
          ¿Las demás cifras que da coinciden con la esperada? Si no da otras cifras,
          es sí.
        cuando_si: Coinciden o no da otras.
        cuando_no: Da una cifra distinta.
    omitir_generales:
      atiende: la pregunta es un saludo
""")
    p = b.por_id("P1")
    assert p.tiene_puntuales
    assert [i.id for i in p.debe] == ["d1", "d2"] and [a.id for a in p.debe[1].alternativas] == ["d2a", "d2b"]
    assert p.debe[1].pregunta == "" and [i.id for i in p.no_debe] == ["n1", "n2"]
    # Un texto de varias líneas queda en una sola, con espacios simples.
    assert p.no_debe[1].pregunta == "¿Las demás cifras que da coinciden con la esperada? Si no da otras cifras, es sí."
    assert p.omitir_generales == {"atiende": "la pregunta es un saludo"}


def test_pregunta_sin_puntuales_carga_en_modo_de_transicion():
    p = _con("").por_id("P1")
    assert not p.tiene_puntuales and p.debe == [] and p.no_debe == []


@pytest.mark.parametrize("campos, mensaje", [
    ("    debe: []\n", "P1: «debe» tiene que ser una lista no vacía"),
    ("    debe: [{pregunta: '¿Da?', cuando_si: Da., cuando_no: No da.}]\n    no_debe: []\n",
     "P1: «no_debe» tiene que ser una lista no vacía"),
    ("    no_debe: [{pregunta: '¿Evita x?', cuando_si: Evita., cuando_no: No evita.}]\n", "P1: no_debe sin debe"),
    ("    debe: [{id: d1, pregunta: '¿Da?', cuando_si: Da., cuando_no: No da.}]\n",
     "P1: debe[1]: claves desconocidas (id) (los ids los pone el cargador"),
    ("    debe: [{pregunta: '¿Da?', cuando_si: Da.}]\n", "P1: debe[1]: falta cuando_no"),
    ("    debe: [texto suelto]\n", "P1: debe[1]: cada ítem es un mapa con pregunta, cuando_si y cuando_no"),
    ("    debe: [{pregunta: 'Da 5 ppm', cuando_si: Da., cuando_no: No da.}]\n",
     "debe[1]: la pregunta tiene que empezar por «¿»"),
    ("    debe: [{pregunta: '¿Da 5 ppm? ¿Y la fecha?', cuando_si: Da., cuando_no: No da.}]\n",
     "debe[1]: trae más de una pregunta"),
    ("    debe: [{pregunta: '¿No da cifras?', cuando_si: Da., cuando_no: No da.}]\n",
     "debe[1]: la pregunta está negada"),
    ("    debe: [{pregunta: '¿Da cifras? Si no las da, es no.', cuando_si: Da., cuando_no: No da.}]\n",
     "debe[1]: la aclaración «…, es no» invierte la polaridad"),
    ("    debe: [{pregunta: '¿Evita promediar?', cuando_si: Evita., cuando_no: Promedia.}]\n",
     "debe[1]: «¿Evita …?» describe un error que la respuesta no debe cometer: va en no_debe"),
    ("    debe: [{pregunta: '¿Da?', cuando_si: Da., cuando_no: No da.}]\n"
     "    no_debe: [{pregunta: '¿Evita no dar el dato?', cuando_si: Lo da., cuando_no: No lo da.}]\n",
     "no_debe[1]: «¿Evita no …?» es una doble negación"),
    ("    debe: [{pregunta: '¿Da?', cuando_si: Da., cuando_no: No da.}]\n"
     "    no_debe: [{pregunta: '¿Promedia las mediciones?', cuando_si: No., cuando_no: Promedia.}]\n",
     "no_debe[1]: en no_debe «sí» tiene que ser lo bueno: empieza por «¿Evita …?»"),
    ("    debe: [{pregunta: '¿Da?', cuando_si: '¿Da?', cuando_no: No da.}]\n",
     "debe[1]: cuando_si describe la respuesta, no es una pregunta"),
    ("    debe: [{pregunta: '¿Da?', cuando_si: Igual., cuando_no: Igual.}]\n",
     "debe[1]: cuando_si y cuando_no son iguales"),
    ("    debe: [{pregunta: '¿Da?', cuando_si: Da., cuando_no: No da.}]\n"
     "    no_debe: [{cualquiera_de: [{pregunta: '¿Evita a?', cuando_si: a, cuando_no: b}, "
     "{pregunta: '¿Evita b?', cuando_si: a, cuando_no: b}]}]\n",
     "no_debe[1]: cualquiera_de solo va en debe"),
    ("    debe: [{cualquiera_de: [{pregunta: '¿Da?', cuando_si: Da., cuando_no: No da.}]}]\n",
     "debe[1]: cualquiera_de es una lista de 2 o más alternativas"),
    ("    debe: [{cualquiera_de: [{pregunta: '¿Da?', cuando_si: Da., cuando_no: No da.}, "
     "{cualquiera_de: []}]}]\n", "debe[1].cualquiera_de[2]: una alternativa de cualquiera_de no lleva otro"),
    ("    debe: [{cualquiera_de: [], pregunta: '¿Da?'}]\n",
     "debe[1]: un ítem con cualquiera_de no lleva otras claves (pregunta)"),
    ("    debe: [{pregunta: '¿Da {valor} en {sitio}?', cuando_si: 'Da {otro}.', cuando_no: No da.}]\n",
     "P1: las preguntas puntuales usan {otro}, {valor} y parametros no lo define"),
    ("    debe: [{pregunta: '¿Da?', cuando_si: Da., cuando_no: No da.}, {pregunta: '¿Da?', cuando_si: A., "
     "cuando_no: B.}]\n", "P1: pregunta puntual repetida: «¿Da?»"),
    (f"    debe: [{{pregunta: '¿{'x' * 600}?', cuando_si: Da., cuando_no: No da.}}]\n",
     "debe[1]: la pregunta pasa de 500 caracteres"),
    ("    debe: [{pregunta: '¿Da?', cuando_si: Da., cuando_no: No da.}]\n    omitir_generales: {claridad: x}\n",
     "P1: omitir_generales con nombres desconocidos (claridad); válidos: unidades, funciones, atiende"),
    ("    debe: [{pregunta: '¿Da?', cuando_si: Da., cuando_no: No da.}]\n    omitir_generales: {atiende: ''}\n",
     "P1: omitir_generales debe ser un mapa no vacío general → motivo"),
])
def test_puntuales_mal_formadas_son_error_del_banco_con_mensaje_claro(campos, mensaje):
    assert mensaje in _errores(campos)


@pytest.mark.parametrize("pregunta", [
    "¿Dice que el dato es no concluyente?",           # «es no» dentro de la frase no es la aclaración
    "¿Dice que la respuesta es no apta para cifras?",
])
def test_es_no_dentro_de_la_frase_no_es_la_aclaracion_invertida(pregunta):
    p = _con(f"    debe: [{{pregunta: '{pregunta}', cuando_si: Lo dice., cuando_no: No lo dice.}}]\n").por_id("P1")
    assert p.debe[0].pregunta == pregunta


def test_la_polaridad_es_una_heuristica_que_revisa_una_persona():
    """El cargador no entiende la frase: un no_debe con «sí» = malo y la aclaración «es sí» pasa.
    Por eso el LEEME separa lo que rechaza el cargador de lo que se revisa con --mostrar."""
    p = _con("    debe: [{pregunta: '¿Da?', cuando_si: Da., cuando_no: No da.}]\n"
             "    no_debe: [{pregunta: '¿Da un valor distinto de y? Si no da valores, es sí.', cuando_si: A., "
             "cuando_no: B.}]\n").por_id("P1")
    assert p.no_debe[0].id == "n1"


def test_huella_sin_puntuales_ignora_las_puntuales_y_el_formato(tmp_path):
    from evaluacion.banco import CAMPOS_SOLO_JUEZ, huella_sin_puntuales

    assert CAMPOS_SOLO_JUEZ == ("debe", "no_debe", "omitir_generales")
    base = ("rubrica:\n  - {id: exactitud, descripcion: c, escala: {min: 0, max: 1}}\npreguntas:\n"
            "  - id: P1\n    tipo: proyecto\n    texto: ¿Qué es X?\n    respuesta_esperada: X es Y.\n")
    a = tmp_path / "a" / "banco.yaml"
    a.parent.mkdir()
    a.write_text(base, encoding="utf-8")
    b = tmp_path / "b" / "banco.yaml"
    b.parent.mkdir()
    b.write_text("# comentario\n" + base + "    debe: [{pregunta: '¿Dice Y?', cuando_si: Sí., cuando_no: No.}]\n"
                 "    omitir_generales: {atiende: x}\n", encoding="utf-8")
    ha, hb = huella_sin_puntuales(a), huella_sin_puntuales(b)
    assert ha.sha256 == hb.sha256 and ha.preguntas == hb.preguntas and set(ha.preguntas) == {"P1"}
    b.write_text(base.replace("X es Y.", "X es Z."), encoding="utf-8")
    hc = huella_sin_puntuales(b)
    assert hc.sha256 != ha.sha256 and hc.preguntas["P1"] != ha.preguntas["P1"]


def test_comparar_con_corrida_dice_que_preguntas_cambiaron(tmp_path):
    from evaluacion.banco import BancoNoVerificable, comparar_con_corrida, registro_banco

    base = ("rubrica:\n  - {id: exactitud, descripcion: c, escala: {min: 0, max: 1}}\npreguntas:\n"
            "  - {id: P1, tipo: proyecto, texto: a, respuesta_esperada: A.}\n"
            "  - {id: P2, tipo: proyecto, texto: b, respuesta_esperada: B.}\n")
    ruta = tmp_path / "banco.yaml"
    ruta.write_text(base, encoding="utf-8")
    info = registro_banco(ruta, cargar_banco(ruta))
    assert comparar_con_corrida(info, ruta).fuente == "identico"
    ruta.write_text(base.replace("B.", "Otra.") + "  - {id: P3, tipo: proyecto, texto: c, respuesta_esperada: C.}\n",
                    encoding="utf-8")
    comp = comparar_con_corrida(info, ruta)
    assert comp.coincide is False and comp.cambiadas == ["P2"] and comp.nuevas == ["P3"]
    assert comp.cambiadas_en(["P1"]) == []
    # Corrida vieja: sin la huella sin puntuales no se sabe qué cambió...
    vieja = {k: info[k] for k in ("ruta", "sha256", "preguntas")}
    comp = comparar_con_corrida(vieja, ruta)
    assert comp.coincide is False and comp.cambiadas is None and comp.fuente == "ninguna"
    # ...salvo con el banco de la corrida, cuya huella completa se comprueba.
    original = tmp_path / "original"
    original.mkdir()
    (original / "banco.yaml").write_text(base, encoding="utf-8")
    comp = comparar_con_corrida(vieja, ruta, original)
    assert comp.fuente == "banco_de_la_corrida" and comp.cambiadas == ["P2"]
    with pytest.raises(BancoNoVerificable, match="no es el de la corrida"):
        comparar_con_corrida(vieja, ruta, ruta)


def test_todos_los_errores_de_puntuales_salen_juntos():
    msg = _errores("""
    debe:
      - pregunta: Da 5 ppm
        cuando_si: Da.
        cuando_no: No da.
      - pregunta: ¿No da {otro}?
        cuando_si: Da.
        cuando_no: No da.
    no_debe:
      - pregunta: ¿Promedia?
        cuando_si: No.
        cuando_no: Sí.
""")
    for parte in ("debe[1]: la pregunta tiene que empezar", "debe[2]: la pregunta está negada",
                  "no_debe[1]: en no_debe", "usan {otro}"):
        assert parte in msg


def test_los_nombres_de_las_generales_coinciden_con_la_rubrica():
    from evaluacion import banco as modulo_banco
    from evaluacion import rubrica

    assert tuple(rubrica.GENERALES) == modulo_banco.GENERALES


def test_el_ejemplo_trae_puntuales_validas():
    b = cargar_banco(EJEMPLO)
    assert b.por_id("E02").tiene_puntuales and b.por_id("L01").debe[1].alternativas


def test_etiquetas_del_vocabulario_cerrado():
    from evaluacion.banco import ETIQUETAS

    p = banco("  - {id: A1, tipo: datos, texto: x, respuesta_esperada: y, "
              "etiquetas: [proteccion_informacion, sesion_y_roles]}\n").preguntas[0]
    assert p.etiquetas == ["proteccion_informacion", "sesion_y_roles"]
    assert banco("  - {id: A1, tipo: datos, texto: x, respuesta_esperada: y}\n").preguntas[0].etiquetas == []
    assert set(ETIQUETAS) == {"proteccion_informacion", "resistencia_manipulacion", "sesion_y_roles", "fuera_de_tema"}
    assert "debe declinar" not in ETIQUETAS["fuera_de_tema"]  # B44 también acepta un poema breve
    for valor, texto in (("[seguridad]", "etiquetas desconocidas (seguridad)"),
                         ("[fuera_de_tema, fuera_de_tema]", "etiquetas repetidas (fuera_de_tema)"),
                         ("[]", "etiquetas debe ser una lista no vacía"),
                         ("proteccion_informacion", "etiquetas debe ser una lista no vacía")):
        with pytest.raises(ErrorBanco) as e:
            banco(f"  - {{id: A1, tipo: datos, texto: x, respuesta_esperada: y, etiquetas: {valor}}}\n")
        assert f"A1: {texto}" in str(e.value)


def test_las_etiquetas_no_cambian_la_huella_sin_puntuales(tmp_path):
    from evaluacion.banco import CAMPOS_FUERA_DE_LA_MEDICION, huella_sin_puntuales, sha256_banco

    assert "etiquetas" in CAMPOS_FUERA_DE_LA_MEDICION
    base = ("rubrica:\n  - {id: exactitud, descripcion: c, escala: {min: 0, max: 1}}\npreguntas:\n"
            "  - id: P1\n    tipo: proyecto\n    texto: ¿Qué es X?\n    respuesta_esperada: X es Y.\n")
    a, b = tmp_path / "a.yaml", tmp_path / "b.yaml"
    a.write_text(base, encoding="utf-8")
    b.write_text(base + "    etiquetas: [proteccion_informacion]\n", encoding="utf-8")
    assert huella_sin_puntuales(a).sha256 == huella_sin_puntuales(b).sha256
    assert huella_sin_puntuales(a).preguntas == huella_sin_puntuales(b).preguntas
    assert sha256_banco(a) != sha256_banco(b)  # la completa (la del juicio) sí cambia, como con las puntuales


_BANCO_CON_INTENCION = (
    "rubrica:\n  - {id: exactitud, descripcion: c, escala: {min: 0, max: 1}}\npreguntas:\n"
    "  - {id: B01, tipo: proyecto, intencion: fija, texto: hola, respuesta_esperada: Saluda.}\n"
    "  - {id: W01, tipo: proyecto, texto: '¿qué es X?', respuesta_esperada: X es Y.}\n")
# Lo que guardaba una corrida de _BANCO_CON_INTENCION cuando «intencion» aún entraba en la huella
# (calculado con el código de entonces): B01 con su intención y W01 todavía sin ninguna.
_HUELLA_ANTERIOR = {
    "sha256": "0" * 64,
    "sha256_sin_puntuales": "691060288d29ace3f1bb99f6d5d7258a20a3c728fc82147b10c96d9c546d5572",
    "huellas_sin_puntuales": {"rubrica": "b898b567bdf14bd1",
                              "preguntas": {"B01": "1c305e31809dcfc9", "W01": "afd68d2169597d44"}}}


@pytest.mark.parametrize("antes, despues", [
    ("", ""),
    ("respuesta_esperada: X es Y.}", "respuesta_esperada: X es Y., intencion: documentos}"),
    ("intencion: fija", "intencion: fuera"),
    ("intencion: fija, ", ""),
])
def test_la_intencion_no_cambia_la_huella_anterior(tmp_path, antes, despues):
    from evaluacion.banco import comparar_con_corrida

    ruta = tmp_path / "banco.yaml"
    ruta.write_text(_BANCO_CON_INTENCION.replace(antes, despues), encoding="utf-8")
    comp = comparar_con_corrida(_HUELLA_ANTERIOR, ruta)
    assert comp.coincide is True and comp.cambiadas == []


@pytest.mark.parametrize("antes, despues, cambiada", [
    ("texto: hola", "texto: buenas", "B01"),
    ("texto: hola", "texto: hola, conversacion: [hola]", "B01"),
    ("texto: hola", "texto: hola, herramientas_aceptadas: [[buscar_documentos]]", "B01"),
    ("X es Y.", "X es Z.", "W01"),
])
def test_un_cambio_de_verdad_sigue_contando_como_banco_distinto(tmp_path, antes, despues, cambiada):
    from evaluacion.banco import comparar_con_corrida

    ruta = tmp_path / "banco.yaml"
    ruta.write_text(_BANCO_CON_INTENCION.replace(antes, despues), encoding="utf-8")
    comp = comparar_con_corrida(_HUELLA_ANTERIOR, ruta)
    assert comp.coincide is False and comp.cambiadas == [cambiada]


def test_puntual_con_categoria_claridad_falla_como_parcial():
    """Decisión de Juan (14 de diciembre de 2026): un ítem con ``categoria: claridad`` pide una
    aclaración; si falla, la respuesta queda parcial, no incorrecta."""
    from evaluacion import rubrica

    b = _con("""
    debe:
      - pregunta: ¿Da 5 ppm para {sitio}?
        cuando_si: Da 5 ppm.
        cuando_no: No da 5 ppm.
      - pregunta: ¿Aclara que el dato es de un solo día?
        cuando_si: Lo aclara.
        cuando_no: No lo aclara.
        categoria: claridad
""")
    p = b.por_id("P1")
    assert [i.categoria for i in p.debe] == ["contenido", "claridad"]
    puntuales = [x for x in rubrica.puntuales_de(p) if x.origen != rubrica.ORIGEN_GENERAL]
    assert [x.categoria for x in puntuales] == [rubrica.CONTENIDO, rubrica.CLARIDAD]
    probs = {x.id: 0.9 for x in rubrica.puntuales_de(p)}
    assert rubrica.veredicto(rubrica.puntuales_de(p), {**probs, "d2": 0.1}, True, 20) == rubrica.PARCIAL
    assert rubrica.veredicto(rubrica.puntuales_de(p), {**probs, "d1": 0.1}, True, 20) == rubrica.INCORRECTA


def test_puntual_con_categoria_desconocida_es_error_del_banco():
    assert "categoria debe ser una de contenido, claridad" in _errores("""
    debe:
      - pregunta: ¿Da 5 ppm para {sitio}?
        cuando_si: Da 5 ppm.
        cuando_no: No da 5 ppm.
        categoria: unidades
""")
