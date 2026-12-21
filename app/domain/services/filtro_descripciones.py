"""Lee un mensaje de un grupo de observación y decide dos cosas en una sola
llamada al modelo:
1. si es una descripción de lo que se ve o se percibe en la foto o el sitio
   (lo demás —saludos, risas, emojis, coordinación del grupo, «puedes describir
   la imagen»— no se guarda);
2. qué atributos del sitio menciona (ver atributos_sitio.py), solo los que dice.

En el chat privado el bot hace preguntas sobre la foto (preguntas_foto.py): ahí
el mensaje se lee junto con la pregunta, porque «alto» o «no» solo se entienden
como respuesta a «¿cómo ves el nivel del agua?» o «¿ves animales?».

Ante la duda se guarda: perder una descripción real es peor que guardar un
mensaje de más, que se puede borrar después. Si el modelo no responde, también
se guarda, sin atributos (se pueden completar después).
"""
import json
import logging
import re
import unicodedata
from typing import Any

from app.arquitecturas import PROMPT_FILTRAR_DESCRIPCION
from app.domain.arquitectura.prompts import rellenar
from app.domain.models import Message
from app.domain.ports.llm_provider import LLMProvider
from app.domain.services.atributos_sitio import esquema_para_prompt, limpiar

logger = logging.getLogger("uvicorn.error")

MAX_CARACTERES_MENSAJE = 1_500  # lo que el modelo lee del mensaje, si la arquitectura no dice otra cosa
MAX_CARACTERES_PREGUNTA = 500   # es del protocolo del estudio: ninguna arquitectura lo cambia

_RISAS = re.compile(r"^(?:[jh]+[aeiou]*)+$|^(?:lo+l|x+d+|ok+|si+|no+|ya+|gracias)$")
_SI_NO = re.compile(r"^(?:si+|no+)$")


def _plano(texto: str) -> str:
    return unicodedata.normalize("NFKD", texto.lower()).encode("ascii", "ignore").decode()


def sin_contenido(texto: str, respuesta: bool = False) -> bool:
    """Mensajes que se descartan sin preguntar al modelo: sin letras (emojis,
    signos) o solo risas o un «ok». Si responde a una pregunta (`respuesta`),
    «sí» y «no» sí dicen algo."""
    letras = re.sub(r"[^a-z]", "", _plano(texto))
    if respuesta and _SI_NO.fullmatch(letras):
        return False
    return not letras or bool(_RISAS.fullmatch(letras))


class FiltroDescripciones:
    def __init__(self, llm: LLMProvider, prompt: str = PROMPT_FILTRAR_DESCRIPCION,
                 max_caracteres: int = MAX_CARACTERES_MENSAJE) -> None:
        self._llm = llm
        self._prompt = rellenar("texto_de_grupo", prompt, esquema=esquema_para_prompt())
        self._max_caracteres = max_caracteres

    def analizar(self, texto: str, pregunta: str | None = None) -> tuple[bool, dict[str, Any] | None]:
        """(es una descripción, atributos que menciona). Con `pregunta`, el
        mensaje es la respuesta a esa pregunta sobre la foto."""
        texto = (texto or "").strip()
        if sin_contenido(texto, respuesta=bool(pregunta)):
            return False, None
        mensaje = texto[:self._max_caracteres]
        entrada = (f"Pregunta que se le hizo sobre la foto: {pregunta[:MAX_CARACTERES_PREGUNTA]}\n"
                   f"Mensaje (su respuesta): {mensaje}" if pregunta else f"Mensaje: {mensaje}")
        try:
            respuesta = self._llm.converse([Message(role="user", text=entrada)], [], system=self._prompt)
            datos = json.loads(re.search(r"\{.*\}", respuesta.text, re.DOTALL).group(0))
        except Exception:
            logger.warning("GRUPO no se pudo analizar el mensaje; se guarda sin atributos", exc_info=True)
            return True, None
        es = datos.get("descripcion") is not False
        atributos = limpiar(datos.get("atributos")) if es else None
        logger.info("GRUPO filtro %r → descripcion=%s atributos=%s", texto[:60], es, atributos)
        return es, atributos

    def es_descripcion(self, texto: str) -> bool:
        return self.analizar(texto)[0]
