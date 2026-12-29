"""Decorador del LLMProvider que anota el consumo de cada llamada durante la evaluación.

Envuelve al proveedor (el FailoverProvider del container) ANTES de armar el orquestador.
Anota solo tokens, proveedor, modelo, latencia y causa de rechazo por llamada: nunca los
mensajes, el prompt ni la respuesta. Las herramientas usadas no salen de aquí sino de
``respond()["tools_used"]`` del orquestador, que incluye las que añade el código
(las que pidió el modelo, en el ``Rastro``).

Varios modelos
--------------
Con perfiles en la arquitectura, cada agente de chat puede usar otro modelo: ``canal`` envuelve cada
uno y todos anotan en el mismo medidor, así cada llamada se cuenta una sola vez. Una llamada sin
consumo (rechazada, cortada o sin usage) lleva el proveedor y el modelo configurados en su canal.

Varios agentes a la vez
-----------------------
En una pregunta mixta cada agente corre en su propio hilo, con una copia del contexto de quien
pregunta. Por eso el turno al que pertenece una llamada y la parte del bot que la hace viajan en ese
contexto (``_turno``, ``_parte``) y no en el medidor, y las causas de rechazo son de cada hilo. Un
agente que se pasó de tiempo sigue solo hasta terminar su llamada, que se paga: ``tomar`` la espera,
así queda en su pregunta y no en la siguiente. Después de ``tomar`` el turno está cerrado y no hace
más llamadas.

El clasificador (``ClasificadorMedido``) anota en el mismo medidor. Que no responda no es un rechazo
del modelo: la pregunta la atiende el agente general y queda en ``fallas_clasificador``.

Causa de los rechazos (por qué una llamada quedó SATURADO)
----------------------------------------------------------
El FailoverProvider de la app atrapa el ``ProveedorNoDisponible`` de cada proveedor y, si
ninguno atiende, devuelve una respuesta SATURADO sin decir por qué. Para conocer la causa sin
tocar ``app/``, ``observar_rechazos`` envuelve cada proveedor de la cadena (la lista que el
FailoverProvider ya armó, con la construcción de producción) en ``ProveedorObservado``, que ve
la excepción, anota la causa y la vuelve a lanzar: el FailoverProvider se comporta igual.

Se eligió esto y no leer el registro («rechazó la llamada: HTTP %s») porque la excepción trae el
dato estructurado (``status_code`` de la respuesta HTTP, o el tipo del error de red), no depende
del texto ni del nivel de los mensajes de registro, y cubre también los timeouts y los errores
de conexión, que no pasan por ese mensaje. Si la app cambia y el proveedor ya no expone la
cadena, ``observar_rechazos`` falla al armar la corrida, nunca en silencio.

Clasificación (``clasificar_rechazo``):

- Infraestructura → la pregunta queda SATURADO (``causa_saturado``): HTTP 429, 5xx, cualquier
  otro 4xx que no sea de la petición (401, 402, 403, 404...), y errores de conexión. El
  ejecutor para la corrida ante el primer 401, 402, 403 o 404 (``HTTP_DETIENE``): repetir no
  arregla una llave, un crédito o un modelo que no sirven, y cada pregunta seguiría gastando.
- Falla del bot → la pregunta NO es SATURADO sino respuesta fallida (``fallo_bot``): HTTP 400,
  413 y 422 (la petición que armó el bot no es válida o es demasiado grande).
- «Sin respuesta a tiempo» (``CAUSA_SIN_TIEMPO``): timeout del cliente, HTTP 408 y HTTP 504. La
  primera vez se trata como SATURADO (se puede repetir con ``--repetir-saturadas``); si al
  repetir la pregunta vuelve a pasar, el ejecutor la cuenta como falla del bot.

Consumo perdido: una llamada sin respuesta a tiempo o con un 502/504 de la pasarela pudo
llegar al modelo y cobrarse sin que el cliente vea el consumo. Se anota ``consumo_perdido``
(consumo desconocido, no 0), igual que una llamada que lanza un error o que se corta con Ctrl+C.
"""

from __future__ import annotations

import re
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterator, Sequence

from app.domain.models import Consumo, Message, ModelReply, ToolSpec
from app.domain.ports.clasificador_intencion import Clasificacion, ClasificadorIntencion, RevisionGuias
from app.domain.ports.llm_provider import LLMProvider, ProveedorNoDisponible
from evaluacion.esquema import PARTE_CLASIFICADOR, LlamadaLLM

HTTP_FALLA_BOT = frozenset({400, 413, 422})
HTTP_SIN_TIEMPO = frozenset({408, 504})
# Códigos que no se arreglan repitiendo: llave inválida (401), sin crédito (402), sin permiso
# (403) o modelo/ruta inexistente (404). El ejecutor para la corrida ante el primero.
HTTP_DETIENE = frozenset({401, 402, 403, 404})
CAUSA_SIN_TIEMPO = "sin respuesta a tiempo"
CAUSA_INTERRUMPIDA = "interrumpida (Ctrl+C)"
CAUSA_CONEXION = "conexión"
CAUSA_DESCONOCIDA = "rechazo sin causa conocida"
CAUSA_ABANDONADA = "no terminó: nadie esperaba ya su respuesta"
# Cuánto se espera, al cerrar un turno, a la llamada de un agente que se pasó de tiempo. Es más que el
# plazo del cliente del proveedor: si aun así no termina, su consumo queda como desconocido.
ESPERA_LLAMADAS_S = 150.0
# Causas con las que la llamada pudo cobrarse sin que se conozca el consumo.
CAUSAS_CONSUMO_INCIERTO = frozenset({CAUSA_SIN_TIEMPO, "HTTP 502"})


class SinCadenaDeProveedores(RuntimeError):
    """El proveedor de la app ya no expone la cadena de proveedores que la evaluación observa."""


def _es_tipo(exc: BaseException | None, fragmento: str) -> bool:
    return exc is not None and any(fragmento in k.__name__ for k in type(exc).__mro__)


def _por_codigo(estado: int) -> tuple[str, bool]:
    if estado in HTTP_SIN_TIEMPO:
        return CAUSA_SIN_TIEMPO, False
    return f"HTTP {estado}", estado in HTTP_FALLA_BOT


def clasificar_rechazo(exc: BaseException) -> tuple[str, bool]:
    """(causa, es_falla_del_bot) de un ``ProveedorNoDisponible``.

    Mira primero la excepción original (``__cause__``: ``status_code`` de un error HTTP, o un
    error de tiempo o de conexión) y, si no la hay, el mensaje («cerebras: HTTP 400»,
    «cerebras: APITimeoutError»). Del mensaje solo se toma un código precedido de «HTTP» (un
    número suelto puede ser parte del nombre del modelo). «Sin respuesta a tiempo» vuelve con
    ``False``: el ejecutor decide si es la segunda vez (falla del bot)."""
    origen = exc.__cause__ or exc.__context__
    estado = getattr(origen, "status_code", None)
    if isinstance(estado, int) and not isinstance(estado, bool):
        return _por_codigo(estado)
    if _es_tipo(origen, "Timeout"):
        return CAUSA_SIN_TIEMPO, False
    if _es_tipo(origen, "Connect") or _es_tipo(origen, "Connection"):
        return CAUSA_CONEXION, False
    texto = str(exc)
    m = re.search(r"\bHTTP\s*([1-5]\d\d)\b", texto)
    if m:
        return _por_codigo(int(m.group(1)))
    if re.search(r"timeout|timed out", texto, re.IGNORECASE):
        return CAUSA_SIN_TIEMPO, False
    if re.search(r"connect", texto, re.IGNORECASE):
        return CAUSA_CONEXION, False
    return CAUSA_DESCONOCIDA, False


def codigo_http(causa: str | None) -> int | None:
    """El código de una causa «HTTP 401» (None si la causa no es un código HTTP)."""
    m = re.fullmatch(r"HTTP (\d{3})", causa or "")
    return int(m.group(1)) if m else None


class TurnoCerrado(RuntimeError):
    """Un agente que se pasó de tiempo iba a hacer otra llamada cuando la pregunta ya terminó."""


@dataclass
class _Turno:
    inicio: float = field(default_factory=time.monotonic)
    llamadas: list[LlamadaLLM] = field(default_factory=list)
    en_curso: dict[int, LlamadaLLM] = field(default_factory=dict)  # por si no alcanzan a terminar
    cerrado: bool = False


_turno: ContextVar[_Turno | None] = ContextVar("turno_medido", default=None)
_parte: ContextVar[str] = ContextVar("parte_del_bot", default="")
_rechazos: ContextVar[list[tuple[str, bool]] | None] = ContextVar("rechazos_de_la_llamada", default=None)


@contextmanager
def de_parte(parte: str) -> Iterator[None]:
    """Las llamadas de este bloque las hace esa parte del bot (``esquema.PARTE_*``)."""
    marca = _parte.set(parte)
    try:
        yield
    finally:
        _parte.reset(marca)


class LLMMedido(LLMProvider):
    def __init__(self, interno: LLMProvider, al_anotar: Callable[[LlamadaLLM], Any] | None = None,
                 proveedor: str = "", modelo: str = "") -> None:
        self._interno = interno
        # Con lo que se etiqueta una llamada que no informa su consumo.
        self._proveedor, self._modelo = proveedor, modelo
        self._suelto = _Turno()  # el de una llamada fuera de un turno
        self._cambio = threading.Condition()
        # Se llama con cada llamada en el momento en que termina (el libro de consumo), una a la vez.
        self.al_anotar = al_anotar

    def iniciar(self) -> None:
        """Empieza a anotar un turno nuevo (descarta lo anterior)."""
        _turno.set(_Turno())

    def tomar(self, espera_s: float = ESPERA_LLAMADAS_S) -> list[LlamadaLLM]:
        """Las llamadas anotadas desde ``iniciar``; cierra el turno. Espera a las que siguen en curso
        (las de un agente que se pasó de tiempo); la que no termina queda con consumo desconocido."""
        turno, causa = _turno.get() or self._suelto, CAUSA_ABANDONADA
        with self._cambio:
            try:
                self._cambio.wait_for(lambda: not turno.en_curso, espera_s)
            except KeyboardInterrupt:
                causa = CAUSA_INTERRUMPIDA
                raise
            finally:
                self._abandonar(turno, causa)
        _turno.set(None)
        return turno.llamadas

    def interrumpir(self) -> None:
        """Con Ctrl+C: anota sin esperar las llamadas en curso de los demás hilos, que se pagan."""
        with self._cambio:
            self._abandonar(_turno.get() or self._suelto, CAUSA_INTERRUMPIDA)
        _turno.set(None)

    def _abandonar(self, turno: _Turno, causa: str) -> None:
        turno.cerrado = True
        if turno is self._suelto:
            self._suelto = _Turno()
        ahora = time.monotonic() - turno.inicio
        for clave, llamada in list(turno.en_curso.items()):
            self._guardar(turno, clave, replace(llamada, latencia_s=round(ahora - llamada.inicio_s, 3),
                                                consumo_perdido=True, causa=causa))

    def anotar_rechazo(self, causa: str, falla_bot: bool) -> None:
        """Lo llama ``ProveedorObservado`` cuando un proveedor de la cadena rechaza la llamada."""
        rechazos = _rechazos.get()
        if rechazos is not None:
            rechazos.append((causa, falla_bot))

    def _abrir(self, proveedor: str, modelo: str) -> tuple[_Turno, int, LlamadaLLM]:
        with self._cambio:
            turno = _turno.get() or self._suelto
            if turno.cerrado:
                raise TurnoCerrado("la pregunta ya terminó: no se gasta otra llamada")
            llamada = LlamadaLLM(proveedor=proveedor, modelo=modelo, parte=_parte.get(),
                                 inicio_s=round(time.monotonic() - turno.inicio, 3))
            turno.en_curso[id(llamada)] = llamada
        return turno, id(llamada), llamada

    def _guardar(self, turno: _Turno, clave: int, llamada: LlamadaLLM | None) -> None:
        """Termina una llamada en curso; con None no hubo llamada. La que ya se dio por perdida no se
        anota otra vez."""
        with self._cambio:
            if turno.en_curso.pop(clave, None) is not None and llamada is not None:
                turno.llamadas.append(llamada)
                if self.al_anotar is not None:
                    self.al_anotar(llamada)
            self._cambio.notify_all()

    def canal(self, interno: LLMProvider, proveedor: str, modelo: str) -> LLMProvider:
        """Otro modelo medido por este mismo medidor (el de un perfil de la arquitectura)."""
        return _Canal(self, interno, proveedor, modelo)

    def converse(self, messages: list[Message], tools: list[ToolSpec], system: str | None = None,
                 **opciones: Any) -> ModelReply:
        return self._medir(self._interno, self._proveedor, self._modelo, messages, tools, system, **opciones)

    def _medir(self, interno: LLMProvider, proveedor: str, modelo: str, messages: list[Message],
               tools: list[ToolSpec], system: str | None, **opciones: Any) -> ModelReply:
        rechazos: list[tuple[str, bool]] = []
        marca = _rechazos.set(rechazos)
        try:
            return self._anotar(proveedor, modelo, lambda: interno.converse(messages, tools, system, **opciones),
                                lambda reply: _datos_de_respuesta(reply, rechazos))
        finally:
            _rechazos.reset(marca)

    def _anotar(self, proveedor: str, modelo: str, llamar: Callable[[], Any],
                datos: Callable[[Any], dict[str, Any] | None]) -> Any:
        """Hace una llamada y la anota con los ``datos`` que salen de su respuesta (None: al final no
        se llamó a nadie)."""
        turno, clave, llamada = self._abrir(proveedor, modelo)
        inicio = time.monotonic()
        try:
            respuesta = llamar()
        except (Exception, KeyboardInterrupt) as exc:
            # No se sabe cuánto consumió (pudo facturarse): se anota ANTES de dejar seguir el
            # error, también con Ctrl+C, para que el libro no pierda la llamada.
            causa = CAUSA_INTERRUMPIDA if isinstance(exc, KeyboardInterrupt) else type(exc).__name__
            self._guardar(turno, clave, replace(llamada, latencia_s=round(time.monotonic() - inicio, 3),
                                                consumo_perdido=True, causa=causa))
            raise
        latencia, campos = round(time.monotonic() - inicio, 3), datos(respuesta)
        self._guardar(turno, clave, None if campos is None else replace(llamada, latencia_s=latencia, **campos))
        return respuesta


def _datos_de_respuesta(reply: ModelReply, rechazos: list[tuple[str, bool]]) -> dict[str, Any]:
    if getattr(reply, "saturado", False):
        # Una falla del bot manda sobre un rechazo de infraestructura en la misma llamada.
        del_bot = [c for c, bot in rechazos if bot]
        causa = del_bot[0] if del_bot else (rechazos[-1][0] if rechazos else None)
        # Un rechazo sin respuesta a tiempo o de la pasarela pudo cobrarse: consumo desconocido.
        incierto = any(c in CAUSAS_CONSUMO_INCIERTO for c, _ in rechazos)
        return {"saturado": True, "causa": causa, "fallo_bot": bool(del_bot), "consumo_perdido": incierto}
    consumo = getattr(reply, "consumo", None)
    return {"sin_usage": True} if consumo is None else _datos_de_consumo(consumo)


def _datos_de_consumo(consumo: Consumo) -> dict[str, Any]:
    datos = {"tokens_entrada": int(consumo.tokens_entrada or 0), "tokens_salida": int(consumo.tokens_salida or 0),
             "estimado": bool(consumo.estimado)}
    # Sin proveedor o modelo en el consumo quedan los configurados.
    return datos | {k: v for k, v in (("proveedor", consumo.proveedor), ("modelo", consumo.modelo)) if v}


def _datos_de_clasificacion(clasificacion: Clasificacion | RevisionGuias) -> dict[str, Any] | None:
    consumo = clasificacion.consumo
    if consumo is None:  # en pausa: no se llamó a nadie
        return None
    datos = _datos_de_consumo(consumo)
    if clasificacion.disponible:
        return datos
    codigo = re.match(r"HTTP \d{3}", clasificacion.causa)
    datos["causa"] = codigo.group() if codigo else clasificacion.causa
    if datos["estimado"]:  # el adaptador estima lo que pudo cobrarse; aquí es consumo desconocido
        return datos | {"tokens_entrada": 0, "tokens_salida": 0, "estimado": False, "consumo_perdido": True}
    return datos | {"saturado": not (datos["tokens_entrada"] or datos["tokens_salida"])}


class LLMDeParte(LLMProvider):
    """El modelo de un agente, con sus llamadas anotadas a nombre de esa parte del bot."""

    def __init__(self, interno: LLMProvider, parte: str) -> None:
        self._interno, self._de = interno, parte

    def converse(self, messages: list[Message], tools: list[ToolSpec], system: str | None = None,
                 **opciones: Any) -> ModelReply:
        with de_parte(self._de):
            return self._interno.converse(messages, tools, system, **opciones)


class ClasificadorMedido(ClasificadorIntencion):
    """El clasificador de la arquitectura, con sus llamadas en el mismo medidor que las de los agentes."""

    def __init__(self, interno: ClasificadorIntencion, medido: LLMMedido, proveedor: str, modelo: str) -> None:
        self._interno, self._medido = interno, medido
        self._proveedor, self._modelo = proveedor, modelo

    def clasificar(self, pregunta: str, anterior: str | None = None) -> Clasificacion:
        with de_parte(PARTE_CLASIFICADOR):
            return self._medido._anotar(self._proveedor, self._modelo,
                                        lambda: self._interno.clasificar(pregunta, anterior), _datos_de_clasificacion)

    def revisar_guias(self, pregunta: str, textos: Sequence[str], anterior: str | None = None) -> RevisionGuias:
        with de_parte(PARTE_CLASIFICADOR):
            return self._medido._anotar(self._proveedor, self._modelo,
                                        lambda: self._interno.revisar_guias(pregunta, textos, anterior),
                                        _datos_de_clasificacion)


class _Canal(LLMProvider):
    def __init__(self, medido: LLMMedido, interno: LLMProvider, proveedor: str, modelo: str) -> None:
        self._medido, self._interno = medido, interno
        self._proveedor, self._modelo = proveedor, modelo

    def converse(self, messages: list[Message], tools: list[ToolSpec], system: str | None = None,
                 **opciones: Any) -> ModelReply:
        return self._medido._medir(self._interno, self._proveedor, self._modelo, messages, tools, system, **opciones)


class ProveedorObservado(LLMProvider):
    """Un proveedor de la cadena del FailoverProvider: anota la causa de cada rechazo en el
    medidor y vuelve a lanzar la excepción sin cambiarla."""

    def __init__(self, interno: LLMProvider, medido: LLMMedido) -> None:
        self._interno = interno
        self._medido = medido

    def converse(self, messages: list[Message], tools: list[ToolSpec], system: str | None = None,
                 **opciones: Any) -> ModelReply:
        try:
            return self._interno.converse(messages, tools, system, **opciones)
        except ProveedorNoDisponible as exc:
            self._medido.anotar_rechazo(*clasificar_rechazo(exc))
            raise

    def __getattr__(self, nombre: str) -> Any:
        return getattr(self._interno, nombre)


def observar_rechazos(proveedor: LLMProvider, medido: LLMMedido) -> None:
    """Envuelve cada proveedor de la cadena del FailoverProvider de la app en ``ProveedorObservado``.

    Modifica la instancia recién creada para esta corrida (el container la vuelve a crear al
    salir), no la clase ni la configuración de producción."""
    cadena = getattr(proveedor, "_proveedores", None)
    if not isinstance(cadena, list) or not cadena:
        raise SinCadenaDeProveedores(
            f"el proveedor del modelo ({type(proveedor).__name__}) no expone la cadena de proveedores "
            "(_proveedores) que la evaluación observa para saber por qué se rechaza una llamada")
    proveedor._proveedores = [p if isinstance(p, ProveedorObservado) else ProveedorObservado(p, medido)
                              for p in cadena]
