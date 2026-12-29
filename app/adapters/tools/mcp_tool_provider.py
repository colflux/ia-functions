"""Cliente MCP genérico: se conecta a un servidor MCP remoto (protocolo
MCP sobre HTTP), descubre sus tools y las expone como un ToolProvider más.
El orquestador no sabe que esto es HTTP ni que hay un proceso aparte detrás
— para él es una tool igual que cualquier otra."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any, TypeVar

import anyio
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from app.config import settings
from app.domain.models import ToolSpec
from app.domain.ports.tool_provider import ToolProvider

T = TypeVar("T")

SIN_RESPUESTA = ("El servicio de datos no respondió a tiempo, así que no se sabe si el dato existe. No inventes "
                 "el dato ni digas que no existe o que no hay datos: di que no se pudo consultar y que lo "
                 "intente de nuevo más tarde.")
# Los plazos de la librería van detrás del nuestro, que es el que manda.
_MARGEN_S = 5


class SinRespuesta(TimeoutError):
    """El servidor MCP no contestó dentro del plazo."""


class McpToolProvider(ToolProvider):
    # Las llama el código, no el modelo: se pueden ejecutar y no se le ofrecen.
    ocultas = ["agrupar_sitios"]

    def __init__(self, url: str) -> None:
        self._url = url
        self._specs = asyncio.run(self._fetch_tools())

    async def _en_sesion(self, plazo: float, pedir: Callable[[ClientSession], Awaitable[T]]) -> T:
        """Abre una sesión, hace el pedido y la cierra, todo dentro del plazo: sin él, la librería
        espera hasta 5 minutos a un servidor que acepta la conexión y calla."""
        limite = timedelta(seconds=plazo + _MARGEN_S)
        recibido: list[T] = []
        try:
            with anyio.fail_after(plazo):
                async with streamablehttp_client(self._url, timeout=limite, sse_read_timeout=limite) as (read, write, _):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        recibido.append(await pedir(session))
        except TimeoutError:
            if not recibido:  # si lo que se colgó fue el cierre, la respuesta ya está
                raise SinRespuesta(SIN_RESPUESTA) from None
        return recibido[0]

    async def _fetch_tools(self) -> list[ToolSpec]:
        result = await self._en_sesion(settings.mcp_plazo_lista_s, lambda session: session.list_tools())
        return [
            ToolSpec(name=t.name, description=t.description or "", parameters=t.inputSchema)
            for t in result.tools if t.name not in self.ocultas
        ]

    def list_tools(self) -> list[ToolSpec]:
        return self._specs

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return asyncio.run(self._call_tool(name, arguments))

    async def _call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            result = await self._en_sesion(settings.mcp_plazo_consulta_s,
                                           lambda session: session.call_tool(name, arguments))
        except SinRespuesta:
            # El campo, y no el texto, es lo que distingue «no contestó» de los demás errores.
            return {"error": SIN_RESPUESTA, "sin_respuesta": True}
        text = "".join(block.text for block in result.content if block.type == "text")
        if not text:
            return {}
        try:
            return json.loads(text)
        except ValueError:
            return {"result": text}
