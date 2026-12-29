"""Pone el dato antes que la definición del gas o del flujo, cuando nadie preguntó qué son.

A «promedio de CO2 en Cundinamarca» contestaba «El CO2 es el gas que… En Cundinamarca, el promedio es…». La
definición ayuda, pero después: no se quita ni se cambia ninguna palabra, solo el orden de las frases."""
import re

from app.domain.services.piezas.dictado import plano
from app.domain.services.piezas.turno import PasoSalida, Turno

_PIDE_EXPLICACION = re.compile(r"\b(?:que|k|q) (?:es|son|significa\w*|quiere\w* decir|diferencia\w*)\b|\bsignific\w+|\bexpli\w+"
                               r"|\bdefin\w+|\bdiferencia\w*|\b(?:por ?que|para que)\b"
                               r"|\bcomo (?:se|es|son|funciona\w*|afecta\w*|influye\w*|cambia\w*)\b")
_TEMA = r"(?:(?:co2|ch4|metano) de flujo|flujos?(?: de (?:co2|ch4|n2o|metano|gas(?:es)?))?|co2|ch4|n2o|metano|(?:dioxido|monoxido|oxido) \w+(?: de carbono)?)"
_DEFINICION = re.compile(rf"\W*(?:el|la|los|las|un)?\s*{_TEMA}\s*(?:\([^)]*\)\s*)?"
                         r"(?::|,? (?:es|son|significa|indica|mide|quiere decir)\b)")
_FORMULAS = re.compile(r"\b(?:co2|ch4|n2o|m2)\b")
_DATO = re.compile(r"\d|\b(?:dos|tres|cuatro)\b|\bno (?:hay|tiene|tengo|encontre|se encontr\w+)\b")
# Una frase que se apoya en la anterior no puede quedar de primera.
_DEPENDE = re.compile(r"\W*(?:est[eao]s?|es[eao]s?|su|sus|se|pero|asi|tambien|ademas|por eso|aqui|alli|ahi|ambos|ambas|cuando|si"
                      r"|estos|un valor|el valor es|los valores son|entre)\b")
_MAX_DEFINICIONES = 2


class PrimeroElDato(PasoSalida):
    def aplicar(self, turno: Turno, respuesta: str) -> str:
        if _PIDE_EXPLICACION.search(plano(turno.texto)):
            return respuesta
        trozos = re.split(r"((?<=[.?!])\s+)", respuesta)  # frases en los pares, lo que las separa en los impares
        frases = trozos[::2]
        cuantas = 0
        while cuantas < len(frases) and cuantas <= _MAX_DEFINICIONES and _es_definicion(frases[cuantas]):
            cuantas += 1
        if not 0 < cuantas <= _MAX_DEFINICIONES or cuantas == len(frases):
            return respuesta
        dato = plano(frases[cuantas])
        if not _DATO.search(_FORMULAS.sub(" ", dato)) or _DEPENDE.match(dato) or re.match(r"\s*(?:[-•]|\d+[.)])", frases[cuantas]) \
                or dato.rstrip().endswith(":"):
            return respuesta
        frases = [frases[cuantas], *frases[:cuantas], *frases[cuantas + 1:]]
        trozos[::2] = frases
        return "".join(trozos)


def _es_definicion(frase: str) -> bool:
    llana = plano(frase)
    return bool(_DEFINICION.match(llana)) and not re.search(r"\d", _FORMULAS.sub(" ", llana))
