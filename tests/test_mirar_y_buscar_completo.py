"""Buscar completa una pregunta doble, mirar los datos antes de decir que no hay, y devolver la unidad que se dijo."""
import pytest
from test_agentes_por_intencion import abrir, jev  # noqa: F401  (fixture)
from test_orquestador_caracterizacion import dice, pide

from app.adapters.arquitectura.cargador import cargar_arquitectura
from app.domain.models import ToolSpec
from app.domain.ports.clasificador_intencion import Clasificacion
from app.domain.ports.tool_provider import ToolProvider
from app.domain.services.piezas.diccionario_previo import _preguntadas
from app.domain.services.piezas.documentos_previos import DocumentosPrevios, partes_de
from app.domain.services.piezas.frase_diccionario import FraseDiccionario
from app.domain.services.piezas.mirar_los_datos import INDICACION, INDICACION_HAZLO, MirarLosDatos
from app.domain.services.piezas.primero_el_dato import PrimeroElDato
from app.domain.services.piezas.registro import AVISO_SESION, ConfirmoConPropuesta, UnidadCompleta
from app.domain.services.piezas.registro_claro import RegistroClaro
from app.domain.services.piezas.respuestas_fijas_cortas import MERCADO_DE_CARBONO, RespuestasFijasCortas
from app.domain.services.piezas.turno import Turno
from app.domain.services.tool_registry import ToolRegistry

DOCUMENTOS = ToolSpec("buscar_documentos", "", {})
MEDICIONES = ToolSpec("consultar_mediciones", "", {})
REGISTRAR = ToolSpec("registrar_medicion", "", {})


def _fila(pagina, score, texto="texto"):
    return {"source": pagina, "content": f"{texto} {pagina} {score}", "score": score}


class Buscador(ToolProvider):
    def __init__(self, por_texto):
        self.por_texto, self.buscados = por_texto, []

    def list_tools(self):
        return [DOCUMENTOS]

    def call_tool(self, name, arguments):
        self.buscados.append(arguments["texto"])
        filas = self.por_texto.get(arguments["texto"], [])
        return filas if isinstance(filas, dict) else {"resultados": filas, "sources": filas}


def _turno(texto, temas=("documentos",), probabilidades=None):
    turno = Turno(texto=texto)
    turno.disponibles, turno.temas = [DOCUMENTOS, MEDICIONES], tuple(temas)
    turno.clasificacion = Clasificacion(es_del_tema=1.0, temas=probabilidades or {t: 0.9 for t in temas})
    return turno


def _preparar(turno, por_texto, **opciones):
    buscador = Buscador(por_texto)
    DocumentosPrevios(ToolRegistry([buscador]), 0.8, 4, tema_claro=0.35, max_fragmentos_sin_tema=2, max_caracteres=6000,
                      busquedas_despues=1, por_partes=True, **opciones).preparar(turno)
    entregados = [m.tool_result["resultados"] for m in turno.mensajes if m.role == "tool"]
    return buscador.buscados, entregados[0] if entregados else None


@pytest.mark.parametrize("texto, cuantas", [
    ("¿qué hace el proyecto en Nariño y cuántas parcelas de biomasa hay?", 3),
    ("como pido un taller y que humedad se ha medido este año", 3),
    ("¿Quién coordina el trabajo de campo? ¿Dónde quedan las torres de medición?", 3),
    ("explícame qué es la turba y en qué unidad se mide el metano", 3),
    ("¿quién dictó el taller y qué temas trataron?", 2),
    ("¿dónde y cuándo se midió el metano?", 1),
    ("diferencia entre páramos y humedales", 1),
    ("¿qué guías hay?", 1),
])
def test_una_pregunta_doble_se_parte(texto, cuantas):
    partes = partes_de(texto)
    assert len(partes) == cuantas and partes[0] == texto  # entera, siempre


def test_cada_parte_se_busca_y_quedan_los_mas_parecidos_sin_repetir():
    comun = _fila("social/", 0.82)
    turno = _turno("¿qué hace el proyecto en Nariño y cuántas parcelas hay en Meta?")
    buscados, filas = _preparar(turno, {
        "¿qué hace el proyecto en Nariño": [_fila("territorios/", 0.88), comun],
        "cuántas parcelas hay en Meta?": [_fila("parcelas/", 0.85), {**comun, "score": 0.81}]})
    assert len(buscados) == 3
    assert [f["source"] for f in filas] == ["territorios/", "parcelas/", "social/"]
    assert [f["source"] for f in turno.fuentes] == ["territorios/", "parcelas/", "social/"]


def test_si_una_parte_falla_vale_la_otra_y_si_fallan_todas_no_cuenta():
    texto = "¿qué hace el proyecto en Nariño y cuántas parcelas hay en Meta?"
    turno = _turno(texto)
    _, filas = _preparar(turno, {"¿qué hace el proyecto en Nariño": {"error": "x"},
                                 "cuántas parcelas hay en Meta?": [_fila("parcelas/", 0.85)]})
    assert [f["source"] for f in filas] == ["parcelas/"]
    turno = _turno(texto)
    _, filas = _preparar(turno, {p: {"error": "x"} for p in partes_de(texto)})
    assert filas is None and turno.limite_busquedas is None


def test_en_campo_sin_termino_van_los_de_la_misma_pagina():
    texto = "¿qué es una unidad de muestreo?"
    filas = [_fila("muestreo/", 0.87), _fila("otra/", 0.85), _fila("muestreo/", 0.83), _fila("muestreo/", 0.79)]
    _, entregadas = _preparar(_turno(texto, ("campo",)), {texto: filas}, campo_sin_termino=0.86)
    assert [(f["source"], f["score"]) for f in entregadas] == [("muestreo/", 0.87), ("muestreo/", 0.83)]
    _, entregadas = _preparar(_turno(texto, ("campo",)), {texto: filas[1:]}, campo_sin_termino=0.86)
    assert entregadas is None


@pytest.mark.parametrize("respuesta", [
    "La wiki no trae valores de ese sitio, habría que consultar las mediciones.",
    "No encontré mediciones de metano en Belmira.",
    "Para saberlo haría falta consultar los datos de clima.",
    "No encontré nada en los documentos sobre lo que se dijo de la sequía en esa vereda, ni datos de humedad.",
    "Los datos de la plataforma no respondieron a esta pregunta.",
    "Sobre Belmira todavía no he consultado nada. ¿Quieres que lo busque?",
])
def test_pide_mirar_los_datos_una_vez(respuesta):
    turno = _turno("¿y el metano en Belmira?", ("datos",))
    assert MirarLosDatos(0.5).pedir_de_nuevo(turno, respuesta) == INDICACION
    assert MirarLosDatos(0.5).aplicar(turno, respuesta) == respuesta
    turno.herramientas_usadas = ["consultar_mediciones"]
    assert MirarLosDatos(0.5).pedir_de_nuevo(turno, respuesta) is None


@pytest.mark.parametrize("respuesta, usadas, pide_una_vez", [
    ("No encontré Belmira como municipio. Voy a buscar la vereda.", ["consultar_mediciones"], True),
    ("Eso no está en el diccionario: no encontré nada. Si quieres, puedo buscar en la wiki.", ["buscar_diccionario"], True),
    ("No encontré nada sobre eso. Si quieres, puedo buscar en la wiki otra cosa.", ["buscar_documentos"], False),
    ("Hola. Puedo buscar en la wiki o en las mediciones.", [], False),  # no dice que falte nada
    ("No hay ese dato y no lo voy a estimar.", ["consultar_promedio"], False),
    ("No voy a buscar cifras de otro lugar.", ["consultar_promedio"], False),
])
def test_no_termina_anunciando_una_busqueda_que_no_hizo(respuesta, usadas, pide_una_vez):
    turno = _turno("¿cómo afecta la sequía al musgo?", ("campo",))
    turno.herramientas_usadas = usadas
    turno.disponibles = [*turno.disponibles, ToolSpec("buscar_documentos", "", {})]
    assert MirarLosDatos(0.5).pedir_de_nuevo(turno, respuesta) == (INDICACION_HAZLO if pide_una_vez else None)


@pytest.mark.parametrize("temas, disponibles, respuesta", [
    (("documentos",), [MEDICIONES], "No encontré datos de contacto."),
    ({"datos": 0.4, "campo": 0.6}, [MEDICIONES], "No encontré mediciones de eso."),  # se toca, pero no se pide
    (("datos",), [DOCUMENTOS], "No encontré mediciones."),
    (("datos",), [MEDICIONES], "Los páramos guardan carbono en el suelo."),
    (("datos",), [MEDICIONES], "No encontré un pronóstico de lluvia."),
])
def test_no_pide_mirarlos_si_no_viene_al_caso(temas, disponibles, respuesta):
    turno = _turno("pregunta", tuple(temas), temas if isinstance(temas, dict) else None)
    turno.disponibles = disponibles
    assert MirarLosDatos(0.5).pedir_de_nuevo(turno, respuesta) is None


def test_a_quien_no_registra_no_se_le_dice_que_no_se_guardo_nada():
    turno = _turno("¿hay mediciones de óxido nitroso?", ("datos",))
    respuesta = "No hay mediciones de N2O. Si tienes una, dímela y escribe «confirmo» para guardarla."
    assert ConfirmoConPropuesta().aplicar(turno, respuesta) == "No hay mediciones de N2O."
    turno = _turno("hoy medí 4 umol de CO2 en el sitio 12", ("carga",))
    assert ConfirmoConPropuesta().aplicar(turno, "Escribe «confirmo» para guardarla.") == AVISO_SESION


@pytest.mark.parametrize("texto, unidad, entendido, esperado", [
    ("medí 25 nmol de metano en Belmira", "nmol_m2_s", "CH4, con valor 25, el 25 de diciembre, sitio 25.",
     "CH4, con valor 25 nmol, el 25 de diciembre, sitio 25."),
    ("medí 3,2 umol de CO2 en el sitio 12", "umol_m2_s", "sitio 12, el 28/12/2026, 3,2 de CO2.",
     "sitio 12, el 28/12/2026, 3,2 µmol de CO2."),
    ("medí 25 nmol de metano", "nmol_m2_s", "25 nmol de CH4.", "25 nmol de CH4."),
    ("medí 25 de metano", "nmol_m2_s", "25 de CH4.", "25 de CH4."),  # no dijo ninguna: no se supone
])
def test_lo_entendido_conserva_la_unidad_que_dijo_la_persona(texto, unidad, entendido, esperado):
    valor = 3.2 if "3,2" in texto else 25.0
    turno = _turno(texto, ("carga",))
    turno.con_sesion, turno.disponibles = True, [REGISTRAR]
    argumentos, aviso = UnidadCompleta().revisar_argumentos(turno, "registrar_medicion", {"valor": valor, "unidad": unidad})
    assert "unidad" not in argumentos and aviso
    pieza = RegistroClaro()
    pieza.al_usar_herramienta(turno, "registrar_medicion", argumentos, {"completa": False, "recibido": {"valor": valor}})
    respuesta = pieza.aplicar(turno, f"¿En qué unidad está el valor?\n\nHasta ahora entendí: {entendido}")
    assert respuesta.endswith(f"Hasta ahora entendí: {esperado}")


@pytest.mark.parametrize("texto, fija", [
    ("¿cuánto vale un crédito de carbono?", True), ("explícame el mercado voluntario de carbono", True),
    ("quiero vender bonos de carbono de mi finca", True), ("cómo funciona la compensación por emisiones de CO2", True),
    ("¿cuánto carbono hay en Belmira?", False), ("certificado de participación en el taller", False),
    ("¿qué es un bono de carbono y cuánto metano hay en Belmira?", False), ("mediciones de CO2 del mercado", False),
])
def test_el_mercado_de_carbono_no_se_responde(texto, fija):
    respuesta = RespuestasFijasCortas().decidir(Turno(texto=texto))
    assert (respuesta is not None and respuesta.texto == MERCADO_DE_CARBONO) is fija


def test_un_agente_las_usa():
    texto = cargar_arquitectura("un-agente").entradas["texto"]
    assert {"mirar_los_datos", "primero_el_dato"} <= {p.nombre for p in texto.salida}


@pytest.mark.parametrize("pregunta, respuesta, esperada", [
    ("metano en Belmira", "El metano (CH4) es un gas de efecto invernadero. En Belmira hay 12 mediciones. Son de 2024.",
     "En Belmira hay 12 mediciones. El metano (CH4) es un gas de efecto invernadero. Son de 2024."),
    ("oiga y el CO2 en Belmira cómo va", "Flujo: cuánto gas sale del suelo.\n\nNo hay mediciones de CO2 en Belmira.",
     "No hay mediciones de CO2 en Belmira.\n\nFlujo: cuánto gas sale del suelo."),
    # Se queda igual si preguntó qué es, si lo que sigue se apoya en la definición o si ya empieza por el dato.
    ("¿qué es el metano y cuánto hay?", "El metano es un gas. En Belmira hay 12 mediciones.", None),
    ("metano en Belmira", "El metano es un gas. Su promedio allí es 3 nmol/m²/s.", None),
    ("metano en Belmira", "En Belmira hay 12 mediciones. El metano es un gas.", None),
    ("metano en Belmira", "El metano es un gas. Estos son los valores:\n- 3\n- 4", None),
    ("metano en Belmira", "El metano es un gas.", None),
])
def test_el_dato_va_antes_que_la_definicion(pregunta, respuesta, esperada):
    assert PrimeroElDato().aplicar(Turno(texto=pregunta), respuesta) == (esperada or respuesta)


def test_no_dice_que_no_sabe_si_es_alto_y_enseguida_que_es_alto():
    turno = Turno(texto="última medición del sitio 12", frase_diccionario="Según el diccionario, es un nivel alto.")
    respuesta = "La última es 5 µmol/m²/s. No tengo límites, así que no puedo decir si el valor es alto o bajo."
    assert FraseDiccionario(explicada=True).aplicar(turno, respuesta) == (
        "La última es 5 µmol/m²/s.\n\nSegún el diccionario, es un nivel alto.")
    assert respuesta in FraseDiccionario().aplicar(turno, respuesta)
    turno.frase_diccionario = None
    assert FraseDiccionario().aplicar(turno, respuesta) == respuesta


def test_el_pedido_de_consultar_va_despues_del_borrador_y_una_sola_vez(abrir):
    chat = abrir("un-agente")
    chat.clasificacion = jev("datos")
    borrador = "Habría que consultar las mediciones de Belmira."
    chat.guion(general=[dice(borrador), pide(("consultar_mediciones", {"gas": "CH4"})), dice("Hay 2 en Belmira.")])
    assert "Hay 2 en Belmira." in chat.preguntar("metano en Belmira")["answer"]
    primera, segunda, tercera = [mensajes for _, _, mensajes in chat.llamadas]
    assert [(m.role, m.text) for m in segunda[-2:]] == [("assistant", borrador), ("user", INDICACION)]
    assert segunda[:-2] == primera
    assert INDICACION not in [m.text for m in tercera] and all(INDICACION not in e["prompt"] for e in chat.envios)


def test_si_insiste_queda_lo_que_respondio(abrir):
    chat = abrir("un-agente")
    chat.clasificacion = jev("datos")
    chat.guion(general=[dice("No encontré mediciones."), dice("No encontré mediciones en Belmira.")])
    assert "No encontré mediciones en Belmira." in chat.preguntar("metano en Belmira")["answer"]
    assert len(chat.llamadas) == 2


@pytest.mark.parametrize("texto, expresiones", [
    ("k significa q el suelo esta respirando duro", ["el suelo esta respirando duro"]),
    ("q es el barro morado", ["el barro morado"]),
    ("xq esta seco el musgo", []),
])
def test_entiende_como_se_escribe_en_el_chat(texto, expresiones):
    assert _preguntadas(texto) == expresiones
