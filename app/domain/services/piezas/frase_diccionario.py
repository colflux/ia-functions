"""Agrega la frase del diccionario de campo cuando el dato consultado cumple una de sus reglas."""
import logging
import re
from typing import Any

from app.domain.services.piezas.diccionario_previo import HERRAMIENTA_DICCIONARIO
from app.domain.services.piezas.dictado import plano
from app.domain.services.piezas.frases import quitar_frases
from app.domain.services.piezas.oferta_excel import pide_excel
from app.domain.services.piezas.turno import PasoSalida, Turno
from app.domain.services.reglas_diccionario import Regla, unidad_normalizada

logger = logging.getLogger("uvicorn.error")

_DEFINICION = re.compile(r"Definición ecológica:\s*(.+?)\.(?:\s|$)", re.DOTALL)  # la primera frase

_NO_SABE_SI_ES_ALTO = re.compile(
    r"\bno (?:tengo|hay|trae\w*|encontre)\b[^.\n]{0,40}\b(?:limites?|rangos?|referencias?)\b[^.\n]{0,80}\b(?:alt|baj|normal)\w*"
    r"|\bno (?:se )?(?:puedo|puede|es posible|se sabe|se)\b[^.\n]{0,40}\bsi\b[^.\n]{0,40}\b(?:alt|baj)[oa]s?\b")


class FraseDiccionario(PasoSalida):
    """Si el dato que devolvió la herramienta cumple una regla del diccionario de campo (p. ej.
    CH4 ≥ 0.0735 µmol/m²/s → «olor a huevo podrido»), agrega la frase al final de la respuesta. La
    regla la evalúa el código y la frase la pone el código: dejarla al modelo hacía que la omitiera
    cuando la respuesta era larga.

    Con `solo_de_un_sitio` la frase sale solo si se consultó un sitio y no se pidió el Excel: con el máximo de
    un municipio entero, «en ese lugar» no era ningún lugar. Con `unidad_legible`, la unidad va escrita para
    leerla y no con el código de la base. Con `explicada`, dice qué tan alto es el valor y qué es lo que se
    puede observar, con el nivel y la definición del diccionario."""

    def __init__(self, reglas=None, solo_de_un_sitio: bool = False, unidad_legible: bool = False,
                 explicada: bool = False) -> None:
        self._reglas = reglas
        self._solo_de_un_sitio = solo_de_un_sitio
        self._unidad_legible = unidad_legible
        self._explicada = explicada

    def al_usar_herramienta(self, turno: Turno, nombre: str, argumentos: dict[str, Any],
                            resultado: dict[str, Any]) -> None:
        # Si la pregunta ya es sobre una expresión del diccionario, esa es la
        # relación que importa: no se añade otra por regla. La pudo buscar el
        # código antes de repartir (hay_terminos) o el modelo.
        ya = turno.hay_terminos or HERRAMIENTA_DICCIONARIO in turno.herramientas_usadas
        if not ya and not turno.frase_diccionario and self._viene_al_caso(turno, argumentos, resultado):
            turno.frase_diccionario = self._anotar(nombre, argumentos, resultado, turno.fuentes)

    def aplicar(self, turno: Turno, respuesta: str) -> str:
        if not turno.frase_diccionario:
            return respuesta
        if not self._explicada:  # solo entonces la frase dice qué tan alto es
            return f"{respuesta}\n\n{turno.frase_diccionario}"
        # Decía «no puedo decir si es alto» y la frase, enseguida, «es un nivel alto».
        sin_duda = quitar_frases(respuesta, lambda f: bool(_NO_SABE_SI_ES_ALTO.search(plano(f)))) or respuesta
        return f"{sin_duda}\n\n{turno.frase_diccionario}"

    def _viene_al_caso(self, turno: Turno, argumentos: dict[str, Any], resultado: dict[str, Any]) -> bool:
        if not self._solo_de_un_sitio:
            return True
        sitio = str(argumentos.get("sitio") or "").strip()
        # «428,429» es un lugar entero (todo_el_lugar), que puede tener puntos a kilómetros, y «guatavita» en `sitio`,
        # un municipio: la herramienta lo consulta completo.
        varios = "," in sitio or len(resultado.get("sitios") or []) > 1
        return bool(sitio) and not varios and not (turno.acepta_excel or pide_excel(turno.texto))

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
        if self._unidad_legible:
            unidad = unidad_normalizada(unidad) or unidad
            que = "el valor más alto" if nombre == "consultar_mediciones" else que
        termino = re.sub(r"\s*/.*$", "", regla.termino).strip("“”\" ")
        if self._explicada:
            return _explicar(regla, gas, que, f"{valor:g} {unidad}", termino)
        return (f"Según el diccionario de campo, con {que} ({valor:g} {unidad}) es posible observar "
                f"«{termino}» en ese lugar.")


def _explicar(regla: Regla, gas: str, que: str, dato: str, termino: str) -> str:
    definicion = _DEFINICION.search(regla.contenido)
    es = f": {definicion[1][0].lower()}{definicion[1][1:]}" if definicion else ""
    return (f"Según el diccionario de campo, {que} ({dato}) es un nivel {regla.nivel.lower()} de {gas}. Con un nivel así "
            f"es posible observar «{termino}» en ese lugar{es}.")
