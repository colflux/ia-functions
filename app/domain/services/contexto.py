"""Datos de la petición en curso que las herramientas necesitan y el modelo no
debe ver: la sesión de quien escribe. El chat la envía con cada mensaje; la
ruta /chat la deja aquí y las herramientas de escritura la leen para verificar
con el backend el nivel de la persona."""
from contextvars import ContextVar
from dataclasses import dataclass

autorizacion_actual: ContextVar[str | None] = ContextVar("autorizacion_actual", default=None)


@dataclass(frozen=True)
class ContextoConsumo:
    """A qué conversación se cargan las llamadas al modelo de la petición en curso.
    Lo pone la ruta /chat; lo lee el registro de consumo. ``origen`` None = el de
    la configuración (CONSUMO_ORIGEN)."""
    conversacion_id: str | None = None
    usuario: str | None = None
    origen: str | None = None


consumo_actual: ContextVar[ContextoConsumo | None] = ContextVar("consumo_actual", default=None)
