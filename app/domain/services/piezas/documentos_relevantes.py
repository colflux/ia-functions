"""Le entrega al modelo solo los fragmentos de documentos más cercanos a la pregunta.

El mínimo fijo de la búsqueda deja pasar casi todo, así que aquí el corte es relativo: quedan los que
están a menos de `margen` del mejor, hasta `max_fragmentos`. El mejor queda siempre. Lo marcado como
planeado va al final, para que no se lea como lo que ya existe, salvo que la pregunta sea por planes,
requisitos u hoja de ruta. Las fuentes de lo que se descarta no se citan."""
import re
import unicodedata
from typing import Any

from app.domain.services.piezas.turno import Ajuste, Turno
from app.domain.services.wiki import MARCA_PLANEADO

HERRAMIENTA_DOCUMENTOS = "buscar_documentos"
# Sobre el texto en minúsculas y sin tildes: plan, planes, planean, planeado, planificada…
_POR_PLANES = re.compile(
    r"\b(plan(es|e[ao]\w*|ificad\w*|ificacion)?|requisitos?|requerimientos?|hoja de ruta|road ?map)\b")


class DocumentosRelevantes(Ajuste):
    def __init__(self, max_fragmentos: int, margen: float) -> None:
        self._max_fragmentos = max_fragmentos
        self._margen = margen

    def ajustar_en_turno(self, turno: Turno, herramienta: str, resultado: dict[str, Any],
                         argumentos: dict[str, Any] | None = None) -> dict[str, Any]:
        """Mira la pregunta de la persona, no el texto que buscó el modelo."""
        filas = resultado.get("resultados")
        if herramienta != HERRAMIENTA_DOCUMENTOS or not filas:
            return resultado
        ordenadas = sorted(filas, key=_parecido, reverse=True)
        mejor = _parecido(ordenadas[0])
        cuantas = 1 + sum(mejor - _parecido(f) < self._margen for f in ordenadas[1:self._max_fragmentos])
        quedan, fuera = ordenadas[:cuantas], ordenadas[cuantas:]
        if not _es_por_planes(turno.texto):
            quedan.sort(key=lambda f: MARCA_PLANEADO in str(f.get("content")))
        _retirar_fuentes(turno.fuentes, fuera)
        return {**resultado, "resultados": quedan}


def _parecido(fila: dict[str, Any]) -> float:
    return fila.get("score", 0)


def _es_por_planes(pregunta: str) -> bool:
    sin_tildes = unicodedata.normalize("NFKD", pregunta.lower()).encode("ascii", "ignore").decode()
    return bool(_POR_PLANES.search(sin_tildes))


def _retirar_fuentes(fuentes: list[dict], descartadas: list[dict]) -> None:
    """Una por fragmento descartado, y la última que coincida: es la de esta consulta, así que no se pierde
    la de un fragmento igual que otra consulta sí entregó. La fuente no se compara por nombre porque al
    modelo le llega el visible y la cita lleva la clave del bucket."""
    for fila in reversed(descartadas):
        for i in range(len(fuentes) - 1, -1, -1):
            if (fuentes[i].get("content"), fuentes[i].get("score")) == (fila.get("content"), fila.get("score")):
                del fuentes[i]
                break
