"""Una frase que ya se dijo no se dice otra vez.

Va de última en `salida`: también cuenta lo que agrega el código (el aviso de la sesión, la nota del diccionario).
Solo quita frases iguales, sin mirar mayúsculas, tildes ni signos: una con otra cifra u otra palabra puede traer un
dato distinto, y se queda."""
import re

from app.domain.services.piezas.dictado import plano
from app.domain.services.piezas.frases import quitar_frases
from app.domain.services.piezas.turno import PasoSalida, Turno

# En una lista cada línea es un dato: dos mediciones pueden tener la misma fecha y el mismo valor.
_DE_LISTA = re.compile(r"\s*(?:[-•*–]|\d+[.)])\s")
_MIN_PALABRAS = 4  # «No hay datos.» puede ir bajo dos lugares distintos


class SinRepetir(PasoSalida):
    def aplicar(self, turno: Turno, respuesta: str) -> str:
        dichas: set[tuple[str, ...]] = set()

        def repetida(frase: str) -> bool:
            # Con el punto y el signo: «-3.5» no es «35» ni «3.5».
            clave = tuple(re.findall(r"-?\d+(?:[.,]\d+)*|[a-z]+", plano(frase)))
            if len(clave) < _MIN_PALABRAS or _DE_LISTA.match(frase):
                return False
            if clave in dichas:
                return True
            dichas.add(clave)
            return False

        limpia = quitar_frases(respuesta, repetida)
        # quitar_frases también acomoda los espacios: si no sobraba nada, sale tal cual.
        return respuesta if limpia == quitar_frases(respuesta, lambda _: False) else limpia
