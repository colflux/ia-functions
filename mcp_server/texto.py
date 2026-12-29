"""Normalización de texto para comparar nombres escritos por personas."""

import re
import unicodedata

# Lo que puede ir antes del número de un sitio («el sitio», «sitio n°», «id»…) y después («(vereda, municipio)»).
# La pieza lugar_consultado de la app repite esta regla: son paquetes separados y una prueba las compara.
ANTES_DEL_NUMERO = r"(?:(?:el\s+)?sitio\s*)?(?:(?:n[uú]mero|nro\.?|n\.?\s*[°º]|no\.|#|id)\s*)?"
DESPUES_DEL_NUMERO = r"(?:\s*\(.*\))?"
_NUMERO_DICHO = re.compile(ANTES_DEL_NUMERO + r"([^()]*)(?:\(.*\))?", re.IGNORECASE)
_MAX_NUMERO_DICHO = 200  # ningún número de sitio dicho es más largo


# «IDEAM_Humedales_Flujos_PNN Chingaza_lagunaseca_10»: el parque y el nombre que usa la gente.
_CODIGO = re.compile(r"^.*PNN[ _](?P<parque>[^_]+)_(?P<nombre>.+)$")
_NUMERAL = re.compile(r"[ _]+P?[\d.]+\s*$")


def nombre_y_parque(nombre: str) -> tuple[str, str]:
    """El nombre de un sitio sin el código ni el número del registro, y su parque («» si no lo trae)."""
    codigo = _CODIGO.match(nombre)
    corto = codigo["nombre"] if codigo else nombre
    return _NUMERAL.sub("", corto).strip() or corto, codigo["parque"].strip() if codigo else ""


def normalizar(texto) -> str:
    """Minúsculas, sin tildes, sin espacios ni signos.

    Los sitios se llaman SanAntonioParamos o ChocolatalBInt, pero nadie los
    escribe así. Normalizando ambos lados, san antonio paramos encuentra
    SanAntonioParamos."""
    base = unicodedata.normalize("NFKD", str(texto or "").lower())
    return "".join(c for c in base if c.isalnum())


_UNIDADES = {p: n for n, p in enumerate(
    "uno dos tres cuatro cinco seis siete ocho nueve".split(), 1)}
_HASTA_29 = {**_UNIDADES, **{p: n for n, p in enumerate(
    ("diez once doce trece catorce quince dieciseis diecisiete dieciocho diecinueve veinte "
     "veintiuno veintidos veintitres veinticuatro veinticinco veintiseis veintisiete "
     "veintiocho veintinueve").split(), 10)}}
_DECENAS = {p: n * 10 for n, p in enumerate(
    "treinta cuarenta cincuenta sesenta setenta ochenta noventa".split(), 3)}
_CENTENAS = {p: n * 100 for n, p in enumerate(
    ("ciento doscientos trescientos cuatrocientos quinientos seiscientos setecientos "
     "ochocientos novecientos").split(), 1)}


def _hasta_999(palabras: list[str]) -> int | None:
    if palabras == ["cien"]:
        return 100
    centenas = 0
    if palabras and palabras[0] in _CENTENAS:
        centenas, palabras = _CENTENAS[palabras[0]], palabras[1:]
        if not palabras:
            return centenas if centenas > 100 else None  # «ciento» solo no es un número
    if len(palabras) == 1:
        resto = _HASTA_29.get(palabras[0], _DECENAS.get(palabras[0]))
    elif len(palabras) == 3 and palabras[0] in _DECENAS and palabras[1] == "y" and palabras[2] in _UNIDADES:
        resto = _DECENAS[palabras[0]] + _UNIDADES[palabras[2]]
    else:
        resto = None
    return None if resto is None else centenas + resto


def _numero(palabras: list[str]) -> int | None:
    """De cero a 999999; None si las palabras no forman exactamente un número."""
    if palabras == ["cero"]:
        return 0
    if "mil" not in palabras:
        return _hasta_999(palabras)
    corte = palabras.index("mil")
    antes, despues = palabras[:corte], palabras[corte + 1:]
    miles = 1
    if antes:
        # Delante de «mil», «uno» se acorta: «veintiún mil», «treinta y un mil».
        antes[-1] = {"un": "uno", "veintiun": "veintiuno"}.get(antes[-1], antes[-1])
        miles = _hasta_999(antes)
        if miles == 1:  # no se dice «un mil»
            return None
    resto = _hasta_999(despues) if despues else 0
    return None if miles is None or resto is None else miles * 1000 + resto


def en_cifras(sitio):
    """El sitio dicho en palabras, en cifras: «sitio ciento cinco» → «105».

    Solo si, quitando lo que se dice antes y después de un número, todo lo demás es un número. Cualquier
    otra cosa («Tres Esquinas», «sitio 105») vuelve tal cual."""
    # Con los espacios juntados, la expresión no se demora repartiéndolos entre sus partes.
    texto = " ".join(unicodedata.normalize("NFC", str(sitio or "")).split())
    dicho = _NUMERO_DICHO.fullmatch(texto) if len(texto) <= _MAX_NUMERO_DICHO else None
    numero = _numero([normalizar(p) for p in dicho.group(1).split()]) if dicho else None
    return sitio if numero is None else str(numero)
