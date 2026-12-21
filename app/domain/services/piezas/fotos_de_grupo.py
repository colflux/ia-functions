"""Lo que la IA ve en una foto de un grupo de observación de Telegram.

`ObservarFoto` es la entrada `foto_de_grupo`: una sola llamada decide si la foto sirve para
COLFLUX y anota lo que se ve con claridad, con los mismos atributos que se extraen de las
descripciones de la gente (atributos_sitio.py). Lo que no se ve (olor, temperatura, el suelo al
pisarlo) queda en null. Así la IA es un observador más para contrastar.

`DetallarFoto` es la pieza `detallar_foto`: una descripción lo más detallada posible, por
aspectos que siguen las preguntas que responden las personas (paisaje, agua, nivel del agua,
suelo, vegetación, fauna) más cielo y luz, intervención humana, otros detalles y lo que la foto
no permite saber. Va en la hoja «Descripción IA» del Excel."""
import json
import logging
import re
from typing import Any

from app.domain.arquitectura.prompts import rellenar
from app.domain.ports.image_model import ImageModel
from app.domain.services.atributos_sitio import esquema_para_prompt, limpiar
from app.domain.services.observaciones_grupo import CAMPOS_DETALLE_IA

logger = logging.getLogger("uvicorn.error")

MAX_DESCRIPCION = 1000
MAX_CAMPO = 4000  # de cada aspecto de la descripción detallada


class ObservarFoto:
    def __init__(self, modelo: ImageModel, instruccion: str) -> None:
        self._modelo = modelo
        self._instruccion = rellenar("foto_de_grupo", instruccion, esquema=esquema_para_prompt())

    def observar(self, contenido: bytes, mime: str) -> dict[str, Any] | None:
        """{"relacionado", "descripcion", "atributos"} o None si la respuesta no se entiende."""
        texto = self._modelo.preguntar(contenido, mime, self._instruccion).text
        try:
            veredicto = json.loads(re.search(r"\{.*\}", texto, re.DOTALL).group(0))
        except (AttributeError, json.JSONDecodeError):
            logger.warning("GRUPO respuesta de visión ilegible: %r", texto[:200])
            return None
        if not isinstance(veredicto, dict) or not isinstance(veredicto.get("relacionado"), bool):
            return None
        atributos = limpiar(veredicto.get("atributos"))
        if atributos:
            atributos.pop("certeza", None)
        return {"relacionado": veredicto["relacionado"],
                "descripcion": str(veredicto.get("descripcion", "")).strip()[:MAX_DESCRIPCION],
                "atributos": atributos}


class DetallarFoto:
    def __init__(self, modelo: ImageModel, instruccion: str) -> None:
        self._modelo = modelo
        self._instruccion = rellenar("detallar_foto", instruccion)

    def detallar(self, contenido: bytes, mime: str) -> tuple[dict[str, str], str] | None:
        """(la descripción por aspecto (CAMPOS_DETALLE_IA), el modelo que la hizo), o None si
        la respuesta no se entiende."""
        respuesta = self._modelo.preguntar(contenido, mime, self._instruccion)
        texto = respuesta.text
        try:
            # strict=False: el modelo a veces deja saltos de línea dentro de los textos.
            crudo = json.loads(re.search(r"\{.*\}", texto, re.DOTALL).group(0), strict=False)
        except (AttributeError, json.JSONDecodeError):
            logger.warning("GRUPO descripción detallada ilegible: %r", texto[:200])
            return None
        if not isinstance(crudo, dict):
            return None
        detalle = {campo: str(crudo.get(campo) or "").strip()[:MAX_CAMPO] for campo in CAMPOS_DETALLE_IA}
        return (detalle, respuesta.consumo.modelo) if detalle["general"] else None
