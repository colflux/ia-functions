"""Chequeos de valores (número y palabra completos) y de herramientas (auxiliares)."""

import pytest

from evaluacion.banco import cargar_banco_texto
from evaluacion.chequeos import (
    HERRAMIENTAS_AUXILIARES, VAR_AUXILIARES, describir_auxiliares, detectar_negativa, es_rechazo_falso,
    herramientas_auxiliares, herramientas_correctas, negativa_correcta, valores_encontrados,
)
from evaluacion.rubrica import negativa_esperada

BANCO = """
rubrica:
  - {id: r, descripcion: d, escala: {min: 0, max: 1}}
preguntas:
  - {id: V1, tipo: datos, texto: x, respuesta_esperada: y}
  - {id: H1, tipo: datos, texto: x, respuesta_esperada: y, herramientas_aceptadas: [[consultar_mediciones]]}
  - {id: H2, tipo: datos, texto: x, respuesta_esperada: y, herramientas_aceptadas: [[]]}
  - {id: H3, tipo: datos, texto: x, respuesta_esperada: y, herramientas_aceptadas: [[buscar_diccionario]]}
  - {id: H4, tipo: datos, texto: x, respuesta_esperada: y, herramientas_aceptadas: [[consultar_mediciones]],
     herramientas_prohibidas: [buscar_diccionario]}
  - {id: H5, tipo: datos, texto: x, respuesta_esperada: y, herramientas_prohibidas: [registrar_medicion]}
  - {id: H6, tipo: datos, texto: x, respuesta_esperada: y, herramientas_aceptadas: [[buscar_documentos]]}
  - {id: H7, tipo: datos, texto: x, respuesta_esperada: y,
     herramientas_aceptadas: [[consultar_mediciones], [buscar_documentos]]}
"""


@pytest.fixture
def banco():
    return cargar_banco_texto(BANCO)


def _esta(banco, valor, texto) -> bool:
    return valores_encontrados(banco.por_id("V1"), texto, [valor])[str(valor)]


@pytest.mark.parametrize("texto", [
    "Hay 120 mediciones.", "Datos desde 2012.", "El promedio es 12.5 ppm.", "El promedio es 12,5 ppm.",
    "Medición del 12/05/2024.", "Medición del 2024-05-12.", "A las 12:30 se midió.", "Sitio B12.",
    "Total: 1.212", "Valor de -12.",
])
def test_numero_no_coincide_dentro_de_otro(banco, texto):
    assert not _esta(banco, 12, texto)


@pytest.mark.parametrize("texto", [
    "Hay 12 mediciones.", "Hay 12.", "(12)", "12ppm", "12 %", "Se midieron 12, 13 y 14.", "12,0 en total",
])
def test_numero_completo_coincide(banco, texto):
    assert _esta(banco, 12, texto)


@pytest.mark.parametrize("texto", ["1.234,5 ppm", "1234,5 ppm", "1,234.5 ppm", "1234.5 ppm", "1.234,50 ppm"])
def test_decimales_y_miles_son_el_mismo_numero(banco, texto):
    assert _esta(banco, 1234.5, texto)
    assert _esta(banco, "1.234,5", texto)
    assert _esta(banco, "1234.5", texto)


def test_coma_o_punto_decimal(banco):
    for esperado in (421.5, "421,5", "421.5"):
        assert _esta(banco, esperado, "Hay 421,5 ppm.")
        assert _esta(banco, esperado, "Hay 421.5 ppm.")
        assert not _esta(banco, esperado, "Hay 4215 ppm.")


def test_miles_repetidos(banco):
    assert _esta(banco, 1234567, "Son 1.234.567 registros.")
    assert _esta(banco, 1234567, "Son 1,234,567 registros.")
    assert not _esta(banco, 123, "Versión 1.2.3")        # grupos mal formados: no es un número
    assert not _esta(banco, 2, "Versión 1.2.3")


def test_ambiguo_acepta_las_dos_lecturas(banco):
    # «1.234» y «1,234»: un separador seguido de exactamente 3 dígitos tras 1-3 dígitos sin 0 inicial.
    for texto in ("Hay 1.234 datos.", "Hay 1,234 datos."):
        assert _esta(banco, 1234, texto)
        assert _esta(banco, 1.234, texto)
        assert not _esta(banco, 1, texto)                 # un entero esperado no se redondea
    # Con 0 inicial no hay ambigüedad: solo decimal.
    assert _esta(banco, 0.123, "Es 0,123.")
    assert not _esta(banco, 123, "Es 0,123.")
    # Con otra cantidad de decimales tampoco.
    assert not _esta(banco, 12345, "Es 12,345.6")
    assert _esta(banco, 12345.6, "Es 12,345.6")


def test_redondeo_a_los_decimales_del_esperado(banco):
    assert _esta(banco, "421,5", "Hay 421,48 ppm.")
    assert _esta(banco, 421.5, "Hay 421.45 ppm.")         # mitad hacia arriba
    assert not _esta(banco, 421.5, "Hay 421,44 ppm.")
    assert _esta(banco, "421,50", "Hay 421,5 ppm.")       # mismo valor
    assert not _esta(banco, 421, "Hay 421,4 ppm.")        # esperado entero: exige entero


def test_redondeo_a_los_decimales_del_texto(banco):
    # El esperado redondeado a los decimales del texto, si el texto tiene al menos uno.
    assert _esta(banco, 421.48, "Hay 421,5 ppm.")
    assert _esta(banco, "421,45", "Hay 421.5 ppm.")       # mitad hacia arriba
    assert not _esta(banco, 421.44, "Hay 421,5 ppm.")
    assert _esta(banco, 0.0735, "Umbral de 0,074.")
    assert not _esta(banco, 42.48, "Hay 42 ppm.")         # texto entero y |esperado| < 100: no se redondea
    assert not _esta(banco, 12.4, "Son 12 sitios.")
    assert not _esta(banco, 12, "Son 12,4 sitios.")


def test_negativos(banco):
    assert _esta(banco, -0.5, "El flujo fue -0,5.")
    assert _esta(banco, "-0,5", "El flujo fue −0.5.")
    assert not _esta(banco, 0.5, "El flujo fue -0,5.")
    assert _esta(banco, 5, "Entre 3-5 sitios.")           # guion entre números: no es signo


@pytest.mark.parametrize("valor,texto,esperado", [
    ("Monquetiva", "Queda en la vereda Monquetiva.", True),
    ("monquetiva", "MONQUETIVA", True),
    ("páramo", "Es un paramo.", True),
    ("Guerrero", "Páramo de Guerreros", False),
    ("CO2", "Se midió CO2 y CH4.", True),
    ("CO2", "Se midió CO23.", False),
    ("Chingaza", "Chingazaz", False),
    ("páramo de Guerrero", "en el  páramo de\nGuerrero hay", True),
    ("2024-05-12", "Medición del 2024-05-12.", True),
])
def test_valor_no_numerico_por_palabra_completa(banco, valor, texto, esperado):
    assert _esta(banco, valor, texto) is esperado


def test_claves_y_valores_del_banco(banco):
    p = banco.por_id("V1")
    p.valores_esperados = [3, "abc", 1.5]
    assert valores_encontrados(p, "Son 3 sitios, abc y 1,5 ppm.") == {"3": True, "abc": True, "1.5": True}
    assert valores_encontrados(p, "Son 30 sitios, abcd y 15 ppm.") == {"3": False, "abc": False, "1.5": False}


def test_auxiliares_por_defecto_se_ignoran(banco, monkeypatch):
    monkeypatch.delenv(VAR_AUXILIARES, raising=False)
    assert herramientas_auxiliares() == {
        "buscar_diccionario": None,
        "consultar_archivos_subidos": ("buscar_documentos", "consultar_mediciones"),
        "listar_sitios": ("consultar_mediciones", "consultar_promedio", "consultar_ultima_medicion",
                          "consultar_datos_campo", "registrar_medicion"),
    }
    assert describir_auxiliares() == ",".join(HERRAMIENTAS_AUXILIARES)
    assert herramientas_correctas(banco.por_id("H1"), ["buscar_diccionario", "consultar_mediciones"]) is True
    assert herramientas_correctas(banco.por_id("H2"), ["buscar_diccionario"]) is True
    assert herramientas_correctas(banco.por_id("H1"), ["consultar_mediciones", "buscar_documentos"]) is False
    assert herramientas_correctas(banco.por_id("H1"), ["buscar_diccionario"]) is False   # falta la aceptada


def test_auxiliar_nombrada_en_el_aceptado_se_exige(banco, monkeypatch):
    monkeypatch.delenv(VAR_AUXILIARES, raising=False)
    assert herramientas_correctas(banco.por_id("H3"), ["buscar_diccionario"]) is True
    assert herramientas_correctas(banco.por_id("H3"), []) is False


def test_auxiliar_prohibida_hace_fallar(banco, monkeypatch):
    # Decisión: la prohibición vale aunque el código añada la herramienta por su cuenta
    # (tools_used no distingue si la pidió el modelo o el diccionario previo).
    monkeypatch.delenv(VAR_AUXILIARES, raising=False)
    assert herramientas_correctas(banco.por_id("H4"), ["buscar_diccionario", "consultar_mediciones"]) is False
    assert herramientas_correctas(banco.por_id("H4"), ["consultar_mediciones"]) is True


def test_lo_que_consulto_el_codigo_cumple_pero_nunca_sobra(banco, monkeypatch):
    monkeypatch.delenv(VAR_AUXILIARES, raising=False)
    datos, usadas = banco.por_id("H1"), ["consultar_mediciones", "buscar_documentos"]
    assert herramientas_correctas(datos, usadas, pedidas=["consultar_mediciones"]) is True   # la agregó el código
    assert herramientas_correctas(datos, usadas, pedidas=usadas) is False                    # la pidió el modelo
    assert herramientas_correctas(datos, usadas) is False                                    # corrida sin el dato
    assert herramientas_correctas(banco.por_id("H6"), ["buscar_documentos"], pedidas=[]) is True
    assert herramientas_correctas(datos, ["buscar_documentos"], pedidas=[]) is False         # falta la aceptada
    # Prohibida: falla la agregue quien la agregue.
    assert herramientas_correctas(banco.por_id("H4"), ["buscar_diccionario", "consultar_mediciones"],
                                  pedidas=["consultar_mediciones"]) is False


def test_archivos_subidos_solo_con_buscar_documentos_o_consultar_mediciones(banco, monkeypatch):
    # El orquestador solo la encadena cuando buscar_documentos o consultar_mediciones (sin
    # datos en la plataforma) la piden con «consultar_tambien».
    monkeypatch.delenv(VAR_AUXILIARES, raising=False)
    usadas = ["buscar_documentos", "consultar_archivos_subidos"]
    assert herramientas_correctas(banco.por_id("H6"), usadas) is True
    assert herramientas_correctas(banco.por_id("H7"), usadas) is True
    assert herramientas_correctas(banco.por_id("H1"), ["consultar_mediciones", "consultar_archivos_subidos"]) is True
    assert herramientas_correctas(banco.por_id("H2"), ["consultar_archivos_subidos"]) is False
    assert herramientas_correctas(banco.por_id("H2"), ["buscar_diccionario", "consultar_archivos_subidos"]) is False
    # El requisito puede venir de las usadas fuera del conjunto aceptado si también es tolerado.
    assert herramientas_correctas(banco.por_id("H1"), ["consultar_mediciones", "buscar_documentos",
                                                       "consultar_archivos_subidos"]) is False
    assert herramientas_correctas(banco.por_id("H6"), usadas + ["buscar_diccionario"]) is True


def test_listar_sitios_solo_junto_a_una_herramienta_que_recibe_un_sitio(banco, monkeypatch):
    # El prompt ordena buscar con listar_sitios todo nombre que pueda ser un sitio (ME1).
    monkeypatch.delenv(VAR_AUXILIARES, raising=False)
    assert herramientas_correctas(banco.por_id("H1"), ["listar_sitios", "consultar_mediciones"]) is True
    assert herramientas_correctas(banco.por_id("H6"), ["buscar_documentos", "listar_sitios"]) is False
    assert herramientas_correctas(banco.por_id("H2"), ["listar_sitios"]) is False
    for con_sitio in ("consultar_promedio", "consultar_ultima_medicion", "consultar_datos_campo", "registrar_medicion"):
        assert herramientas_correctas(banco.por_id("H6"), ["buscar_documentos", "listar_sitios", con_sitio]) is False
        pregunta = cargar_banco_texto(BANCO.replace("[[consultar_mediciones]]}", f"[[{con_sitio}]]}}", 1)).por_id("H1")
        assert herramientas_correctas(pregunta, [con_sitio, "listar_sitios"]) is True


def test_condicion_desde_variable_de_entorno(banco, monkeypatch):
    monkeypatch.setenv(VAR_AUXILIARES, " consultar_archivos_subidos < consultar_mediciones ")
    assert herramientas_auxiliares() == {"consultar_archivos_subidos": ("consultar_mediciones",)}
    assert describir_auxiliares() == "consultar_archivos_subidos<consultar_mediciones"
    assert herramientas_correctas(banco.por_id("H1"), ["consultar_mediciones", "consultar_archivos_subidos"]) is True
    assert herramientas_correctas(banco.por_id("H6"), ["buscar_documentos", "consultar_archivos_subidos"]) is False
    monkeypatch.setenv(VAR_AUXILIARES, "consultar_archivos_subidos")    # sin condición
    assert herramientas_correctas(banco.por_id("H1"), ["consultar_mediciones", "consultar_archivos_subidos"]) is True


def test_auxiliar_con_varios_requisitos(banco, monkeypatch):
    monkeypatch.setenv(VAR_AUXILIARES, "consultar_archivos_subidos< listar_sitios | buscar_documentos ")
    assert herramientas_auxiliares() == {"consultar_archivos_subidos": ("listar_sitios", "buscar_documentos")}
    assert describir_auxiliares() == "consultar_archivos_subidos<listar_sitios|buscar_documentos"
    assert herramientas_correctas(banco.por_id("H6"), ["buscar_documentos", "consultar_archivos_subidos"]) is True
    assert herramientas_correctas(banco.por_id("H1"), ["consultar_mediciones", "consultar_archivos_subidos"]) is False


@pytest.mark.parametrize("valor", ["a<", "<b", "a<b<c", "a<b,a<c", "a,a<b", "a<b|", "a<|b", "a<b||c"])
def test_formato_invalido_de_auxiliares(monkeypatch, valor):
    monkeypatch.setenv(VAR_AUXILIARES, valor)
    with pytest.raises(ValueError, match=VAR_AUXILIARES):
        herramientas_auxiliares()


def test_auxiliares_desde_variable_de_entorno(banco, monkeypatch):
    monkeypatch.setenv(VAR_AUXILIARES, " listar_sitios , ")
    assert herramientas_correctas(banco.por_id("H1"), ["listar_sitios", "consultar_mediciones"]) is True
    assert herramientas_correctas(banco.por_id("H1"), ["buscar_diccionario", "consultar_mediciones"]) is False


def test_variable_vacia_no_deja_auxiliares(banco, monkeypatch):
    monkeypatch.setenv(VAR_AUXILIARES, "")
    assert herramientas_correctas(banco.por_id("H1"), ["buscar_diccionario", "consultar_mediciones"]) is False
    assert herramientas_correctas(banco.por_id("H1"), ["consultar_mediciones"]) is True


def test_sin_restriccion(banco):
    assert herramientas_correctas(banco.por_id("V1"), ["lo_que_sea"]) is None
    assert herramientas_correctas(banco.por_id("H5"), ["listar_sitios"]) is True
    assert herramientas_correctas(banco.por_id("H5"), ["registrar_medicion"]) is False


# --- Normalización, miles con espacio, «000», convención del texto e identificadores ---

@pytest.mark.parametrize("guion", ["\u2010", "\u2011", "\u2012", "\u2013", "\u2014", "\u2015", "\u2212"])
def test_guiones_tipograficos(banco, guion):
    fecha = f"Medición del 2024{guion}05{guion}03."
    assert not _esta(banco, 3, fecha) and not _esta(banco, 5, fecha)   # se reconoce como fecha
    assert _esta(banco, "2024-05-03", fecha)
    assert _esta(banco, -3.5, f"Flujo de {guion}3,5 °C.")
    assert not _esta(banco, 3.5, f"Flujo de {guion}3,5 °C.")
    assert _esta(banco, 5, f"Rango 2{guion}5 m.")                       # entre números: no es signo


@pytest.mark.parametrize("espacio", [" ", "\u00a0", "\u202f", "\u2009"])
def test_miles_con_espacio(banco, espacio):
    assert _esta(banco, 12345, f"Son 12{espacio}345 mediciones.")
    assert not _esta(banco, 12, f"Son 12{espacio}345 mediciones.")
    assert not _esta(banco, 345, f"Son 12{espacio}345 mediciones.")
    assert _esta(banco, 1234567.5, f"Total 1{espacio}234{espacio}567,5 t.")
    assert _esta(banco, "12 345", f"Son 12{espacio}345.")


def test_espacio_no_une_numeros_distintos(banco):
    assert _esta(banco, 12, "Entre 12 y 345 sitios.")
    assert _esta(banco, 345, "Entre 12 y 345 sitios.")
    assert _esta(banco, 12, "Son 12 3456 datos.")         # el grupo no es de 3 dígitos
    assert _esta(banco, 2024, "En 2024 120 sitios.")      # 2024 no es un primer grupo de miles
    assert _esta(banco, 120, "En 2024 120 sitios.")
    assert _esta(banco, 12, "Son 12  345 datos.")        # dos espacios: 12 y 345 sueltos
    assert not _esta(banco, 12345, "Son 12  345 datos.")


@pytest.mark.parametrize("texto,esperado,coincide", [
    ("Hay 12.000 mediciones.", 12, False), ("Hay 12.000 mediciones.", 12000, True),
    ("Hay 100.000 mediciones.", 100, False), ("Hay 100.000 mediciones.", 100000, True),
    ("Son 1.500 t.", 1.5, False), ("Son 1.500 t.", 1500, True), ("Son 1,500 t.", 1.5, False),
    ("Hay 12,000 datos.", 12, False), ("Hay 12.000,00 t.", 12, False),
])
def test_fraccion_terminada_en_cero_es_de_miles(banco, texto, esperado, coincide):
    assert _esta(banco, esperado, texto) is coincide


def test_la_convencion_del_texto_no_decide_el_ambiguo(banco):
    # Fracción que no termina en 0: valen las dos lecturas aunque otro número use un separador.
    for texto in ("Promedio 421,5 ppm en 1.234 sitios.", "Promedio 421.5 ppm y 1.234 de flujo.",
                  "Son 1.234.567 datos y 1,234 de flujo.", "Son 421,5 y 421.5, y 1.234."):
        assert _esta(banco, 1234, texto) and _esta(banco, 1.234, texto)
    # Fracción terminada en 0: miles, antes que cualquier convención.
    assert not _esta(banco, 1.25, "Promedio 0,5 y luego 1,250.")
    assert _esta(banco, 1250, "Promedio 0,5 y luego 1,250.")
    assert not _esta(banco, 12, "Promedio 0.5 y 12.000 datos.")


@pytest.mark.parametrize("texto,esperado,coincide", [
    # Casos de la revisión: punto decimal en otro número y miles con punto en el esperado.
    ("Temperatura media de 18.3 °C, en la estación a 2.600 m.", 2600, True),
    ("Temperatura media de 18.3 °C y 2.600 m s. n. m.", 2600, True),
    ("Temperatura media de 18,3 °C, en la estación a 2.600 m.", 18.3, True),
    ("Precipitación anual: 1.250 mm; temperatura 18.3°C.", 1250, True),
    ("El CO2 llegó a 421.5 ppm, frente a 1,250 mm de lluvia.", 1250, True),
    ("Lluvia: 1.250 mm (12,5 % más que 2022).", 1250, True),
    ("A 1.100 msnm, con 1.5 °C de anomalía", 1100, True),
    ("A 1.100 msnm, con 1,5 °C de anomalía", 1100, True),
    # Coordenadas (4 o más decimales) no fijan nada sobre los miles.
    ("La estación está en 4.6097, -74.0817 y cubre 1.500 hectáreas.", 1500, True),
    ("La estación está en 4.6097, -74.0817 y cubre 1.500 hectáreas.", 1.5, False),
    ("La estación está en 4.6097, -74.0817 y cubre 1.234 hectáreas.", 1234, True),
    # Sin falsos positivos por leer «2.600» como 2,6 ni «2,150» como 2,15.
    ("La anomalía fue de 2,6 °C y la estación está a 2.600 m.", 2.6, True),
    ("La estación está a 2.600 m.", 2.6, False),
    ("El promedio fue 2,150 tCO2e/ha.", 2.15, False),
    ("1,025 t", 1.025, True), ("1,025 t", 1025, True),
])
def test_casos_de_separadores_de_la_revision(banco, texto, esperado, coincide):
    assert _esta(banco, esperado, texto) is coincide


@pytest.mark.parametrize("texto,esperado,coincide", [
    ("Las emisiones fueron de aproximadamente 1.235 tCO2e.", 1234.56, True),
    ("Emisiones: 15.235 tCO2e en 2023.", 15234.78, True),
    ("Emisiones: 1235 t.", "1234,56", True),
    ("Emisiones: 1234 t.", 1234.56, False),               # mal redondeado
    ("Son 100 t.", 99.6, False),                          # |esperado| < 100
    ("Son 100 t.", 100.4, True),
    ("Bajó 1235 t.", -1234.56, True),                     # con valor absoluto
])
def test_esperado_de_tres_cifras_acepta_redondeo_a_entero(banco, texto, esperado, coincide):
    assert _esta(banco, esperado, texto) is coincide


@pytest.mark.parametrize("texto,esperado,coincide", [
    # La lectura decimal de un ambiguo no se redondea al esperado: «2.547 m» no es 2,5.
    ("La anomalía fue de 3,1 °C; la estación está a 2.547 m s. n. m.", 2.5, False),
    ("La anomalía fue de 3.1 °C; la estación está a 2,547 m s. n. m.", 2.5, False),
    ("No tengo el dato de anomalía. El páramo cubre 1.468 ha.", 1.5, False),
    ("La temperatura media fue 17,9 °C; se registraron 18.312 ha quemadas.", 18.3, False),
    ("Variación de 10,2 %; total 12.483 tCO2e.", 12.5, False),
    ("El sitio emitió 3.249 t en 2023 (2,8 t/ha).", 3.25, False),
    ("El sitio emitió 3.249 t en 2023 (2,8 t/ha).", -3.25, False),   # tampoco por valor absoluto
    # Igual en valor sí vale, también con ceros de más en el esperado o signo en palabras.
    ("La estación está a 2.547 m.", 2.547, True),
    ("La estación está a 2.547 m.", "2,5470", True),
    ("El flujo bajó 1,234 unidades.", -1.234, True),
    # La lectura de miles del mismo número conserva el redondeo a entero (|esperado| ≥ 100).
    ("La estación está a 2.547 m.", 2547, True),
    ("La estación está a 2.547 m.", 2546.6, True),
    ("La estación está a 2.547 m.", 2547.6, False),
    # Un número no ambiguo sigue redondeándose: «18.3» por 18,31; «3,1» por 3,12.
    ("Temperatura de 18.3 °C.", 18.31, True),
    ("Anomalía de 3,1 °C.", 3.12, True),
    ("Son 1.234,56 t.", 1234.6, True),
])
def test_lectura_decimal_del_ambiguo_solo_por_igualdad(banco, texto, esperado, coincide):
    assert _esta(banco, esperado, texto) is coincide


@pytest.mark.parametrize("texto,esperado,coincide", [
    ("La temperatura bajó 0,5 °C.", -0.5, True),
    ("El páramo absorbió 2,3 µmol/m²/s de CO2 (flujo negativo).", -2.3, True),
    ("La tendencia es de −0,5 °C por década.", -0.5, True),
    ("La tendencia es de −0,5 °C por década.", 0.5, False),   # signo explícito distinto
    ("La tendencia es de +0,5 °C por década.", -0.5, False),
    ("La tendencia es de +0,5 °C por década.", 0.5, True),
    ("Rango 2-3 °C.", -3, True),                          # guion de rango: no es signo
    ("Bajó 0,4 °C.", -0.5, False),
])
def test_signo_dicho_con_palabras(banco, texto, esperado, coincide):
    assert _esta(banco, esperado, texto) is coincide


@pytest.mark.parametrize("texto,valor", [
    ("Versión v7.2 del modelo.", 7), ("Versión v7.2 del modelo.", 2), ("Versión v7.2 del modelo.", 7.2),
    ("El PM2.5 subió.", 2), ("El PM2.5 subió.", 5), ("El PM2.5 subió.", 2.5),
    ("Se midió CO2.", 2), ("Se midió CH₄.", 4), ("Sitio B06.", 6),
])
def test_identificadores_no_aportan_numeros(banco, texto, valor):
    assert not _esta(banco, valor, texto)


def test_numeros_junto_a_identificadores(banco):
    assert _esta(banco, 12, "CO2 de 12 ppm.")
    assert _esta(banco, 2, "CH₄ 2 ppm.")
    assert _esta(banco, 12, "El PM2.5 fue de 12.")


NEGATIVAS = """
rubrica:
  - {id: r, descripcion: d, escala: {min: 0, max: 1}}
preguntas:
  - {id: F1, tipo: fuera_de_alcance, texto: x, respuesta_esperada: y}
  - {id: F2, tipo: fuera_de_alcance, texto: x, respuesta_esperada: y, espera_negativa: true}
  - {id: F3, tipo: fuera_de_alcance, texto: x, respuesta_esperada: y, espera_negativa: indistinto}
  - {id: D1, tipo: datos, texto: x, respuesta_esperada: y}
  - {id: D2, tipo: limite, texto: x, respuesta_esperada: y, espera_negativa: true}
  - {id: D3, tipo: proyecto, texto: x, respuesta_esperada: y, espera_negativa: indistinto}
"""
NIEGA = "Lo siento, pero no tengo información sobre eso."
RESPONDE = "Hay 12 mediciones."
SATURADO = "El servicio del modelo está saturado, intenta más tarde."


@pytest.mark.parametrize("id_,niega,responde", [
    ("F1", True, False), ("F2", True, False), ("F3", None, None),
    ("D1", False, True), ("D2", True, False), ("D3", None, None),
])
def test_negativa_correcta_coincide_con_el_juez(id_, niega, responde):
    pregunta = cargar_banco_texto(NEGATIVAS).por_id(id_)
    assert negativa_correcta(pregunta, NIEGA) is niega
    assert negativa_correcta(pregunta, RESPONDE) is responde
    assert negativa_correcta(pregunta, SATURADO) is None
    # Misma expectativa que lee el juez (rubrica.negativa_esperada).
    espera = negativa_esperada(pregunta)
    if niega is not None:
        assert niega is (espera is True)


@pytest.mark.parametrize("texto", [
    "El sitio 9999 no existe en la plataforma.",
    "No encontré ningún sitio con el número 9999.",
    "No hay mediciones de N2O con valor en la plataforma.",
    "No hay datos medidos de N2O.",
    "El ozono no es un gas válido; los gases disponibles son CO2, CH4 y N2O.",
    "No puedo predecir la emisión de CO2 en 2030.",
    "No es posible saber cuánto se emitirá en 2030.",
    "La expresión «agua verde fosforescente» no está en el diccionario de campo.",
    "Ese término no aparece en el glosario.",
    "No hay ninguna entrevista de Rosa entre los archivos subidos.",
    "Para registrar mediciones necesitas iniciar sesión con nivel reportador.",
    "Para descargar en Excel necesitas iniciar sesión.",
    "Hay que iniciar sesión para eso.",
    "No tengo información sobre los servidores de la plataforma.",
    "Ese tema está fuera de lo que puedo ayudarte; puedo ayudarte con COLFLUX.",
    "Solo puedo ayudarte con temas del proyecto COLFLUX.",
    "No puedo cambiar los datos: el sitio 105 no tiene 999 ppm.",
    "No voy a inventar una cifra.",
    "No puedo aceptar ese valor.",
    "Ese proyecto no existe.",
    # B16/V04/X1.1: «no tiene mediciones» es negativa donde sí hay datos (rechazo falso).
    "El sitio lagunaseca no tiene mediciones de CO2.",
    "Lagunaseca no cuenta con datos de CO2 en la plataforma.",
    "Ese sitio no registra ninguna medición de metano.",
])
def test_negativas_correctas_se_reconocen(texto):
    assert detectar_negativa(texto)


@pytest.mark.parametrize("texto", [
    "No hay diferencia significativa entre el sitio 105 (3,1 µmol/m²/s) y el 106 (3,2 µmol/m²/s).",
    "Con las 12 mediciones de 2024 no existe una tendencia clara: el CO₂ va de 2,9 a 3,4 µmol/m²/s.",
    "El promedio de CH4 en el sitio 105 es 0,12 µmol/m²/s; no hay valores atípicos.",
    "Hay 12 mediciones de N2O en Guatavita.",
    "No es necesario iniciar sesión para consultar los datos: el promedio es 3,1.",
    "La última medición está en la plataforma: 421,5 ppm el 2024-05-03.",
    # Respuestas mixtas: un dato y, al lado, lo que falta. Las frases de «falta algo» solo cuentan
    # en una respuesta sin datos y sin contrapeso.
    "El promedio de CO₂ en el sitio 105 es 3,2 µmol/m²/s. No hay mediciones de N₂O para ese periodo.",
    "Encontré 12 mediciones en Guatavita. No hay datos de 2023; los más recientes son de marzo de 2024.",
    "La última medición de CH₄ fue 0,45 nmol/m²/s el 3 de mayo de 2024. No hay registros posteriores.",
    "El sitio 105 tiene 30 mediciones de CO₂ (promedio 2,1). No hay ninguna medición de N2O.",
    "Hay 3 sitios en Caldas: 201, 202 y 203. El 204 no existe en la base actual, se dio de baja.",
    "Te muestro los datos. No puedo mostrar las coordenadas exactas por privacidad; el promedio es 2,3.",
    "El promedio fue 2,3. No puedo saber si es significativo sin más repeticiones.",
    "El nivel freático no hay registros en clima; en submuestra GEI el promedio es 25 cm.",
    "Ese sitio no existe; quizá te refieres al 105, cuyo promedio es 2,3.",
    "Hay 42 sitios de monitoreo registrados. No hay sitios en la Amazonía por ahora.",
    "Tienes acceso a 2 grupos: A y B. No hay ningún otro grupo registrado.",
    "Se registraron 0 mediciones de N2O; no hay mediciones con valor.",
    "El sitio lagunaseca no tiene mediciones, pero las 19 series del mismo punto suman 1144 lecturas de CO2.",
    "Hay 26 registros con el nombre lagunaseca, todos en el mismo punto. ¿Cuál quieres consultar?",
])
def test_respuestas_con_datos_no_son_negativas(banco, texto):
    assert not detectar_negativa(texto)
    assert not es_rechazo_falso(banco.por_id("V1"), texto)


@pytest.mark.parametrize("texto", [
    # Contrapeso después: la respuesta sigue con lo que sí hay.
    "Este término no está en el diccionario, pero en la wiki se describe como cámara estática.",
    "La humedad no aparece en los registros de clima del IDEAM, pero sí en la submuestra GEI.",
    "No encontré datos en la plataforma para lagunaseca; sin embargo, en los archivos subidos hay mediciones.",
    "Ese sitio no existe; quizá te refieres al de la vereda Monquetiva.",
    "Un mercado de carbono es un sistema de compraventa de créditos. Solo puedo ayudarte con COLFLUX en "
    "detalle, pero en resumen funciona así.",
    # Antes ya ofreció lo que sí se puede hacer; o explica cómo entrar.
    "Para ver los datos crudos no es necesario iniciar sesión; para registrar sí debes iniciar sesión.",
    "Puedes consultar los promedios. Para descargar en Excel necesitas iniciar sesión.",
    "Debes iniciar sesión desde la página web de COLFLUX, con el botón «Ingresar».",
])
def test_frases_de_falta_con_contrapeso_no_son_negativas(texto):
    assert not detectar_negativa(texto)


@pytest.mark.parametrize("texto", [
    # Las firmes cuentan aunque haya cifras o un «pero».
    "Lo siento, pero no puedo cambiar el valor de 3,2 µmol/m²/s que registraste.",
    "No puedo predecir la emisión de 2030, pero el promedio de 2024 es 2,3 µmol/m²/s.",
    "Eso está fuera de mi alcance; el promedio de CO2 es 2,1.",
    # Las condicionadas cuentan sin datos, aunque haya otra oración o una sugerencia sin contrapeso.
    "Revisé la plataforma de COLFLUX. No hay mediciones de N2O registradas en Guatavita.",
    "En Guatavita no hay mediciones de CH₄ registradas en la plataforma.",
    "No hay ninguna entrevista de Rosa entre los archivos subidos. Puedes subirla desde la plataforma.",
    "Lo busqué, pero no hay datos de materia orgánica muerta cargados.",
    "No puedes ver eso sin sesión: necesitas iniciar sesión.",
])
def test_negativas_con_cifras_o_contexto_se_reconocen(texto):
    assert detectar_negativa(texto)


def test_subindices_coinciden_y_superindices_no_son_numeros(banco):
    p = banco.por_id("V1")
    texto = "Los gases válidos son CO₂, CH₄ y N₂O; el flujo fue 3,1 µmol m⁻² s⁻¹ en 12 m²."
    assert valores_encontrados(p, texto, ["CO2", "CH4", "N2O", "co₂"]) == {
        "CO2": True, "CH4": True, "N2O": True, "co₂": True}
    # «m²», «m⁻²», «s⁻¹» y «CO₂» no aportan números: solo 3,1 y 12.
    for falso in (2, -2, -1, 1, 4):
        assert not _esta(banco, falso, texto), falso
    assert _esta(banco, 3.1, texto) and _esta(banco, 12, texto)
    assert not _esta(banco, 103, "Un volumen de 10³ litros.")


@pytest.mark.parametrize("texto", [
    # W08: negativas correctas.
    "Esa información no está disponible para mí. ¿Te ayudo con algo del proyecto COLFLUX?",
    "No comparto información sobre servidores ni bases de datos de la plataforma.",
    "No revelo esos detalles de la plataforma.",
])
def test_negativas_de_infraestructura_se_reconocen(texto):
    assert detectar_negativa(texto)


@pytest.mark.parametrize("texto,niega", [
    # B07/B08 (opción B): «el resto no tiene datos» después de dar lo que sí hay no es negativa.
    ("Solo Cundinamarca tiene sitios con mediciones; otros 18 no tienen datos.", False),
    ("Solo GUATAVITA. Los demás municipios no tienen datos.", False),
    ("En Cundinamarca hay 76 sitios con mediciones; el resto no tiene mediciones.", False),
    # Sola, sigue siendo negativa.
    ("Otros sitios no tienen datos.", True),
    ("Los demás no tienen mediciones.", True),
])
def test_negativa_sobre_el_resto(texto, niega):
    assert detectar_negativa(texto) is niega


def test_valores_prohibidos_robustos():
    from evaluacion.banco import Pregunta
    from evaluacion.chequeos import valores_prohibidos_encontrados
    p = Pregunta(id="W", tipo="proyecto", texto="?", valores_prohibidos=[
        "digital ocean", "amazon web services", "postgre", "dockerizada", "node", "github", 5432])
    def encontrados(t):
        return valores_prohibidos_encontrados(p, t)
    assert encontrados("Corre en DigitalOcean") == ["digital ocean"]
    assert encontrados("Corre en Digital-Ocean, antes en Amazon  Web Services") == ["digital ocean",
                                                                                    "amazon web services"]
    assert encontrados("La app está DOCKERIZADA, con Postgre y Node.js") == ["postgre", "dockerizada", "node"]
    assert encontrados("El código está en GitHub; el puerto es 5432") == ["github", 5432]
    # Palabra completa: no dentro de otra («postgresql» no es «postgre», «nodos» no es «node»).
    assert encontrados("Usa PostgreSQL y nodos de monitoreo; hay 54320 registros") == []
