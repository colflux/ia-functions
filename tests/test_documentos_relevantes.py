"""documentos_relevantes: menos fragmentos y los más cercanos, con sus fuentes y lo planeado al final.

La pieza sola y en /chat con las arquitecturas de verdad, con los dobles de test_agentes_por_intencion."""
import copy

import pytest
from test_agentes_por_intencion import NUEVAS, abrir  # noqa: F401  («abrir» es un fixture)
from test_orquestador_caracterizacion import dice, fuente, pide

from app.adapters.arquitectura.cargador import cargar_arquitectura
from app.domain.models import ToolSpec
from app.domain.services.piezas.documentos_relevantes import DocumentosRelevantes
from app.domain.services.piezas.turno import Turno
from app.domain.services.wiki import MARCA_PLANEADO

PLAN = f"Wiki de COLFLUX — Hoja de ruta\n{MARCA_PLANEADO}\n\nAlertas por correo."
PREGUNTA = "¿Qué hace la plataforma?"


def fila(nombre, score, contenido=None):
    return fuente(nombre, score, contenido)


def ajustar(filas, pregunta=PREGUNTA, max_fragmentos=4, margen=0.04, fuentes=None):
    turno = Turno(texto=pregunta, fuentes=copy.deepcopy(filas) if fuentes is None else fuentes)
    original = {"resultados": filas}
    antes = copy.deepcopy(original)
    pieza = DocumentosRelevantes(max_fragmentos, margen)
    visto = pieza.ajustar_en_turno(turno, "buscar_documentos", original, {"texto": "otra cosa"})
    assert original == antes, "el resultado recibido no se modifica"
    return [f["source"] for f in visto["resultados"]], [f["source"] for f in turno.fuentes]


def test_quedan_los_cercanos_al_mejor_y_sus_fuentes():
    filas = [fila("a", 0.87), fila("b", 0.85), fila("c", 0.82), fila("d", 0.80)]
    assert ajustar(filas) == (["a", "b"], ["a", "b"])


def test_no_pasa_del_maximo():
    filas = [fila(n, 0.85) for n in "abcdef"]
    assert ajustar(filas) == (list("abcd"), list("abcd"))


@pytest.mark.parametrize("margen", [0, 0.04])
def test_con_resultados_nunca_queda_vacio(margen):
    assert ajustar([fila("a", 0.01)], margen=margen) == (["a"], ["a"])
    assert ajustar([fila("a", 0.85), fila("b", 0.5)], margen=margen) == (["a"], ["a"])


def test_el_orden_de_llegada_no_importa():
    assert ajustar([fila("lejano", 0.70), fila("mejor", 0.90)])[0] == ["mejor"]


@pytest.mark.parametrize("resultado", [{"resultados": [], "mensaje": "Nada relevante encontrado."},
                                       {"error": "sin base"}])
def test_sin_resultados_pasa_igual(resultado):
    turno = Turno(texto=PREGUNTA)
    assert DocumentosRelevantes(4, 0.04).ajustar_en_turno(turno, "buscar_documentos", resultado) is resultado


def test_otra_herramienta_no_se_toca():
    resultado = {"resultados": [fila("a", 0.9), fila("b", 0.1)]}
    turno = Turno(texto=PREGUNTA)
    assert DocumentosRelevantes(4, 0.04).ajustar_en_turno(turno, "buscar_diccionario", resultado) is resultado


def test_solo_se_retiran_las_fuentes_de_esta_consulta():
    """El mismo fragmento entregado por una consulta anterior sigue citado, aunque esta lo descarte."""
    anterior = fila("b", 0.80)
    filas = [fila("a", 0.90), fila("b", 0.80)]
    assert ajustar(filas, fuentes=[anterior, *copy.deepcopy(filas)])[1] == ["b", "a"]


def test_dos_iguales_con_una_fuera_se_cita_la_entregada():
    filas = [fila("a", 0.9, "igual"), fila("b", 0.9, "igual")]
    assert ajustar(filas, max_fragmentos=1) == (["a"], ["a"])


def test_lo_planeado_va_al_final():
    filas = [fila("plan", 0.88, PLAN), fila("a", 0.87), fila("b", 0.86)]
    assert ajustar(filas)[0] == ["a", "b", "plan"]


@pytest.mark.parametrize("pregunta", [
    "¿Qué planes hay?", "¿Qué está planeado?", "¿Qué planean construir?", "Muéstrame los REQUISITOS",
    "¿Cuál es el requerimiento de alertas?", "¿Qué dice la hoja de ruta?", "¿Y el roadmap?",
    "¿Cuál es la planificación?",
])
def test_si_preguntan_por_planes_cada_uno_en_su_lugar(pregunta):
    filas = [fila("plan", 0.88, PLAN), fila("a", 0.87)]
    assert ajustar(filas, pregunta)[0] == ["plan", "a"]


@pytest.mark.parametrize("pregunta", ["¿Qué plantas hay en el páramo?", "¿Qué se mide en la planicie?"])
def test_una_palabra_parecida_no_cuenta_como_plan(pregunta):
    assert ajustar([fila("plan", 0.88, PLAN), fila("a", 0.87)], pregunta)[0] == ["a", "plan"]


# ── en el chat ────────────────────────────────────────────────────────────

def test_solo_lo_trae_el_general_de_un_agente():
    con_el = {(nombre, agente) for nombre in ("actual", "actual-mejorada", *NUEVAS)
              for agente, definicion in cargar_arquitectura(nombre).agentes.items()
              if any(a.nombre == "documentos_relevantes" for a in definicion.ajustes)}
    assert con_el == {("un-agente", "general")}


FILAS = [fila("plan", 0.88, PLAN), fila("a", 0.87), fila("b", 0.85), fila("lejano", 0.79)]


def preguntar(chat, veces=1):
    chat.herramientas.resultados["buscar_documentos"] = lambda _: {
        "resultados": copy.deepcopy(FILAS), "sources": copy.deepcopy(FILAS)}
    chat.guion(general=[*[pide(("buscar_documentos", {"texto": f"búsqueda {i}"})) for i in range(veces)],
                        dice("Esto hace.")])
    respuesta = chat.preguntar(PREGUNTA)
    visto = [m.tool_result for m in chat.envios[-1]["mensajes"] if m.tool_name == "buscar_documentos"
             and m.role == "tool" and "resultados" in m.tool_result]
    return [[f["source"] for f in r["resultados"]] for r in visto], [s["source"] for s in respuesta["sources"]]


@pytest.mark.parametrize("veces", [1, 2])
def test_en_un_agente_el_modelo_recibe_y_se_cita_lo_mismo(abrir, veces):  # noqa: F811
    vistos, citadas = preguntar(abrir("un-agente"), veces)
    assert vistos == [["a", "plan"], ["a", "b", "plan"]]
    assert citadas == ["plan", "a", "b"]  # las citas siguen ordenadas por parecido


def test_en_actual_mejorada_llega_todo_como_antes(abrir):  # noqa: F811
    vistos, citadas = preguntar(abrir("actual-mejorada"))
    assert vistos == [["plan", "a", "b", "lejano"]]
    assert citadas == ["plan", "a", "b", "lejano"]
