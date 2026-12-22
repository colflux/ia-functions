"""`prompt_por_pregunta`: la primera vuelta lleva la base y los bloques de las herramientas que se ofrecen;
desde la segunda, o si no se sabe de qué trata la pregunta, el prompt va completo.

Sin red ni modelos: el clasificador, el modelo y las herramientas son dobles; el orquestador es el de
verdad, los textos son los de prompts/ y la definición se carga como cualquier arquitectura."""

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock

import pytest
import test_orquestador_caracterizacion as car
import yaml
from test_piezas_intencion import CON_PREGUNTA, DICTADO, FUERA, Clasificador, dice

from app.adapters.arquitectura.cargador import CARPETA, arquitecturas_disponibles, cargar_arquitectura
from app.domain.arquitectura.definicion import Agente, BloquePrompt, PromptPorPregunta
from app.domain.models import Message, ModelReply, ToolCall
from app.domain.ports.clasificador_intencion import Clasificacion
from app.domain.services.agent_orchestrator import AgentOrchestrator
from app.domain.services.piezas.cierre import INDICACION_CIERRE
from app.domain.services.piezas.oferta_excel import OFERTA_EXCEL, acepta_excel
from app.domain.services.piezas.prompt_por_pregunta import prompt_inicial
from app.domain.services.piezas.turno import Rastro, Turno
from app.domain.services.tool_registry import ToolRegistry

BLOQUES = {
    "archivos_y_grupos": {"fragmento": "general_archivos_y_grupos",
                          "con_herramientas": ["consultar_archivos_subidos", "consultar_observaciones_grupo"]},
    "registro": {"fragmento": "general_registro",
                 "con_herramientas": ["registrar_medicion", "consultar_mediciones_chat"]},
    "excel": {"fragmento": "general_excel", "al_pedir_excel": True},
}
TODOS = tuple(BLOQUES)
PAQUETES = {
    "datos": ["consultar_mediciones", "consultar_ultima_medicion"],
    "documentos": ["buscar_documentos", "consultar_archivos_subidos"],
    "campo": ["buscar_diccionario"],
    "carga": ["registrar_medicion", "consultar_mediciones_chat"],
}
SIGUE_UN_REGISTRO = [Message("user", "medí 3 umol/m2/s de CO2 en el sitio 105"),
                     Message("assistant", "¿La medición fue de día o de noche?")]
CON_OFERTA = [CON_PREGUNTA[0], Message("assistant", f"Hay 2.\n\n{OFERTA_EXCEL}")]


def fragmento(nombre: str) -> str:
    return (CARPETA / "prompts" / f"{nombre}.txt").read_text(encoding="utf-8").removesuffix("\n")


def prompt(*bloques: str) -> str:
    """El esperado, armado aquí a mano: la base, siempre, y esos bloques al final."""
    return "\n\n".join(map(fragmento, ["general_base", "lenguaje_sencillo", *(BLOQUES[b]["fragmento"] for b in bloques)]))


COMPLETO = prompt(*TODOS)


class Modelo:
    """Pide algo distinto en cada vuelta y contesta en la última de las pedidas. Guarda lo que recibe."""

    def __init__(self, vueltas=2):
        self.vueltas, self.recibido = vueltas, []

    @property
    def prompts(self):
        return [r["prompt"] for r in self.recibido]

    def converse(self, messages, tools, system=None, **opciones):
        hechas = sum(m.role == "tool" for m in messages)
        self.recibido.append({"prompt": system, "ofrecidas": [t.name for t in tools],
                              "pregunta": next(m.text for m in reversed(messages) if m.role == "user")})
        if hechas >= self.vueltas - 1 or opciones.get("solo_texto"):
            return ModelReply(text="listo")
        return ModelReply(tool_calls=[ToolCall(name=tools[0].name, arguments={"n": hechas})])


@pytest.fixture
def armar(tmp_path):
    def _armar(clasificador, historial=(), activo=True, bloques=BLOQUES, system_prompt=None, vueltas=2, **agente):
        datos = yaml.safe_load((CARPETA / "actual.yaml").read_text(encoding="utf-8"))
        datos.update(respuestas={"fuera_de_tema": FUERA}, clasificador={"proveedor": "jev", "modelo": "jev-1.13.0"})
        datos["entradas"]["texto"] = {
            "pasos": [{"filtro_tema": {"umbral": 0.05}}, {"detectar_temas": {"umbral": 0.2, "umbral_carga": 0.35}}],
            "rutas": {"fuera": {"respuesta": "fuera_de_tema"}, "carga": {"agente": "general"},
                      "por_defecto": {"agente": "general"}}}
        datos["agentes"]["general"].update({
            "prompt": ["general_base", "lenguaje_sencillo"], "antes": [], "max_vueltas": 4,
            "prompt_por_pregunta": {"activo": activo, "bloques": bloques},
            "herramientas": {"disponibles": "todas", "primera_vuelta": {
                "por_tema": PAQUETES, "siempre": ["listar_sitios"], "con_sesion": ["consultar_observaciones_grupo"]}},
            **agente})
        (tmp_path / "prompts").mkdir(exist_ok=True)
        for ruta in (CARPETA / "prompts").glob("*.txt"):
            (tmp_path / "prompts" / ruta.name).write_bytes(ruta.read_bytes())
        (tmp_path / "actual.yaml").write_text(yaml.safe_dump(datos, allow_unicode=True, sort_keys=False), encoding="utf-8")
        motor = AgentOrchestrator(Modelo(vueltas), ToolRegistry([car._Herramientas({})]),
                                  car._Conversaciones(list(historial), None), clasificador=clasificador,
                                  definicion=cargar_arquitectura("actual", tmp_path), system_prompt=system_prompt)
        motor.modelo = motor._llm
        return motor
    return _armar


def preguntar(motor, texto="cuanto metano hay", sesion=None) -> Rastro:
    rastro = Rastro()
    assert motor.respond(texto, "ana", sesion, rastro=rastro)["answer"]
    return rastro


# ── la primera vuelta ──────────────────────────────────────────────────────

@pytest.mark.parametrize("temas,bloques", [
    (("campo",), ()),
    (("datos",), ()),
    (("documentos",), ("archivos_y_grupos",)),
    (("carga",), ("registro",)),
    (("documentos", "carga"), ("archivos_y_grupos", "registro")),
])
def test_la_primera_vuelta_lleva_los_bloques_de_lo_que_se_ofrece_y_la_segunda_todos(armar, temas, bloques):
    motor = armar(Clasificador(dice(**dict.fromkeys(temas, 0.9))))
    rastro = preguntar(motor)
    assert motor.modelo.prompts == [prompt(*bloques), COMPLETO]
    assert rastro.bloques == bloques
    assert rastro.ofrecidas == tuple(motor.modelo.recibido[0]["ofrecidas"])


@pytest.mark.parametrize("herramienta,bloque", [
    (h, nombre) for nombre, b in BLOQUES.items() for h in b.get("con_herramientas", ())])
def test_basta_una_de_las_herramientas_del_bloque(armar, herramienta, bloque):
    motor = armar(Clasificador(dice(campo=0.9)), herramientas={"disponibles": "todas", "primera_vuelta": {
        "por_tema": PAQUETES, "siempre": [herramienta]}})
    assert preguntar(motor).bloques == (bloque,)
    assert motor.modelo.prompts[0] == prompt(bloque)


def test_cuenta_la_herramienta_que_se_suma_con_la_sesion(armar):
    motor = armar(Clasificador(dice(campo=0.9)))
    assert preguntar(motor, sesion=car.SESION).bloques == ("archivos_y_grupos",)
    assert motor.modelo.prompts[0] == prompt("archivos_y_grupos")


def test_cuenta_la_herramienta_que_agrega_una_pieza_previa(armar):
    motor = armar(Clasificador(dice(campo=0.9)), SIGUE_UN_REGISTRO, antes=["seguimiento_de_registro"])
    rastro = preguntar(motor, "fue de día")
    assert "registrar_medicion" in rastro.ofrecidas and "registrar_medicion" not in PAQUETES["campo"]
    assert motor.modelo.prompts == [prompt("registro"), COMPLETO]


def test_un_dictado_lleva_el_de_registro_sin_clasificar(armar):
    clasificador = Clasificador(dice(campo=0.9))
    motor = armar(clasificador)
    assert preguntar(motor, DICTADO).bloques == ("registro",) and not clasificador.llamadas


def test_los_bloques_van_en_el_orden_del_archivo(armar):
    al_reves = dict(reversed(BLOQUES.items()))
    motor = armar(Clasificador(dice(documentos=0.9, carga=0.9)), bloques=al_reves)
    assert preguntar(motor).bloques == ("registro", "archivos_y_grupos")
    assert motor.modelo.prompts == [prompt("registro", "archivos_y_grupos"), prompt(*al_reves)]


# ── el Excel ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("texto,historial", [("pásame las mediciones en Excel", CON_PREGUNTA),
                                             ("sí, descárgalos", CON_OFERTA)])
def test_pedir_o_aceptar_el_excel_lleva_su_bloque(armar, texto, historial):
    motor = armar(Clasificador(dice(datos=0.9)), historial)
    assert "excel" in preguntar(motor, texto).bloques
    assert fragmento("general_excel") in motor.modelo.prompts[0]


@pytest.mark.parametrize("texto,historial", [("pásame los datos en Excel", CON_PREGUNTA), ("dale", CON_OFERTA)])
def test_el_excel_no_depende_de_que_falten_los_temas(texto, historial):
    """Hoy al pedirlo no se clasifica y va todo; si algún día hubiera temas, su bloque no se puede perder."""
    opcion = PromptPorPregunta(True, "base", (BloquePrompt("excel", "e", "EXCEL", al_pedir_excel=True),
                                              BloquePrompt("otro", "o", "OTRO", ("registrar_medicion",))))
    turno = Turno(texto, acepta_excel=acepta_excel(texto, historial), temas=("datos",))
    assert prompt_inicial(Agente("a", "m", prompt_por_pregunta=opcion), turno, []) == ("base\n\nEXCEL", ("excel",))


def test_una_pregunta_de_datos_que_no_lo_pide_no_lo_lleva(armar):
    motor = armar(Clasificador(dice(datos=0.9)), CON_OFERTA)
    assert preguntar(motor, "¿y en el sitio 7?").bloques == ()
    assert fragmento("general_excel") not in motor.modelo.prompts[0]


# ── cuándo va completo ─────────────────────────────────────────────────────

@pytest.mark.parametrize("respuesta", [dice(), dice(datos=0.19), Clasificacion(causa="tiempo agotado"),
                                       RuntimeError("caído")],
                         ids=["ningún tema", "bajo el límite", "no disponible", "excepción"])
def test_sin_temas_o_con_jev_caido_va_completo(armar, respuesta):
    motor = armar(Clasificador(respuesta))
    assert preguntar(motor).bloques == TODOS
    assert motor.modelo.prompts == [COMPLETO, COMPLETO]


def test_sin_letras_ni_numeros_no_se_clasifica_y_va_completo(armar):
    motor = armar(Clasificador(dice(campo=0.9)))
    assert preguntar(motor, "¿?").bloques == TODOS and motor.modelo.prompts[0] == COMPLETO


@pytest.mark.parametrize("temas", [("campo",), ("documentos",)])
def test_apagado_va_completo_en_todas_las_vueltas(armar, temas):
    motor = armar(Clasificador(dice(**dict.fromkeys(temas, 0.9))), activo=False, vueltas=3)
    rastro = preguntar(motor)
    assert motor.modelo.prompts == [COMPLETO] * 3 and rastro.bloques == TODOS
    assert set(rastro.ofrecidas) == {"listar_sitios", *PAQUETES[temas[0]]}  # las herramientas se siguen eligiendo


def test_apagarlo_es_cambiar_una_linea(armar, tmp_path):
    armar(Clasificador(dice()))
    archivo = tmp_path / "actual.yaml"
    encendido = archivo.read_text(encoding="utf-8")
    assert encendido.count("activo: true") == 1
    antes = cargar_arquitectura("actual", tmp_path).agentes["general"]
    archivo.write_text(encendido.replace("activo: true", "activo: false"), encoding="utf-8")
    despues = cargar_arquitectura("actual", tmp_path).agentes["general"]
    assert (antes.prompt_por_pregunta.activo, despues.prompt_por_pregunta.activo) == (True, False)
    assert antes.prompt == despues.prompt == COMPLETO


def test_el_agente_declara_el_completo_y_todos_sus_fragmentos(armar, tmp_path):
    armar(Clasificador(dice()))
    general = cargar_arquitectura("actual", tmp_path).agentes["general"]
    assert general.prompt == COMPLETO
    assert general.fragmentos == ("general_base", "lenguaje_sencillo", *(b["fragmento"] for b in BLOQUES.values()))


def test_la_indicacion_de_cierre_se_agrega_al_completo(armar):
    motor = armar(Clasificador(dice(campo=0.9)), vueltas=9, max_vueltas=3, cierre_obligado=True)
    preguntar(motor)
    assert motor.modelo.prompts == [prompt(), COMPLETO, f"{COMPLETO}\n\n{INDICACION_CIERRE}"]


def test_el_prompt_que_inyecta_la_evaluacion_reemplaza_todo(armar):
    motor = armar(Clasificador(dice(documentos=0.9)), system_prompt="Otro prompt.")
    rastro = preguntar(motor)
    assert motor.modelo.prompts == ["Otro prompt."] * 2
    assert rastro.bloques == () and "consultar_archivos_subidos" in rastro.ofrecidas


# ── los agentes sin la opción ──────────────────────────────────────────────

@pytest.mark.parametrize("nombre", arquitecturas_disponibles())
@pytest.mark.parametrize("tema", ["datos", "documentos", "campo", "carga"])
def test_sin_la_opcion_el_prompt_es_el_de_siempre_en_todas_las_vueltas(nombre, tema):
    """Byte a byte los fragmentos del archivo, en cada arquitectura del repositorio."""
    definicion = cargar_arquitectura(nombre)
    modelo = Modelo(vueltas=3)
    motor = AgentOrchestrator(modelo, ToolRegistry([car._Herramientas({})]), car._Conversaciones([], None),
                              clasificador=Clasificador(dice(**{tema: 0.99})), definicion=definicion, usuarios=MagicMock())
    rastro = preguntar(motor)
    agente = definicion.agentes[rastro.agentes[-1]]
    if agente.prompt_por_pregunta:
        pytest.skip(f"«{agente.nombre}» usa prompt_por_pregunta")
    esperado = "\n\n".join(map(fragmento, agente.fragmentos)).encode()
    cierre = f"\n\n{INDICACION_CIERRE}".encode() if agente.cierre_obligado and agente.max_vueltas == 3 else b""
    assert [p.encode() for p in modelo.prompts] == [esperado, esperado, esperado + cierre]
    assert rastro.bloques == ()


# ── una sola instancia, y sin textos de nadie ──────────────────────────────

def test_dos_preguntas_a_la_vez_no_mezclan_sus_bloques(armar):
    barrera = threading.Barrier(2, timeout=10)

    def segun(pregunta):
        barrera.wait()
        return dice(documentos=0.9) if "informe" in pregunta else dice(campo=0.9)

    motor = armar(Clasificador(segun=segun), vueltas=1)
    with ThreadPoolExecutor(2) as hilos:
        for i in range(10):
            for hilo in [hilos.submit(preguntar, motor, f"{t} {i}") for t in ("informe", "hervidero")]:
                hilo.result()
    assert len(motor.modelo.recibido) == 20
    for r in motor.modelo.recibido:
        assert r["prompt"] == (prompt("archivos_y_grupos") if "informe" in r["pregunta"] else prompt()), r["pregunta"]


def test_el_rastro_y_el_registro_no_llevan_lo_que_escribio_la_persona(armar, caplog):
    motor = armar(Clasificador(dice(documentos=0.9)))
    with caplog.at_level(logging.INFO):
        rastro = preguntar(motor, "palabra-secreta del informe")
    assert "PROMPT por pregunta: base, archivos_y_grupos" in caplog.text
    assert "palabra-secreta" not in caplog.text and "palabra-secreta" not in repr(rastro)
    assert set(rastro.ofrecidas) <= set(car.CATALOGO) and set(rastro.bloques) <= set(TODOS)


def test_un_rastro_usado_otra_vez_no_conserva_lo_anterior(armar):
    motor, rastro = armar(Clasificador(segun=lambda p: dice(0.0 if "ajiaco" in p else 0.99, campo=0.9))), Rastro()
    motor.respond("qué es un hervidero", "ana", rastro=rastro)
    assert rastro.ofrecidas
    motor.respond("receta de ajiaco", "ana", rastro=rastro)
    assert (rastro.ruta, rastro.ofrecidas, rastro.bloques) == ("fuera", (), ())
