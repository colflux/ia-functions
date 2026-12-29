"""Las piezas que salieron de las observaciones de Juan sobre 21 respuestas del bot (28 de diciembre de 2026).

Sin red, base de datos ni modelos. Las frases son las que contestó el bot ese día; los sitios, inventados sobre las
herramientas de verdad de mcp_server."""
from dataclasses import replace
from datetime import date
from types import SimpleNamespace

import pytest
import test_cierre_de_vueltas as cierre
import test_motor_arquitectura as motor
import test_orquestador_caracterizacion as car
from test_avisos_de_lugar import sitio
from test_lugar_consultado import Tools, backend  # noqa: F401  (fixture)

from app.adapters.arquitectura.cargador import arquitecturas_disponibles, cargar_arquitectura
from app.domain.models import Message, PendingConfirmation, ToolSpec
from app.domain.ports.clasificador_intencion import Clasificacion
from app.domain.services.piezas.cuantas_muestra import CuantasMuestra
from app.domain.services.piezas.diccionario_previo import DiccionarioPrevio
from app.domain.services.piezas.excel_con_sesion import SIN_SESION, ExcelConSesion
from app.domain.services.piezas.fecha_de_hoy import EventosPasados, FechaDeHoy
from app.domain.services.piezas.decir_vereda import DecirVereda
from app.domain.services.piezas.frase_diccionario import FraseDiccionario
from app.domain.services.piezas.lugar_consultado import LUGAR_COMPLETO, LugarConsultado
from app.domain.services.piezas.palabras_sencillas import PalabrasSencillas
from app.domain.services.piezas.registro_claro import APERTURA, RegistroClaro
from app.domain.services.piezas.sin_nombres_internos import en_palabras
from app.domain.services.piezas.sin_repetir import SinRepetir
from app.domain.services.piezas.solo_con_fuente import PIDE_SIN_INVENTAR, SIN_CONTACTO, SoloConFuente
from app.domain.services.piezas.todo_el_lugar import CIERRE, TodoElLugar
from app.domain.services.piezas.turno import Turno
from mcp_server import backend_client
from mcp_server.tools.lugares import agrupar_sitios

dice, pide = cierre.dice, cierre.pide

NUEVAS = {"fecha_de_hoy", "todo_el_lugar", "registro_claro", "sin_nombres_internos", "sin_repetir",
          "solo_con_fuente", "palabras_sencillas", "cuantas_muestra", "eventos_pasados", "decir_vereda",
          "guia_para_otra_cosa", "sin_confirmar_de_mas", "decir_que_es_del_proyecto", "sin_suponer_metodo", "solo_de_las_fuentes", "lo_consultado", "unidades_aparte"}


def test_solo_las_usa_un_agente_y_sin_repetir_va_de_ultima():
    for nombre in arquitecturas_disponibles():
        definicion = cargar_arquitectura(nombre)
        salida = [p.nombre for p in definicion.entradas["texto"].salida]
        usadas = {p.nombre for a in definicion.agentes.values() for p in (*a.antes, *a.ajustes)} | set(salida)
        assert usadas & NUEVAS == (NUEVAS if nombre == "un-agente" else set()), nombre
        if nombre == "un-agente":
            assert salida[-1] == "sin_repetir"


# ── nombres internos ───────────────────────────────────────────────────────

@pytest.mark.parametrize("dijo,queda", [
    ("(fuente\u202flistar_sitios; fuente\u202fconsultar_mediciones).",
     "(fuente: la lista de sitios y las mediciones de COLFLUX)."),                                             # B13
    ("Los datos provienen de la herramienta\u202fconsultar_mediciones del proyecto COLFLUX.",
     "Los datos provienen de las mediciones del proyecto COLFLUX."),                                           # B17
    ("Fuente: consulta\u202fconsultar_mediciones del sistema COLFLUX.", "Fuente: las mediciones del sistema COLFLUX."),
    ("Fuente: resultado de registrar_medicion.", "Fuente: el registro de mediciones de COLFLUX."),
    ("ninguno tiene mediciones cargadas (campo\u202fcon_mediciones\u202f=\u202ffalse).",
     "ninguno tiene mediciones cargadas."),                                                                    # B05
    ("hay 18 sitios (lista mostrada por la herramienta listar_sitios).", "hay 18 sitios."),
    ("del conjunto de mediciones (se generó con exportar=true).", "del conjunto de mediciones."),              # S02
    ("no existen datos de COS [consultar_promedio].", "no existen datos de COS."),                             # M13
    ("(\u202fFuente: diccionario\u201124\u202f)", "(\u202fFuente: diccionario de campo\u202f)"),               # V02
    ("la unidad exacta del valor (umol_m2_s, nmol_m2_s o g_m2_h)", "la unidad exacta del valor (µmol/m²/s, nmol/m²/s o g/m²/h)"),
    ("68.5 µmol\u202f/m²\u202f/s (umol_m2_s)", "68.5 µmol/m²/s"),
    ("- IDEAM_Humedales_Flujos_PNN Chingaza_lagunaseca_10 (id 430)", "- lagunaseca 10, PNN Chingaza (número 430)"),
    ("- IDEAM_Humedales_Flujos_PNN Chingaza lagunaseca 1 (número 428)", "- lagunaseca 1, PNN Chingaza (número 428)"),
    ("(en el sitio IDEAM_Humedales_Flujos_PNN\u202fChingaza_calostros_3)", "(en el sitio calostros 3, PNN Chingaza)"),
    ("- IDEAM_COS_PNN Chingaza_Palacios_P1", "- Palacios P1, PNN Chingaza"),
])
def test_lo_interno_se_dice_con_palabras_o_se_quita(dijo, queda):
    assert en_palabras(dijo) == queda


@pytest.mark.parametrize("texto", [
    "El valor más alto es 68.5 µmol/m²/s (el 22 de enero de 2025), según las mediciones de COLFLUX.",
    "IDEAM y SWAMP son proyectos del PNN Chingaza.", "Fuente: diccionario de campo COLFLUX.",
    "Escribe a (4.676372, -73.787781) y elige [1] o [2].", "Es ALTO si el flujo de CO₂ ≥ 3.145 µmol/m²/s."])
def test_lo_demas_no_cambia(texto):
    assert en_palabras(texto) == texto


# ── no repetir ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("dijo,queda", [
    ("Hay 76 sitios con mediciones. Están en Monquetiva.\n\nHay 76 sitios con mediciones.",
     "Hay 76 sitios con mediciones. Están en Monquetiva."),
    (f"{SIN_SESION}\n\nPara descargar los datos en excel tienes que iniciar sesion en la plataforma", SIN_SESION)])
def test_una_frase_igual_sale_una_sola_vez(dijo, queda):
    assert SinRepetir().aplicar(Turno(""), dijo) == queda


@pytest.mark.parametrize("texto", [
    "El sitio 105 tiene 27 mediciones. El sitio 106 tiene 27 mediciones.",
    "La última medición fue de -3.5 en total. La última medición fue de 3.5 en total.",
    "- 5 oct 2021: -5.35 (sin unidad)\n- 5 oct 2021: -5.35 (sin unidad)",  # dos mediciones, no una repetida
    "En Caldas:\n- No hay datos.\nEn Meta:\n- No hay datos.", "Una  frase con   espacios propios."])
def test_lo_que_trae_otro_dato_se_queda(texto):
    assert SinRepetir().aplicar(Turno(""), texto) == texto


def test_como_descargar_lo_dice_solo_el_aviso():
    turno = Turno("mediciones de Guatavita", hubo_datos=True)
    dijo = "Hay 2.067 mediciones. Inicia sesión en la plataforma para descargarlas."
    assert ExcelConSesion(object(), []).aplicar(turno, dijo) == f"Hay 2.067 mediciones.\n\n{SIN_SESION}"


# ── la fecha de hoy ────────────────────────────────────────────────────────

def test_la_fecha_va_en_el_mensaje_y_no_en_lo_que_se_guarda():
    turno = Turno("¿cómo me inscribo?", mensajes=[Message("user", "hola"), Message("assistant", "Hola."),
                                                  Message("user", "¿cómo me inscribo?")])
    FechaDeHoy(lambda: date(2026, 12, 28)).preparar(turno)
    assert "Hoy es lunes 28 de diciembre de 2026." in turno.mensajes[-1].text
    assert turno.mensajes[0].text == "hola" and turno.texto == "¿cómo me inscribo?"
    assert "pasado" not in turno.mensajes[-1].text  # en general hacía decir «COLFLUX fue un proyecto»


@pytest.mark.parametrize("fecha,paso", [
    ("Septiembre de 2026 · Leticia", True), ("21 al 24 de agosto de 2026", True), ("9, 11 y 13 de mayo de 2026", True),
    ("27 de diciembre de 2026", True), ("28 de diciembre de 2026", False), ("Diciembre de 2026", False),
    ("30 de noviembre de 2026 al 5 de enero de 2027", False), ("2 de marzo de 2027", False), ("Próximamente", False)])
def test_solo_los_eventos_con_fecha_cumplida_se_senalan(fecha, paso):
    resultado = {"resultados": [{"content": f"Curso\nFecha de Curso: {fecha}\nCOLFLUX es un proyecto."}]}
    sale = EventosPasados(lambda: date(2026, 12, 28)).ajustar("buscar_documentos", resultado)
    assert sale.get("eventos_que_ya_pasaron") == ([f"Curso ({fecha})"] if paso else None)
    assert ("va en presente" in sale.get("nota_eventos", "")) == paso


def test_sin_eventos_no_se_dice_nada_del_tiempo():
    pieza = EventosPasados(lambda: date(2026, 12, 28))
    entrevista = {"resultados": [{"content": "Fecha: 12 de julio de 2026\nLa Ley 1448 de 2011."}]}
    assert pieza.ajustar("buscar_documentos", entrevista) == entrevista
    assert pieza.ajustar("listar_sitios", {"sitios": []}) == {"sitios": []}


# ── la vereda, los valores «típicos» y el Excel sin sesión ─────────────────

@pytest.mark.parametrize("texto,respuesta,agrega", [
    ("¿qué sitios hay en Guatavita?", "Hay 76 sitios.", True), ("¿qué sitios hay en Guatavita?", "Hay 76 en Monquetiva.", False),
    ("¿cuánto metano hay en Guatavita?", "Hay 76 sitios.", False)])
def test_la_vereda_se_dice_si_preguntan_por_los_sitios(texto, respuesta, agrega):
    pieza, turno = DecirVereda(), Turno(texto)
    pieza.al_usar_herramienta(turno, "listar_sitios", {"municipio": "Guatavita"}, {"vereda_comun": "MONQUETIVA"})
    assert pieza.aplicar(turno, respuesta) == respuesta + ("\n\nTodos están en la vereda Monquetiva." if agrega else "")


@pytest.mark.parametrize("dijo,trae,queda", [
    ("Las últimas son de 0,01‑0,17 µmol/m²/s, valores típicos para la zona. Hay 1 162.", "",
     "Las últimas son de 0,01‑0,17 µmol/m²/s. Hay 1 162."),
    ("Hay 5. Son valores habituales en esta región.", "", "Hay 5."),
    ("Son valores típicos para la zona. Hay 5.", "rango típico", "Son valores típicos para la zona. Hay 5."),
    ("Hay 5. No se indica si es típico de la zona.", "", "Hay 5. No se indica si es típico de la zona."),
    ("Hay 5. El frailejón es una planta típica de los páramos.", "", "Hay 5. El frailejón es una planta típica de los páramos.")])
def test_que_un_valor_es_tipico_necesita_fuente(dijo, trae, queda):
    pieza = SoloConFuente()
    turno = Turno("¿cuánto metano hay?", mensajes=[Message("tool", "", tool_result={"valor": 5, "nota": trae})])
    pieza.al_usar_herramienta(turno, "consultar_mediciones", {}, {"total_mediciones": 5})
    assert pieza.aplicar(turno, dijo) == queda


@pytest.mark.parametrize("dijo,resumen", [
    ("No se pudo preparar el Excel. Fuente: mediciones de COLFLUX.", True), ("Hay 2.067 mediciones de CO2.", False)])
def test_sin_sesion_el_excel_dice_al_menos_que_hay(dijo, resumen):
    consulta = {"gas": "CO2", "ambito": "municipio GUATAVITA", "total_mediciones": 2067, "desde": "2021-04-29", "hasta": "2025-01-22"}
    turno = Turno("quiero los datos de Guatavita en Excel", mensajes=[
        Message("tool", "", tool_name="consultar_mediciones", tool_result=consulta)] * 2, sin_excel=SIN_SESION)
    sale = ExcelConSesion(SimpleNamespace(), []).aplicar(turno, dijo)
    hay = "Hay 2067 mediciones de CO2 (municipio Guatavita), entre el 29 de abril de 2021 y el 22 de enero de 2025."
    assert sale == f"{SIN_SESION}\n\n{hay if resumen else dijo}"


# ── registrar una medición ─────────────────────────────────────────────────

DICTADO = "medí metano en lagunaseca ayer, 25 nmol, de noche"
ENTENDIDO = ("Hasta ahora entendí: 25 de CH4, el 27 de diciembre de 2026, de noche. Si algo está mal, "
             "dímelo.")
RECIBIDO = {"gas": "CH4", "valor": 25.0, "condicion_luz": "noche", "fecha": "2026-12-27"}


def registrar(resultado, respuesta, **turno):
    pieza, t = RegistroClaro(), Turno(DICTADO, con_sesion=True, herramientas_usadas=["registrar_medicion"], **turno)
    pieza.al_usar_herramienta(t, "registrar_medicion", {}, resultado)
    return pieza.aplicar(t, respuesta)


def test_empieza_por_lo_que_entendio_y_lo_que_falta():
    assert registrar({"completa": False, "recibido": RECIBIDO}, "¿Cuál sitio?") == (
        f"{APERTURA}\n\n¿Cuál sitio?\n\n{ENTENDIDO}")


@pytest.mark.parametrize("dijo", [
    f"Anotado: registré 25 de CH4, con fecha de ayer. {APERTURA}\n¿Cuál sitio?", "Quedó registrada. ¿Cuál sitio?"])
def test_mientras_falte_algo_no_dice_que_ya_quedo_registrada(dijo):
    assert registrar({"completa": False, "recibido": RECIBIDO}, dijo) == f"{APERTURA}\n\n¿Cuál sitio?\n\n{ENTENDIDO}"


def test_lo_que_iba_antes_de_la_apertura_no_se_pierde():
    dijo = f"Hay varios sitios con ese nombre. {APERTURA} ¿Cuál es? Dímelo para que la registre."
    r = registrar({"completa": False, "recibido": {}}, dijo)
    assert r.startswith(APERTURA) and "Hay varios sitios" in r and "para que la registre" in r


def test_no_lo_agrega_si_ya_lo_dijo_o_si_no_falta_nada():
    dicho = f"{APERTURA}\n\n¿Cuál sitio?\n\nEsto entendí: 25 de metano."
    assert registrar({"completa": False, "recibido": RECIBIDO}, dicho) == dicho
    propuesta = PendingConfirmation(id="", tool_name="guardar_medicion", arguments={})
    assert registrar({"completa": True}, "Escribe «confirmo».", propuesta=propuesta) == "Escribe «confirmo»."
    assert registrar({"error": "Inicia sesión."}, "Inicia sesión.") == "Inicia sesión."


def test_sin_la_herramienta_solo_abre_y_no_dice_que_entendio():
    aplicar = RegistroClaro().aplicar
    assert aplicar(Turno(DICTADO, con_sesion=True), "¿Cuál sitio?") == f"{APERTURA}\n\n¿Cuál sitio?"
    assert aplicar(Turno("¿cuánto metano hay?", con_sesion=True), "¿Cuál sitio?") == "¿Cuál sitio?"


# ── la frase del diccionario ───────────────────────────────────────────────

def frase(contenido):
    regla = replace(car._regla("Agua café / color té"), contenido=contenido, nivel="ALTO", gas="CO2")
    pieza = FraseDiccionario(car._Reglas({("CO2", "umol_m2_s", 5.9): regla}), True, True, True)
    turno = Turno("última de CO2 en el sitio 105")
    pieza.al_usar_herramienta(turno, "consultar_ultima_medicion", {"variable": "CO2", "sitio": "105"},
                              {"ultima": {"valor": 5.9, "unidad": "umol_m2_s"}})
    return turno.frase_diccionario


def test_la_frase_dice_que_tan_alto_es_y_que_se_observa():
    inicio = ("Según el diccionario de campo, la última medición (5.9 µmol/m²/s) es un nivel alto de CO2. Con un nivel "
              "así es posible observar «Agua café» en ese lugar")
    assert frase("Definición ecológica: Agua con materia orgánica disuelta o arrastrada. Variable asociada: Flujo de "
                 "CO2.") == f"{inicio}: agua con materia orgánica disuelta o arrastrada."
    assert frase("sin definición") == f"{inicio}."


@pytest.mark.parametrize("sitio_pedido,sale", [("105", True), ("428,429", False)])
def test_la_frase_no_sale_si_se_consulto_un_lugar_entero(sitio_pedido, sale):
    pieza = FraseDiccionario(car._Reglas({("CO2", "umol_m2_s", 5.9): car._regla("Agua café / color té")}), True, True)
    turno = Turno("CO2 en lagunaseca")
    pieza.al_usar_herramienta(turno, "consultar_mediciones", {"gas": "CO2", "sitio": sitio_pedido},
                              {"mayor_por_unidad": {"umol_m2_s": {"valor": 5.9}}})
    assert bool(turno.frase_diccionario) == sale


def test_la_frase_no_sale_si_el_sitio_era_un_municipio():
    pieza = FraseDiccionario(car._Reglas({("CH4", "umol_m2_s", 68.5): car._regla("Olor a huevo podrido")}), True, True)
    turno = Turno("oiga y el metano en guatavita como va")
    pieza.al_usar_herramienta(turno, "consultar_mediciones", {"gas": "CH4", "sitio": "guatavita"},
                              {"sitios": [{"id": 1}, {"id": 2}], "mayor_por_unidad": {"umol_m2_s": {"valor": 68.5}}})
    assert turno.frase_diccionario is None


CODIGOS = [f"IDEAM_Humedales_Flujos_PNN Chingaza_lagunaseca_{n} (id {420 + n})" for n in range(8, 16)]


def pregunta_el_sitio(opciones, dijo):
    pieza, turno = RegistroClaro(), Turno("medí metano en lagunaseca ayer, 25 nmol, de noche", con_sesion=True)
    pieza.al_usar_herramienta(turno, "registrar_medicion", {}, {
        "completa": False, "recibido": {"gas": "CH4"}, "faltan": [], "problemas": [], "opciones_de_sitio": opciones})
    return pieza.aplicar(turno, dijo)


def test_si_hay_varios_sitios_pregunta_cual_con_opciones():
    dicho = pregunta_el_sitio(CODIGOS, "¿A cuál de los sitios te refieres? ¿En qué unidad está el valor? "
                                       "¿Cuál es la fecha?")
    assert dicho.startswith("Para registrar tu medición me falta lo siguiente:\n\n¿En cuál sitio fue? Hay 8 con ese "
                            "nombre, por ejemplo: lagunaseca 8, PNN Chingaza (número 428); ")
    assert "¿En qué unidad está el valor? ¿Cuál es la fecha?" in dicho
    assert "te refieres" not in dicho and "IDEAM_" not in dicho
    assert "¿En cuál sitio fue: lagunaseca 8, PNN Chingaza (número 428); lagunaseca 9" in pregunta_el_sitio(CODIGOS[:2], "")
    assert "sitio" not in pregunta_el_sitio([], "¿Fue de día o de noche?")
    assert "¿En cuál sitio fue" not in pregunta_el_sitio(CODIGOS[:2], "- lagunaseca 8 (número 428)\n- lagunaseca 9 (número 429)")


# ── solo lo que tiene fuente ───────────────────────────────────────────────

def con_fuente(dijo, *resultados, herramienta="buscar_documentos"):
    pieza, turno = SoloConFuente(), Turno("")
    for resultado in resultados:
        turno.mensajes.append(Message(role="tool", tool_name=herramienta, tool_result=resultado))
        pieza.al_usar_herramienta(turno, herramienta, {}, resultado)
    return pieza.aplicar(turno, dijo)


WIKI = {"resultados": [{"content": "El diplomado dura 100 horas y es en Leticia."}]}
INVENTADO = "La inscripción se gestionaba en la wiki, donde había un formulario y los datos de contacto para registrarse."


def test_un_contacto_que_ninguna_fuente_trae_se_quita():
    assert con_fuente(f"El diplomado es en Leticia. {INVENTADO}", WIKI) == f"El diplomado es en Leticia. {SIN_CONTACTO}"
    assert con_fuente("Escribe a info@colflux.co.", WIKI) == SIN_CONTACTO


EN_UNA_FRASE = ("Para inscribirte al taller, que es presencial, llena el formulario de la página. (Información extraída de la "
                "wiki de COLFLUX).")


def test_si_solo_queda_la_cita_de_la_fuente_no_se_deja_suelta():
    assert con_fuente(EN_UNA_FRASE, WIKI) == SIN_CONTACTO
    assert con_fuente("Llena el formulario. Fuente: wiki de COLFLUX.", WIKI) == SIN_CONTACTO


@pytest.mark.parametrize("dijo,pide", [
    (EN_UNA_FRASE, True), ("Sigue estos pasos:\n1. Prepara una carta para la vereda.\n2. Envía un correo.\n"
                          "3. Propón una fecha para la visita.", True), ("Escribe un correo a los organizadores.", True),
    ("El diplomado dura 100 horas y es en Leticia. " + INVENTADO, False),  # queda lo útil
    ("La wiki no dice cómo inscribirse.", False), ("Dura 100 horas.", False)])
def test_se_pide_de_nuevo_solo_si_no_quedaria_nada_util(dijo, pide):
    turno = Turno("", mensajes=[Message(role="tool", tool_name="buscar_documentos", tool_result=WIKI)])
    assert SoloConFuente().pedir_de_nuevo(turno, dijo) == (PIDE_SIN_INVENTAR if pide else None)
    assert SoloConFuente().pedir_de_nuevo(Turno(""), dijo) is None  # respuesta fija, sin consultar nada


@pytest.mark.parametrize("pregunta,dijo,queda", [
    ("la mata está mordida por debajo", "No está tal cual en el diccionario, pero se parece a “la mata está mordida por debajo”. ¿Qué más nota?",
     "No está tal cual en el diccionario. ¿Qué más nota?"),
    ("el charco está rosado", "No está tal cual, pero se parece a «Charco rosado». ¿Qué más nota?", "No está tal cual. ¿Qué más nota?"),
    ("el charco está rosado", "No está tal cual, pero se parece a «Agua café / color té».",
     "No está tal cual, pero se parece a «Agua café / color té».")])
def test_una_expresion_no_se_parece_a_ella_misma(pregunta, dijo, queda):
    turno = Turno(pregunta, mensajes=[Message(role="tool", tool_name="buscar_diccionario", tool_result={"resultados": []})])
    assert SoloConFuente().aplicar(turno, dijo) == queda


@pytest.mark.parametrize("segunda,sale", [
    (dice("El taller es presencial y no encontré cómo inscribirse."), "El taller es presencial y no encontré cómo inscribirse."),
    (dice(EN_UNA_FRASE), SIN_CONTACTO)])  # si insiste, no se le pide otra vez
def test_el_modelo_la_escribe_de_nuevo_una_sola_vez(segunda, sale):
    definicion = motor.definir(lambda d: (
        d["agentes"]["general"].update({"max_vueltas": 4, "antes": [], "cierre_obligado": True}),
        d["entradas"]["texto"].update({"salida": ["solo_con_fuente"]})))
    modelo = cierre.Modelo(pide(("buscar_documentos", {"texto": "taller"})), dice(EN_UNA_FRASE), segunda)
    orquestador, _, _ = motor.armar(definicion, modelo, {"buscar_documentos": WIKI})
    assert orquestador.respond("¿cómo me inscribo al taller?", "ana")["answer"] == sale
    assert [PIDE_SIN_INVENTAR in ll["prompt"] for ll in modelo.llamadas] == [False, False, True]


@pytest.mark.parametrize("dijo,trae", [
    ("Puedes reportarlo con el formulario web.", "Reporta con el Formulario web."),
    ("Escribe a ana@x.co.", "Contacto: ana@x.co."),
    ("La wiki no trae un formulario ni un correo.", ""), ("El suelo está en contacto con el agua.", "")])
def test_el_que_si_esta_o_se_niega_se_queda(dijo, trae):
    assert con_fuente(dijo, {"resultados": [{"content": trae}]}) == dijo


def test_una_respuesta_fija_no_se_toca():
    assert con_fuente("Escribe tu correo y tu contraseña, y toca «Ingresar».") == "Escribe tu correo y tu contraseña, y toca «Ingresar»."


def test_lo_que_ya_se_dijo_en_la_conversacion_cuenta_como_fuente():
    turno = Turno("¿y dónde está?", historial=[Message(role="assistant", text="Se reporta con un formulario.")])
    turno.mensajes.append(Message(role="tool", tool_name="buscar_documentos", tool_result=WIKI))
    assert SoloConFuente().aplicar(turno, "El formulario está en Reportar.") == "El formulario está en Reportar."


CURSO = {"resultados": [{"content": "Curso de alto nivel\n📅Septiembre 2026 📍Leticia"}]}


@pytest.mark.parametrize("dijo,queda", [
    # De Cerebras (W05): lo que sí sale de la wiki se conserva.
    ("Según la wiki, el curso es en septiembre de 2026 en Leticia y la inscripción se gestionó a través de la página.",
     f"Según la wiki, el curso es en septiembre de 2026 en Leticia. {SIN_CONTACTO}"),
    ("La inscripción aún no está abierta; se anunciará en la wiki.", SIN_CONTACTO),
    # También de Cerebras: que diga «no se especifican» no vuelve cierto lo que afirmó antes.
    ("La información indica que la inscripción se gestionó en la página, pero no se especifican pasos ni formularios.",
     "No se especifican pasos ni formularios."),
    ("La wiki no trae el costo, pero la inscripción es gratuita.", SIN_CONTACTO),
    ("El encuentro es gratuito. Es en Leticia.", f"Es en Leticia. {SIN_CONTACTO}"),
    ("Debes postularte en la convocatoria.", SIN_CONTACTO)])
def test_un_tramite_que_ninguna_fuente_trae_se_quita_en_cualquier_tema(dijo, queda):
    assert con_fuente(dijo, CURSO) == queda


@pytest.mark.parametrize("dijo", [
    "No encontré en la wiki cómo inscribirse ni el costo.", "La wiki no menciona requisitos.",
    "Va en la guía (fuente: https://x.io/context/requisitos/f59/).",
    "No encontré los pasos, el costo y los requisitos.", "La inscripción no se detalla en la wiki.",
    "No se detallan los pasos de inscripción.", "No tengo información sobre el proceso de inscripción.",
    "El curso es en Leticia."])
def test_decir_que_no_esta_se_queda(dijo):
    assert con_fuente(dijo, CURSO) == dijo


def test_no_repite_que_no_lo_encontro_ni_deja_los_pasos_a_medias():
    assert con_fuente("La inscripción se hace en la página. No se detallan más pasos.", CURSO) == "No se detallan más pasos."
    assert con_fuente("1. Abre la página.\n2. Llena el formulario.\nEso es todo.", CURSO) \
        == SIN_CONTACTO  # «1, 2, 4» engaña; antes se le pide al modelo escribirla de nuevo
    assert con_fuente("- Es en Leticia.\n- Llena el formulario.", CURSO) == f"- Es en Leticia. {SIN_CONTACTO}"
    assert con_fuente("Te recomiendo contactar al equipo del proyecto.", CURSO).startswith("Te recomiendo")


def test_el_tramite_que_la_fuente_si_trae_se_queda():
    dijo = "Para inscribirte, llena el formulario."
    assert con_fuente(dijo, {"resultados": [{"content": "Inscripciones: formulario en la página."}]}) == dijo


def test_que_la_persona_lo_pregunte_no_es_fuente():
    turno = Turno("¿hay un formulario para la inscripción?")
    turno.mensajes.append(Message(role="tool", tool_name="buscar_documentos", tool_result=CURSO))
    assert SoloConFuente().aplicar(turno, "Sí, hay un formulario para la inscripción.") == SIN_CONTACTO


@pytest.mark.parametrize("dijo,queda", [
    ("Las 10 mediciones más recientes son, por ejemplo, ‑5.35 y ‑2.65.",
     "Algunas de las mediciones más recientes son, por ejemplo, ‑5.35 y ‑2.65."),
    ("Se ven los cinco valores más altos, como 5,68 y 4.", "Se ven algunos de los valores más altos, como 5,68 y 4."),
    ("Las diez más recientes son:\n\n- 1\n- 2", "Algunas de las más recientes son:\n\n- 1\n- 2"),
    ("Las dos más recientes son:\n- 1\n- 2", None), ("Las 10 más recientes van de -6,4 a 7,46.", None),
    ("Solo se muestran las 10 mediciones más recientes; el resto no.", None),
    ("Las 5 más recientes fueron 0.16, 0.19, 0.16, 0.19 y 0.14.", None)])
def test_no_anuncia_mas_de_las_que_escribe(dijo, queda):
    assert CuantasMuestra().aplicar(Turno(""), dijo) == (queda or dijo)


SUPUESTO = ("Sin embargo, la mitad de las muestras supera el 9.7 % de carbono, lo que sugiere que en Caldas "
            "probablemente esté alrededor de ese rango.")


def test_no_supone_una_cifra_para_un_lugar_sin_datos():
    def dice(dijo, *resultados):
        return con_fuente(dijo, *resultados, herramienta="consultar_promedio")
    assert dice(f"No hay datos de Caldas. {SUPUESTO}", {"sin_datos": True}) == "No hay datos de Caldas."
    for sin_cambio in ((SUPUESTO, {"promedio": 9.7}), (SUPUESTO, {"sin_datos": True}, {"promedio": 9.7}), (SUPUESTO,),
                       ("Probablemente aún no se ha medido.", {"sin_datos": True})):
        assert dice(*sin_cambio) == sin_cambio[0]


@pytest.mark.parametrize("dijo,queda", [
    ("Es una señal de condiciones fuertemente reductoras (poco oxígeno).",
     "Es una señal de muy poco oxígeno en el suelo o en el agua."),
    ("señala condiciones fuertemente reductoras y una regla", "señala muy poco oxígeno en el suelo o en el agua y una regla"),
    ("Se forma bajo condiciones anaeróbicas.", "Se forma con muy poco oxígeno."),
    ("por descomposición anaeróbica", "por descomposición sin oxígeno"),
    ("confirma que el ambiente es anóxico.", "confirma que el ambiente tiene muy poco oxígeno."),
    ("indica ambientes anóxicos con metano", "indica ambientes con muy poco oxígeno con metano"),
    ("señal de anoxia", "señal de falta de oxígeno"), ("bacterias anaerobias", "bacterias anaerobias"),
    ("Las condiciones de luz son de noche.", "Las condiciones de luz son de noche.")])
def test_lo_tecnico_se_dice_con_palabras_sencillas(dijo, queda):
    assert PalabrasSencillas().aplicar(Turno(""), dijo) == queda


def test_si_pregunta_por_la_palabra_tecnica_no_se_cambia():
    dicho = "Las condiciones anaerobias son ambientes sin oxígeno."
    assert PalabrasSencillas().aplicar(Turno("¿qué son las condiciones anaerobias?"), dicho) == dicho


# ── lo que se observa en campo ─────────────────────────────────────────────

CERCANOS = [{"source": f"diccionario-0{n} {t}", "content": t, "score": 0.82} for n, t in
            enumerate(("Agua café / color té", "Olor a huevo podrido / podrido", "Olor a pantano", "Suelo firme"), 1)]


def previo(texto, temas, **opciones):
    class Diccionario:
        def call_tool(self, *_):
            return {"resultados": CERCANOS, "sources": CERCANOS}
    turno = Turno(texto, disponibles=[ToolSpec("buscar_diccionario", "", {})], temas=tuple(temas),
                  clasificacion=Clasificacion(0.7, temas))
    DiccionarioPrevio(Diccionario(), 0.86, 2, True, **opciones).preparar(turno)
    return turno


VERDOSA = "el agua esta como verdosa y huele feo que puede ser"


def test_una_observacion_sin_termino_recibe_los_mas_cercanos():
    turno = previo(VERDOSA, {"campo": 0.96}, cercanos_si_describe=3)
    entregado = turno.mensajes[-1].tool_result
    assert [r["termino"] for r in entregado["resultados"]] == [
        "Agua café / color té", "Olor a huevo podrido / podrido", "Olor a pantano"]
    assert "es una pregunta del proyecto" in entregado["nota"] and "No está tal cual" in entregado["nota"]
    # El prompt lo permite para «lo que altera» estos ecosistemas, y con eso agregaba algas.
    assert "no vale el conocimiento general" in entregado["nota"]
    assert turno.herramientas_usadas == ["buscar_diccionario"] and not turno.hay_terminos and len(turno.fuentes) == 3


@pytest.mark.parametrize("texto,terminos", [
    ("la laguna se ve lechosa", ["Agua café / color té"]), ("el barro está pegajoso", ["Suelo firme"]),
    ("el frailejón está morado", []),  # ninguno habla de plantas
    ("está como raro todo por aquí", ["Agua café / color té", "Olor a huevo podrido / podrido", "Olor a pantano"])])
def test_los_cercanos_hablan_de_lo_que_se_observo(texto, terminos):
    turno = previo(texto, {"campo": 0.96}, cercanos_si_describe=3)
    entregado = turno.mensajes[-1].tool_result
    assert [r["termino"] for r in entregado["resultados"]] == terminos and len(turno.fuentes) == len(terminos)
    assert "no la rechaces" in entregado["nota"] and ("pero se parece a" in entregado["nota"]) == bool(terminos)


def test_si_la_busqueda_falla_no_se_dice_que_no_esta():
    class Caido:
        def call_tool(self, *_):
            raise RuntimeError
    turno = Turno(VERDOSA, disponibles=[ToolSpec("buscar_diccionario", "", {})], temas=("campo",),
                  clasificacion=Clasificacion(0.7, {"campo": 0.96}))
    DiccionarioPrevio(Caido(), 0.86, 2, True, cercanos_si_describe=3).preparar(turno)
    assert turno.mensajes == []


@pytest.mark.parametrize("texto,temas,opciones", [
    (VERDOSA, {"campo": 0.96}, {}), (VERDOSA, {"campo": 0.4, "datos": 0.9}, {"cercanos_si_describe": 3}),
    ("¿qué es un bono de carbono?", {"campo": 0.95}, {"cercanos_si_describe": 3}),
    ("¿qué es el estándar BADM de AmeriFlux?", {"campo": 0.89}, {"cercanos_si_describe": 3}),
    ("¿por qué los páramos son importantes para el agua de Bogotá?", {"campo": 0.68}, {"cercanos_si_describe": 3})])
def test_lo_que_no_describe_una_observacion_no_los_recibe(texto, temas, opciones):
    assert previo(texto, temas, **opciones).mensajes == []


# ── todo el lugar ──────────────────────────────────────────────────────────

LAGUNA = "IDEAM_Humedales_Flujos_PNN Chingaza_lagunaseca_{}"
# OTRO queda a 3 km de PUNTO, y LEJOS, a unos 170.
PUNTO, OTRO, LEJOS = (4.676372, -73.787781), (4.70, -73.80), (4.86, -75.33)


class ConLugares(Tools):
    def call_tool(self, nombre, argumentos):
        return agrupar_sitios(**argumentos) if nombre == "agrupar_sitios" else super().call_tool(nombre, argumentos)


def registro(n, punto=PUNTO, nombre=LAGUNA, **lugar):
    return {**sitio(n, nombre.format(n), **lugar), "latitud": punto[0], "longitud": punto[1]}


@pytest.fixture
def plataforma(backend, monkeypatch):  # noqa: F811
    """(sitios, medir): `medir(ids)` les pone una medición; los demás no tienen."""
    sitios, mediciones = backend

    def medir(ids):
        mediciones.extend({"sitio_id": n, "sitio_nombre": LAGUNA.format(n), "fecha": "2021-10-05", "valor": 1.0,
                           "unidad": None} for n in ids)

    monkeypatch.setattr(backend_client, "get_resumen", lambda *_, **__: {"features": [
        {"properties": {"id": m["sitio_id"], "promedio": 1.0}} for m in mediciones]})
    return sitios, medir


@pytest.fixture
def laguna(plataforma):
    sitios, medir = plataforma
    sitios += [registro(n) for n in range(20, 27)]
    medir((20, 21))
    return sitios


def consultar(herramienta, argumentos, minimo=7, opciones=5, texto=""):
    turno, tools = Turno(texto), ConLugares()
    piezas = [TodoElLugar(tools, minimo, opciones), LugarConsultado(tools, 5)]
    enviados, aviso = piezas[0].revisar_argumentos(turno, herramienta, argumentos)
    resultado = tools.call_tool(herramienta, enviados)
    for pieza in piezas:
        resultado = pieza.ajustar_en_turno(turno, herramienta, resultado, argumentos)
    return enviados, aviso, resultado


CO2 = {"gas": "CO2", "sitio": "lagunaseca"}


def test_muchos_registros_en_un_punto_se_consultan_enteros(laguna):
    enviados, aviso, resultado = consultar("consultar_mediciones", {**CO2, "exportar": True})
    assert enviados == {"gas": "CO2", "exportar": True, "sitio": "20,21,22,23,24,25,26"}
    assert "7 sitios registrados en el mismo punto" in aviso and "PNN Chingaza" in aviso and CIERRE in aviso
    assert resultado["total_mediciones"] == 2 and resultado["registros_con_mediciones"] == 2
    assert "preguntar_cual" not in resultado and "preguntar_lugar" not in resultado
    assert "IDEAM_" not in str({k: v for k, v in resultado.items() if k != "exportar"})
    assert len(resultado["exportar"]["filas"]) == 2  # el Excel sí dice de qué registro es cada fila


@pytest.mark.parametrize("cuantos", [50, 51, 200])
def test_no_hay_tope_de_registros(plataforma, cuantos):
    sitios, medir = plataforma
    sitios += [registro(n) for n in range(1000, 1000 + cuantos)]
    medir(range(1000, 1000 + cuantos))
    resultado = consultar("consultar_mediciones", CO2)[2]
    assert resultado["total_mediciones"] == resultado["registros_con_mediciones"] == cuantos


@pytest.mark.parametrize("municipio", ["FOMEQUE", None])
def test_un_lugar_grande_es_uno_solo_aunque_sus_puntos_esten_lejos(plataforma, municipio):
    """Con el mismo municipio, a cualquier distancia; sin él, mientras haya otro punto suyo a 20 km o menos."""
    sitios, medir = plataforma
    sitios += [registro(n, (4.0 + n / 10, -73.5), municipio=municipio) for n in range(20)]  # 11 km entre uno y otro
    medir(range(0, 20, 2))
    _, aviso, resultado = consultar("consultar_mediciones", CO2)
    assert "20 sitios registrados en 20 puntos, el más lejano a 211,3 km" in aviso
    assert (resultado["total_mediciones"], resultado["puntos_con_mediciones"]) == (10, 10)


@pytest.mark.parametrize("punto,entra", [(OTRO, True), (LEJOS, False)])
def test_el_que_no_trae_municipio_va_con_el_mas_cercano_de_su_nombre(laguna, plataforma, punto, entra):
    laguna[0]["municipio"] = "FOMEQUE"
    laguna.append(registro(30, punto))
    plataforma[1]((30,))
    resultado = consultar("consultar_mediciones", CO2)[2]
    assert (resultado.get("total_mediciones") == 3) == entra and ("preguntar_lugar" in resultado) == (not entra)


def test_el_que_no_trae_municipio_no_une_dos_municipios(plataforma):
    sitios, medir = plataforma
    sitios += [registro(n, (4.0, -73.0), municipio="A") for n in range(4)]
    sitios += [registro(n, (4.2, -73.0), municipio="B") for n in range(4, 8)] + [registro(8, (4.09, -73.0))]
    medir(range(9))
    lugares = agrupar_sitios("lagunaseca")["lugares"]
    assert [(x["municipio"], x["registros"], len(x["puntos"])) for x in lugares] == [("A", 5, 2), ("B", 4, 1)]


def test_con_la_vereda_solo_salen_los_puntos_que_registran_otra(plataforma):
    sitios, _ = plataforma
    sitios += [registro(n, (4.0 + n / 100, -73.0), municipio="A", vereda=v) for n, v in enumerate("XY")]
    sitios += [registro(2, (4.02, -73.0), municipio="A")]
    [lugar] = agrupar_sitios("lagunaseca", vereda="X")["lugares"]
    assert [p["ids"] for p in lugar["puntos"]] == [[0], [2]]


def test_los_que_no_tienen_coordenadas_no_bloquean_y_se_dice(laguna):
    laguna.append(registro(30, (None, None)))
    _, aviso, resultado = consultar("consultar_mediciones", CO2)
    assert resultado["total_mediciones"] == 2 and "1 registro con ese nombre sin coordenadas" in aviso


def test_otro_lugar_sin_mediciones_no_hace_preguntar(laguna):
    laguna.append(registro(30, LEJOS))
    _, aviso, resultado = consultar("consultar_mediciones", CO2)
    assert resultado["total_mediciones"] == 2 and "Hay otro lugar con ese nombre o uno parecido, sin mediciones" in aviso


@pytest.fixture
def dos_lugares(laguna, plataforma):
    """lagunaseca en FOMEQUE (7 registros, 2 con una medición) y en GUASCA (2, y uno no trae el municipio)."""
    laguna[0]["municipio"] = "FOMEQUE"
    laguna += [registro(30, OTRO, municipio="GUASCA"), registro(31, OTRO)]
    plataforma[1]((30, 31))
    return laguna


def test_en_municipios_distintos_pregunta_por_lugares_y_no_por_codigos(dos_lugares):
    for argumentos in (CO2, {**CO2, "exportar": True}):
        resultado = consultar("consultar_mediciones", argumentos)[2]
        assert set(resultado) == {LUGAR_COMPLETO, "preguntar_lugar"}  # ni cifras ni filas de uno elegido al azar
    assert resultado["preguntar_lugar"]["opciones"] == [
        "«lagunaseca» (PNN Chingaza, municipio FOMEQUE)", "«lagunaseca» (PNN Chingaza, municipio GUASCA)"]
    assert "preguntar_lugar" in consultar("consultar_ultima_medicion", {"variable": "CO2", "sitio": "lagunaseca"})[2]
    # Al decir el municipio queda uno, con todos sus registros aunque algunos no lo traigan.
    assert consultar("consultar_mediciones", {**CO2, "municipio": "Guasca"})[2]["total_mediciones"] == 2


@pytest.mark.parametrize("dijo", ["todos", "los dos", "muéstrame ambos"])
def test_si_los_pide_todos_se_consultan_juntos_y_se_cuentan_aparte(dos_lugares, dijo):
    _, aviso, resultado = consultar("consultar_mediciones", CO2, texto=dijo)
    assert "no los sumes" in aviso and [(x["lugar"][-8:], x["mediciones"], x["maximo_por_unidad"])
                                        for x in resultado["por_lugar"]] == [
        ("FOMEQUE)", 2, {"sin unidad": 1.0}), (" GUASCA)", 2, {"sin unidad": 1.0})]
    assert all(m["lugar"] for m in resultado["mediciones"]) and "IDEAM_" not in str(resultado)


def test_si_se_describen_igual_los_distingue_el_punto(laguna, plataforma):
    laguna.append(registro(30, LEJOS, nombre="IDEAM_COS_PNN Chingaza_LagunaSeca_P1"))
    plataforma[1]((30,))
    una, otra = consultar("consultar_mediciones", CO2)[2]["preguntar_lugar"]["opciones"]
    assert una == "«lagunaseca» (PNN Chingaza), punto 4.67637, -73.78778"
    assert otra.startswith("«LagunaSeca» (PNN Chingaza), punto 4.86000, -75.33000 (a 17")


@pytest.mark.parametrize("latitud,longitud,total", [(4.67637, -73.78778, 2), (4.7, -73.8, 1)])
def test_se_puede_pedir_un_solo_punto_del_lugar(laguna, plataforma, latitud, longitud, total):
    laguna.append(registro(30, OTRO))
    plataforma[1]((30,))
    assert consultar("consultar_mediciones", CO2)[2]["total_mediciones"] == 3
    assert consultar("consultar_mediciones", {**CO2, "latitud": latitud, "longitud": longitud})[2][
        "total_mediciones"] == total


def test_en_los_archivos_se_busca_por_el_nombre_y_no_por_los_numeros(laguna, monkeypatch):
    monkeypatch.setattr(backend_client, "get_mediciones", lambda **_: [])
    resultado = consultar("consultar_mediciones", CO2)[2]
    assert resultado["sin_datos"] and resultado["consultar_tambien"]["argumentos"]["terminos"] == ["CO2", "lagunaseca"]


def test_con_mas_lugares_que_opciones_lo_dice(plataforma):
    sitios, medir = plataforma
    sitios += [registro(n, (4.0 + n / 100, -73.0), municipio=f"M{n}") for n in range(10)]
    medir(range(10))
    pregunta = consultar("consultar_mediciones", CO2, opciones=3)[2]["preguntar_lugar"]
    assert len(pregunta["opciones"]) == 3 and "di que hay 10" in pregunta["nota"]


def test_no_mezcla_lugares_de_otro_nombre_en_la_misma_coordenada(laguna, plataforma):
    laguna.append(registro(30, nombre="ChocolatalBCons"))
    plataforma[1]((30,))
    assert consultar("consultar_mediciones", CO2)[2]["total_mediciones"] == 2


@pytest.mark.parametrize("responde", [{"error": "Herramienta desconocida"}, {"result": "Unknown tool"}])
def test_si_el_servidor_no_agrupa_se_pregunta_como_antes(laguna, monkeypatch, responde):
    monkeypatch.setattr("test_respuestas_claras.agrupar_sitios", lambda **_: responde)
    enviados, aviso, resultado = consultar("consultar_mediciones", CO2)
    assert enviados == CO2 and aviso is None and "preguntar_cual" in resultado


def test_un_registro_en_particular_se_puede_pedir_por_su_nombre(laguna):
    laguna[0]["nombre"] = LAGUNA.format("2")  # «lagunaseca 2» también está dentro de «lagunaseca 21»…
    assert consultar("consultar_mediciones", {"gas": "CO2", "sitio": "lagunaseca 2"})[0]["sitio"] == 20


@pytest.mark.parametrize("herramienta,argumentos", [
    ("listar_sitios", {"filtro": "lagunaseca"}), ("consultar_ultima_medicion", {"variable": "CO2", "sitio": "lagunaseca"})])
def test_las_demas_dicen_que_es_un_solo_lugar(laguna, herramienta, argumentos):
    resultado = consultar(herramienta, argumentos)[2]
    assert "es un lugar con 7 sitios registrados" in resultado[LUGAR_COMPLETO] and "candidatos" not in resultado


def test_el_listado_cuenta_los_lugares(laguna):
    assert not {"sitios", "mostrados", "resumen", "registros_con_ese_nombre"} & set(consultar("listar_sitios", {"filtro": "lagunaseca"})[2])
    laguna.append(registro(30, LEJOS))
    assert "están en 2 lugares" in consultar("listar_sitios", {"filtro": "lagunaseca"})[2][LUGAR_COMPLETO]


@pytest.mark.parametrize("argumentos", [{"gas": "CO2"}, {"gas": "CO2", "sitio": "20"},
                                        {"gas": "CO2", "latitud": 4.6, "longitud": -73.7}])
def test_lo_que_no_es_un_nombre_no_se_toca(laguna, argumentos):
    pieza = TodoElLugar(ConLugares(), 7, 5)
    assert pieza.revisar_argumentos(Turno(""), "consultar_mediciones", argumentos) == (argumentos, None)


def test_el_minimo_es_desde_donde_la_herramienta_ya_no_suma(laguna):
    [pieza] = [p for p in cargar_arquitectura("un-agente").agentes["general"].ajustes if p.nombre == "todo_el_lugar"]
    minimo = pieza.parametros["min_registros"]
    assert "error" in Tools().call_tool("consultar_mediciones", {"sitio": "lagunaseca"}) and len(laguna) == minimo
    laguna.pop()
    assert "error" not in Tools().call_tool("consultar_mediciones", {"sitio": "lagunaseca"})
