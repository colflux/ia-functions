"""Decorador del LLMProvider que anota el consumo de cada llamada durante la evaluación.

Envuelve al proveedor (el FailoverProvider del container) ANTES de armar el orquestador.
Anota solo tokens, proveedor, modelo, latencia y costo por llamada: nunca los mensajes, el
prompt ni la respuesta. Las herramientas usadas no salen de aquí sino de
``respond()["tools_used"]`` del orquestador, que incluye las que añade el código.
"""

from __future__ import annotations

import threading
import time

from app.domain.models import Message, ModelReply, ToolSpec
from app.domain.ports.llm_provider import LLMProvider
from evaluacion.esquema import LlamadaLLM


class LLMMedido(LLMProvider):
    def __init__(self, interno: LLMProvider) -> None:
        self._interno = interno
        self._llamadas: list[LlamadaLLM] = []
        self._candado = threading.Lock()

    def iniciar(self) -> None:
        """Empieza a anotar un turno nuevo (descarta lo anterior)."""
        with self._candado:
            self._llamadas = []

    def tomar(self) -> list[LlamadaLLM]:
        """Las llamadas anotadas desde ``iniciar`` (y vacía la lista)."""
        with self._candado:
            llamadas, self._llamadas = self._llamadas, []
        return llamadas

    def converse(self, messages: list[Message], tools: list[ToolSpec], system: str | None = None) -> ModelReply:
        inicio = time.monotonic()
        reply = self._interno.converse(messages, tools, system)
        latencia = round(time.monotonic() - inicio, 3)
        consumo = getattr(reply, "consumo", None)
        if getattr(reply, "saturado", False):
            llamada = LlamadaLLM(latencia_s=latencia, saturado=True, costo_usd=0.0)
        elif consumo is None:
            llamada = LlamadaLLM(latencia_s=latencia, sin_usage=True)
        else:
            llamada = LlamadaLLM(
                proveedor=consumo.proveedor, modelo=consumo.modelo,
                tokens_entrada=int(consumo.tokens_entrada or 0), tokens_salida=int(consumo.tokens_salida or 0),
                latencia_s=latencia, costo_usd=consumo.costo_usd, estimado=bool(consumo.estimado),
            )
        with self._candado:
            self._llamadas.append(llamada)
        return reply
