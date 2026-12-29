"""No deja decir que unas mediciones son de torre o de cámara si la herramienta no lo sabe.

`consultar_mediciones` avisa que sus datos no traen el método («no lo supongas»), y a «¿hay mediciones de alguna
torre?» contestaba que sí, con el total de las mediciones de CO₂. Aquí esa frase se cambia por lo que sí se sabe."""
import re
from typing import Any

from app.domain.services.piezas.dictado import plano
from app.domain.services.piezas.turno import PasoSalida, Turno

NO_SE_SABE = "En la plataforma hay mediciones de gases, pero sus datos no dicen si se tomaron con torre o con cámara."
_METODO = re.compile(r"\b(?:torres?|camaras?|covarianza|eddy)\b")
_DATOS = re.compile(r"\b(?:medicion(?:es)?|registros?|datos|valores)\b")
# Una frase sobre lo que hay aquí, con el verbo que sea. Explicar qué es una torre, o contar qué dice la wiki de ellas, no
# afirma que haya mediciones.
_DE_AQUI = re.compile(r"\b(?:plataforma|colflux|base de datos|sitios?|registrad[oa]s|disponibles?|\d{2,})\b")
_EXPLICA = re.compile(r"\b(?:torres?|camaras?|covarianza|eddy)\b[^.]{0,60}\b(?:es|son) una?s?\b"
                      r"|\b(?:wiki|guias?|documentos?|documentacion|estandar|manual(?:es)?)\b")
_FOTO = re.compile(r"\b(?:fotos?|imagen(?:es)?)\b")
_NIEGA = re.compile(r"\b(?:no|ni|tampoco|sin)\b")


class SinSuponerMetodo(PasoSalida):
    def al_usar_herramienta(self, turno: Turno, nombre: str, argumentos: dict[str, Any],
                            resultado: dict[str, Any]) -> None:
        if resultado.get("metodo"):  # solo lo trae la que no lo sabe
            turno.metodo_sin_dato = True

    def aplicar(self, turno: Turno, respuesta: str) -> str:
        if not turno.metodo_sin_dato or not _pregunta_por_el_metodo(turno.texto):
            return respuesta
        dicho, lineas = False, []
        for linea in respuesta.splitlines():
            frases = []
            for frase in re.split(r"(?<=[.?!])\s+", linea):
                sencilla = plano(frase)
                habla = (all(p.search(sencilla) for p in (_METODO, _DATOS, _DE_AQUI))
                         and not _EXPLICA.search(re.sub(r"\([^)]*\)", " ", sencilla)))  # sin la cita de la fuente
                if habla and not _NIEGA.search(sencilla):
                    if not dicho:
                        frases.append(NO_SE_SABE)
                    dicho = True
                    continue
                # Ya aclaró que no se sabe, aunque sea con otras palabras.
                dicho = dicho or bool(_METODO.search(sencilla) and _NIEGA.search(sencilla) and _DATOS.search(sencilla))
                frases.append(frase)
            lineas.append(" ".join(frases))
        texto = "\n".join(lineas).strip()
        return texto if dicho else f"{texto}\n\n{NO_SE_SABE}"


def _pregunta_por_el_metodo(texto: str) -> bool:
    pregunta = plano(texto)
    return bool(_METODO.search(pregunta) and not _FOTO.search(pregunta))  # «la foto que tomé con la cámara»
