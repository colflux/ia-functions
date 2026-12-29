"""Con qué prompt empieza cada pregunta: la opción `prompt_por_pregunta` de un agente.

La base va siempre. Cada bloque explica cómo usar unas herramientas, así que solo sirve si se ofrecen, o si
la persona pidió el Excel. Ante la duda va completo: es el mismo de siempre, solo que más largo.

Aquí no se guarda nada: el orquestador es uno para todo el servicio, y lo que decide sale del Turno."""
import logging
from collections.abc import Iterable

from app.domain.arquitectura.definicion import Agente
from app.domain.arquitectura.prompts import unir
from app.domain.models import ToolSpec
from app.domain.services.piezas.oferta_excel import pide_excel
from app.domain.services.piezas.turno import Turno

logger = logging.getLogger("uvicorn.error")


def prompt_inicial(agente: Agente, turno: Turno, ofrecidas: Iterable[ToolSpec]) -> tuple[str, tuple[str, ...]]:
    """El prompt de una vuelta y los bloques que lleva; desde la segunda va `agente.prompt`, salvo con `despues`.
    `ofrecidas` son las herramientas que se declaran en esa vuelta, vengan de donde vengan."""
    opcion = agente.prompt_por_pregunta
    if opcion is None:
        return agente.prompt, ()
    bloques = opcion.bloques
    if opcion.activo and turno.temas:  # sin temas se ofrecen todas las herramientas, y va completo
        nombres = {t.name for t in ofrecidas}
        excel = turno.acepta_excel or pide_excel(turno.texto)
        bloques = tuple(b for b in bloques
                        if (excel if b.al_pedir_excel else nombres.intersection(b.con_herramientas)))
    llevados = tuple(b.nombre for b in bloques)
    logger.info("PROMPT por pregunta: %s", ", ".join(("base", *llevados)))
    return unir([opcion.base, *(b.texto for b in bloques)]), llevados
