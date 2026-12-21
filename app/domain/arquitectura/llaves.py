"""Detecta valores con aspecto de llave de proveedor.

El repositorio es público y las llaves van solo en el .env. Ante la duda se
rechaza: un valor que solo parece una llave se puede escribir de otra forma; una
llave publicada hay que darla por perdida. Quien arme un mensaje de error debe
pasar los valores por `visible`, para no copiar la llave en los registros.
"""
import re

OCULTO = "(valor oculto: tiene aspecto de llave)"

_CONOCIDAS = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"(?:sk|csk|pk|rk|xai|hf|gsk|tgp|r8|ghp|gho|ghs|ghu|github_pat|glpat|xox[a-z])[-_][A-Za-z0-9_-]{8,}"
    r"|AIza[A-Za-z0-9_-]{12,}"          # Google
    r"|AQ\.[A-Za-z0-9_-]{12,}"
    r"|(?:AKIA|ASIA)[A-Z0-9]{12,}"      # AWS
    r"|eyJ[A-Za-z0-9_-]{12,}"           # JWT
    r"|\d{8,10}:[A-Za-z0-9_-]{30,}"     # bot de Telegram
    r"|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
    r")"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY"
    r"|\bBearer\s+[A-Za-z0-9._-]{12,}"
)
# Tramos sin guiones: los nombres de modelo los llevan y se parten antes de este largo.
_TRAMO = re.compile(r"[A-Za-z0-9]{24,}")
_TRAMO_MIXTO = re.compile(r"[A-Za-z0-9+/_=]{32,}")


def parece_llave(texto: str) -> bool:
    if _CONOCIDAS.search(texto):
        return True
    if any(re.search(r"\d", t) and re.search(r"[A-Za-z]", t) for t in _TRAMO.findall(texto)):
        return True
    return any(re.search(r"\d", t) and re.search(r"[a-z]", t) and re.search(r"[A-Z]", t)
               for t in _TRAMO_MIXTO.findall(texto))


def visible(valor: object, largo: int = 80) -> str:
    """El valor entre comillas para un mensaje de error, recortado; oculto si parece una
    llave. Se comprueba entero antes de recortar: un pedazo ya no se reconocería."""
    texto = "vacío" if valor is None else str(valor)
    if parece_llave(texto):
        return OCULTO
    texto = " ".join(texto.split())
    return f"«{texto if len(texto) <= largo else texto[:largo] + '…'}»"
