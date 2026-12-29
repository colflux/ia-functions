"""«Las 10 mediciones más recientes son, por ejemplo, …» con cuatro valores: dice «algunas de las».

El modelo repite cuántas filas recibió aunque escriba menos, y la persona busca las que faltan. Vale para cualquier
cantidad y cualquier cosa que se liste (mediciones, valores, sitios). Y si anuncia una lista que no viene («aquí se
listan los 10 con más mediciones»), esa frase se quita, salvo que traiga una medida. No se toca un resumen de todas, como «las 10 más
recientes van de -6,4 a 7,46»."""
import re

from app.domain.services.piezas.turno import PasoSalida, Turno

_CUANTOS = {"dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7, "ocho": 8, "nueve": 9, "diez": 10}
_LAS_N = re.compile(rf"\b(?P<art>las|los)\s(?P<n>\d{{1,2}}|{'|'.join(_CUANTOS)})\s(?=[^.:;\n]{{0,40}}?"
                    r"\b(?:recientes|altos|altas|bajos|bajas|mayores|menores|grandes)\b)", re.IGNORECASE)
_EJEMPLO = re.compile(r"\bpor ejemplo\b|\(ejemplos?\)|\bcomo\s*[:,]?\s*[-‑–−]?\d", re.IGNORECASE)
_ANUNCIA = re.compile(
    r"\b(?:aqu[ií]|a continuaci[oó]n|abajo|en (?:la|esta) respuesta)\b[^.\n]*\b(?:list|muestr|present|aparec|est[aá]n|tienes|van)\w*"
    r"|\b(?:list|muestr|present|aparec)\w*\b[^.\n]*\b(?:aqu[ií]|a continuaci[oó]n|abajo|en (?:la|esta) respuesta)\b"
    r"|\bse (?:muestran?|listan?|presentan?)\b[^.\n]*\b(?:una muestra|\d+|recientes)\b"
    r"|\b(?:las|los) (?:\d+|dos|tres|cuatro|cinco|diez)\b[^.\n]*\baparecen\b", re.IGNORECASE)
_MEDIDA = re.compile(r"\d[\d.,]*\s*(?:[µμu]?mol|nmol|mg\b|g[/ ]|°|%)")
_ITEM = re.compile(r"\s*(?:[-•*–]|\d+[.)])\s")


class CuantasMuestra(PasoSalida):
    def aplicar(self, turno: Turno, respuesta: str) -> str:
        lineas = respuesta.splitlines()
        for i, linea in enumerate(lineas):
            if not _LAS_N.search(linea):
                continue
            frases = re.split(r"(?<=[.?!])\s+", linea)
            for j, frase in enumerate(frases):
                dicha = _LAS_N.search(frase)
                if not dicha:
                    continue
                n = _CUANTOS.get(dicha["n"].lower()) or int(dicha["n"])
                presenta = j == len(frases) - 1 and frase.rstrip().endswith(":")
                if _EJEMPLO.search(frase, dicha.end()) or (presenta and 0 < _items(lineas[i + 1:]) < n):
                    frases[j] = frase[:dicha.start()] + _algunas(dicha["art"]) + " " + frase[dicha.end():]
            lineas[i] = " ".join(frases)
        return _sin_listas_ausentes(lineas) or respuesta


def _sin_listas_ausentes(lineas: list[str]) -> str:
    quedan = []
    for i, linea in enumerate(lineas):
        if _ANUNCIA.search(linea) and not _ITEM.match(linea) and not _items(lineas[i + 1:]):
            frases = re.split(r"(?<=[.?!])\s+", linea)
            # Con dos puntos y algo después, la lista va en la misma frase.
            linea = " ".join(f for f in frases if not _ANUNCIA.search(f) or _MEDIDA.search(f) or re.search(r":\s*\S", f))
            if not linea:
                continue
        quedan.append(linea)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(quedan)).strip()


def _items(lineas: list[str]) -> int:
    """Cuántas líneas de lista siguen; las vacías no la cortan."""
    cuantos = 0
    for linea in lineas:
        if _ITEM.match(linea):
            cuantos += 1
        elif linea.strip():
            break
    return cuantos


def _algunas(articulo: str) -> str:
    dicho = "algunas de las" if articulo.lower() == "las" else "algunos de los"
    return dicho.capitalize() if articulo[0].isupper() else dicho
