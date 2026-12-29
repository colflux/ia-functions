import functools
import inspect

import anyio
from mcp.server.fastmcp import FastMCP

from mcp_server.config import MCP_PORT
from mcp_server.tools.lugares import agrupar_sitios
from mcp_server.tools.mediciones import consultar_promedio, consultar_ultima_medicion
from mcp_server.tools.datos import consultar_datos_campo
from mcp_server.tools.mediciones_gei import consultar_mediciones
from mcp_server.tools.sitios import listar_sitios

# Las mediciones dictadas en el chat no pasan por este servidor: las registra el
# asistente en su propia base (app/adapters/tools/mediciones_chat_tool_provider.py)
# hasta que el ETL de la plataforma pueda recibirlas.

# Consultas que se atienden a la vez, entre todas las personas; las demás esperan su
# turno. Acota la carga que se le manda al backend, que es el mismo de la plataforma.
# El cliente compartido de backend_client no pone tope de conexiones: lo que acota la
# carga es este límite.
MAX_HERRAMIENTAS_A_LA_VEZ = 16


class ServidorEnHilos(FastMCP):
    """FastMCP ejecuta una herramienta síncrona dentro de su bucle de eventos: mientras
    una espera al backend, esperan todas. Aquí cada una corre en un hilo aparte, así
    que lo que usen las herramientas debe aguantar hilos."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Propio, para no repartirse los hilos que anyio comparte con lo demás.
        self._turnos = anyio.CapacityLimiter(MAX_HERRAMIENTAS_A_LA_VEZ)

    def add_tool(self, fn, *args, **kwargs):
        @functools.wraps(fn)
        async def en_hilo(**argumentos):
            return await anyio.to_thread.run_sync(functools.partial(fn, **argumentos), limiter=self._turnos)

        # FastMCP arma el esquema que ve el modelo con la firma: la de la herramienta,
        # con sus anotaciones ya resueltas en su módulo y no en este.
        en_hilo.__signature__ = inspect.signature(fn, eval_str=True)
        # Con otro nombre: las pruebas cuentan cada llamada a «add_tool» como una herramienta.
        registrar = super().add_tool
        registrar(en_hilo, *args, **kwargs)


app = ServidorEnHilos("colflux-backend", port=MCP_PORT)

app.add_tool(listar_sitios)
app.add_tool(consultar_mediciones)
app.add_tool(consultar_datos_campo)
app.add_tool(consultar_promedio)
app.add_tool(consultar_ultima_medicion)
# La usa el código del asistente (app/domain/services/piezas/todo_el_lugar.py), que no se la ofrece al modelo.
app.add_tool(agrupar_sitios)

if __name__ == "__main__":
    app.run(transport="streamable-http")
