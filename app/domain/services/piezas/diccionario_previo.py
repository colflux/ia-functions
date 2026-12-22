"""Entrega al modelo, antes de preguntarle, los términos del diccionario de campo que nombra la pregunta."""
import logging
import re
import unicodedata

from app.domain.models import Message, ToolCall
from app.domain.services.piezas.turno import PasoPrevio, Turno
from app.domain.services.tool_registry import ToolRegistry

logger = logging.getLogger("uvicorn.error")

HERRAMIENTA_DICCIONARIO = "buscar_diccionario"
# Palabras de los títulos del diccionario que no identifican un término por sí solas.
PALABRAS_GENERICAS = {"olor", "color", "agua", "suelo", "zona", "esta", "sigue", "igual", "noche", "entre"}


def _normalizar_termino(texto: str) -> str:
    """Minúsculas, sin tildes, comillas ni signos: «“El humedal está hirviendo”» → «el humedal esta hirviendo»."""
    base = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", base).split())


def _nombrado(fila: dict, palabras: set[str], es_definicion: bool) -> bool:
    """La pregunta nombra el término aunque el parecido por significado no llegue al umbral.
    Una expresión de dos o más palabras propias («huela a huevo podrido» → «Olor a huevo
    podrido») cuenta en cualquier pregunta; una sola palabra («¿qué es un páramo?») solo en
    preguntas de definición, para que «mediciones del páramo de Guerrero» no traiga la suya."""
    titulo = re.sub(r"^diccionario-\d+\s*", "", str(fila.get("source", "")))
    for parte in titulo.split("/"):
        propias = {p for p in _normalizar_termino(parte).split() if len(p) >= 4 and p not in PALABRAS_GENERICAS}
        if propias and propias <= palabras and (len(propias) >= 2 or es_definicion):
            return True
    return False


class DiccionarioPrevio(PasoPrevio):
    """Si la pregunta se parece mucho a un término del diccionario de campo, su definición se le
    entrega al modelo desde el principio, como si la hubiera pedido. Dejándolo decidir, ante «¿qué
    es la turba desnuda?» respondía de memoria con una definición propia, aunque el término está
    en el diccionario. Con un umbral alto no se cargan definiciones en preguntas de datos."""

    def __init__(self, tools: ToolRegistry, parecido_minimo: float, max_terminos: int) -> None:
        self._tools = tools
        self._parecido_minimo = parecido_minimo
        self._max_terminos = max_terminos

    def preparar(self, turno: Turno) -> None:
        if HERRAMIENTA_DICCIONARIO not in {t.name for t in turno.disponibles}:
            return
        resultados, fuentes = self.terminos(turno)
        if not resultados:
            return
        llamada = ToolCall(name=HERRAMIENTA_DICCIONARIO, arguments={"texto": turno.texto})
        turno.mensajes.append(Message(role="assistant", text="", tool_calls=[llamada]))
        turno.mensajes.append(Message(role="tool", tool_call_id=llamada.id, tool_name=HERRAMIENTA_DICCIONARIO,
                                      tool_result={"resultados": resultados,
                                                   "nota": "Términos del diccionario de campo muy parecidos a la "
                                                           "pregunta. Si aplican, úsalos y cítalos."}))
        turno.herramientas_usadas.append(HERRAMIENTA_DICCIONARIO)
        turno.fuentes.extend(fuentes)

    def terminos(self, turno: Turno) -> tuple[list[dict], list[dict]]:
        """(términos que nombra la pregunta, sus fuentes). Busca una sola vez por pregunta: lo que
        trajo la búsqueda queda en el turno para quien lo necesite después."""
        if turno.busqueda_diccionario is None:
            try:
                turno.busqueda_diccionario = self._tools.call_tool(HERRAMIENTA_DICCIONARIO, {"texto": turno.texto})
            except Exception:  # sin diccionario la pregunta se atiende igual
                logger.exception("DICCIONARIO PREVIO falló")
                turno.busqueda_diccionario = {}
        resultados = self._cercanos(turno.texto, turno.busqueda_diccionario.get("resultados"))
        if not resultados:
            return [], []
        turno.hay_terminos = True
        logger.info("DICCIONARIO PREVIO %s", [(r.get("source"), round(r.get("score", 0), 3)) for r in resultados])
        return resultados, self._cercanos(turno.texto, turno.busqueda_diccionario.get("sources"))

    def _cercanos(self, texto: str, filas: list[dict] | None) -> list[dict]:
        pregunta = _normalizar_termino(texto)
        palabras = set(pregunta.split())
        # Solo en preguntas de definición: en «mediciones del páramo de Guerrero»
        # nombrar «páramo» no pide su definición.
        es_definicion = bool(re.search(r"\b(que (es|son|significa|quiere decir)|define|definicion|significado)\b",
                                       pregunta))
        return [f for f in filas or [] if f.get("score", 0) >= self._parecido_minimo
                or _nombrado(f, palabras, es_definicion)][:self._max_terminos]
