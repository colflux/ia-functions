"""Dice en qué vereda están los sitios de un municipio, si es una sola y la respuesta no la nombra.

`listar_sitios` ya se lo entrega al modelo con un «dilo», y a veces contestaba solo «hay 76 sitios»."""
import re
from typing import Any

from app.domain.arquitectura.catalogo import HERRAMIENTA_SITIOS
from app.domain.services.piezas.dictado import plano
from app.domain.services.piezas.turno import PasoSalida, Turno

_PREGUNTA_POR_SITIOS = re.compile(r"\bsitios?\b|\bpuntos?\b|\blugares\b")


class DecirVereda(PasoSalida):
    def al_usar_herramienta(self, turno: Turno, nombre: str, argumentos: dict[str, Any],
                            resultado: dict[str, Any]) -> None:
        if nombre == HERRAMIENTA_SITIOS and argumentos.get("municipio"):
            turno.vereda_comun = resultado.get("vereda_comun")

    def aplicar(self, turno: Turno, respuesta: str) -> str:
        vereda = turno.vereda_comun
        if not vereda or not _PREGUNTA_POR_SITIOS.search(plano(turno.texto)) or plano(vereda) in plano(respuesta):
            return respuesta
        return f"{respuesta}\n\nTodos están en la vereda {vereda.title()}."
