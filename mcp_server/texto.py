"""Normalización de texto para comparar nombres escritos por personas."""

import unicodedata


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

    Solo si todo el texto es un número, con o sin «sitio» o «número» delante.
    Cualquier otra cosa («Tres Esquinas», «sitio 105») vuelve tal cual."""
    palabras = [normalizar(p) for p in str(sitio or "").split()]
    for delante in ("sitio", "numero"):
        if palabras[:1] == [delante]:
            palabras = palabras[1:]
    numero = _numero(palabras)
    return sitio if numero is None else str(numero)
