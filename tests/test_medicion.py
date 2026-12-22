"""Causa de los rechazos del proveedor: infraestructura (SATURADO) o falla del bot. Sin red."""

from __future__ import annotations

import threading
import time
from contextvars import copy_context

import httpx
import openai
import pytest

from app.adapters.llm.failover import FailoverProvider
from app.domain.models import Consumo, ModelReply
from app.domain.ports.clasificador_intencion import Clasificacion
from app.domain.ports.llm_provider import LLMProvider, ProveedorNoDisponible
from evaluacion.medicion import (
    CAUSA_ABANDONADA, CAUSA_CONEXION, CAUSA_INTERRUMPIDA, CAUSA_SIN_TIEMPO, ClasificadorMedido, LLMDeParte, LLMMedido,
    ProveedorObservado, SinCadenaDeProveedores, TurnoCerrado, clasificar_rechazo, codigo_http, observar_rechazos,
)

PETICION = httpx.Request("POST", "https://api.cerebras.test/v1/chat/completions")


def _desde(origen: Exception, mensaje: str = "cerebras: rechazo") -> ProveedorNoDisponible:
    try:
        raise origen
    except Exception as exc:
        try:
            raise ProveedorNoDisponible(mensaje) from exc
        except ProveedorNoDisponible as final:
            return final


def _http(estado: int) -> ProveedorNoDisponible:
    return _desde(openai.APIStatusError("x", response=httpx.Response(estado, request=PETICION), body=None))


@pytest.mark.parametrize("estado,falla_bot", [
    (400, True), (413, True), (422, True),
    (429, False), (500, False), (502, False), (503, False), (401, False), (402, False), (403, False), (404, False),
])
def test_clasificacion_por_codigo_http(estado, falla_bot):
    assert clasificar_rechazo(_http(estado)) == (f"HTTP {estado}", falla_bot)
    assert codigo_http(f"HTTP {estado}") == estado


def test_sin_respuesta_a_tiempo_unifica_timeout_408_y_504_y_conexion_es_infraestructura():
    # La primera vez no es falla del bot (el ejecutor decide al repetir la pregunta).
    for exc in (openai.APITimeoutError(request=PETICION), httpx.ReadTimeout("lento")):
        assert clasificar_rechazo(_desde(exc)) == (CAUSA_SIN_TIEMPO, False)
    for estado in (408, 504):
        assert clasificar_rechazo(_http(estado)) == (CAUSA_SIN_TIEMPO, False)
    assert clasificar_rechazo(_desde(openai.APIConnectionError(request=PETICION))) == (CAUSA_CONEXION, False)
    assert clasificar_rechazo(_desde(httpx.ConnectError("sin red"))) == (CAUSA_CONEXION, False)
    assert codigo_http(CAUSA_SIN_TIEMPO) is None and codigo_http(None) is None


@pytest.mark.parametrize("mensaje,esperado", [
    ("cerebras: HTTP 413", ("HTTP 413", True)),
    ("cerebras: HTTP 504", (CAUSA_SIN_TIEMPO, False)),
    ("cerebras: APITimeoutError", (CAUSA_SIN_TIEMPO, False)),
    ("cerebras: APIConnectionError", (CAUSA_CONEXION, False)),
    # un número suelto (p. ej. del nombre del modelo) no es un código HTTP: solo con «HTTP» delante
    ("429 cuota", ("rechazo sin causa conocida", False)),
    ("groq: modelo llama 405 caído", ("rechazo sin causa conocida", False)),
    ("cerebras: gpt-oss-120b no disponible", ("rechazo sin causa conocida", False)),
])
def test_sin_excepcion_original_se_lee_el_mensaje(mensaje, esperado):
    assert clasificar_rechazo(ProveedorNoDisponible(mensaje)) == esperado


class Rechaza(LLMProvider):
    def __init__(self, exc):
        self.exc, self.nombre = exc, "cerebras"

    def converse(self, messages, tools, system=None):
        raise self.exc


class Responde(LLMProvider):
    def converse(self, messages, tools, system=None):
        return ModelReply(text="hola")


def test_la_cadena_real_del_failover_queda_observada_y_se_comporta_igual():
    interno = FailoverProvider([Rechaza(_http(400))])
    medido = LLMMedido(interno)
    anotadas = []
    medido.al_anotar = anotadas.append
    observar_rechazos(interno, medido)
    assert all(isinstance(p, ProveedorObservado) for p in interno._proveedores)
    assert interno._proveedores[0].nombre == "cerebras"  # delega atributos
    reply = medido.converse([], [])
    assert reply.saturado  # el FailoverProvider responde igual que en producción
    [llamada] = medido.tomar()
    assert llamada.saturado and llamada.causa == "HTTP 400" and llamada.fallo_bot
    assert anotadas == [llamada]
    observar_rechazos(interno, medido)  # idempotente
    assert not isinstance(interno._proveedores[0]._interno, ProveedorObservado)


def test_falla_del_bot_manda_sobre_infraestructura_y_un_exito_tras_rechazo_no_es_saturado():
    interno = FailoverProvider([Rechaza(_http(429)), Rechaza(_http(400))])
    medido = LLMMedido(interno)
    observar_rechazos(interno, medido)
    medido.converse([], [])
    [llamada] = medido.tomar()
    assert llamada.causa == "HTTP 400" and llamada.fallo_bot
    interno = FailoverProvider([Rechaza(_http(503)), Responde()])
    medido = LLMMedido(interno)
    observar_rechazos(interno, medido)
    medido.converse([], [])
    [llamada] = medido.tomar()
    assert not llamada.saturado and llamada.causa is None


def test_error_que_no_es_del_proveedor_queda_como_consumo_perdido():
    medido = LLMMedido(FailoverProvider([Rechaza(RuntimeError("se cayó"))]))
    with pytest.raises(RuntimeError):
        medido.converse([], [])
    [llamada] = medido.tomar()
    assert llamada.consumo_perdido and llamada.causa == "RuntimeError"


def test_sin_cadena_de_proveedores_falla_en_vez_de_callar():
    with pytest.raises(SinCadenaDeProveedores, match="_proveedores"):
        observar_rechazos(Responde(), LLMMedido(Responde()))


@pytest.mark.parametrize("origen,causa", [
    (openai.APITimeoutError(request=PETICION), CAUSA_SIN_TIEMPO),
    (openai.APIStatusError("x", response=httpx.Response(504, request=PETICION), body=None), CAUSA_SIN_TIEMPO),
    (openai.APIStatusError("x", response=httpx.Response(502, request=PETICION), body=None), "HTTP 502"),
])
def test_sin_respuesta_a_tiempo_y_502_de_la_pasarela_son_consumo_perdido(origen, causa):
    # Pudieron llegar al modelo y cobrarse: consumo desconocido (no 0) y la llamada no cuenta como ok.
    interno = FailoverProvider([Rechaza(_desde(origen))])
    medido = LLMMedido(interno)
    observar_rechazos(interno, medido)
    medido.converse([], [])
    [llamada] = medido.tomar()
    assert llamada.saturado and llamada.causa == causa and not llamada.fallo_bot
    assert llamada.consumo_perdido


def test_un_429_no_es_consumo_perdido():
    interno = FailoverProvider([Rechaza(_http(429))])
    medido = LLMMedido(interno)
    observar_rechazos(interno, medido)
    medido.converse([], [])
    [llamada] = medido.tomar()
    assert not llamada.consumo_perdido


def test_ctrl_c_durante_una_llamada_queda_anotado_antes_de_propagarse():
    anotadas = []
    medido = LLMMedido(FailoverProvider([Rechaza(KeyboardInterrupt())]), al_anotar=anotadas.append)
    with pytest.raises(KeyboardInterrupt):
        medido.converse([], [])
    [llamada] = anotadas
    assert llamada.consumo_perdido and llamada.causa == CAUSA_INTERRUMPIDA


def test_un_canal_anota_en_el_mismo_medidor_con_su_modelo_y_una_sola_vez():
    anotadas = []
    medido = LLMMedido(FailoverProvider([Rechaza(_http(429))]), al_anotar=anotadas.append,
                       proveedor="cerebras", modelo="del-env")
    interno = FailoverProvider([Rechaza(_http(503))])
    observar_rechazos(interno, medido)
    canal = medido.canal(interno, "groq", "del-perfil")
    medido.iniciar()
    canal.converse([], [])
    medido.converse([], [])
    llamadas = medido.tomar()
    assert llamadas == anotadas
    assert [(x.proveedor, x.modelo, x.saturado) for x in llamadas] == [("groq", "del-perfil", True),
                                                                       ("cerebras", "del-env", True)]
    assert llamadas[0].causa == "HTTP 503"


# ── varios agentes a la vez ────────────────────────────────────────────────

class Espera(LLMProvider):
    """Contesta (o rechaza) cuando `sigue` lo deje; `empezo` avisa que la llamada ya salió."""

    def __init__(self, tokens=10, exc=None):
        self.empezo, self.sigue, self.tokens, self.exc = threading.Event(), threading.Event(), tokens, exc

    def converse(self, messages, tools, system=None):
        self.empezo.set()
        assert self.sigue.wait(5)
        if self.exc:
            raise self.exc
        return ModelReply(text="listo", consumo=Consumo("cerebras", "m", self.tokens, 1))


def _en_hilo(funcion) -> threading.Thread:
    hilo = threading.Thread(target=copy_context().run, args=(funcion,), daemon=True)
    hilo.start()
    return hilo


def test_dos_agentes_a_la_vez_no_mezclan_su_parte_ni_sus_causas():
    medido = LLMMedido(Responde())
    datos, documentos = Espera(exc=_http(400)), Espera(exc=_http(503))
    agentes = {}
    for nombre, modelo in (("datos", datos), ("documentos", documentos)):
        cadena = FailoverProvider([modelo])
        observar_rechazos(cadena, medido)
        agentes[nombre] = LLMDeParte(medido.canal(cadena, nombre, "m"), f"agente:{nombre}")
    medido.iniciar()
    hilos = [_en_hilo(lambda a=a: a.converse([], [])) for a in agentes.values()]
    assert datos.empezo.wait(5) and documentos.empezo.wait(5)  # las dos en curso
    documentos.sigue.set(), datos.sigue.set()
    [h.join(5) for h in hilos]
    llamadas = {x.parte: x for x in medido.tomar()}
    assert {p: (x.causa, x.fallo_bot, x.proveedor) for p, x in llamadas.items()} == {
        "agente:datos": ("HTTP 400", True, "datos"), "agente:documentos": ("HTTP 503", False, "documentos")}


def test_la_llamada_de_un_agente_que_se_paso_de_tiempo_queda_en_su_pregunta():
    anotadas = []
    lento = Espera(tokens=70)
    medido = LLMMedido(lento, al_anotar=anotadas.append)
    medido.iniciar()
    hilo = _en_hilo(lambda: medido.converse([], []))
    assert lento.empezo.wait(5)
    threading.Timer(0.05, lento.sigue.set).start()
    [llamada] = medido.tomar()  # la espera
    hilo.join(5)
    medido.iniciar()
    assert medido.tomar() == [] and anotadas == [llamada] and llamada.tokens_entrada == 70


def test_la_que_no_termina_queda_una_sola_vez_con_consumo_desconocido_y_no_gasta_mas():
    anotadas, errores = [], []
    lento = Espera()
    medido = LLMMedido(lento, al_anotar=anotadas.append)
    medido.iniciar()

    def agente():
        medido.converse([], [])
        try:
            medido.converse([], [])
        except TurnoCerrado as exc:
            errores.append(exc)

    hilo = _en_hilo(agente)
    assert lento.empezo.wait(5)
    [llamada] = medido.tomar(espera_s=0)
    assert llamada.consumo_perdido and llamada.causa == CAUSA_ABANDONADA
    lento.empezo.clear()
    lento.sigue.set()
    hilo.join(5)
    assert anotadas == [llamada] and errores and not lento.empezo.is_set()


def test_ctrl_c_anota_sin_esperar_lo_que_estaban_haciendo_los_agentes():
    anotadas = []
    lento = Espera()
    medido = LLMMedido(lento, al_anotar=anotadas.append)
    medido.iniciar()
    _en_hilo(lambda: medido.converse([], []))
    assert lento.empezo.wait(5)
    inicio = time.monotonic()
    medido.interrumpir()
    assert time.monotonic() - inicio < 1 and medido.tomar() == []
    assert [(x.causa, x.consumo_perdido) for x in anotadas] == [(CAUSA_INTERRUMPIDA, True)]
    lento.sigue.set()


# ── el clasificador ────────────────────────────────────────────────────────

class Jev:
    def __init__(self, respuesta):
        self.respuesta = respuesta

    def clasificar(self, pregunta, anterior=None):
        return self.respuesta


def _consumo_jev(entrada, salida, estimado=False):
    return Consumo("typesafe", "jev-1.13.0", entrada, salida, estimado=estimado)


@pytest.mark.parametrize("respuesta,esperado", [
    # (tokens de entrada, consumo desconocido, saturado, causa)
    (Clasificacion(0.9, {}, consumo=_consumo_jev(900, 5)), (900, False, False, None)),
    (Clasificacion(causa="tiempo agotado", consumo=_consumo_jev(880, 5, True)), (0, True, False, "tiempo agotado")),
    (Clasificacion(causa="respuesta ilegible", consumo=_consumo_jev(900, 5)), (900, False, False, "respuesta ilegible")),
    (Clasificacion(causa="HTTP 429 RESOURCE_EXHAUSTED", consumo=_consumo_jev(0, 0)), (0, False, True, "HTTP 429")),
])
def test_el_clasificador_anota_lo_que_pago_y_por_que_no_respondio(respuesta, esperado):
    medido = LLMMedido(Responde())
    clasificador = ClasificadorMedido(Jev(respuesta), medido, "jev", "jev-1.13.0")
    medido.iniciar()
    assert clasificador.clasificar("x") is respuesta
    [x] = medido.tomar()
    assert (x.tokens_entrada, x.consumo_perdido, x.saturado, x.causa) == esperado
    assert (x.parte, x.proveedor, x.modelo) == ("clasificador", "typesafe", "jev-1.13.0") and not x.fallo_bot


def test_el_clasificador_en_pausa_no_es_una_llamada():
    medido = LLMMedido(Responde())
    medido.iniciar()
    ClasificadorMedido(Jev(Clasificacion(causa="en pausa por fallas seguidas")), medido, "jev", "m").clasificar("x")
    assert medido.tomar() == []
