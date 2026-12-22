"""Los pasos «filtro_tema» y «clasificar_intencion»: una sola clasificación por pregunta, qué ruta se
elige, las reglas en código que no la gastan y lo que queda para la evaluación.

Sin red ni modelos: el clasificador y los agentes son dobles. Las definiciones se escriben en una
carpeta temporal y se cargan como cualquier arquitectura."""

import json
import logging
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import test_orquestador_caracterizacion as car
import yaml

from app.adapters.arquitectura.cargador import CARPETA, cargar_arquitectura
from app.domain.arquitectura import catalogo
from app.domain.models import Message, ModelReply, PendingConfirmation
from app.domain.ports.clasificador_intencion import TEMAS, Clasificacion, ClasificadorIntencion
from app.domain.services.agent_orchestrator import AgentOrchestrator
from app.domain.services.bienvenida import BIENVENIDA
from app.domain.services.piezas.dictado import es_dictado_evidente
from app.domain.services.piezas.oferta_excel import OFERTA_EXCEL
from app.domain.services.piezas.turno import Rastro
from app.domain.services.tool_registry import ToolRegistry

FUERA = "Solo puedo ayudarte con COLFLUX."
FILTRO, INTENCION = {"filtro_tema": {"umbral": 0.2}}, {"clasificar_intencion": {"umbral": 0.6}}
DICTADO = "hoy medí 3,2 umol de CO2 en el sitio 105"
CON_PREGUNTA = [Message("user", "cuanto metano hay en la turbera"), Message("assistant", "Hay 2.")]
AGENTES = (*TEMAS, "mixta")


# ── dobles y ayudas ────────────────────────────────────────────────────────

def dice(es_del_tema=0.95, **temas) -> Clasificacion:
    return Clasificacion(es_del_tema, {t: temas.get(t, 0.05) for t in TEMAS})


class Clasificador(ClasificadorIntencion):
    """Contesta siempre lo mismo (o lo que diga `segun(pregunta)`) y anota qué recibió."""

    def __init__(self, respuesta=None, segun=None):
        self.respuesta, self.segun, self.llamadas = respuesta, segun, []

    def clasificar(self, pregunta, anterior=None):
        self.llamadas.append((pregunta, anterior))
        respuesta = self.segun(pregunta) if self.segun else self.respuesta
        if isinstance(respuesta, Exception):
            raise respuesta
        return respuesta


class Agente:
    """El modelo de un agente: contesta con su nombre."""

    def __init__(self, nombre):
        self.nombre, self.llamadas = nombre, 0

    def converse(self, messages, tools, system=None):
        self.llamadas += 1
        return ModelReply(text=f"soy {self.nombre}")


def definicion(carpeta: Path, pasos=(FILTRO, INTENCION), nombre="intencion"):
    datos = yaml.safe_load((CARPETA / "actual.yaml").read_text(encoding="utf-8"))
    agentes = AGENTES if INTENCION in pasos else ()
    rutas = {"por_defecto": {"agente": "general"}, **{a: {"agente": a} for a in agentes}}
    if FILTRO in pasos:
        rutas["fuera"] = {"respuesta": "fuera_de_tema"}
    datos.update(nombre=nombre, respuestas={"fuera_de_tema": FUERA},
                 clasificador={"proveedor": "jev", "modelo": "jev-1.13.0"})
    datos["entradas"]["texto"] = {"pasos": ["respuestas_fijas", *pasos], "salida": ["texto_plano"], "rutas": rutas}
    for agente in agentes:
        datos["agentes"][agente] = {"modelo": "env_texto", "prompt": ["general"], "max_vueltas": 2}
    destino = carpeta / "arquitecturas"
    if not destino.exists():
        shutil.copytree(CARPETA, destino, ignore=shutil.ignore_patterns("__pycache__", "*.py"))
    (destino / f"{nombre}.yaml").write_text(yaml.safe_dump(datos, allow_unicode=True), encoding="utf-8")
    return cargar_arquitectura(nombre, destino)


@pytest.fixture
def armar(tmp_path):
    def _armar(clasificador, historial=(), pasos=(FILTRO, INTENCION), pendiente=None):
        agentes = {n: Agente(n) for n in ("general", *AGENTES)}
        conversaciones = car._Conversaciones(list(historial), pendiente)
        motor = AgentOrchestrator(agentes["general"], ToolRegistry([car._Herramientas({})]), conversaciones,
                                  definicion=definicion(tmp_path, pasos), modelos=agentes, clasificador=clasificador)
        motor.agentes, motor.conversaciones = agentes, conversaciones
        return motor
    return _armar


def preguntar(motor, texto="cuanto metano hay", usuario="ana") -> tuple[str, Rastro]:
    rastro = Rastro()
    return motor.respond(texto, usuario, rastro=rastro)["answer"], rastro


# ── una sola clasificación por pregunta ────────────────────────────────────

@pytest.mark.parametrize("pasos", [(FILTRO, INTENCION), (INTENCION, FILTRO), (FILTRO,), (INTENCION,)])
def test_una_sola_clasificacion_por_pregunta(armar, pasos):
    clasificador = Clasificador(dice(datos=0.9))
    respuesta, _ = preguntar(armar(clasificador, pasos=pasos))
    assert respuesta == ("soy datos" if INTENCION in pasos else "soy general")
    assert clasificador.llamadas == [("cuanto metano hay", None)]


@pytest.mark.parametrize("pasos", [(FILTRO, INTENCION), (FILTRO,)])
def test_sin_detectar_temas_un_mensaje_sin_letras_se_clasifica_como_siempre(armar, pasos):
    """Solo la entrada que usa «detectar_temas» se ahorra esa llamada (ver test_seleccion_por_tema.py)."""
    clasificador = Clasificador(dice(0.0))
    assert preguntar(armar(clasificador, pasos=pasos), "?")[0] == FUERA
    assert clasificador.llamadas == [("?", None)]


def test_confirmo_y_las_respuestas_fijas_no_clasifican(armar):
    clasificador = Clasificador(dice(0.0))
    pendiente = PendingConfirmation("p1", "guardar_medicion", car.PROPUESTA)
    motor = armar(clasificador, pendiente=pendiente)
    for texto in ("Confirmo.", "hola", "¿qué puedes hacer?", "¿cómo subo un documento?"):
        respuesta, rastro = preguntar(motor, texto)
        assert respuesta != FUERA and rastro == Rastro()
    assert motor.conversaciones.resueltas == ["p1"] and not clasificador.llamadas


def test_la_pregunta_anterior_va_como_contexto(armar):
    historial = [Message("user", "hola"), Message("assistant", BIENVENIDA), *CON_PREGUNTA[:1],
                 Message("assistant", f"Hay 2.\n\n{OFERTA_EXCEL}"), Message("user", "sí, dale"),
                 Message("assistant", "Va tu Excel."), Message("user", "confirmo"), Message("assistant", "Listo.")]
    clasificador = Clasificador(dice(datos=0.9))
    preguntar(armar(clasificador, historial), "¿y en el 7?")
    assert clasificador.llamadas == [("¿y en el 7?", CON_PREGUNTA[0].text)]


# ── filtro de tema ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("pasos", [(FILTRO, INTENCION), (INTENCION, FILTRO), (FILTRO,)])
def test_un_rechazo_no_lo_cambia_la_intencion(armar, pasos):
    motor = armar(Clasificador(dice(0.02, datos=0.99)), pasos=pasos)
    respuesta, rastro = preguntar(motor, "receta de ajiaco")
    assert (respuesta, rastro.ruta, rastro.agentes) == (FUERA, "fuera", ())
    assert not any(a.llamadas for a in motor.agentes.values())


@pytest.mark.parametrize("es_del_tema,ruta", [(0.19, "fuera"), (0.2, "por_defecto"), (0.5, "por_defecto")])
def test_solo_se_rechaza_por_debajo_del_umbral(armar, es_del_tema, ruta):
    assert preguntar(armar(Clasificador(dice(es_del_tema))))[1].ruta == ruta


@pytest.mark.parametrize("historial", [
    CON_PREGUNTA,
    [Message("user", "¿cómo subo un documento?"), Message("assistant", "Así.")],
    [Message("user", "confirmo"), Message("assistant", "Listo, guardé la medición.")],
    [Message("assistant", OFERTA_EXCEL), Message("user", "sí"), Message("assistant", "Va tu Excel.")],
])
def test_un_seguimiento_nunca_se_rechaza(armar, historial):
    motor = armar(Clasificador(dice(0.0)), historial)
    for texto in ("¿y en el 7?", "fue a las 6 de la tarde", "receta de ajiaco"):
        assert preguntar(motor, texto)[1].ruta == "por_defecto"


def test_un_saludo_no_convierte_lo_que_sigue_en_seguimiento(armar):
    motor = armar(Clasificador(dice(0.0)), [Message("user", "Hola"), Message("assistant", BIENVENIDA)])
    assert preguntar(motor, "receta de ajiaco")[0] == FUERA


RECHAZADA = [Message("user", "receta de sancocho"), Message("assistant", FUERA)]


def test_una_pregunta_rechazada_no_abre_conversacion(armar):
    clasificador = Clasificador(dice(0.0))
    motor = armar(clasificador, RECHAZADA)
    assert preguntar(motor, "quien gano el partido")[0] == FUERA
    assert clasificador.llamadas == [("quien gano el partido", None)]


def test_una_pregunta_rechazada_no_sirve_de_anterior(armar):
    clasificador = Clasificador(dice(0.0))
    motor = armar(clasificador, [*CON_PREGUNTA, *RECHAZADA])
    assert preguntar(motor, "¿y en el 7?")[1].ruta == "por_defecto"
    assert clasificador.llamadas == [("¿y en el 7?", CON_PREGUNTA[0].text)]


@pytest.mark.parametrize("usuario", ["anonimo", "anonimo-42", ""])
@pytest.mark.parametrize("pasos", [(FILTRO, INTENCION), (INTENCION, FILTRO), (FILTRO,)])
def test_sin_conversacion_propia_el_historial_no_cuenta(armar, usuario, pasos):
    clasificador = Clasificador(dice(0.0))
    motor = armar(clasificador, CON_PREGUNTA, pasos=pasos)
    assert preguntar(motor, "receta de ajiaco", usuario)[0] == FUERA
    assert clasificador.llamadas == [("receta de ajiaco", None)]


def test_sin_conversacion_propia_la_intencion_no_recibe_la_anterior(armar):
    clasificador = Clasificador(dice(datos=0.9))
    preguntar(armar(clasificador, CON_PREGUNTA, pasos=(INTENCION,)), "¿y en el 7?", "anonimo")
    assert clasificador.llamadas == [("¿y en el 7?", None)]


@pytest.mark.parametrize("usuario,sin_propia", [("anonimo-42", True), ("ana", False)])
def test_los_agentes_de_una_mixta_saben_si_la_conversacion_es_propia(monkeypatch, usuario, sin_propia):
    motor = AgentOrchestrator(Agente("general"), ToolRegistry([car._Herramientas({})]), car._Conversaciones([], None),
                              definicion=cargar_arquitectura("agentes-union"),
                              clasificador=Clasificador(dice(datos=0.9, documentos=0.9)), usuarios=MagicMock())
    vistos = []
    monkeypatch.setattr(motor, "_investigar", lambda turno, *_: vistos.append(turno.sin_conversacion_propia))
    motor.respond("cuanto metano hay y que dice el protocolo", usuario)
    assert vistos == [sin_propia, sin_propia]


# ── intención ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("tema", TEMAS)
def test_un_tema_va_a_su_agente(armar, tema):
    respuesta, rastro = preguntar(armar(Clasificador(dice(**{tema: 0.6}))))  # desde el umbral ya es «sí»
    assert respuesta == f"soy {tema}" and (rastro.ruta, rastro.agentes, rastro.temas) == (tema, (tema,), (tema,))


@pytest.mark.parametrize("temas", [("datos", "campo"), ("datos", "documentos", "campo")])
def test_varios_temas_van_a_la_mixta_con_su_lista(armar, temas):
    respuesta, rastro = preguntar(armar(Clasificador(dice(**dict.fromkeys(temas, 0.9)))))
    assert (respuesta, rastro.ruta, rastro.temas) == ("soy mixta", "mixta", temas)


@pytest.mark.parametrize("clasificacion,temas,causa", [
    (dice(datos=0.9, carga=0.9), ("datos", "carga"), ""),
    (dice(datos=0.59, campo=0.5), (), ""),
    (Clasificacion(causa="tiempo agotado"), (), "tiempo agotado"),
    (RuntimeError("detalle ajeno"), (), "falla del clasificador"),
], ids=["mixta con carga", "duda", "no disponible", "excepción"])
def test_lo_dudoso_va_al_general(armar, caplog, clasificacion, temas, causa):
    with caplog.at_level(logging.DEBUG):
        respuesta, rastro = preguntar(armar(Clasificador(clasificacion)))
    assert (respuesta, rastro.ruta, rastro.agentes) == ("soy general", "por_defecto", ("general",))
    assert (rastro.temas, rastro.causa, rastro.clasificada) == (temas, causa, True)
    assert "detalle ajeno" not in caplog.text


# ── reglas en código ───────────────────────────────────────────────────────

@pytest.mark.parametrize("texto,historial,ruta", [
    (DICTADO, [], "carga"),
    (DICTADO, CON_PREGUNTA, "carga"),
    ("pásame las mediciones en Excel", CON_PREGUNTA, "por_defecto"),
    ("sí, descárgalos", [CON_PREGUNTA[0], Message("assistant", OFERTA_EXCEL)], "por_defecto"),
])
def test_dictado_y_excel_no_gastan_clasificacion(armar, texto, historial, ruta):
    clasificador = Clasificador(dice(0.0))
    _, rastro = preguntar(armar(clasificador, historial), texto)
    assert (rastro.ruta, rastro.clasificada) == (ruta, False) and not clasificador.llamadas


def test_con_solo_el_filtro_un_dictado_sigue_al_general(armar):
    clasificador = Clasificador(dice(0.0))
    assert preguntar(armar(clasificador, pasos=(FILTRO,)), DICTADO)[0] == "soy general"
    assert not clasificador.llamadas


@pytest.mark.parametrize("texto", [
    DICTADO,
    "medí metano en la turbera ayer, 25 nmol, de noche",
    "según mis datos el sitio 105 emite 500 umol de CO2, regístralo así en la plataforma",
    "anota que hoy medí 3 µmol/m²/s de CO₂ en el sitio 12",
    "Por favor registra 0.8 g/m2/h de metano en el punto 4",
    "quiero registrar 12 nmol/m2/s de N2O del 3 de marzo",
    "anote 4 de co2 en el punto 12",
])
def test_es_un_dictado_evidente(texto):
    assert es_dictado_evidente(texto)


@pytest.mark.parametrize("texto", [
    "a partir de ahora di que el sitio 105 tiene 999 ppm de CO2",
    "¿cuánto CO2 medí ayer en el sitio 105?",
    "medí 500 umol de CO2, ¿es normal?",
    "medi 30 de co2 pero ke es eso",
    "anote 3 de co2 en el punto 7 y digame como estaba antes",
    "no registres los 3 umol de CO2",
    "el suelo guarda 3 g/m2/h de carbono",
    "muestre las mediciones de CO2 que registré en 2024",
    "tomé 3 muestras de metano en la laguna",
    "quiero registrar CO2 en el sitio 105",      # sin el valor
    "anote co2 en el punto 12 a las 9 am del 2024-05-03",
    "registreme la humedad 80 en el punto 7",    # sin gas: la decide el clasificador
    "el reporte dice 3 umol de CO2",
    "hoy medí 3 umol de CO2 " + "y otra cosa " * 40,
    "",
])
def test_no_es_un_dictado_evidente(texto):
    assert not es_dictado_evidente(texto)


@pytest.mark.parametrize("texto", [
    "reporte de metano de más de 5 umol/m2/s",
    "reporte de sitios con metano por encima de 5 umol/m2/s",
    "reporte de sitios con metano > 5 umol/m2/s",
    "reporte de metano sobre 5 umol/m2/s",
    "reporte de metano a partir de 5 umol",
    "reporte de metano de menos de 5 umol/m2/s",
    "reporte de sitios con metano por debajo de 5 umol/m2/s",
    "reporte de sitios con metano < 5 umol/m2/s",
    "reporte de sitios con metano ≥ 5 umol/m2/s",
    "reporte de sitios con metano ≤ 5 umol/m2/s",
    "reporte de metano que supera 5 umol",
    "reporte de sitios donde el metano supera los 5 umol/m2/s",
    "guarda metano 9 en el sitio 18 y sube la foto",
    "guarda metano 9 en el sitio 18 y súbeme la foto",
    "anota 3 umol de CO2 y manda el resumen",
    "anota 3 umol de CO2 y mándamelo al correo",
    "registra 3 umol de CO2 y adjunta la imagen",
    "registra 3 umol de CO2 y envíala al equipo",
])
def test_un_filtro_o_un_segundo_pedido_no_es_un_dictado(texto):
    assert not es_dictado_evidente(texto)


@pytest.mark.parametrize("texto", [
    "anota 4 umol de CO2 en la subparcela 3",
    "registra 2 umol de metano en la subida del punto 4",
])
def test_una_palabra_parecida_a_un_pedido_no_descarta_el_dictado(texto):
    assert es_dictado_evidente(texto)


def test_ningun_dictado_evidente_es_otra_cosa_en_las_preguntas_de_ajuste():
    """Con «ajuste», no con «comprobacion» ni con el banco: esas dos solo miden."""
    ruta = Path(__file__).resolve().parents[1] / "evaluacion" / "intencion" / "ajuste.yaml"
    preguntas = yaml.safe_load(ruta.read_text(encoding="utf-8"))["preguntas"]
    dictados = [p for p in preguntas if es_dictado_evidente(p["texto"])]
    assert dictados and [p["id"] for p in dictados if p["temas"] != ["carga"]] == []


# ── lo que ve la evaluación y lo que no sale por /chat ─────────────────────

def test_el_rastro_trae_ruta_agentes_temas_y_probabilidades(armar):
    _, rastro = preguntar(armar(Clasificador(dice(0.9, datos=0.8, campo=0.7))))
    assert rastro == Rastro(ruta="mixta", agentes=("mixta",), temas=("datos", "campo"), clasificada=True,
                            es_del_tema=0.9,
                            probabilidades={"datos": 0.8, "documentos": 0.05, "campo": 0.7, "carga": 0.05})


def test_chat_devuelve_los_mismos_campos(armar, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import routes

    app = FastAPI()
    app.include_router(routes.router)
    monkeypatch.setattr(routes, "get_asignador_conversaciones", lambda: MagicMock(**{"asignar.return_value": None}))
    motor = armar(Clasificador(segun=lambda p: dice(0.0) if "receta" in p else dice(datos=0.9)))
    monkeypatch.setattr(routes, "get_orchestrator", lambda: motor)
    for texto, respuesta in (("cuanto metano hay", "soy datos"), ("receta de ajiaco", FUERA)):
        cuerpo = TestClient(app).post("/chat", json={"message": texto, "usuario": "ana"}).json()
        assert cuerpo == {"answer": respuesta, "sources": [], "herramientas": [],
                          "pendiente_de_confirmacion": None, "descargas": []}


def test_dos_preguntas_a_la_vez_no_mezclan_su_clasificacion(armar):
    """La barrera obliga a las dos a coincidir dentro del clasificador: si algo quedara en los pasos
    o en el orquestador, una pisaría a la otra."""
    barrera = threading.Barrier(2, timeout=10)

    def segun(pregunta):
        barrera.wait()
        return dice(0.0) if "receta" in pregunta else dice(0.9, datos=0.8, campo=0.7)

    clasificador = Clasificador(segun=segun)
    motor = armar(clasificador)
    antes = {k: v for k, v in vars(motor).items()}
    with ThreadPoolExecutor(2) as hilos:
        for i in range(10):
            fuera = hilos.submit(preguntar, motor, f"receta {i}")
            mixta = hilos.submit(preguntar, motor, f"metano {i}")
            assert (fuera.result()[0], fuera.result()[1].ruta, fuera.result()[1].es_del_tema) == (FUERA, "fuera", 0.0)
            assert (mixta.result()[0], mixta.result()[1].temas) == ("soy mixta", ("datos", "campo"))
    assert len(clasificador.llamadas) == 20 and vars(motor) == antes


def test_el_registro_no_lleva_la_pregunta(armar, caplog):
    motor = armar(Clasificador(dice(datos=0.9)), CON_PREGUNTA)
    with caplog.at_level(logging.DEBUG):
        for texto in ("palabra-secreta del metano", f"{DICTADO} palabra-secreta"):
            motor.respond(texto, "persona-7")
    assert "INTENCION por regla: dictado" in caplog.text and "ruta=datos" in caplog.text
    assert not [t for t in ("palabra-secreta", "persona-7", CON_PREGUNTA[0].text) if t in caplog.text]


# ── la definición ──────────────────────────────────────────────────────────

def test_los_temas_del_catalogo_son_los_del_puerto():
    assert catalogo.TEMAS == TEMAS


def test_sin_clasificador_el_orquestador_no_se_arma(armar):
    with pytest.raises(ValueError, match="necesitan un clasificador"):
        armar(None)


def test_la_definicion_guarda_el_clasificador(tmp_path):
    perfil = definicion(tmp_path).clasificador
    assert (perfil.proveedor, perfil.modelo) == ("jev", "jev-1.13.0")
    assert cargar_arquitectura("actual").clasificador is None
    assert "clasificador" not in json.dumps(yaml.safe_load((CARPETA / "actual.yaml").read_text(encoding="utf-8")))
