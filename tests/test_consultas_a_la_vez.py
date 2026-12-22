"""`consultas_a_la_vez`: lo que el modelo pide en una misma vuelta se ejecuta a la vez y se entrega en orden.

Sin red, base de datos ni modelos: todo son dobles. Que dos consultas coinciden se comprueba con barreras,
que no dependen de la velocidad del equipo; el tiempo se mide en una sola prueba, con margen."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock

import pytest
import test_motor_arquitectura as motor
import test_orquestador_caracterizacion as car
from test_agentes_por_intencion import SESION, abrir, jev  # noqa: F401  (fixture)

from app.adapters.arquitectura.cargador import arquitecturas_disponibles, cargar_arquitectura
from app.domain.arquitectura.catalogo import CONSULTAS_A_LA_VEZ, MAX_CONSULTAS_DE_APOYO
from app.domain.models import ToolSpec
from app.domain.services import agent_orchestrator
from app.domain.services.agent_orchestrator import AgentOrchestrator
from app.domain.services.consumo import en_conversacion
from app.domain.services.contexto import autorizacion_actual, consumo_actual
from app.domain.services.piezas.cierre import NOTA_REPETIDA
from app.domain.services.piezas.varios_agentes import Cupo
from app.domain.services.tool_registry import ToolRegistry

dice, pide, fuente = car.dice, car.pide, car.fuente
SITIOS, MEDICIONES, CAMPO = ("listar_sitios", {}), ("consultar_mediciones", {"gas": "CH4"}), ("consultar_datos_campo", {})
REGISTRAR = ("registrar_medicion", {"gas": "CO2"})


# ── dobles y ayudas ────────────────────────────────────────────────────────

class Herramientas:
    """Cada herramienta es un dict o una función de sus argumentos. Anota cuándo empezó y terminó cada una,
    en qué hilo y con qué sesión y conversación."""

    def __init__(self, resultados):
        self.resultados, self.llamadas, self.sucesos = resultados, [], []
        self.activas = self.maximo = 0
        self._candado = threading.Lock()

    def list_tools(self):
        return [ToolSpec(n, n, {"type": "object", "properties": {}}) for n in car.CATALOGO]

    def call_tool(self, nombre, argumentos):
        consumo = consumo_actual.get()
        with self._candado:
            self.activas += 1
            self.maximo = max(self.maximo, self.activas)
            self.sucesos.append(("empieza", nombre))
            self.llamadas.append({"nombre": nombre, "argumentos": argumentos, "sesion": autorizacion_actual.get(),
                                  "conversacion": consumo and consumo.conversacion_id, "hilo": threading.get_ident()})
        try:
            resultado = self.resultados.get(nombre, {})
            return resultado(argumentos) if callable(resultado) else dict(resultado)
        finally:
            with self._candado:
                self.activas -= 1
                self.sucesos.append(("termina", nombre))

    @property
    def nombres(self):
        return [ll["nombre"] for ll in self.llamadas]


def definir(tope=4, **opciones):
    """El general de actual.yaml, sin búsqueda previa: solo se ejecuta lo que pide el modelo."""
    if tope:
        opciones["consultas_a_la_vez"] = tope
    return motor.definir(lambda d: d["agentes"]["general"].update({"antes": [], **opciones}))


def preguntar(*pedidas, resultados=None, definicion=None, sesion=None, **opciones):
    """Una pregunta en la que el modelo pide todo en la primera vuelta y responde en la segunda."""
    herramientas = Herramientas(resultados or {})
    modelo, conversaciones = motor.Modelo(pide(*pedidas), dice("Listo.")), car._Conversaciones([], None)
    orquestador = AgentOrchestrator(modelo, ToolRegistry([herramientas]), conversaciones,
                                    definicion=definicion or definir(), **opciones)
    respuesta = orquestador.respond("¿cuánto metano hay?", "ana", sesion)
    return respuesta, herramientas, modelo, conversaciones


def recibidos(modelo):
    """(herramienta, resultado) en el orden en que los leyó el modelo."""
    return [(m.tool_name, m.tool_result) for m in modelo.llamadas[-1]["mensajes"] if m.role == "tool"]


def tras(segundos, resultado):
    return lambda argumentos: time.sleep(segundos) or dict(resultado)


@pytest.fixture(autouse=True)
def cupo(monkeypatch):
    nuevo = Cupo(MAX_CONSULTAS_DE_APOYO)
    monkeypatch.setattr(agent_orchestrator, "_APOYO", nuevo)
    return nuevo


def hasta(condicion, segundos=5):
    limite = time.monotonic() + segundos
    while not condicion() and time.monotonic() < limite:
        time.sleep(0.01)
    assert condicion()


# ── a la vez ───────────────────────────────────────────────────────────────

def test_dos_consultas_lentas_tardan_lo_que_la_mas_lenta():
    lentas = {"listar_sitios": tras(0.6, {}), "consultar_mediciones": tras(0.8, {})}
    inicio = time.monotonic()
    preguntar(SITIOS, MEDICIONES, resultados=lentas)
    assert 0.8 <= time.monotonic() - inicio < 1.2  # una por una serían 1,4


def test_las_dos_estan_en_curso_al_mismo_tiempo():
    barrera = threading.Barrier(2, timeout=5)  # si van una por una, la primera nunca pasa
    juntas = lambda argumentos: {"llegó": barrera.wait() is not None}
    _, _, modelo, _ = preguntar(SITIOS, MEDICIONES, resultados={"listar_sitios": juntas, "consultar_mediciones": juntas})
    assert recibidos(modelo) == [("listar_sitios", {"llegó": True}), ("consultar_mediciones", {"llegó": True})]


def test_nunca_pasan_del_tope():
    pedidas = [("consultar_mediciones", {"sitio": n}) for n in range(6)]
    de_a_tres = threading.Barrier(3, timeout=5)

    def consultar(argumentos):
        de_a_tres.wait()
        time.sleep(0.1)  # si hubiera más de tres hilos, los demás empezarían mientras tanto
        return {"sitio_id": argumentos["sitio"]}

    _, herramientas, modelo, _ = preguntar(*pedidas, definicion=definir(tope=3),
                                           resultados={"consultar_mediciones": consultar})
    assert herramientas.maximo == 3 and len(herramientas.llamadas) == 6
    assert [r["sitio_id"] for _, r in recibidos(modelo)] == list(range(6))


# ── en el orden en que se pidieron ─────────────────────────────────────────

def _escenario(demoras):
    """Tres consultas con fuentes, hojas de Excel y una encadenada. Las fuentes empatan en parecido: su orden
    es el de llegada."""
    primera, segunda, tercera = demoras
    return {
        "consultar_mediciones": tras(primera, {
            "total": 1, "sources": [fuente("uno.pdf")], "exportar": {"titulo": "Uno", "filas": [{"a": 1}]},
            "consultar_tambien": {"herramienta": "consultar_archivos_subidos", "argumentos": {"solo_lista": True}}}),
        "consultar_datos_campo": tras(segunda, {
            "total": 2, "sources": [fuente("dos.pdf")], "exportar": {"titulo": "Dos", "filas": [{"b": 2}]}}),
        "consultar_mediciones_chat": tras(tercera, {
            "total": 3, "sources": [fuente("tres.pdf")], "exportar": {"titulo": "Tres", "filas": [{"c": 3}]}}),
        "consultar_archivos_subidos": {"archivos": [], "sources": [fuente("cuatro.pdf")]},
    }


@pytest.mark.parametrize("demoras", [(0.15, 0.08, 0), (0, 0.08, 0.15), (0.08, 0.15, 0)])
def test_todo_queda_igual_que_si_fueran_una_por_una(demoras):
    pedidas = (MEDICIONES, CAMPO, ("consultar_mediciones_chat", {}))

    def resultado(definicion):
        descargas = car._Descargas({"nombre": "datos.xlsx"})
        respuesta, herramientas, modelo, conversaciones = preguntar(
            *pedidas, resultados=_escenario(demoras), definicion=definicion, descargas=descargas)
        return (respuesta, recibidos(modelo), descargas.llamadas, conversaciones.turnos), herramientas.maximo

    (a_la_vez, maximo), (una_por_una, de_a_una) = resultado(definir()), resultado(definir(tope=None))
    assert a_la_vez == una_por_una and maximo > 1 == de_a_una  # la que no demora puede no coincidir con otra
    respuesta, leidos, hojas, _ = a_la_vez
    assert [r.get("total") for _, r in leidos] == [1, 2, 3, None]  # la encadenada, al final
    assert [f["source"] for f in respuesta["sources"]] == ["uno.pdf", "dos.pdf", "tres.pdf", "cuatro.pdf"]
    assert [h["titulo"] for h in hojas[0]] == ["Uno", "Dos", "Tres"]
    assert respuesta["tools_used"] == [n for n, _ in leidos]


def test_el_turno_solo_se_toca_en_el_hilo_de_la_pregunta(monkeypatch):
    """Los ajustes y las piezas de salida, en orden y en un solo hilo."""
    vistos = []

    class Ajuste(agent_orchestrator.Ajuste):
        def revisar_argumentos(self, turno, herramienta, argumentos):
            vistos.append(("antes", herramienta, threading.get_ident()))
            return argumentos, None

        def ajustar(self, herramienta, resultado, argumentos=None):
            vistos.append(("después", herramienta, threading.get_ident()))
            return resultado

    monkeypatch.setitem(motor.piezas.CONSTRUCTORES, "avisos_de_lugar", lambda servicios, **p: Ajuste())
    preguntar(SITIOS, MEDICIONES, resultados={"listar_sitios": tras(0.1, {})},
              definicion=definir(ajustes=[{"avisos_de_lugar": {"proyectos": ["SWAMP"]}}]))
    assert vistos == [(cuando, h, threading.get_ident()) for cuando in ("antes", "después")
                      for h in ("listar_sitios", "consultar_mediciones")]


# ── sesión, consumo y personas simultáneas ─────────────────────────────────

def test_dos_preguntas_simultaneas_no_mezclan_sesion_consumo_ni_resultados():
    barrera = threading.Barrier(4, timeout=10)  # las cuatro consultas, dos por persona, coinciden

    def eco(argumentos):
        barrera.wait()
        return {"de": argumentos["de"], "sources": [fuente(f"{argumentos['de']}.pdf")]}

    herramientas = Herramientas({"consultar_mediciones": eco, "consultar_datos_campo": eco})

    class Modelo:
        def converse(self, mensajes, tools, system=None):
            de = mensajes[0].text
            if len(mensajes) == 1:
                return pide(("consultar_mediciones", {"de": de}), ("consultar_datos_campo", {"de": de}))
            return dice(" y ".join(m.tool_result["de"] for m in mensajes if m.role == "tool"))

    orquestador = AgentOrchestrator(Modelo(), ToolRegistry([herramientas]), car._Conversaciones([], None),
                                    definicion=definir())
    sesiones = {"ana": "Token ana", "leo": None}

    def preguntar_como(quien, texto):
        with en_conversacion(f"conv-{quien}", quien):
            return orquestador.respond(texto, quien, sesiones[quien])

    with ThreadPoolExecutor(2) as hilos:
        for i in range(10):
            respuestas = {q: hilos.submit(preguntar_como, q, f"{q}-{i}") for q in sesiones}
            for quien, respuesta in respuestas.items():
                assert respuesta.result()["answer"].startswith(f"{quien}-{i} y {quien}-{i}")
                assert [f["source"] for f in respuesta.result()["sources"]] == [f"{quien}-{i}.pdf"]
    assert len(herramientas.llamadas) == 40
    for llamada in herramientas.llamadas:
        quien = llamada["argumentos"]["de"].split("-")[0]
        assert (llamada["sesion"], llamada["conversacion"]) == (sesiones[quien], f"conv-{quien}")


# ── lo que no se ejecuta dos veces, o no se ejecuta a la vez ───────────────

@pytest.mark.parametrize("no_repetir", [True, False])
def test_una_repetida_en_la_misma_vuelta_se_ejecuta_una_vez(no_repetir):
    _, herramientas, modelo, _ = preguntar(
        ("consultar_mediciones", {"gas": "CH4", "sitio": 105}), SITIOS,
        ("consultar_mediciones", {"sitio": 105, "gas": "CH4"}),  # la misma, en otro orden
        definicion=definir(no_repetir_consultas=no_repetir), resultados={"consultar_mediciones": {"total": 3}})
    assert sorted(herramientas.nombres) == ["consultar_mediciones", "listar_sitios"]
    assert recibidos(modelo) == [("consultar_mediciones", {"total": 3}), ("listar_sitios", {}),
                                 ("consultar_mediciones", {"nota": NOTA_REPETIDA})]
    pedidas = [c.id for m in modelo.llamadas[-1]["mensajes"] for c in m.tool_calls]
    assert [m.tool_call_id for m in modelo.llamadas[-1]["mensajes"] if m.role == "tool"] == pedidas


def test_registrar_una_medicion_va_siempre_sola():
    parejas = threading.Barrier(2, timeout=5)
    en_pareja = lambda argumentos: {"llegó": parejas.wait() is not None}
    _, herramientas, modelo, _ = preguntar(
        SITIOS, MEDICIONES, REGISTRAR, ("registrar_medicion", {"gas": "CH4"}), CAMPO, ("buscar_documentos", {}),
        resultados={**{n: en_pareja for n in car.CATALOGO}, "registrar_medicion": tras(0.05, {})})
    sucesos = herramientas.sucesos
    for i in (i for i, s in enumerate(sucesos) if s == ("empieza", "registrar_medicion")):
        assert sucesos[i + 1] == ("termina", "registrar_medicion")  # nada empieza ni termina mientras tanto
        abiertas = [n for que, n in sucesos[:i] if que == "empieza"], [n for que, n in sucesos[:i] if que == "termina"]
        assert sorted(abiertas[0]) == sorted(abiertas[1])           # ni había algo en curso
    assert herramientas.maximo == 2  # las demás sí van a la vez, antes y después
    assert [n for n, _ in recibidos(modelo)] == ["listar_sitios", "consultar_mediciones", "registrar_medicion",
                                                 "registrar_medicion", "consultar_datos_campo", "buscar_documentos"]


def test_una_herramienta_ajena_no_se_ejecuta_y_las_demas_si():
    solo = {"disponibles": ["listar_sitios", "consultar_mediciones"]}
    respuesta, herramientas, modelo, _ = preguntar(SITIOS, ("buscar_documentos", {}), ("inventada", {}), MEDICIONES,
                                                   definicion=definir(herramientas=solo))
    assert sorted(herramientas.nombres) == ["consultar_mediciones", "listar_sitios"]
    assert recibidos(modelo) == [
        ("listar_sitios", {}), ("buscar_documentos", {"error": "Herramienta no disponible: buscar_documentos"}),
        ("inventada", {"error": "Herramienta desconocida: inventada"}), ("consultar_mediciones", {})]
    assert respuesta["tools_used"] == ["listar_sitios", "inventada", "consultar_mediciones"]


# ── cuando algo falla ──────────────────────────────────────────────────────

@pytest.mark.parametrize("cual", [0, 1, 2])
def test_si_una_falla_las_demas_se_entregan_y_el_modelo_lee_el_error(cual):
    pedidas = (SITIOS, MEDICIONES, CAMPO)
    resultados = {nombre: {"total": 1} for nombre, _ in pedidas}
    resultados[pedidas[cual][0]] = MagicMock(side_effect=RuntimeError("sin conexión"))

    def leidos(tope):
        respuesta, _, modelo, _ = preguntar(*pedidas, resultados=resultados, definicion=definir(tope))
        assert respuesta["answer"].startswith("Listo.")
        return recibidos(modelo)

    assert leidos(4) == leidos(None)  # como hoy
    assert [r for _, r in leidos(4)] == [{"error": "RuntimeError: sin conexión"} if i == cual else {"total": 1}
                                         for i in range(3)]


def test_el_cupo_del_servicio_alcanza_para_la_pregunta_mas_grande():
    assert MAX_CONSULTAS_DE_APOYO >= CONSULTAS_A_LA_VEZ.maximo - 1


@pytest.mark.parametrize("libres,maximo", [(0, 1), (1, 2)])
def test_sin_hilos_de_apoyo_libres_se_hacen_igual_sin_esperar(monkeypatch, libres, maximo):
    ocupado = Cupo(libres)
    monkeypatch.setattr(agent_orchestrator, "_APOYO", ocupado)
    pedidas, juntas = (SITIOS, MEDICIONES, CAMPO, ("buscar_documentos", {})), threading.Barrier(maximo, timeout=5)
    llega = lambda argumentos: {"llegó": juntas.wait() is not None}
    _, herramientas, modelo, _ = preguntar(*pedidas, resultados={n: llega for n, _ in pedidas})
    assert recibidos(modelo) == [(n, {"llegó": True}) for n, _ in pedidas] and herramientas.maximo == maximo
    hasta(lambda: ocupado.libres == libres)


def test_si_no_se_puede_crear_el_hilo_las_hace_el_de_la_pregunta(monkeypatch, cupo):
    monkeypatch.setattr(agent_orchestrator.Thread, "start", MagicMock(side_effect=RuntimeError("can't start new thread")))
    _, herramientas, modelo, _ = preguntar(SITIOS, MEDICIONES)
    assert {ll["hilo"] for ll in herramientas.llamadas} == {threading.get_ident()} and len(recibidos(modelo)) == 2
    assert cupo.libres == MAX_CONSULTAS_DE_APOYO


def test_el_cupo_vuelve_aunque_fallen(cupo):
    falla = MagicMock(side_effect=RuntimeError("sin conexión"))
    for _ in range(MAX_CONSULTAS_DE_APOYO):
        preguntar(SITIOS, MEDICIONES, CAMPO, resultados={n: falla for n in car.CATALOGO})
    hasta(lambda: cupo.libres == MAX_CONSULTAS_DE_APOYO)


def test_si_se_acaba_el_tiempo_no_empieza_otra_consulta():
    """El agente de una mixta al que se le vence el plazo: `detenido` lo pone otro hilo."""
    herramientas = Herramientas({})
    orquestador = AgentOrchestrator(motor.Modelo(), ToolRegistry([herramientas]), car._Conversaciones([], None),
                                    definicion=definir(tope=2))
    turno = agent_orchestrator.Turno("algo", disponibles=herramientas.list_tools())

    def vencer(argumentos):
        turno.detenido = True
        return {}

    herramientas.resultados["listar_sitios"] = vencer
    agent_orchestrator._APOYO.libres = 0  # una tras otra: la segunda empezaría ya vencido el plazo
    llamadas = pide(SITIOS, MEDICIONES).tool_calls
    orquestador._atender_tanda(turno, llamadas, 2, [])
    assert herramientas.nombres == ["listar_sitios"] and [m.tool_name for m in turno.mensajes] == ["listar_sitios"]


# ── quién la tiene ─────────────────────────────────────────────────────────

def test_solo_la_enciende_el_general_de_un_agente():
    con_ella = {(nombre, agente.nombre): agente.consultas_a_la_vez for nombre in arquitecturas_disponibles()
                for agente in cargar_arquitectura(nombre).agentes.values() if agente.consultas_a_la_vez}
    assert con_ella == {("un-agente", "general"): 4}


@pytest.mark.parametrize("nombre", ["actual", "actual-mejorada", "agentes", "agentes-busqueda", "agentes-union"])
def test_las_demas_ejecutan_una_por_una(abrir, monkeypatch, nombre):  # noqa: F811
    monkeypatch.setattr(agent_orchestrator, "Thread", MagicMock(side_effect=AssertionError("no debía lanzar hilos")))
    chat = abrir(nombre)
    herramientas = chat.herramientas = _vigilar(chat)
    chat.guion(general=[pide(SITIOS, MEDICIONES, CAMPO), dice("Listo.")])
    assert chat.preguntar("pregunta de prueba")["answer"].startswith("Listo.")
    pedidas = [s for s in herramientas.sucesos if s[1] != "buscar_diccionario"]  # la búsqueda previa
    assert pedidas == [(que, n) for n, _ in (SITIOS, MEDICIONES, CAMPO) for que in ("empieza", "termina")]


def test_un_agente_por_chat_las_hace_a_la_vez(abrir):  # noqa: F811
    chat = abrir("un-agente")
    chat.clasificacion = jev("datos")
    barrera = threading.Barrier(3, timeout=5)
    herramientas = _vigilar(chat, barrera, {n for n, _ in (SITIOS, MEDICIONES, CAMPO)})
    chat.guion(general=[pide(SITIOS, MEDICIONES, CAMPO), dice("Listo.")])
    r = chat.preguntar("pregunta de prueba", SESION)
    assert r["answer"].startswith("Listo.") and herramientas.maximo == 3
    assert [n for n in r["herramientas"] if n != "buscar_diccionario"] == [SITIOS[0], MEDICIONES[0], CAMPO[0]]
    leidas = [m.tool_name for m in chat.envios[-1]["mensajes"] if m.role == "tool"]
    assert leidas[-3:] == [SITIOS[0], MEDICIONES[0], CAMPO[0]]
    assert {ll["sesion"] for ll in herramientas.llamadas} == {f"Token {SESION}"}


def _vigilar(chat, barrera=None, juntas=()):
    """Pone a anotar las herramientas del servicio; las de `juntas` se esperan entre sí."""
    herramientas = Herramientas({n: lambda a: {} if barrera.wait() is None else {} for n in juntas})
    chat.herramientas.call_tool = herramientas.call_tool
    return herramientas
