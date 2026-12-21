"""La entrada `imagen`: decide si una foto subida en la web tiene que ver con COLFLUX y si es lo
que la persona dijo que iba a subir."""
import json
import logging
import re
from typing import Any

from app.domain.arquitectura.prompts import rellenar
from app.domain.ports.image_model import ImageModel

logger = logging.getLogger("uvicorn.error")

MAX_OBSERVACIONES = 4  # las mismas que pide la instrucción


class RevisarImagen:
    def __init__(self, modelo: ImageModel, instruccion: str) -> None:
        self._modelo = modelo
        self._instruccion = instruccion

    def revisar(self, contenido: bytes, mime: str, descripcion: str) -> dict[str, Any] | None:
        """{"relacionado": bool, "coincide": bool, "motivo": str, "descripcion": str,
        "observaciones": [rasgos visibles en lenguaje de campo]}, o None si la respuesta del
        modelo no se pudo interpretar."""
        instruccion = rellenar("imagen", self._instruccion, descripcion=descripcion.strip())
        texto = self._modelo.preguntar(contenido, mime, instruccion).text
        coincidencia = re.search(r"\{.*\}", texto, re.DOTALL)
        try:
            veredicto = json.loads(coincidencia.group(0)) if coincidencia else None
        except json.JSONDecodeError:
            veredicto = None
        if not isinstance(veredicto, dict) or not isinstance(veredicto.get("relacionado"), bool):
            logger.warning("VISION respuesta ilegible: %r", texto)
            return None
        observaciones = veredicto.get("observaciones")
        return {
            "relacionado": veredicto["relacionado"],
            "coincide": veredicto.get("coincide") is not False,
            "motivo": str(veredicto.get("motivo", "")).strip(),
            "descripcion": str(veredicto.get("descripcion", "")).strip(),
            "observaciones": [str(o).strip() for o in observaciones if str(o).strip()][:MAX_OBSERVACIONES]
            if isinstance(observaciones, list) else [],
        }
