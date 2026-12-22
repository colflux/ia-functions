"""Agrega la frase del diccionario de campo cuando el dato consultado cumple una de sus reglas."""
import logging
import re
from typing import Any

from app.domain.services.piezas.diccionario_previo import HERRAMIENTA_DICCIONARIO
from app.domain.services.piezas.turno import PasoSalida, Turno

logger = logging.getLogger("uvicorn.error")


class FraseDiccionario(PasoSalida):
    """Si el dato que devolvió la herramienta cumple una regla del diccionario de campo (p. ej.
    CH4 ≥ 0.0735 µmol/m²/s → «olor a huevo podrido»), agrega la frase al final de la respuesta. La
    regla la evalúa el código y la frase la pone el código: dejarla al modelo hacía que la omitiera
    cuando la respuesta era larga."""

    def __init__(self, reglas=None) -> None:
        self._reglas = reglas

    def al_usar_herramienta(self, turno: Turno, nombre: str, argumentos: dict[str, Any],
                            resultado: dict[str, Any]) -> None:
        # Si la pregunta ya es sobre una expresión del diccionario, esa es la
        # relación que importa: no se añade otra por regla. La pudo buscar el
        # código antes de repartir (hay_terminos) o el modelo.
        ya = turno.hay_terminos or HERRAMIENTA_DICCIONARIO in turno.herramientas_usadas
        if not ya and not turno.frase_diccionario:
            turno.frase_diccionario = self._anotar(nombre, argumentos, resultado, turno.fuentes)

    def aplicar(self, turno: Turno, respuesta: str) -> str:
        return f"{respuesta}\n\n{turno.frase_diccionario}" if turno.frase_diccionario else respuesta

    def _anotar(self, nombre: str, argumentos: dict, resultado: dict, fuentes: list[dict]) -> str | None:
        if self._reglas is None or not isinstance(resultado, dict):
            return None
        try:
            if nombre == "consultar_ultima_medicion" and (argumentos.get("categoria") or "flujos") == "flujos":
                gas = str(argumentos.get("variable") or "")
                ultima = resultado.get("ultima") or {}
                candidatos = [(ultima.get("valor"), ultima.get("unidad"), "la última medición")]
            elif nombre == "consultar_mediciones":
                gas = str(argumentos.get("gas") or "CO2")
                candidatos = [(m.get("valor"), unidad, f"el valor más alto en {unidad}")
                              for unidad, m in (resultado.get("mayor_por_unidad") or {}).items()]
            else:
                return None
            for valor, unidad, que in candidatos:
                regla = self._reglas.evaluar(gas, unidad, valor)
                if regla:
                    break
            else:
                return None
        except Exception:
            logger.exception("REGLAS no se pudo evaluar el resultado de %s", nombre)
            return None
        logger.info("REGLAS %s %s %s cumple «%s»", gas, valor, unidad, regla.termino)
        resultado["diccionario_de_campo"] = (f"Con {que} se cumple la regla del término «{regla.termino}». "
                                             "El chat agrega esa frase al final: no la repitas.")
        fuentes.append({"source": regla.fuente, "content": regla.contenido, "score": 1.0})
        termino = re.sub(r"\s*/.*$", "", regla.termino).strip("“”\" ")
        return (f"Según el diccionario de campo, con {que} ({valor:g} {unidad}) es posible observar "
                f"«{termino}» en ese lugar.")
