"""Quitar de una respuesta las frases que no deben llegar a la persona."""
import re
from collections.abc import Callable


def quitar_frases(texto: str, sobra: Callable[[str], bool]) -> str:
    """El texto sin las frases que `sobra` señala; vacío si eran todas."""
    lineas = []
    for linea in texto.splitlines():  # línea por línea, para conservar los párrafos
        frases = re.split(r"(?<=[.?!])\s+", linea)
        lineas.append(" ".join(f for f in frases if not sobra(f)))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lineas)).strip()
