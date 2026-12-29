"""Cambia por palabras de todos los días las técnicas sobre la falta de oxígeno, que trae el diccionario de campo o
agrega el modelo.

El modelo copiaba «condiciones fuertemente reductoras», o decía que «el ambiente es anóxico», sin explicarlo, aunque se
le pide no hacerlo. Solo cambian expresiones que tienen un equivalente exacto; las cifras y las reglas no se tocan. Si
la persona pregunta por una de esas palabras no se cambia nada: la respuesta tiene que nombrarla."""
import re

from app.domain.services.piezas.dictado import plano
from app.domain.services.piezas.turno import PasoSalida, Turno

_PREGUNTADA = re.compile(r"\b(?:reductor|anaerob|anoxi|hipoxi)")
# Con el paréntesis que la explica, si lo trae: «(poco oxígeno)» quedaría repetido.
_EXPLICADA = r"(?:\s*\([^()\n]*ox[ií]geno[^()\n]*\))?"
_MUY = r"(?:(?:muy|fuertemente|altamente|totalmente|completamente)\s)?"
_SIN_OXIGENO = rf"{_MUY}(?:reductor(?:es|as?)?|anaer[oó]bic[oa]s?|anaerobi[oa]s?|an[oó]xic[oa]s?|hip[oó]xic[oa]s?)\b{_EXPLICADA}"
_LUGAR = r"(?:ambientes?|suelos?|zonas?|medios?|aguas?|sitios?|lugar(?:es)?|capas?|sedimentos?)"
_CAMBIOS = tuple((re.compile(patron, re.IGNORECASE), sencilla) for patron, sencilla in (
    (rf"\b(?:en|bajo)\scondiciones\s{_SIN_OXIGENO}", "con muy poco oxígeno"),
    (rf"\bcondiciones\s{_SIN_OXIGENO}", "muy poco oxígeno en el suelo o en el agua"),
    (rf"\b(descomposici[oó]n|digesti[oó]n|respiraci[oó]n)\s{_SIN_OXIGENO}", r"\1 sin oxígeno"),
    (rf"\b({_LUGAR})\s{_SIN_OXIGENO}", r"\1 con muy poco oxígeno"),
    (rf"\b(?:es|est[aá])\s{_SIN_OXIGENO}", "tiene muy poco oxígeno"),
    (rf"\b(?:son|est[aá]n)\s{_SIN_OXIGENO}", "tienen muy poco oxígeno"),
    (rf"\b(?:anoxia|hipoxia|anaerobiosis)\b{_EXPLICADA}", "falta de oxígeno"),
))


class PalabrasSencillas(PasoSalida):
    def aplicar(self, turno: Turno, respuesta: str) -> str:
        if _PREGUNTADA.search(plano(turno.texto)):
            return respuesta
        for tecnica, sencilla in _CAMBIOS:
            respuesta = tecnica.sub(sencilla, respuesta)
        return respuesta
