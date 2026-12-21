from abc import ABC, abstractmethod

from app.domain.models import ModelReply


class ImageModel(ABC):
    """Un modelo que puede ver imágenes. No sabe para qué se le pregunta: cada parte del
    asistente le da su instrucción y lee la respuesta a su manera."""

    @abstractmethod
    def preguntar(self, contenido: bytes, mime: str, instruccion: str) -> ModelReply:
        """Una sola llamada con la imagen y la instrucción, sin memoria de las anteriores.
        La respuesta siempre trae `consumo`, con el modelo que atendió. Lanza
        ProveedorNoDisponible si el proveedor no pudo atenderla; ese error nunca lleva la
        imagen ni la llave, así que se puede dejar en el log."""
        raise NotImplementedError
