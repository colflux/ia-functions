"""Dice que unos datos son de todo un proyecto cuando se preguntó por un lugar y la consulta no los separa.

El clima no se puede filtrar por municipio. La herramienta lo avisa, y a «¿qué temperatura hay en Cundinamarca?»
contestaba «en Cundinamarca hay 4.959 registros», como si fuera el dato de allí."""
import re
from typing import Any

from app.domain.services.piezas.dictado import plano
from app.domain.services.piezas.turno import PasoSalida, Turno

HERRAMIENTA_CAMPO = "consultar_datos_campo"
_YA_LO_DICE = re.compile(r"\btodo el proyecto\b|\bno\b[^.\n]*\b(?:separ|filtr)\w*|\bno (?:son )?(?:solo|exclusiv\w*) de\b")


class DecirQueEsDelProyecto(PasoSalida):
    def al_usar_herramienta(self, turno: Turno, nombre: str, argumentos: dict[str, Any],
                            resultado: dict[str, Any]) -> None:
        # La última consulta con datos es la que cuenta: si después miró un sitio, el dato sí es de allí.
        if nombre == HERRAMIENTA_CAMPO and resultado.get("total"):
            turno.de_todo_el_proyecto = resultado.get("alcance")

    def aplicar(self, turno: Turno, respuesta: str) -> str:
        alcance = turno.de_todo_el_proyecto
        if not alcance or not re.search(r"\d", respuesta) or _YA_LO_DICE.search(plano(respuesta)):
            return respuesta
        return f"{respuesta}\n\n{alcance}"
