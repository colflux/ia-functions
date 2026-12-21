"""Decorador del LLMProvider que anota el consumo de cada llamada durante la evaluación.

Envuelve al proveedor (el FailoverProvider del container) ANTES de armar el orquestador.
Anota solo tokens, proveedor, modelo, latencia y causa de rechazo por llamada: nunca los
mensajes, el prompt ni la respuesta. Las herramientas usadas no salen de aquí sino de
``respond()["tools_used"]`` del orquestador, que incluye las que añade el código.

Varios modelos
--------------
Con perfiles en la arquitectura, cada agente de chat puede usar otro modelo: ``canal`` envuelve cada
uno y todos anotan en el mismo medidor, así cada llamada se cuenta una sola vez. Una llamada sin
consumo (rechazada, cortada o sin usage) lleva el proveedor y el modelo configurados en su canal.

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
from typing import Any, Callable

from app.domain.models import Message, ModelReply, ToolSpec
from app.domain.ports.llm_provider import LLMProvider, ProveedorNoDisponible
from evaluacion.esquema import LlamadaLLM

HTTP_FALLA_BOT = frozenset({400, 413, 422})
HTTP_SIN_TIEMPO = frozenset({408, 504})
# Códigos que no se arreglan repitiendo: llave inválida (401), sin crédito (402), sin permiso
# (403) o modelo/ruta inexistente (404). El ejecutor para la corrida ante el primero.
HTTP_DETIENE = frozenset({401, 402, 403, 404})
CAUSA_SIN_TIEMPO = "sin respuesta a tiempo"
CAUSA_INTERRUMPIDA = "interrumpida (Ctrl+C)"
CAUSA_CONEXION = "conexión"
CAUSA_DESCONOCIDA = "rechazo sin causa conocida"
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


class LLMMedido(LLMProvider):
    def __init__(self, interno: LLMProvider, al_anotar: Callable[[LlamadaLLM], Any] | None = None,
                 proveedor: str = "", modelo: str = "") -> None:
        self._interno = interno
        # Con lo que se etiqueta una llamada que no informa su consumo.
        self._proveedor, self._modelo = proveedor, modelo
        self._llamadas: list[LlamadaLLM] = []
        self._rechazos: list[tuple[str, bool]] = []
        self._candado = threading.Lock()
        # Se llama con cada llamada en el momento en que termina (el libro de consumo).
        self.al_anotar = al_anotar

    def iniciar(self) -> None:
        """Empieza a anotar un turno nuevo (descarta lo anterior)."""
        with self._candado:
            self._llamadas = []
            self._rechazos = []

    def tomar(self) -> list[LlamadaLLM]:
        """Las llamadas anotadas desde ``iniciar`` (y vacía la lista)."""
        with self._candado:
            llamadas, self._llamadas = self._llamadas, []
        return llamadas

    def anotar_rechazo(self, causa: str, falla_bot: bool) -> None:
        """Lo llama ``ProveedorObservado`` cuando un proveedor de la cadena rechaza la llamada."""
        with self._candado:
            self._rechazos.append((causa, falla_bot))

    def _guardar(self, llamada: LlamadaLLM) -> None:
        with self._candado:
            self._llamadas.append(llamada)
        if self.al_anotar is not None:
            self.al_anotar(llamada)

    def canal(self, interno: LLMProvider, proveedor: str, modelo: str) -> LLMProvider:
        """Otro modelo medido por este mismo medidor (el de un perfil de la arquitectura)."""
        return _Canal(self, interno, proveedor, modelo)

    def converse(self, messages: list[Message], tools: list[ToolSpec], system: str | None = None) -> ModelReply:
        return self._medir(self._interno, self._proveedor, self._modelo, messages, tools, system)

    def _medir(self, interno: LLMProvider, proveedor: str, modelo: str, messages: list[Message],
               tools: list[ToolSpec], system: str | None) -> ModelReply:
        with self._candado:
            self._rechazos = []
        inicio = time.monotonic()
        try:
            reply = interno.converse(messages, tools, system)
        except (Exception, KeyboardInterrupt) as exc:
            # No se sabe cuánto consumió (pudo facturarse): se anota ANTES de dejar seguir el
            # error, también con Ctrl+C, para que el libro no pierda la llamada.
            causa = CAUSA_INTERRUMPIDA if isinstance(exc, KeyboardInterrupt) else type(exc).__name__
            self._guardar(LlamadaLLM(proveedor=proveedor, modelo=modelo,
                                     latencia_s=round(time.monotonic() - inicio, 3), consumo_perdido=True,
                                     causa=causa))
            raise
        latencia = round(time.monotonic() - inicio, 3)
        with self._candado:
            rechazos, self._rechazos = self._rechazos, []
        consumo = getattr(reply, "consumo", None)
        if getattr(reply, "saturado", False):
            # Una falla del bot manda sobre un rechazo de infraestructura en la misma llamada.
            del_bot = [c for c, bot in rechazos if bot]
            causa = del_bot[0] if del_bot else (rechazos[-1][0] if rechazos else None)
            # Un rechazo sin respuesta a tiempo o de la pasarela pudo cobrarse: consumo desconocido.
            incierto = any(c in CAUSAS_CONSUMO_INCIERTO for c, _ in rechazos)
            llamada = LlamadaLLM(proveedor=proveedor, modelo=modelo, latencia_s=latencia, saturado=True,
                                 causa=causa, fallo_bot=bool(del_bot), consumo_perdido=incierto)
        elif consumo is None:
            llamada = LlamadaLLM(proveedor=proveedor, modelo=modelo, latencia_s=latencia, sin_usage=True)
        else:
            llamada = LlamadaLLM(
                proveedor=consumo.proveedor or proveedor, modelo=consumo.modelo or modelo,
                tokens_entrada=int(consumo.tokens_entrada or 0), tokens_salida=int(consumo.tokens_salida or 0),
                latencia_s=latencia, estimado=bool(consumo.estimado),
            )
        self._guardar(llamada)
        return reply


class _Canal(LLMProvider):
    def __init__(self, medido: LLMMedido, interno: LLMProvider, proveedor: str, modelo: str) -> None:
        self._medido, self._interno = medido, interno
        self._proveedor, self._modelo = proveedor, modelo

    def converse(self, messages: list[Message], tools: list[ToolSpec], system: str | None = None) -> ModelReply:
        return self._medido._medir(self._interno, self._proveedor, self._modelo, messages, tools, system)


class ProveedorObservado(LLMProvider):
    """Un proveedor de la cadena del FailoverProvider: anota la causa de cada rechazo en el
    medidor y vuelve a lanzar la excepción sin cambiarla."""

    def __init__(self, interno: LLMProvider, medido: LLMMedido) -> None:
        self._interno = interno
        self._medido = medido

    def converse(self, messages: list[Message], tools: list[ToolSpec], system: str | None = None) -> ModelReply:
        try:
            return self._interno.converse(messages, tools, system)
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
