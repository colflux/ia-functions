"""La arquitectura un-agente: un solo agente responde y los temas que detecta JEV eligen sus herramientas y
los bloques de su prompt en la primera vuelta.

Se usa el archivo de verdad, por /chat o con el orquestador de verdad. Los modelos, JEV y las herramientas
son dobles: sin red y sin gasto. Lo que comparte con las demás está en test_agentes_por_intencion.py, y
cada pieza por separado, en test_seleccion_por_tema.py y test_prompt_por_pregunta.py."""

import re
import shutil
from unittest.mock import MagicMock

import pytest
import test_orquestador_caracterizacion as car
from test_agentes_por_intencion import DICTADO, NO_ES_DE_AQUI, NUEVAS, RECHAZO, SESION, SUYAS, abrir, jev  # noqa: F401  (fixture)
from test_orquestador_caracterizacion import dice, pide
from test_piezas_intencion import Clasificador
from test_piezas_intencion import dice as clasifica
from test_prompt_general_partido import GENERAL, TOTAL_FRASES, frases
from test_prompt_por_pregunta import Modelo, fragmento, preguntar

from app.adapters.arquitectura.cargador import CARPETA, arquitecturas_disponibles, cargar_arquitectura
from app.adapters.clasificacion.jev import ClasificadorJev
from app.bootstrap import container as c
from app.config import settings
from app.domain.arquitectura.catalogo import HERRAMIENTAS
from app.domain.models import Message
from app.domain.ports.clasificador_intencion import TEMAS, Clasificacion
from app.domain.services.agent_orchestrator import AgentOrchestrator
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
ARCHIVOS, REGISTRO, EXCEL = "general_archivos_y_grupos", "general_registro", "general_excel"


FIJA = ("general_base", "lenguaje_sencillo", "conocimiento_general")


def prompt(*bloques):
    return "\n\n".join(map(fragmento, [*FIJA, *bloques]))


COMPLETO = prompt(ARCHIVOS, REGISTRO, EXCEL)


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
    assert definicion.agentes["carga"] == cargar_arquitectura("agentes").agentes["carga"]
    primera = definicion.agentes["general"].herramientas.primera_vuelta
    assert set(primera.siempre) == FIJAS and primera.con_sesion == ("consultar_observaciones_grupo",)
    assert {t: set(p) - FIJAS for t, p in primera.por_tema.items()} == PAQUETES


def test_el_conocimiento_general_va_en_la_parte_fija_y_solo_en_un_agente():
    con_el = {(nombre, agente.nombre) for nombre in arquitecturas_disponibles()
              for agente in cargar_arquitectura(nombre).agentes.values() if "conocimiento_general" in agente.fragmentos}
    assert con_el == {("un-agente", "general")}
    assert cargar_arquitectura("un-agente").agentes["general"].fragmentos[:len(FIJA)] == FIJA  # después, los bloques
    assert re.findall(r"(\d+(?: a \d+)?) palabras", COMPLETO) == ["120"]  # un solo tope, con todos los bloques


# ── qué recibe en cada vuelta ──────────────────────────────────────────────

@pytest.mark.parametrize("temas,bloques", [
    (("datos",), (REGISTRO,)),                      # su paquete trae consultar_mediciones_chat
    (("documentos",), (ARCHIVOS,)),
    (("campo",), ()),
    (("datos", "documentos"), (ARCHIVOS, REGISTRO)),
    (("datos", "carga"), (REGISTRO,)),
])
def test_cada_pregunta_recibe_las_fijas_y_los_paquetes_de_sus_temas(chat, temas, bloques):
    chat.clasificacion = jev(*temas)
    chat.guion(general=[pide(("listar_sitios", {})), dice("Listo.")])
    assert chat.preguntar("pregunta de prueba")["answer"] == "Listo."
    assert vueltas(chat) == [("general", FIJAS.union(*(PAQUETES[t] for t in temas)), prompt(*bloques)),
                             ("general", set(HERRAMIENTAS), COMPLETO)]
    assert len(chat.clasificadas) == 1


def test_con_sesion_va_siempre_la_de_los_grupos(chat):
    chat.clasificacion = jev("campo")
    chat.guion(general=[dice("Listo.")])
    chat.preguntar("pregunta de prueba", SESION)
    assert vueltas(chat) == [("general", FIJAS | {"consultar_observaciones_grupo"}, prompt(ARCHIVOS))]


@pytest.mark.parametrize("temas,agente", [
    ({"carga": 0.35}, "carga"), ({"carga": 0.34}, "general"),
    ({"carga": 0.9, "documentos": 0.34}, "carga"), ({"carga": 0.9, "documentos": 0.35}, "general"),
])
def test_solo_se_desvia_lo_que_es_carga_y_nada_mas(chat, temas, agente):
    chat.clasificacion = Clasificacion(0.95, {t: temas.get(t, 0.0) for t in TEMAS})
    chat.guion(**{agente: [dice("Listo.")]})
    chat.preguntar("quiero dejar una medición mía", SESION)
    assert chat.agentes == [agente]


def test_un_dictado_evidente_va_a_carga_sin_llamar_a_jev(chat):
    chat.guion(carga=[dice("¿Fue de día o de noche?")])
    chat.preguntar(DICTADO, SESION)
    assert [v[:2] for v in vueltas(chat)] == [("carga", SUYAS["carga"])] and not chat.clasificadas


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
def test_apagado_el_general_recibe_todas_las_frases_de_general_txt_en_todas_las_vueltas(tmp_path, tema):
    carpeta = tmp_path / "arquitecturas"
    shutil.copytree(CARPETA, carpeta, ignore=shutil.ignore_patterns("*.py", "__pycache__"))
    archivo = carpeta / "un-agente.yaml"
    encendido = archivo.read_text(encoding="utf-8")
    assert encendido.count("activo: true") == 1
    archivo.write_text(encendido.replace("activo: true", "activo: false"), encoding="utf-8")
    modelo = Modelo(vueltas=3)
    motor = AgentOrchestrator(modelo, ToolRegistry([car._Herramientas({})]), car._Conversaciones([], None),
                              clasificador=Clasificador(clasifica(**{tema: 0.9})), usuarios=MagicMock(),
                              definicion=cargar_arquitectura("un-agente", carpeta))
    assert preguntar(motor).ruta == "por_defecto"
    todas = frases(GENERAL.read_text(encoding="utf-8"))
    assert len(todas) == TOTAL_FRASES and len(modelo.prompts) == 3
    for recibido in modelo.prompts:
        assert recibido == COMPLETO and not [f for f in todas if f not in recibido]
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
