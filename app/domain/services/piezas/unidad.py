"""Si la persona dijo completa la unidad de lo que midió: por área y por tiempo.

La herramienta de registro completa sola «nmol» como «nmol/m²/s». Aquí se mira lo que escribió la persona,
no lo que mandó el modelo, que también la completa por su cuenta."""
import re
from collections.abc import Iterable

from app.domain.services.piezas.dictado import plano

_AREA = r"(?<![a-z])m(?:ts?|etros?)?\s*\^?\s*-?\s*(?:2(?!\d)|cuadrados?)"
_EXPONENTE = r"(?:\s*\^?\s*-?1)?(?![a-z0-9])"
_SEGUNDO, _HORA = rf"s(?:eg(?:s|undos?)?)?{_EXPONENTE}", rf"h(?:rs?|oras?)?{_EXPONENTE}"
_ENTRE = r"[\s/.*_()^-]*(?:(?:por|y|x|de|cada|co2|ch4|n2o|c)\b[\s/.*_()^-]*)*"
# Cada unidad que se puede registrar y su tiempo: umol/m²/h no es umol/m²/s.
_BASES = {
    "nmol": (r"(?:n|nano)\s?mol(?:es)?(?![a-z])", _SEGUNDO),
    "umol": (r"(?:u|micro)\s?mol(?:es)?(?![a-z])", _SEGUNDO),
    "g": (r"g(?:rs?|ramos?)?(?=c\b|co2|ch4|n2o|[^a-z]|$)", _HORA),
    "otra": (r"(?:(?:m|mili|p|pico|k|kilo)?mol(?:es)?|[mku]g|(?:mili|micro|kilo)gramos?|pp[mb])(?![a-z])",
             rf"(?:{_SEGUNDO}|{_HORA})"),
}
_BASES = {nombre: (rf"(?<![a-z]){base}", tiempo) for nombre, (base, tiempo) in _BASES.items()}
_CADENAS = {n: re.compile(rf"{b}(?:{_ENTRE}(?:{_AREA}|{_SEGUNDO}|{_HORA}))*") for n, (b, _) in _BASES.items()}
_COMPLETAS = {n: re.compile(rf"{b}{_ENTRE}(?:{_AREA}{_ENTRE}{t}|{t}{_ENTRE}{_AREA})")
              for n, (b, t) in _BASES.items() if n != "otra"}
_POR_AREA = re.compile(_AREA)
_POR_TIEMPO = {n: re.compile(rf"(?:^\W*|\bpor\s+(?:cada\s+)?|\bcada\s+|{_AREA}{_ENTRE}|{b}{_ENTRE}){t}")
               for n, (b, t) in _BASES.items()}
# Lo que se parece a una parte de la unidad y no lo es: «viento de 5 m/s», «una parcela de 4 m2».
_OTRA_COSA = re.compile(rf"\d\s*(?:k?m|metros|kilometros)\s*(?:/|por)\s*(?:{_SEGUNDO}|{_HORA})"
                        rf"|(?<![a-z\d.,-])\d+(?:[.,]\d+)?\s*{_AREA}")


def dijo_la_unidad(unidad: str, textos: Iterable[str]) -> bool:
    """Si entre todos esos mensajes la persona dijo esa unidad con su área y su tiempo. Puede haberlos
    dicho en mensajes distintos («25 nmol» y después «por metro cuadrado por segundo»)."""
    base = _base(unidad)
    if base is None:
        return True  # no es una de las que se registran: la herramienta la rechaza sola
    textos = [_OTRA_COSA.sub(" ", _legible(t)) for t in textos]
    dichas = {n for n, cadena in _CADENAS.items() if any(cadena.search(t) for t in textos)}
    if dichas and base not in dichas:
        return False
    for otra in dichas - {base}:  # el área y el tiempo de otra medición no son de esta
        textos = [_CADENAS[otra].sub(" ", t) for t in textos]
    return any(_POR_AREA.search(t) for t in textos) and any(_POR_TIEMPO[base].search(t) for t in textos)


def base_dicha(unidad: str, textos: Iterable[str]) -> str | None:
    """Lo que la persona sí dijo de esa unidad («nmol»), aunque le falten el área y el tiempo; None si no la dijo."""
    base = _base(unidad)
    if base is None or not any(_CADENAS[base].search(_legible(t)) for t in textos):
        return None
    return {"umol": "µmol"}.get(base, base)


def unica_completa(texto: str) -> str | None:
    """La unidad completa que nombra el texto; None si no nombra ninguna o nombra varias."""
    texto = _legible(texto)
    completas = [m.group() for patron in _COMPLETAS.values() if (m := patron.search(texto))]
    return completas[0] if len(completas) == 1 else None


def _legible(texto: str) -> str:
    """Los espacios seguidos quedan en uno: con miles, los patrones de arriba tardarían minutos."""
    return " ".join(plano(re.sub("[·⋅•×]", " ", texto)).split())  # «nmol·m⁻²·s⁻¹»


def _base(unidad: str) -> str | None:
    texto = _legible(str(unidad)).replace(" ", "")
    if "nmol" in texto or "nanomol" in texto:
        return "nmol"
    if "umol" in texto or "micromol" in texto:
        return "umol"
    return "g" if re.match(r"g(?:_|/|m|r|$|-|\.|c)", texto) else None
