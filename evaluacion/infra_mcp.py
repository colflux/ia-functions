"""Fallas de infraestructura de los servidores MCP durante la evaluación.

El bot llega a los datos por un servidor MCP aparte (``mcp_server/``, servicio ``mcp-backend``),
con una sesión nueva por llamada (``app/adapters/tools/mcp_tool_provider.py``). Si ese servidor
deja de atender (p. ej. se cae después de la primera sesión), el ``ToolRegistry`` de la app
convierte la excepción del cliente en ``{"error": "..."}``, el modelo la lee como cualquier
resultado y el bot contesta «no hay datos» o «no alcancé a armar la respuesta». Sin esto, la
corrida lo registraría como una respuesta normal y el juez lo contaría como falla del bot.

Dos piezas, sin tocar ``app/`` (mismo enfoque que ``observar_rechazos`` en medicion.py):

- ``chequear_servidores``: antes de la primera pregunta, y antes de gastar, abre varias sesiones
  seguidas contra cada servidor de MCP_SERVERS (cada una inicializa y lista las herramientas,
  igual que el bot). Si alguna falla, la corrida no empieza (``EntornoInvalido``, código 2).
- ``VigiaMcp``: envuelve cada proveedor MCP que arma el container (``McpVigilado``) y anota cada
  llamada. Ve la excepción y la vuelve a lanzar, o devuelve el resultado tal cual: el registro y
  el orquestador se comportan igual que en producción y la persona vería lo mismo.

Qué es falla de infraestructura (``falla_en_resultado`` y cualquier excepción del cliente):

- Cualquier excepción del cliente MCP: error de transporte, HTTP 5xx del servidor MCP, conexión
  rechazada, el ``ExceptionGroup`` del grupo de tareas del cliente... Una respuesta normal de
  una herramienta nunca lanza: llega como resultado.
- Un resultado de error de la herramienta (``isError`` de MCP: el cliente lo entrega como
  ``{"result": "Error executing tool …"}``) cuyo texto es de transporte: la API pública respondió
  5xx, no hubo conexión o se agotó la espera. Un error por argumentos inválidos no lo es.
- NO lo es una respuesta normal de la herramienta, aunque diga que algo falta: «demasiados
  sitios», «sin datos», «no hay ningún sitio…» (``{"error": …}`` o ``{"sin_datos": …}``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

from evaluacion.entorno import EntornoInvalido

# Sesiones seguidas por servidor en el chequeo previo: con una sola no se ve un servidor que se
# apaga al cerrar la primera sesión (anyio 4.16 con mcp 1.9.0).
SESIONES_CHEQUEO = 3
# Preguntas seguidas con falla de infraestructura de las herramientas MCP que detienen la
# corrida. Las que no llaman a ninguna herramienta MCP no cortan ni reinician la cuenta.
UMBRAL_SEGUIDAS = 3

# Prefijo de FastMCP cuando la herramienta lanza dentro del servidor (mcp/server/fastmcp/tools).
_PREFIJO_ERROR_HERRAMIENTA = "Error executing tool "
_TEXTO_TRANSPORTE = re.compile(
    r"Server error '5\d\d|Connection refused|connection attempts failed|Connection reset|"
    r"Server disconnected|Name or service not known|Temporary failure in name resolution|"
    r"timed out|Remote end closed", re.IGNORECASE)
MAX_CAUSA = 300

REVISAR = ("revisa el servicio mcp-backend (docker compose --env-file .env -f evaluacion/compose.eval.yml "
           "logs mcp-backend) y que su imagen tenga las versiones fijadas en requirements.txt (si no, "
           "reconstrúyela: el mismo comando con «build mcp-backend»); si el error es de la API pública "
           "(5xx o sin conexión dentro de la herramienta), revisa que EVAL_API_PUBLICA_URL responda")


def describir(exc: BaseException) -> str:
    """«Tipo: mensaje» de la excepción; de un ExceptionGroup, las excepciones de adentro (ahí está
    la causa real: el grupo solo dice «unhandled errors in a TaskGroup»)."""
    if isinstance(exc, BaseExceptionGroup):
        hojas = "; ".join(describir(e) for e in exc.exceptions)
        return f"{type(exc).__name__}: {hojas}"[:MAX_CAUSA]
    texto = str(exc).strip()
    return (f"{type(exc).__name__}: {texto}" if texto else type(exc).__name__)[:MAX_CAUSA]


def falla_en_resultado(resultado: Any) -> str | None:
    """La causa si el resultado de una herramienta MCP es un error de transporte dentro del
    servidor (la API pública con 5xx, sin conexión o sin respuesta a tiempo); None si es una
    respuesta normal de la herramienta."""
    if not isinstance(resultado, dict) or set(resultado) != {"result"}:
        return None
    texto = resultado["result"]
    if not isinstance(texto, str) or not texto.startswith(_PREFIJO_ERROR_HERRAMIENTA):
        return None
    return texto[:MAX_CAUSA] if _TEXTO_TRANSPORTE.search(texto) else None


@dataclass
class LlamadaMcp:
    servidor: str
    herramienta: str
    ok: bool
    causa: str | None = None

    def como_falla(self) -> dict[str, str]:
        return {"servidor": self.servidor, "herramienta": self.herramienta, "causa": self.causa or ""}


class McpVigilado:
    """Un proveedor MCP del registro, observado: misma interfaz, mismo comportamiento."""

    def __init__(self, interno: Any, servidor: str, vigia: "VigiaMcp") -> None:
        self._interno = interno
        self._servidor = servidor
        self._vigia = vigia

    def list_tools(self):
        return self._interno.list_tools()

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            resultado = self._interno.call_tool(name, arguments)
        except Exception as exc:
            self._vigia.llamadas.append(LlamadaMcp(self._servidor, name, False, describir(exc)))
            raise  # el ToolRegistry la convierte en {"error": …}, como en producción
        causa = falla_en_resultado(resultado)
        self._vigia.llamadas.append(LlamadaMcp(self._servidor, name, causa is None, causa))
        return resultado

    def __getattr__(self, nombre: str) -> Any:  # p. ej. «ocultas», si algún día las tiene
        return getattr(self._interno, nombre)


class VigiaMcp:
    """Anota cada llamada a una herramienta MCP de la corrida (``llamadas``, en orden)."""

    def __init__(self, servidores: dict[str, str]) -> None:
        self._nombres = {url: nombre for nombre, url in servidores.items()}
        self.llamadas: list[LlamadaMcp] = []

    def fabrica(self, original: Callable[[str], Any]) -> Callable[[str], McpVigilado]:
        """Envuelve la clase del container (``McpToolProvider``): ``fabrica(url)`` arma el
        proveedor real y lo devuelve observado."""
        def armar(url: str) -> McpVigilado:
            return McpVigilado(original(url), self._nombres.get(url, url), self)
        return armar

    def marca(self) -> int:
        return len(self.llamadas)

    def desde(self, marca: int) -> list[LlamadaMcp]:
        return self.llamadas[marca:]


def chequear_servidores(servidores: dict[str, str], abrir: Callable[[str], Any],
                        sesiones: int = SESIONES_CHEQUEO) -> None:
    """Abre ``sesiones`` sesiones seguidas contra cada servidor (``abrir(url)`` inicializa y lista
    las herramientas; en la corrida, la clase ``McpToolProvider`` del container) y lanza
    ``EntornoInvalido`` ante la primera que falle. No llama al modelo ni crea la carpeta."""
    for nombre, url in servidores.items():
        for n in range(1, sesiones + 1):
            try:
                proveedor = abrir(url)
                herramientas = proveedor.list_tools()
            except Exception as exc:
                cuando = ("no responde" if n == 1 else
                          f"no responde después de la primera sesión (falló la sesión {n} de {sesiones} "
                          "seguidas)")
                raise EntornoInvalido([
                    f"el servidor MCP «{nombre}» ({url}) {cuando}: {describir(exc)}. Es infraestructura, "
                    f"no el bot, y no se gastó nada; {REVISAR}"]) from exc
            if not herramientas:
                raise EntornoInvalido([
                    f"el servidor MCP «{nombre}» ({url}) no ofrece ninguna herramienta en la sesión {n} de "
                    f"{sesiones}. Es infraestructura, no el bot, y no se gastó nada; {REVISAR}"])
