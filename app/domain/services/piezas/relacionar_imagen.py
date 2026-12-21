"""Las piezas de `imagen.despues`: lo que una foto aceptada permite relacionar con COLFLUX, sin
afirmar nada que la foto no pruebe. Cada una devuelve las líneas que agrega al mensaje."""
import logging
import re
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from app.domain.arquitectura.definicion import Pieza
from app.domain.ports.tool_provider import ToolProvider
from app.domain.services.rag_service import RagService

logger = logging.getLogger("uvicorn.error")

Punto = tuple[float, float]  # latitud, longitud


class PasoImagen:
    """Pieza de `despues` de la entrada `imagen`."""

    def relacionar(self, observaciones: list[str], punto: Punto | None) -> list[str]:
        """`observaciones` son los rasgos que se ven en la foto; `punto`, de dónde es, si se sabe."""
        raise NotImplementedError


class RelacionarDiccionario(PasoImagen):
    """Los términos del diccionario de campo que describen lo que se ve: uno por rasgo."""

    def __init__(self, rag: RagService, parecido_minimo: float, max_terminos: int) -> None:
        self._rag = rag
        self._parecido_minimo = parecido_minimo
        self._max_terminos = max_terminos

    def relacionar(self, observaciones: list[str], punto: Punto | None) -> list[str]:
        lineas: list[str] = []
        vistos: set[str] = set()
        for observacion in observaciones:
            try:
                encontrados = self._rag.retrieve(observacion, 1, self._parecido_minimo, collection="dictionary")
            except Exception:
                logger.exception("CARGA no se pudo consultar el diccionario para %r", observacion)
                continue
            for f in encontrados:
                termino = re.sub(r"^diccionario-\d+\s*", "", f.source)
                if termino in vistos or len(vistos) >= self._max_terminos:
                    continue
                vistos.add(termino)
                definicion = _campo(f.content, "Definición ecológica") or _campo(f.content, "Interpretación")
                lineas.append(f"• Se ve «{observacion}». En el diccionario de campo, «{termino}»: {definicion}")
        return lineas


class RelacionarMediciones(PasoImagen):
    """Cuántas mediciones de cada gas hay ya cerca del punto de la foto."""

    def __init__(self, herramientas: ToolProvider, gases: Sequence[str]) -> None:
        self._herramientas = herramientas
        self._gases = gases

    def relacionar(self, observaciones: list[str], punto: Punto | None) -> list[str]:
        if not punto:
            return []
        partes, ambito = [], ""
        for gas in self._gases:
            try:
                r = self._herramientas.call_tool("consultar_mediciones",
                                                 {"gas": gas, "latitud": punto[0], "longitud": punto[1], "limite": 1})
            except Exception:
                logger.exception("CARGA no se pudieron consultar mediciones de %s cerca de %s", gas, punto)
                continue
            if r.get("total_mediciones"):
                partes.append(f"{gas}: {r['total_mediciones']} mediciones entre {r.get('desde')} y {r.get('hasta')}")
                ambito = ambito or r.get("ambito", "")
            elif r.get("sin_datos") or r.get("ambito"):
                partes.append(f"{gas}: sin mediciones")
                ambito = ambito or r.get("ambito", "")
        if not partes:
            return []
        return [f"• Mediciones que ya hay cerca de ese punto ({ambito or 'el punto indicado'}): "
                + "; ".join(partes) + "."]


def _campo(contenido: str, nombre: str) -> str:
    """Un campo de un término del diccionario: «Nombre: texto.» → texto."""
    m = re.search(rf"{nombre}:\s*(.+?)(?:\.\s+[A-ZÁÉÍÓÚ][a-záéíóú ]+:|$)", contenido, re.DOTALL)
    return (m.group(1).strip().rstrip(".") + ".") if m else ""


CONSTRUCTORES_IMAGEN: dict[str, Callable[..., PasoImagen]] = {
    "relacionar_diccionario": lambda rag, herramientas, **parametros: RelacionarDiccionario(rag, **parametros),
    "relacionar_mediciones": lambda rag, herramientas, **parametros: RelacionarMediciones(herramientas, **parametros),
}


def construir_relaciones(piezas: Iterable[Pieza], rag: Any, herramientas: Any) -> tuple[PasoImagen, ...]:
    """Las piezas de `imagen.despues` listas para usar, en el orden de la definición."""
    return tuple(CONSTRUCTORES_IMAGEN[p.nombre](rag, herramientas, **p.parametros) for p in piezas)
