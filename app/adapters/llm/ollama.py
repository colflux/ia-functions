import json
import time

import requests

from app.adapters.llm._openai_compat import to_openai_messages, to_openai_tools, to_reply
from app.adapters.llm.consumo import construir_consumo
from app.adapters.llm.errores import ErrorProveedor, causa
from app.config import settings
from app.domain.models import Message, ModelReply, ToolCall, ToolSpec
from app.domain.ports.llm_provider import LLMProvider


class OllamaProvider(LLMProvider):
    """Su API no tiene cómo prohibir las herramientas (no admite tool_choice), así que `solo_texto` no
    cambia la petición: al modelo solo se lo pide el prompt. Si aun así pide una, la llamada vuelve en
    `tool_calls` y quien la recibe no la ejecuta. No se borra aquí, porque el texto que la acompaña
    («voy a consultar…») pasaría por respuesta."""

    def __init__(self, modelo: str | None = None) -> None:
        self._base_url = settings.ollama_base_url
        self._model = modelo or settings.ollama_model

    def converse(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        system: str | None = None,
        solo_texto: bool = False,
    ) -> ModelReply:
        inicio = time.monotonic()
        msgs = to_openai_messages(messages, system)
        try:
            response = requests.post(
                f"{self._base_url}/api/chat",
                json={
                    "model": self._model,
                    "messages": msgs,
                    "tools": to_openai_tools(tools) if tools else None,
                    "stream": False,
                },
                timeout=120,
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            raise ErrorProveedor(f"ollama: {causa(exc)}") from None
        datos = response.json()
        message = datos.get("message", {})

        # A diferencia de OpenAI/Groq, Ollama devuelve los argumentos de cada
        # tool_call ya como dict, no como string JSON.
        tool_calls = [
            ToolCall(name=tc["function"]["name"], arguments=tc["function"].get("arguments") or {})
            for tc in message.get("tool_calls") or []
        ]
        reply = to_reply(message.get("content", ""), tool_calls)
        reply.consumo = construir_consumo(
            "ollama", self._model, inicio, datos.get("prompt_eval_count"), datos.get("eval_count"),
            len(json.dumps(msgs, ensure_ascii=False)), len(reply.text))
        return reply
