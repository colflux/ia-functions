"""Decoradores que dejan una fila en el registro de consumo por cada llamada al
modelo, con el componente que la hizo: ``LLMConConsumo`` para los de texto y
``ImagenesConConsumo`` para el de imágenes.

Se arma en ``bootstrap/container.py``: una instancia por componente (orquestador,
carga_documentos, filtro_descripciones, validacion_datos, imagenes…) sobre su proveedor.
La conversación y el origen llegan por ``consumo_actual`` (contextvar), así que ni
/chat ni los servicios cambian. Registrar nunca hace fallar la respuesta: si el
registro lanza una excepción, se deja en el log y la respuesta sigue igual.
"""

import logging
import time
from collections.abc import Callable
from typing import Any

from app.domain.models import Message, ModelReply, RegistroConsumo, ToolSpec
from app.domain.ports.consumo_repository import ConsumoRepository
from app.domain.ports.image_model import ImageModel
from app.domain.ports.llm_provider import LLMProvider
from app.domain.services.contexto import consumo_actual

logger = logging.getLogger("uvicorn.error")


class _ConConsumo:
    def __init__(self, interno: Any, componente: str, repo: ConsumoRepository, origen: str) -> None:
        self._interno = interno
        self.componente = componente
        self._repo = repo
        self._origen = origen

    def _anotar(self, llamar: Callable[[], ModelReply]) -> ModelReply:
        inicio = time.monotonic()
        reply = llamar()
        try:
            self._repo.registrar(self._registro(reply, round(time.monotonic() - inicio, 3)))
        except Exception:
            logger.exception("CONSUMO no se pudo registrar la llamada de %s; la respuesta sigue", self.componente)
        return reply

    def _registro(self, reply: ModelReply, latencia: float) -> RegistroConsumo:
        contexto = consumo_actual.get()
        registro = RegistroConsumo(
            componente=self.componente,
            origen=(contexto.origen if contexto and contexto.origen else self._origen),
            latencia_s=latencia,
            saturado=bool(getattr(reply, "saturado", False)),
            conversacion_id=contexto.conversacion_id if contexto else None,
            usuario=contexto.usuario if contexto and contexto.conversacion_id else None,
        )
        consumo = getattr(reply, "consumo", None)
        if consumo is not None:
            registro.proveedor = consumo.proveedor or ""
            registro.modelo = consumo.modelo or ""
            registro.tokens_entrada = int(consumo.tokens_entrada or 0)
            registro.tokens_salida = int(consumo.tokens_salida or 0)
            registro.latencia_s = float(consumo.latencia_s or latencia)
            registro.costo_usd = consumo.costo_usd
            registro.estimado = bool(consumo.estimado)
        elif registro.saturado:
            registro.costo_usd = 0.0  # ningún proveedor atendió: no se cobró nada
        else:
            registro.estimado = True  # el proveedor no informó nada: tokens desconocidos
        return registro


class LLMConConsumo(_ConConsumo, LLMProvider):
    def converse(self, messages: list[Message], tools: list[ToolSpec], system: str | None = None,
                 **opciones: Any) -> ModelReply:
        return self._anotar(lambda: self._interno.converse(messages, tools, system, **opciones))


class ImagenesConConsumo(_ConConsumo, ImageModel):
    def preguntar(self, contenido: bytes, mime: str, instruccion: str) -> ModelReply:
        return self._anotar(lambda: self._interno.preguntar(contenido, mime, instruccion))
