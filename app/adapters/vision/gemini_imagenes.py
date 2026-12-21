"""La única pieza que le envía imágenes a Gemini: la usan la subida web y los grupos.

Va por su endpoint compatible con OpenAI, con la imagen en base64 dentro del mensaje. Qué se
pregunta y cómo se lee la respuesta es de quien la usa (app/domain/services/piezas)."""
import base64
import logging
import re
import time

from openai import APIError, APIStatusError, OpenAI

from app.adapters.llm.consumo import construir_consumo
from app.adapters.llm.gemini import BASE_URL
from app.domain.models import ModelReply
from app.domain.ports.image_model import ImageModel
from app.domain.ports.llm_provider import ProveedorNoDisponible

TIEMPO_MAXIMO = 60  # segundos por intento; una imagen tarda más que una pregunta de texto


class _SinImagenes(logging.Filter):
    """En DEBUG, la librería de OpenAI escribe cada petición completa: con una imagen serían
    megas de la foto de una persona en el log."""

    def filter(self, record: logging.LogRecord) -> bool:
        return ";base64," not in record.getMessage()


logging.getLogger("openai._base_client").addFilter(_SinImagenes())


def _causa(exc: APIError) -> str:
    """Qué falló, sin el mensaje de Gemini: puede repetir la llave («Consumer 'api_key:…' has
    been suspended») o un trozo de la imagen («Invalid value at …»)."""
    if not isinstance(exc, APIStatusError):
        return type(exc).__name__
    cuerpo = exc.body[0] if isinstance(exc.body, list) and exc.body else exc.body
    error = cuerpo.get("error", cuerpo) if isinstance(cuerpo, dict) else None
    estado = error.get("status") if isinstance(error, dict) else None
    conocido = isinstance(estado, str) and re.fullmatch(r"[A-Z_]{3,40}", estado)
    return f"HTTP {exc.status_code}" + (f" {estado}" if conocido else "")


class GeminiImagenes(ImageModel):
    def __init__(self, api_key: str, modelo: str) -> None:
        # Con los reintentos de la librería: quien espera es una foto, no una conversación.
        self._cliente = OpenAI(api_key=api_key, base_url=BASE_URL, timeout=TIEMPO_MAXIMO)
        self._modelo = modelo

    def preguntar(self, contenido: bytes, mime: str, instruccion: str) -> ModelReply:
        datos = base64.b64encode(contenido).decode()
        inicio = time.monotonic()
        try:
            respuesta = self._cliente.chat.completions.create(
                model=self._modelo,
                temperature=0,
                messages=[{"role": "user", "content": [
                    {"type": "text", "text": instruccion},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{datos}"}},
                ]}],
            )
        except APIError as exc:
            raise ProveedorNoDisponible(f"gemini: {_causa(exc)}") from None
        # Sin opciones (Gemini bloqueó la respuesta) es una respuesta vacía, que también se cobra.
        texto = (respuesta.choices[0].message.content if respuesta.choices else None) or ""
        uso = respuesta.usage
        # Sin usage, la estimación cuenta solo los textos: el largo en base64 no dice nada de los tokens.
        consumo = construir_consumo("gemini", self._modelo, inicio, getattr(uso, "prompt_tokens", None),
                                    getattr(uso, "completion_tokens", None), len(instruccion), len(texto))
        return ModelReply(text=texto, consumo=consumo)
