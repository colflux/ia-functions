"""La arquitectura un-agente: un solo agente responde y los temas que detecta JEV eligen sus herramientas y
los bloques de su prompt en la primera vuelta.

Se usa el archivo de verdad, por /chat o con el orquestador de verdad. Los modelos, JEV y las herramientas
son dobles: sin red y sin gasto. Lo que comparte con las demás está en test_agentes_por_intencion.py, y
cada pieza por separado, en test_seleccion_por_tema.py y test_prompt_por_pregunta.py."""

import re
import shutil
from dataclasses import replace
from unittest.mock import MagicMock

import pytest
import test_orquestador_caracterizacion as car
from test_agentes_por_intencion import DICTADO, NO_ES_DE_AQUI, NUEVAS, RECHAZO, SESION, SUYAS, abrir, jev  # noqa: F401  (fixture)
from test_orquestador_caracterizacion import dice, fuente, pide
from test_piezas_intencion import Clasificador
from test_piezas_intencion import dice as clasifica
from test_prompt_por_pregunta import Modelo, fragmento, preguntar

from app.adapters.arquitectura.cargador import CARPETA, arquitecturas_disponibles, cargar_arquitectura
from app.adapters.clasificacion.jev import ClasificadorJev
from app.adapters.tools import mediciones_chat_tool_provider as mediciones_chat
from app.bootstrap import container as c
from app.config import settings
from app.domain.arquitectura.catalogo import HERRAMIENTAS
from app.domain.models import Message, ModelReply
from app.domain.ports.clasificador_intencion import TEMAS, Clasificacion
from app.domain.services.agent_orchestrator import AgentOrchestrator
from app.domain.services.piezas.cierre import INDICACION_CIERRE, NOTA_SIN_MAS_BUSQUEDAS
from app.domain.services.piezas.diccionario_previo import EL_MISMO, NOTA_NO_ESTA, PARECIDO
from app.domain.services.piezas.diccionario_previo import NOTA as NOTA_DICCIONARIO
from app.domain.services.piezas.documentos_previos import BUSCAR_COMPLETA, ES_DEL_PROYECTO, NOTA, SIN_RESULTADOS
from app.domain.services.piezas.registro import AVISO_SESION, AVISO_UNIDAD, INDICACION_REGISTRO
from app.domain.services.piezas.registro_claro import APERTURA
from app.domain.services.piezas.respuestas_fijas_cortas import BIENVENIDA_CORTA, RespuestasFijasCortas
from app.domain.services.piezas.turno import Turno
from app.domain.services.tool_registry import ToolRegistry

FIJAS = {"listar_sitios", "buscar_documentos", "buscar_diccionario"}
PAQUETES = {
    "datos": {"consultar_mediciones", "consultar_ultima_medicion", "consultar_promedio", "consultar_datos_campo",
              "consultar_mediciones_chat"},
    "documentos": {"consultar_archivos_subidos", "consultar_observaciones_grupo"},
    "campo": set(),
    "carga": {"registrar_medicion", "consultar_mediciones_chat"},
}
ARCHIVOS, GRUPOS, REGISTRO, EXCEL = "un_agente_archivos", "un_agente_grupos", "general_registro", "general_excel"
DESPUES = {"consultar_archivos_subidos"}  # lo que se agrega desde la segunda vuelta


FIJA = ("un_agente",)


def prompt(*bloques):
    return "\n\n".join(map(fragmento, [*FIJA, *bloques]))


COMPLETO = prompt(ARCHIVOS, GRUPOS, REGISTRO, EXCEL)


@pytest.fixture
def chat(abrir):  # noqa: F811
    return abrir("un-agente")


def vueltas(chat):
    """(quién, herramientas, prompt) de cada llamada al modelo."""
    return [(e["agente"], {t.name for t in e["herramientas"]}, e["prompt"]) for e in chat.envios]


# ── la definición ──────────────────────────────────────────────────────────

def test_son_seis_y_por_defecto_sigue_actual(monkeypatch):
    assert set(arquitecturas_disponibles()) == {
        "actual", "actual-mejorada", "un-agente", "agentes", "agentes-busqueda", "agentes-union"}
    monkeypatch.setattr(settings, "arquitectura", "")
    assert c.get_arquitectura().nombre == "actual"


def test_dos_agentes_de_chat_y_el_de_carga_es_el_de_agentes():
    definicion = cargar_arquitectura("un-agente")
    rutas = definicion.entradas["texto"].rutas
    assert {nombre: r.agente for nombre, r in rutas.items()} == {"fuera": None, "carga": "carga",
                                                                 "por_defecto": "general"}
    # Cambia que no contesta un registro sin llamar a la herramienta (nadie más trae esa opción), que sabe qué día es
    # hoy, que empieza por lo que falta y que en la primera vuelta no lista sitios.
    suyo, otro = definicion.agentes["carga"], cargar_arquitectura("agentes").agentes["carga"]
    assert suyo.fragmentos == (*otro.fragmentos, "registro_claro")
    assert [p.nombre for p in suyo.antes] == ["fecha_de_hoy", *(p.nombre for p in otro.antes)]
    assert replace(suyo, exigir_registro=False, fragmentos=otro.fragmentos, prompt=otro.prompt, antes=otro.antes,
                   herramientas=replace(suyo.herramientas, primera_vuelta=None)) == otro
    assert suyo.herramientas.primera_vuelta.solo == ("registrar_medicion", "consultar_mediciones_chat")
    assert [(nombre, a.nombre) for nombre in arquitecturas_disponibles()
            for a in cargar_arquitectura(nombre).agentes.values() if a.exigir_registro] == [("un-agente", "carga")]
    primera = definicion.agentes["general"].herramientas.primera_vuelta
    assert set(primera.siempre) == FIJAS and primera.con_sesion == ("consultar_observaciones_grupo",)
    assert {t: set(p) - FIJAS for t, p in primera.por_tema.items()} == PAQUETES


def test_sus_instrucciones_son_propias_y_ninguna_deja_responder_de_memoria():
    """Decisión de Juan (28 de diciembre de 2026): solo con sus fuentes."""
    assert "Única excepción" not in COMPLETO and "responde breve lo que se sabe" not in COMPLETO
    assert cargar_arquitectura("un-agente").agentes["general"].fragmentos[:len(FIJA)] == FIJA  # después, los bloques
    assert re.findall(r"(\d+(?: a \d+)?) palabras", COMPLETO) == ["120"]  # un solo tope, con todos los bloques


@pytest.mark.parametrize("regla", [
    "No inventes, estimes ni calcules cifras", "conversiones de unidades", "Si no trae unidad, dilo",
    "Lo que significa una expresión de campo sale solo del diccionario", "SWAMP e IDEAM son proyectos, no sitios",
    "No inventes funciones, botones, secciones, niveles de acceso, correos ni formularios", "nunca de memoria", "ni aclarando que es conocimiento general",
    "el mercado de carbono, no se responde", "Nunca digas que no tienes algo sin haberlo consultado",
    "no es el dato de un lugar", "La primera frase responde lo que se preguntó",
])
def test_al_acortarlas_no_se_perdio_ninguna_regla_de_las_que_evitan_inventar(regla):
    assert regla in fragmento("un_agente")


def test_son_mas_cortas_que_las_de_antes():
    """Van en todas las llamadas: con las de actual-mejorada.yaml y sus agregados eran 6.815 caracteres."""
    assert len(fragmento("un_agente")) < 5000


# ── qué recibe en cada vuelta ──────────────────────────────────────────────

@pytest.mark.parametrize("temas,bloques", [
    (("datos",), (REGISTRO,)),                      # su paquete trae consultar_mediciones_chat
    (("documentos",), (ARCHIVOS, GRUPOS)),
    (("campo",), ()),
    (("datos", "documentos"), (ARCHIVOS, GRUPOS, REGISTRO)),
    (("datos", "carga"), (REGISTRO,)),
])
def test_cada_pregunta_recibe_las_fijas_y_los_paquetes_de_sus_temas(chat, temas, bloques):
    chat.clasificacion = jev(*temas)
    chat.guion(general=[pide(("listar_sitios", {})), dice("Listo.")])
    assert chat.preguntar("pregunta de prueba")["answer"] == "Listo."
    primeras = FIJAS.union(*(PAQUETES[t] for t in temas))
    segundos = [b for b in (ARCHIVOS, GRUPOS, REGISTRO) if b in {ARCHIVOS, *bloques}]
    assert vueltas(chat) == [("general", primeras, prompt(*bloques)), ("general", primeras | DESPUES, prompt(*segundos))]
    assert len(chat.clasificadas) == 1


def test_la_que_pide_sin_que_se_le_ofrezca_se_ejecuta_y_sigue_declarada(chat):
    chat.clasificacion = jev("campo")
    chat.guion(general=[pide(("consultar_promedio", {})), pide(("listar_sitios", {})), dice("Listo.")])
    assert "consultar_promedio" in chat.preguntar("pregunta de prueba")["herramientas"]
    assert [v[1] for v in vueltas(chat)] == [FIJAS, FIJAS | DESPUES | {"consultar_promedio"}] + [
        FIJAS | DESPUES | {"consultar_promedio"}]


def test_con_sesion_va_siempre_la_de_los_grupos(chat):
    chat.clasificacion = jev("campo")
    chat.guion(general=[dice("Listo.")])
    chat.preguntar("pregunta de prueba", SESION)
    assert vueltas(chat) == [("general", FIJAS | {"consultar_observaciones_grupo"}, prompt(GRUPOS))]


@pytest.mark.parametrize("temas,agente", [
    ({"carga": 0.35}, "carga"), ({"carga": 0.34}, "general"),
    ({"carga": 0.9, "documentos": 0.34}, "carga"), ({"carga": 0.9, "documentos": 0.35}, "general"),
])
def test_solo_se_desvia_lo_que_es_carga_y_nada_mas(chat, temas, agente):
    chat.clasificacion = Clasificacion(0.95, {t: temas.get(t, 0.0) for t in TEMAS})
    chat.guion(**{agente: [dice("Listo.")]})
    chat.preguntar("quiero dejar una medición mía")  # sin sesión: con ella, «carga» tendría que preparar el registro
    assert chat.agentes == [agente]


def test_un_dictado_evidente_va_a_carga_sin_llamar_a_jev(chat):
    chat.guion(carga=[pide((REGISTRAR, DICHO)), dice("¿Fue de día o de noche?")])
    chat.preguntar(DICTADO, SESION)
    # En la primera no puede listar sitios: registrar_medicion es quien reconoce cuál es.
    assert [v[:2] for v in vueltas(chat)] == [("carga", SUYAS["carga"] - {"listar_sitios"}), ("carga", SUYAS["carga"])]
    assert not chat.clasificadas


# ── un registro no se contesta sin la herramienta que lo prepara ───────────

REGISTRAR = "registrar_medicion"
DICHO = {"sitio": "105", "fecha": "hoy", "gas": "CO2", "valor": 3.2, "unidad": "umol_m2_s"}
FALTA_LUZ, FALTA_UNIDAD = mediciones_chat.PREGUNTAS["condicion_luz"], mediciones_chat.PREGUNTAS["unidad"]
POR_SU_CUENTA = dice("¿El sitio 105 ya existe? Si no, dame sus coordenadas.")
SIN_UNIDAD_COMPLETA = "hoy medí 3,2 umol de CO2 en el sitio 105"


def reintentos(chat):
    """Las llamadas al modelo que llevaron la indicación de llamar a la herramienta."""
    return [n for n, e in enumerate(chat.envios) if INDICACION_REGISTRO in e["prompt"]]


def pregunta(r):
    """Lo que preguntó el modelo, entre lo que agrega registro_claro."""
    assert r["answer"].startswith(f"{APERTURA}\n\n")
    return r["answer"].removeprefix(f"{APERTURA}\n\n").partition("\n\nHasta ahora entendí: ")[0]


def registro_abierto(chat, texto=DICTADO, respuesta="¿La medición fue de día o de noche?"):
    chat.conversaciones.mensajes += [Message("user", texto), Message("assistant", respuesta)]


@pytest.mark.parametrize("dictado,faltan", [(DICTADO, [FALTA_LUZ]), (SIN_UNIDAD_COMPLETA, [FALTA_UNIDAD, FALTA_LUZ])])
def test_un_dictado_pregunta_solo_lo_que_falta_y_al_completarlo_sale_el_resumen(chat, dictado, faltan):
    """El modelo contesta cada vez por su cuenta: el reintento lo lleva a la herramienta."""
    chat.guion(carga=[POR_SU_CUENTA, pide((REGISTRAR, DICHO)), dice(" ".join(faltan))])
    r = chat.preguntar(dictado, SESION)
    resultado = chat.envios[-1]["mensajes"][-1].tool_result
    assert resultado["faltan"] == faltan and resultado["problemas"] == []  # ni el sitio ni sus coordenadas
    assert ("avisos" in resultado) == (FALTA_UNIDAD in faltan) and resultado.get("avisos", [AVISO_UNIDAD]) == [AVISO_UNIDAD]
    assert pregunta(r) == " ".join(faltan) and r["pendiente_de_confirmacion"] is None
    assert reintentos(chat) == [1] and len(chat.envios) == 3
    # Lo que iba a contestar no le llega a la persona ni queda en la conversación.
    assert all(POR_SU_CUENTA.text != m.text for e in chat.envios for m in e["mensajes"])

    chat.envios.clear()
    chat.clasificacion = jev("carga", es_del_tema=0.0)
    resumen = "CO2 = 3,2 µmol/m²/s en el sitio 105, hoy, de día. Escribe «confirmo» para guardarla."
    chat.guion(carga=[dice("Anotado. ¿Confirmas?"), pide((REGISTRAR, {**DICHO, "condicion_luz": "dia"})), dice(resumen)])
    r = chat.preguntar("fue de día" if FALTA_UNIDAD not in faltan else "umol/m2/s, fue de día", SESION)
    assert r["answer"] == resumen and r["pendiente_de_confirmacion"]["sitio_id"] == 105
    assert reintentos(chat) == [1] and len(chat.envios) == 3
    assert not chat.base.filas  # nada se guarda sin «confirmo»

    chat.guion()
    assert chat.preguntar("confirmo", SESION)["answer"].startswith("Listo, guardé la medición")
    assert len(chat.base.filas) == 1


@pytest.mark.parametrize("segunda,queda", [
    (dice("¿Fue de día?"), "¿Fue de día?"),
    (dice(""), POR_SU_CUENTA.text),                                    # el reintento no trajo nada que entregar
    (dice('registrar_medicion({"sitio": "105"})'), POR_SU_CUENTA.text),  # escribió la llamada en vez de hacerla
    (ModelReply(text="Servicio saturado.", saturado=True), POR_SU_CUENTA.text),
])
def test_hay_un_solo_reintento_aunque_insista(chat, segunda, queda):
    chat.guion(carga=[POR_SU_CUENTA, segunda])
    r = chat.preguntar(DICTADO, SESION)
    assert len(chat.envios) == 2 and reintentos(chat) == [1]
    assert pregunta(r) == queda and r["pendiente_de_confirmacion"] is None and not chat.base.filas


def test_consultar_los_sitios_no_reemplaza_a_la_herramienta(chat):
    chat.guion(carga=[pide(("listar_sitios", {"texto": "105"})), POR_SU_CUENTA, pide((REGISTRAR, DICHO)), dice(FALTA_LUZ)])
    assert pregunta(chat.preguntar(DICTADO, SESION)) == FALTA_LUZ
    assert reintentos(chat) == [2] and len(chat.envios) == 4


def test_en_el_reintento_puede_consultar_antes_y_sigue_siendo_uno(chat):
    chat.guion(carga=[POR_SU_CUENTA, pide(("listar_sitios", {"texto": "105"})), dice("¿Cuál sitio?")])
    assert pregunta(chat.preguntar(DICTADO, SESION)) == "¿Cuál sitio?"
    assert len(chat.envios) == 3


def test_sin_vueltas_para_llamarla_y_responder_no_se_reintenta(chat):
    busca = [pide(("listar_sitios", {"texto": str(n)})) for n in range(3)]
    chat.guion(carga=[*busca, POR_SU_CUENTA])
    chat.preguntar(DICTADO, SESION)
    assert len(chat.envios) == 4 and not reintentos(chat)


def test_con_el_servicio_saturado_no_se_reintenta(chat):
    chat.guion(carga=[ModelReply(text="Servicio saturado.", saturado=True)])
    assert chat.preguntar(DICTADO, SESION)["answer"] == "Servicio saturado."
    assert len(chat.envios) == 1


@pytest.mark.parametrize("texto", [
    "cancelar", "cancela eso", "mejor no", "ya no la quiero registrar", "no la guardes", "olvídalo", "bórrala",
    "luego te digo", "no, gracias", "gracias", "no sé", "cambié de idea",
    "¿qué es la turba?", "cuanto metano hay en el 105", "¿cuánto CO2 medí ayer?", "mejor muéstrame los sitios",
    "¿cómo registro una medición?", "¿puedo registrar mediciones?", "que significa CH4",
])
def test_si_cancela_o_cambia_de_tema_no_hay_reintento(chat, texto):
    registro_abierto(chat)
    chat.clasificacion = jev("carga")
    chat.guion(carga=[dice("Listo, no registré nada.")])
    assert chat.preguntar(texto, SESION)["answer"] == "Listo, no registré nada."
    assert chat.agentes == ["carga"] and len(chat.envios) == 1 and not chat.base.filas


@pytest.mark.parametrize("texto", [
    "fue de día", "no, fue de noche", "se me olvidó: de noche", "olvidé decirte que fue de noche", "sí", "en lagunaseca",
    "corrige: eran 4,2", "regístralo", "¿la puedes registrar?", "quiero registrar una medición", "no fue ayer, fue hoy",
    "ya no era de día, de noche", "¿me la registras?", "quiero dejar una medición mía",
])
def test_lo_que_sigue_el_registro_si_lo_exige(chat, texto):
    registro_abierto(chat)
    chat.clasificacion = jev("carga")
    chat.guion(carga=[dice("¿Cuál sitio?"), pide((REGISTRAR, DICHO)), dice(FALTA_LUZ)])
    assert pregunta(chat.preguntar(texto, SESION)) == FALTA_LUZ
    assert reintentos(chat) == [1]


@pytest.mark.parametrize("texto", [DICTADO, "les dejo un dato: 105, CO2, 3 umol"])
def test_sin_sesion_no_hay_reintento(chat, texto):
    chat.clasificacion = jev("carga")
    evidente = texto == DICTADO  # RC1.1: el texto fijo, sin modelo
    chat.guion(carga=[] if evidente else [dice("Inicia sesión.")])
    assert chat.preguntar(texto)["answer"] == (AVISO_SESION if evidente else "Inicia sesión.")
    assert len(chat.envios) == (0 if evidente else 1)


def test_el_general_no_reintenta(chat):
    registro_abierto(chat)
    chat.clasificacion = jev("datos", "carga")
    chat.guion(general=[dice("Contesto yo.")])
    chat.preguntar("fue de día", SESION)
    assert len(chat.envios) == 1


# ── buscar en los documentos antes de preguntarle al modelo ────────────────

PREGUNTA = "¿qué objetivos tiene el proyecto?"
FRAGMENTOS = [fuente(f"wiki-{n}", parecido) for n, parecido in enumerate((0.90, 0.89, 0.88, 0.87, 0.86))]
BUSCAR = "buscar_documentos"


def probabilidades(datos=0.05, documentos=0.05, campo=0.05, carga=0.05):
    return Clasificacion(0.95, {"datos": datos, "documentos": documentos, "campo": campo, "carga": carga})


def con_fragmentos(chat, *filas):
    chat.herramientas.resultados[BUSCAR] = {"resultados": list(filas), "sources": list(filas)}


def buscadas(chat):
    return [argumentos["texto"] for nombre, argumentos in chat.herramientas.llamadas if nombre == BUSCAR]


def entregado(chat):
    """Lo que ya trae de los documentos la primera llamada al modelo; None si no se buscó."""
    return next((m.tool_result for m in chat.envios[0]["mensajes"] if m.tool_name == BUSCAR), None)


@pytest.mark.parametrize("clasificacion,cuantos", [
    (probabilidades(documentos=0.9), 4),
    (probabilidades(datos=0.9, documentos=0.6), 4),                # mixta
    (probabilidades(datos=0.21, campo=0.22, documentos=0.12), 2),  # el caso visto: dos temas apenas detectados
    (probabilidades(), 2),
    (probabilidades(datos=0.3, documentos=0.25), 4),               # ninguno claro, y documentos detectado
    (Clasificacion(causa="caído"), 2),
    (probabilidades(datos=0.9), 0),
    (probabilidades(datos=0.92, documentos=0.25), 0),              # así salen casi todas las de solo datos
    (probabilidades(datos=0.9, campo=0.8), 0),
])
def test_cuando_se_busca_antes_y_cuanto_se_entrega(chat, clasificacion, cuantos):
    chat.clasificacion = clasificacion
    con_fragmentos(chat, *FRAGMENTOS)
    chat.guion(general=[dice("Listo.")])
    r = chat.preguntar(PREGUNTA)
    assert buscadas(chat) == [PREGUNTA] * bool(cuantos)
    assert len((entregado(chat) or {}).get("resultados", [])) == len(r["sources"]) == cuantos
    assert BUSCAR in r["herramientas"] or not cuantos


@pytest.mark.parametrize("texto", ["dame el CH4 en Excel", "?"])
def test_sin_clasificar_no_se_busca(chat, texto):
    chat.guion(general=[dice("Listo.")])
    chat.preguntar(texto, SESION)
    assert not buscadas(chat) and entregado(chat) is None


def test_un_dato_que_sigue_un_registro_no_se_busca(chat):
    chat.conversaciones.mensajes += [Message("user", "hoy medí 3 umol/m2/s de CO2 en el sitio 105"),
                                     Message("assistant", "¿La medición fue de día o de noche?")]
    chat.clasificacion = probabilidades(carga=0.3)
    chat.guion(general=[dice("Listo.")])
    chat.preguntar("fue de día", SESION)
    assert not buscadas(chat)


CONVERSADO = [Message("user", "¿qué es el diplomado?"), Message("assistant", "Un curso.")]


@pytest.mark.parametrize("usuario,previos,clasificacion,completa,del_proyecto", [
    ("ana", [], probabilidades(documentos=0.9), False, True),
    ("ana", CONVERSADO, probabilidades(), True, True),
    ("anonimo", CONVERSADO, probabilidades(), False, True),        # esa conversación puede ser de otra persona
    ("ana", [], Clasificacion(causa="caído"), False, False),       # nadie dijo que sea del proyecto
])
def test_si_no_encuentra_el_modelo_lo_sabe(chat, usuario, previos, clasificacion, completa, del_proyecto):
    chat.conversaciones.mensajes += previos
    chat.clasificacion = clasificacion
    con_fragmentos(chat, fuente("lejos", 0.79))
    chat.guion(general=[dice("No tengo esa información.")])
    r = chat.preguntar("¿y eso cómo se hace?", usuario=usuario)
    recibido = entregado(chat)
    assert recibido["resultados"] == [] and recibido["nota"].startswith(SIN_RESULTADOS)
    assert "di que no tienes esa información" in recibido["nota"]
    assert (BUSCAR_COMPLETA in recibido["nota"]) == completa
    assert (ES_DEL_PROYECTO in recibido["nota"]) == del_proyecto
    assert r["sources"] == [] and r["answer"] == "No tengo esa información."


def test_una_busqueda_que_falla_no_cuenta_como_hecha(chat):
    chat.clasificacion = jev("documentos")
    chat.herramientas.resultados[BUSCAR] = {"error": "RuntimeError: base caída"}
    chat.guion(general=[*(pide((BUSCAR, {"texto": f"otra {n}"})) for n in range(3)), dice("Listo.")])
    assert chat.preguntar(PREGUNTA)["answer"] == "Listo."
    assert entregado(chat) is None and len(buscadas(chat)) == 4


@pytest.mark.parametrize("filas", [FRAGMENTOS, []], ids=["encontró", "no encontró"])
def test_si_insiste_con_otras_palabras_busca_una_vez_mas_y_responde(chat, filas):
    chat.clasificacion = jev("documentos")
    con_fragmentos(chat, *filas)
    chat.guion(general=[pide((BUSCAR, {"texto": "metas"})), pide((BUSCAR, {"texto": "propósitos"})), dice("Listo.")])
    assert chat.preguntar(PREGUNTA)["answer"] == "Listo."
    assert buscadas(chat) == [PREGUNTA, "metas"]
    assert [e["solo_texto"] for e in chat.envios] == [False, False, True]
    assert chat.envios[-1]["mensajes"][-1].tool_result == {"nota": NOTA_SIN_MAS_BUSQUEDAS}
    assert BUSCAR in {t.name for t in chat.envios[-1]["herramientas"]}  # sigue declarada


def test_los_topes_se_cambian_en_el_yaml(tmp_path):
    carpeta = tmp_path / "arquitecturas"
    shutil.copytree(CARPETA, carpeta, ignore=shutil.ignore_patterns("*.py", "__pycache__"))
    archivo = carpeta / "un-agente.yaml"
    texto = archivo.read_text(encoding="utf-8")
    for antes, despues in (("parecido_minimo: 0.80", "parecido_minimo: 0.875"), ("\n          max_caracteres: 6000", "\n          max_caracteres: 1500"),
                           ("busquedas_despues: 1", "busquedas_despues: 0"), ("tema_claro: 0.35", "tema_claro: 0.95")):
        assert texto.count(antes) == 1
        texto = texto.replace(antes, despues)
    archivo.write_text(texto, encoding="utf-8")
    filas = [fuente(f"wiki-{n}", p) | {"content": f"Frase {n}. " * 60} for n, p in enumerate((0.90, 0.89, 0.88, 0.87))]
    herramientas = car._Herramientas({BUSCAR: {"resultados": filas, "sources": filas}})
    modelo = Modelo(vueltas=9)
    motor = AgentOrchestrator(modelo, ToolRegistry([herramientas]), car._Conversaciones([], None),
                              clasificador=Clasificador(clasifica(datos=0.9)), usuarios=MagicMock(),
                              definicion=cargar_arquitectura("un-agente", carpeta))
    salida = motor.respond(PREGUNTA, "ana")
    assert [f["source"] for f in salida["sources"]] == ["wiki-0", "wiki-1"]  # el tercero llega al mínimo y no cabe
    assert [ll["nombre"] for ll in herramientas.llamadas].count(BUSCAR) == 1  # ninguna después de la previa


# ── JEV: una llamada como máximo, y si falla responde el general con todo ──

@pytest.mark.parametrize("texto,clasificacion,llamadas", [
    ("hola", jev(), 0), ("?", jev(), 0), (DICTADO, jev(), 0), ("dame el CH4 en Excel", jev("datos"), 0),
    ("confirmo", jev(), 0), ("cuanto metano hay", jev("datos"), 1), ("cuanto metano hay", jev(), 1),
    (NO_ES_DE_AQUI, jev(es_del_tema=0.01), 1), ("cuanto metano hay", Clasificacion(causa="caído"), 1),
    ("quiero dejar una medición mía", jev("carga"), 1),
])
def test_como_maximo_una_llamada_a_jev_por_pregunta(chat, monkeypatch, texto, clasificacion, llamadas):
    chat.clasificacion = clasificacion
    monkeypatch.setattr(chat, "converse", lambda *a, **k: dice("Listo."))
    chat.preguntar(texto, SESION)
    assert len(chat.clasificadas) == llamadas


@pytest.mark.parametrize("jev_caido", [
    lambda: MagicMock(**{"clasificar.return_value": Clasificacion(causa="tiempo agotado")}),
    lambda: MagicMock(**{"clasificar.side_effect": RuntimeError("caído")}),
    lambda: ClasificadorJev("llave-inventada", "jev-1.13.0"),  # el de verdad, sin red
], ids=["no disponible", "excepción", "sin red"])
def test_si_jev_falla_responde_el_general_con_todo(abrir, jev_caido):  # noqa: F811
    chat = abrir("un-agente", jev_caido())
    chat.guion(general=[pide(("listar_sitios", {})), dice("Contesto yo.")])
    assert chat.preguntar(NO_ES_DE_AQUI)["answer"] == "Contesto yo."
    assert vueltas(chat) == [("general", set(HERRAMIENTAS), COMPLETO)] * 2


# ── el prompt por pregunta, apagado ────────────────────────────────────────

@pytest.mark.parametrize("tema", ["datos", "documentos", "campo"])
def test_apagado_el_general_recibe_el_prompt_completo_en_todas_las_vueltas(tmp_path, tema):
    carpeta = tmp_path / "arquitecturas"
    shutil.copytree(CARPETA, carpeta, ignore=shutil.ignore_patterns("*.py", "__pycache__"))
    archivo = carpeta / "un-agente.yaml"
    encendido = archivo.read_text(encoding="utf-8")
    assert encendido.count("activo: true") == 1
    archivo.write_text(encendido.replace("activo: true", "activo: false"), encoding="utf-8")
    modelo = Modelo(vueltas=3 + (tema == "documentos"))  # lo que se buscó antes ya cuenta como una consulta
    motor = AgentOrchestrator(modelo, ToolRegistry([car._Herramientas({})]), car._Conversaciones([], None),
                              clasificador=Clasificador(clasifica(**{tema: 0.9})), usuarios=MagicMock(),
                              definicion=cargar_arquitectura("un-agente", carpeta))
    assert preguntar(motor).ruta == "por_defecto"
    assert len(modelo.prompts) == 3
    for recibido in modelo.prompts:
        assert recibido.removesuffix(f"\n\n{INDICACION_CIERRE}") == COMPLETO
    # Las herramientas se siguen eligiendo por tema (el doble no registra todas).
    assert set(modelo.recibido[0]["ofrecidas"]) == (FIJAS | PAQUETES[tema]) & set(car.CATALOGO)


# ── el «sí» después del rechazo ───────────────────────────────────────────

@pytest.mark.parametrize("nombre", NUEVAS)
@pytest.mark.parametrize("afirma", ["sí", "dale", "claro", "bueno", "sí, por favor", "Sí."])
def test_un_si_tras_el_rechazo_recibe_la_bienvenida_corta_sin_gastar(abrir, nombre, afirma):  # noqa: F811
    chat = abrir(nombre)
    chat.clasificacion = jev(es_del_tema=0.02)
    assert chat.preguntar(NO_ES_DE_AQUI)["answer"] == RECHAZO
    chat.clasificadas.clear()
    r = chat.preguntar(afirma)
    assert r["answer"] == BIENVENIDA_CORTA and r["herramientas"] == []
    assert not chat.clasificadas and not chat.envios and not chat.herramientas.llamadas


def test_un_si_con_una_pregunta_al_lado_se_atiende_como_cualquier_pregunta(abrir):  # noqa: F811
    chat = abrir("un-agente")
    chat.clasificacion = jev(es_del_tema=0.02)
    chat.preguntar(NO_ES_DE_AQUI)
    chat.clasificacion = jev("datos")
    chat.guion(general=[dice("Hay 2.")])
    r = chat.preguntar("sí, ¿cuánto metano hay en Sumapaz?")
    assert r["answer"] == "Hay 2." and chat.clasificadas[-1] == ("sí, ¿cuánto metano hay en Sumapaz?", None)


def test_un_si_sin_rechazo_antes_se_trata_como_antes(abrir):  # noqa: F811
    chat = abrir("un-agente")
    chat.clasificacion = jev(es_del_tema=0.02)
    assert chat.preguntar("sí")["answer"] == RECHAZO
    assert len(chat.clasificadas) == 1


def test_un_si_despues_de_otra_respuesta_no_es_una_respuesta_al_rechazo():
    fuera = RespuestasFijasCortas()
    historial = [Message("user", NO_ES_DE_AQUI), Message("assistant", RECHAZO),
                 Message("user", "¿y en el 7?"), Message("assistant", "Hay 3.")]
    turno = Turno("sí", historial=historial, texto_fuera=RECHAZO)
    assert fuera.decidir(turno) is None


def test_quien_no_tiene_conversacion_propia_no_cuenta_el_rechazo_previo():
    turno = Turno("sí", historial=[Message("user", NO_ES_DE_AQUI), Message("assistant", RECHAZO)],
                  texto_fuera=RECHAZO, sin_conversacion_propia=True)
    assert RespuestasFijasCortas().decidir(turno) is None


def test_el_si_al_excel_tiene_prioridad_sobre_la_bienvenida():
    turno = Turno("sí", acepta_excel=True, historial=[Message("assistant", RECHAZO)], texto_fuera=RECHAZO)
    assert RespuestasFijasCortas().decidir(turno) is None


def test_sin_ruta_fuera_nada_cambia():
    turno = Turno("sí", historial=[Message("assistant", RECHAZO)], texto_fuera=None)
    assert RespuestasFijasCortas().decidir(turno) is None


@pytest.mark.parametrize("texto", ["sí, 105", "sí 105", "sí, ¿cuánto metano hay?", "si 7"])
def test_un_si_con_numero_tras_el_rechazo_sigue_su_camino(texto):
    turno = Turno(texto, historial=[Message("assistant", RECHAZO)], texto_fuera=RECHAZO)
    assert RespuestasFijasCortas().decidir(turno) is None


def test_un_si_solo_tras_el_rechazo_recibe_la_bienvenida_corta():
    turno = Turno("Sí.", historial=[Message("assistant", RECHAZO)], texto_fuera=RECHAZO)
    assert RespuestasFijasCortas().decidir(turno).texto == BIENVENIDA_CORTA


# ── el término preguntado o solo uno parecido ──────────────────────────────

@pytest.mark.parametrize("pregunta,coincidencia,nota", [
    ("¿Qué significa que huela a vinagre?", EL_MISMO, NOTA_DICCIONARIO),
    ("¿Qué significa olor a vinagre dulce?", PARECIDO, NOTA_NO_ESTA),
])
def test_el_modelo_sabe_si_el_termino_es_el_que_preguntaron(chat, pregunta, coincidencia, nota):
    chat.clasificacion = jev("campo")
    chat.herramientas.resultados["buscar_diccionario"] = car.diccionario(("diccionario-90 Olor a vinagre", 0.9))
    chat.guion(general=[dice("Listo.")])
    chat.preguntar(pregunta)
    [recibido] = [m.tool_result for m in chat.envios[0]["mensajes"] if m.tool_name == "buscar_diccionario"]
    assert [(f["termino"], f["coincidencia"]) for f in recibido["resultados"]] == [("Olor a vinagre", coincidencia)]
    assert recibido["nota"] == nota
