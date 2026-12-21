"""La oferta de descargar los datos en Excel, y cómo se reconoce que la persona lo pide."""
import re
import unicodedata
from typing import Any

from app.domain.arquitectura.catalogo import HERRAMIENTAS_EXPORTABLES
from app.domain.services.piezas.turno import PasoSalida, Turno

OFERTA_EXCEL = "¿Quieres descargar estos datos en Excel o agregar otros (otro gas, otras fechas u otros sitios)?"
AVISO_EXCEL = ("\n\n(La persona acepta la oferta del Excel: vuelve a llamar a las herramientas de los "
               "datos de tu respuesta anterior con exportar=true.)")
_AFIRMA = {"si", "dale", "ok", "okay", "claro", "bueno", "listo", "porfa", "va", "vale", "excel", "quiero", "hagale"}


def acepta_excel(texto: str, historial: list) -> bool:
    """Respuesta corta y afirmativa justo después de que el chat ofreció el Excel."""
    def campo(m, nombre):
        return (m.get(nombre) if isinstance(m, dict) else getattr(m, nombre, None)) or ""
    previo = next((m for m in reversed(historial or []) if campo(m, "role") == "assistant" and campo(m, "text")), None)
    if previo is None or OFERTA_EXCEL not in campo(previo, "text"):
        return False
    plano = unicodedata.normalize("NFKD", texto.lower()).encode("ascii", "ignore").decode()
    palabras = re.findall(r"[a-z]+", plano)
    if not palabras or len(palabras) > 6 or palabras[0] == "no":
        return False
    return bool(_AFIRMA.intersection(palabras)) or any(p.startswith(("descarg", "baj", "export")) for p in palabras)


def pide_excel(texto: str) -> bool:
    return bool(re.search(r"excel|xlsx|exporta", texto.lower()))


def _sin_ofertas_excel(texto: str) -> str:
    """Quita las frases que mencionan Excel (el modelo lo ofrecía donde no había datos)."""
    if "excel" not in texto.lower():
        return texto
    lineas = []
    for linea in texto.splitlines():  # línea por línea, para conservar los párrafos
        frases = re.split(r"(?<=[.?!])\s+", linea)
        lineas.append(" ".join(f for f in frases if "excel" not in f.lower()))
    limpio = re.sub(r"\n{3,}", "\n\n", "\n".join(lineas)).strip()
    return limpio or texto


class OfertaExcel(PasoSalida):
    """La oferta la pone el código, no el modelo: se quitan las frases del modelo que lo mencionan y
    se agrega la oferta solo si una herramienta exportable trajo datos. Dejarla al modelo hacía que
    ofreciera el Excel también tras una definición del diccionario o una lista de sitios."""

    def al_usar_herramienta(self, turno: Turno, nombre: str, argumentos: dict[str, Any],
                            resultado: dict[str, Any]) -> None:
        if nombre in HERRAMIENTAS_EXPORTABLES and not (resultado.get("sin_datos") or resultado.get("error")):
            turno.hubo_datos = True

    def aplicar(self, turno: Turno, respuesta: str) -> str:
        if turno.hojas_excel:  # ya lo pidió: el botón de descarga va con la respuesta
            return respuesta
        respuesta = _sin_ofertas_excel(respuesta)
        return f"{respuesta}\n\n{OFERTA_EXCEL}" if turno.hubo_datos else respuesta
