"""«detectar_temas» y `por_tema`: un solo agente responde, y los temas que detecta el clasificador eligen
qué herramientas se le ofrecen en la primera vuelta.

Sin red ni modelos: el clasificador, el modelo y las herramientas son dobles; el orquestador es el de
verdad y la definición se carga como cualquier arquitectura. Los paquetes de aquí son de prueba."""

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock

import pytest
import test_orquestador_caracterizacion as car
import yaml
from test_piezas_intencion import CON_PREGUNTA, DICTADO, FUERA, Clasificador, dice

from app.adapters.arquitectura.cargador import CARPETA, cargar_arquitectura
from app.domain.models import Message, ModelReply, ToolCall
from app.domain.ports.clasificador_intencion import Clasificacion
from app.domain.services.agent_orchestrator import AgentOrchestrator
from app.domain.services.piezas.oferta_excel import OFERTA_EXCEL
from app.domain.services.piezas.turno import Rastro
from app.domain.services.tool_registry import ToolRegistry

PAQUETES = {
    "datos": ["consultar_mediciones", "consultar_ultima_medicion", "consultar_datos_campo"],
    "documentos": ["buscar_documentos", "consultar_archivos_subidos"],
    "campo": ["buscar_diccionario"],
    "carga": ["registrar_medicion", "consultar_mediciones_chat"],
}
FIJAS = {"listar_sitios"}
TODAS = set(car.CATALOGO)
EXPORTAN = {"consultar_mediciones", "consultar_datos_campo", "consultar_mediciones_chat",
            "consultar_observaciones_grupo"}
UMBRAL, UMBRAL_CARGA = 0.2, 0.35


def paquete(*temas) -> set[str]:
    return FIJAS.union(*(PAQUETES[t] for t in temas))


class Modelo:
    """Pide una herramienta en la primera vuelta y contesta en la segunda. Anota qué se le ofreció en
    cada una, por hilo: las preguntas pueden ir a la vez."""

    def __init__(self, nombre="general"):
        self.nombre, self.vueltas, self.por_pregunta = nombre, [], {}

    def converse(self, messages, tools, system=None):
        ofrecidas = [t.name for t in tools]
        assert len(ofrecidas) == len(set(ofrecidas))
        self.vueltas.append(set(ofrecidas))
        pregunta = next(m.text for m in reversed(messages) if m.role == "user")
        self.por_pregunta.setdefault(pregunta, set(ofrecidas))
        if messages[-1].role == "tool":
            return ModelReply(text=f"soy {self.nombre}")
        return ModelReply(tool_calls=[ToolCall(name=ofrecidas[0], arguments={})])


class Herramientas(car._Herramientas):
    def __init__(self, sin=()):
        super().__init__({})
        self.sin = sin

    def list_tools(self):
        return [t for t in super().list_tools() if t.name not in self.sin]


@pytest.fixture
def armar(tmp_path):
    def _armar(clasificador, historial=(), antes=(), sin=(), enrutador=None):
        datos = yaml.safe_load((CARPETA / "actual.yaml").read_text(encoding="utf-8"))
        datos.update(respuestas={"fuera_de_tema": FUERA}, clasificador={"proveedor": "jev", "modelo": "jev-1.13.0"})
        datos["entradas"]["texto"] = {
            "pasos": ["respuestas_fijas", {"filtro_tema": {"umbral": 0.05}},
                      {"detectar_temas": {"umbral": UMBRAL, "umbral_carga": UMBRAL_CARGA}}],
            "rutas": {"fuera": {"respuesta": "fuera_de_tema"}, "carga": {"agente": "carga"},
                      "por_defecto": {"agente": "general"}}}
        datos["agentes"]["general"].update(antes=list(antes), herramientas={"disponibles": "todas", "primera_vuelta": {
            "por_tema": PAQUETES, "siempre": sorted(FIJAS), "con_sesion": ["consultar_observaciones_grupo"]}})
        datos["agentes"]["carga"] = {"modelo": "env_texto", "prompt": ["general"], "max_vueltas": 3,
                                     "herramientas": {"disponibles": ["registrar_medicion", "listar_sitios"]}}
        (tmp_path / "prompts").mkdir(exist_ok=True)
        for ruta in (CARPETA / "prompts").glob("*.txt"):
            (tmp_path / "prompts" / ruta.name).write_bytes(ruta.read_bytes())
        (tmp_path / "actual.yaml").write_text(yaml.safe_dump(datos, allow_unicode=True), encoding="utf-8")
        modelos = {"general": Modelo(), "carga": Modelo("carga")}
        motor = AgentOrchestrator(modelos["general"], ToolRegistry([Herramientas(sin)]),
                                  car._Conversaciones(list(historial), None), router=enrutador, modelos=modelos,
                                  definicion=cargar_arquitectura("actual", tmp_path), clasificador=clasificador)
        motor.general, motor.carga = modelos["general"], modelos["carga"]
        return motor
    return _armar


def preguntar(motor, texto="cuanto metano hay", usuario="ana", sesion=None) -> tuple[str, Rastro]:
    rastro = Rastro()
    return motor.respond(texto, usuario, sesion, rastro=rastro)["answer"], rastro


# ── qué se ofrece en cada vuelta ───────────────────────────────────────────

@pytest.mark.parametrize("temas", [("datos",), ("documentos",), ("campo",), ("datos", "documentos"),
                                   ("datos", "documentos", "campo", "carga")])
def test_la_primera_vuelta_ofrece_los_paquetes_de_los_temas_y_la_segunda_todas(armar, temas):
    clasificador = Clasificador(dice(**dict.fromkeys(temas, 0.9)))
    motor = armar(clasificador)
    respuesta, rastro = preguntar(motor)
    assert (respuesta, rastro.ruta, rastro.agentes, rastro.temas) == (
        "soy general", "por_defecto", ("general",), temas)
    assert motor.general.vueltas == [paquete(*temas), TODAS]
    assert len(clasificador.llamadas) == 1


def test_un_tema_cuenta_desde_el_umbral(armar):
    motor = armar(Clasificador(dice(datos=UMBRAL, documentos=UMBRAL - 0.01)))
    preguntar(motor)
    assert motor.general.vueltas[0] == paquete("datos")


def test_con_sesion_se_suma_la_de_los_grupos(armar):
    motor = armar(Clasificador(dice(campo=0.9)))
    preguntar(motor, sesion=car.SESION)
    assert motor.general.vueltas[0] == paquete("campo") | {"consultar_observaciones_grupo"}


def test_lo_que_pide_una_pieza_previa_tambien_va(armar):
    """«fue de día» sigue un registro: la herramienta de registrar va aunque el tema detectado sea otro."""
    historial = [Message("user", "medí 3 umol/m2/s de CO2 en el sitio 105"),
                 Message("assistant", "¿La medición fue de día o de noche?")]
    motor = armar(Clasificador(dice(campo=0.9)), historial, antes=["seguimiento_de_registro"])
    preguntar(motor, "fue de día")
    assert motor.general.vueltas[0] == paquete("campo") | {"registrar_medicion"}


def test_no_se_usa_el_enrutador_por_parecido(armar):
    enrutador = MagicMock()
    preguntar(armar(Clasificador(dice(datos=0.9)), enrutador=enrutador))
    enrutador.elegir.assert_not_called()


# ── sin temas van todas ────────────────────────────────────────────────────

@pytest.mark.parametrize("respuesta,causa", [
    (dice(), ""), (Clasificacion(causa="tiempo agotado"), "tiempo agotado"),
    (RuntimeError("caído"), "falla del clasificador"),
], ids=["ningún tema", "no disponible", "excepción"])
def test_sin_temas_o_con_jev_caido_se_ofrecen_todas(armar, respuesta, causa):
    clasificador = Clasificador(respuesta)
    motor = armar(clasificador)
    texto, rastro = preguntar(motor)
    assert (texto, rastro.ruta, rastro.temas, rastro.causa) == ("soy general", "por_defecto", (), causa)
    assert motor.general.vueltas == [TODAS, TODAS]
    assert len(clasificador.llamadas) == 1  # el segundo paso no vuelve a llamar tras la falla


@pytest.mark.parametrize("texto", ["?", "¿?", "...", "👍", "¡!  …"])
@pytest.mark.parametrize("historial", [[], CON_PREGUNTA])
def test_sin_letras_ni_numeros_no_se_clasifica(armar, texto, historial):
    clasificador = Clasificador(dice(0.0, carga=0.99))  # si se le preguntara, la rechazaría
    motor = armar(clasificador, historial)
    respuesta, rastro = preguntar(motor, texto)
    assert (respuesta, rastro) == ("soy general", Rastro(ruta="por_defecto", agentes=("general",)))
    assert motor.general.vueltas == [TODAS, TODAS] and not clasificador.llamadas


def test_un_numero_solo_si_se_clasifica(armar):
    clasificador = Clasificador(dice(datos=0.9))
    preguntar(armar(clasificador, CON_PREGUNTA), "105")
    assert clasificador.llamadas == [("105", CON_PREGUNTA[0].text)]


def test_si_no_hay_ninguna_del_paquete_se_ofrecen_las_que_haya(armar):
    """El servidor de esas herramientas está caído: sin esto el modelo se quedaría solo con las fijas."""
    motor = armar(Clasificador(dice(datos=0.9)), sin=PAQUETES["datos"])
    preguntar(motor)
    assert motor.general.vueltas[0] == TODAS - set(PAQUETES["datos"])


# ── la ruta «carga» ────────────────────────────────────────────────────────

@pytest.mark.parametrize("temas,ruta", [
    ({"documentos": 0.8, "carga": 0.7}, "por_defecto"),                 # «cómo reporto información»
    ({"documentos": UMBRAL_CARGA, "carga": 0.99}, "por_defecto"),
    ({"carga": UMBRAL_CARGA - 0.01}, "por_defecto"),
    ({"carga": UMBRAL_CARGA}, "carga"),
    ({"documentos": UMBRAL_CARGA - 0.01, "carga": UMBRAL_CARGA}, "carga"),
])
def test_solo_se_desvia_lo_que_es_carga_y_nada_mas(armar, temas, ruta):
    motor = armar(Clasificador(dice(**temas)))
    respuesta, rastro = preguntar(motor, "cómo reporto información")
    detectados = tuple(t for t in PAQUETES if temas.get(t, 0) >= UMBRAL)
    assert (rastro.ruta, rastro.temas) == (ruta, detectados)
    if ruta == "carga":
        assert respuesta == "soy carga" and not motor.general.vueltas
    else:
        assert respuesta == "soy general" and motor.general.vueltas[0] == paquete(*detectados)


@pytest.mark.parametrize("historial", [[], CON_PREGUNTA])
def test_un_dictado_evidente_va_a_carga_sin_clasificar(armar, historial):
    clasificador = Clasificador(dice(documentos=0.99))
    respuesta, rastro = preguntar(armar(clasificador, historial), DICTADO)
    assert (respuesta, rastro.ruta, rastro.temas, rastro.clasificada) == ("soy carga", "carga", ("carga",), False)
    assert not clasificador.llamadas


# ── el Excel ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("texto,historial", [
    ("pásame las mediciones en Excel", CON_PREGUNTA),
    ("sí, descárgalos", [CON_PREGUNTA[0], Message("assistant", f"Hay 2.\n\n{OFERTA_EXCEL}")]),
])
def test_pedir_o_aceptar_el_excel_no_clasifica_y_conserva_las_que_exportan(armar, texto, historial):
    clasificador = Clasificador(dice(0.0, carga=0.99))
    motor = armar(clasificador, historial)
    respuesta, rastro = preguntar(motor, texto)
    assert (respuesta, rastro.ruta, rastro.temas, rastro.clasificada) == ("soy general", "por_defecto", (), False)
    assert EXPORTAN <= motor.general.vueltas[0] == TODAS and not clasificador.llamadas


# ── una sola clasificación ─────────────────────────────────────────────────

def test_un_seguimiento_se_clasifica_con_la_pregunta_anterior(armar):
    clasificador = Clasificador(dice(0.0, datos=0.9))
    motor = armar(clasificador, CON_PREGUNTA)
    _, rastro = preguntar(motor, "¿y en el 7?")
    assert clasificador.llamadas == [("¿y en el 7?", CON_PREGUNTA[0].text)]
    assert rastro.ruta == "por_defecto" and motor.general.vueltas[0] == paquete("datos")


def test_lo_ajeno_al_proyecto_se_sigue_rechazando(armar):
    clasificador = Clasificador(dice(0.01, datos=0.9))
    motor = armar(clasificador)
    respuesta, rastro = preguntar(motor, "receta de ajiaco")
    assert (respuesta, rastro.ruta, len(clasificador.llamadas)) == (FUERA, "fuera", 1)
    assert not motor.general.vueltas


def test_dos_preguntas_a_la_vez_no_mezclan_sus_temas(armar):
    barrera = threading.Barrier(2, timeout=10)

    def segun(pregunta):
        barrera.wait()
        return dice(datos=0.9) if "metano" in pregunta else dice(campo=0.9)

    motor = armar(Clasificador(segun=segun))
    with ThreadPoolExecutor(2) as hilos:
        for i in range(10):
            for hilo in [hilos.submit(preguntar, motor, f"{t} {i}") for t in ("metano", "hervidero")]:
                hilo.result()
    for pregunta, ofrecidas in motor.general.por_pregunta.items():
        assert ofrecidas == paquete("datos" if "metano" in pregunta else "campo"), pregunta


def test_el_registro_dice_los_temas_y_no_la_pregunta(armar, caplog):
    with caplog.at_level(logging.INFO):
        preguntar(armar(Clasificador(dice(datos=0.9, campo=0.9))), "palabra-secreta del metano", "persona-7")
    assert "HERRAMIENTAS por tema: datos, campo -> 4 de 10" in caplog.text  # las de los paquetes, sin las fijas
    assert "palabra-secreta" not in caplog.text and "persona-7" not in caplog.text


# ── por /chat ──────────────────────────────────────────────────────────────

def test_chat_responde_igual_que_siempre(armar, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import routes

    app = FastAPI()
    app.include_router(routes.router)
    motor = armar(Clasificador(dice(datos=0.9)))
    monkeypatch.setattr(routes, "get_asignador_conversaciones", lambda: MagicMock(**{"asignar.return_value": None}))
    monkeypatch.setattr(routes, "get_orchestrator", lambda: motor)
    respuesta = TestClient(app).post("/chat", json={"message": "cuanto metano hay", "usuario": "ana"})
    assert respuesta.status_code == 200 and respuesta.json()["answer"] == "soy general"
    assert set(respuesta.json()) == {"answer", "sources", "herramientas", "pendiente_de_confirmacion", "descargas"}
    assert motor.general.vueltas == [paquete("datos"), TODAS]
