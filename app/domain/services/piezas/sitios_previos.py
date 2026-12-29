"""Consulta los sitios del departamento que nombra la pregunta antes de preguntarle al modelo.

Ante «no sé qué puedes hacer con los datos de Caldas», el modelo buscaba en los documentos, no encontraba nada y
decía que no hay datos de Caldas, sin mirar que hay sitios registrados."""
import logging
import re

from app.domain.arquitectura.catalogo import HERRAMIENTA_SITIOS, TEMA_DATOS
from app.domain.models import Message, ToolCall
from app.domain.services.piezas.dictado import nombra_gas_o_unidad, plano
from app.domain.services.piezas.turno import PasoPrevio, Turno
from app.domain.services.tool_registry import ToolRegistry

logger = logging.getLogger("uvicorn.error")

NOTA = ("Sitios registrados en el departamento que nombra la pregunta. Si preguntan por otro dato (un promedio, el "
        "carbono del suelo, la biomasa), consúltalo con su herramienta.")

DEPARTAMENTOS = (
    "Amazonas", "Antioquia", "Arauca", "Atlántico", "Bolívar", "Boyacá", "Caldas", "Caquetá", "Casanare", "Cauca",
    "Cesar", "Chocó", "Córdoba", "Cundinamarca", "Guainía", "Guaviare", "Huila", "La Guajira", "Magdalena", "Meta",
    "Nariño", "Norte de Santander", "Putumayo", "Quindío", "Risaralda", "San Andrés", "Santander", "Sucre", "Tolima",
    "Valle del Cauca", "Vaupés", "Vichada")
_POR_NOMBRE = {plano(nombre): nombre for nombre in DEPARTAMENTOS}
# El más largo primero: «Norte de Santander» no es Santander, ni «Valle del Cauca» es Cauca.
_PIDE_SITIOS = re.compile(r"\bsitios?\b")
MAX_DEPARTAMENTOS = 3  # con más, el modelo consulta la lista por departamentos
_DEPARTAMENTO = re.compile(rf"\b(?:{'|'.join(sorted(_POR_NOMBRE, key=len, reverse=True))})\b")


def departamentos_nombrados(texto: str) -> list[str]:
    """Los departamentos que nombra el texto, en orden y sin repetir."""
    return [_POR_NOMBRE[n] for n in dict.fromkeys(_DEPARTAMENTO.findall(plano(texto)))]


class SitiosPrevios(PasoPrevio):
    """Solo si la pregunta toca los datos y nombra un departamento con sitios registrados, o hasta
    MAX_DEPARTAMENTOS si pregunta por los sitios: ahí basta cuántos hay en cada uno. Lo demás, como comparar varios o
    pedir un gas, lo consulta el modelo. «Meta» o «Caldas» también son otras cosas; sin sitios, no se entrega nada."""

    def __init__(self, tools: ToolRegistry) -> None:
        self._tools = tools

    def preparar(self, turno: Turno) -> None:
        nombrados = departamentos_nombrados(turno.texto)
        if TEMA_DATOS not in turno.temas or not self._toca_consultar(turno, nombrados) \
                or nombra_gas_o_unidad(plano(turno.texto)) \
                or HERRAMIENTA_SITIOS not in {t.name for t in turno.disponibles}:
            return
        for departamento in nombrados:
            self._entregar(turno, departamento, solo_totales=len(nombrados) > 1)

    @staticmethod
    def _toca_consultar(turno: Turno, nombrados: list[str]) -> bool:
        return len(nombrados) == 1 or (1 < len(nombrados) <= MAX_DEPARTAMENTOS
                                       and bool(_PIDE_SITIOS.search(plano(turno.texto))))

    def _entregar(self, turno: Turno, departamento: str, solo_totales: bool) -> None:
        llamada = ToolCall(HERRAMIENTA_SITIOS, {"departamento": departamento})
        try:
            resultado = self._tools.call_tool(llamada.name, llamada.arguments)
        except Exception:  # sin los sitios la pregunta se atiende igual
            logger.exception("SITIOS PREVIOS falló")
            return
        if not resultado.get("total_sitios"):
            return
        logger.info("SITIOS PREVIOS %s: %s sitios", departamento, resultado["total_sitios"])
        turno.mensajes.append(Message(role="assistant", text="", tool_calls=[llamada]))
        # Lo de la herramienta pide preguntar el municipio, aunque la pregunta sea por otra cosa.
        entregado = {k: v for k, v in resultado.items() if k != "siguiente_paso"
                      and not (solo_totales and k in ("sitios", "mostrados", "resumen"))}
        turno.agregar_resultado(llamada, {**entregado, "nota": NOTA})
        turno.herramientas_usadas.append(llamada.name)
