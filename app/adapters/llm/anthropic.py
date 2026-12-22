import json
import math
import time

import anthropic

from app.adapters.llm.consumo import construir_consumo
from app.adapters.llm.errores import ErrorProveedor, causa
from app.adapters.llm.openai_compatible import PAUSA_CUOTA, TIEMPO_MAXIMO
from app.config import settings
from app.domain.models import Message, ModelReply, ToolCall, ToolSpec
from app.domain.ports.llm_provider import LLMProvider, ProveedorNoDisponible


class AnthropicNoDisponible(ErrorProveedor, ProveedorNoDisponible):
    """No contestó a tiempo, está caído o sin cuota: otro proveedor sí puede atender la llamada."""


def _no_disponible(exc: anthropic.APIError) -> bool:
    if isinstance(exc, anthropic.APIConnectionError):  # incluye el plazo vencido
        return True
    return isinstance(exc, anthropic.APIStatusError) and (exc.status_code in (402, 429) or exc.status_code >= 500)


def _espera(exc: anthropic.APIError) -> float:
    """Segundos de pausa tras un 429: los de retry-after o, si no viene o no se entiende, PAUSA_CUOTA."""
    if not (isinstance(exc, anthropic.APIStatusError) and exc.status_code == 429):
        return 0
    try:
        espera = float(exc.response.headers.get("retry-after"))
    except (TypeError, ValueError):
        return PAUSA_CUOTA
    return espera if math.isfinite(espera) and espera >= 0 else PAUSA_CUOTA


def _to_anthropic_messages(messages: list[Message]) -> list[dict]:
    out: list[dict] = []
    for m in messages:
        if m.role == "user":
            out.append({"role": "user", "content": m.text})
        elif m.role == "assistant":
            content = []
            if m.text:
                content.append({"type": "text", "text": m.text})
            for tc in m.tool_calls:
                content.append({"type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.arguments})
            out.append({"role": "assistant", "content": content})
        elif m.role == "tool":
            block = {
                "type": "tool_result",
                "tool_use_id": m.tool_call_id,
                "content": json.dumps(m.tool_result, ensure_ascii=False, default=str),
            }
            # Anthropic exige que todos los tool_result de un mismo turno del
            # modelo viajen juntos en un único mensaje "user".
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
    return out


def _to_anthropic_tools(tools: list[ToolSpec]) -> list[dict]:
    return [
        {"name": t.name, "description": t.description, "input_schema": t.parameters}
        for t in tools
    ]


class AnthropicProvider(LLMProvider):
    def __init__(self, modelo: str | None = None) -> None:
        # Sin reintentos, como los demás: la librería repite también el plazo vencido, y serían tres.
        self._client = anthropic.Anthropic(api_key=settings.anthropic_api_key, timeout=TIEMPO_MAXIMO, max_retries=0)
        self._model = modelo or settings.anthropic_model

    def converse(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        system: str | None = None,
        solo_texto: bool = False,
    ) -> ModelReply:
        kwargs = {}
        if tools:
            kwargs["tools"] = _to_anthropic_tools(tools)
            if solo_texto:
                kwargs["tool_choice"] = {"type": "none"}

        inicio = time.monotonic()
        try:
            response = self._client.messages.create(
                model=self._model,
                max_tokens=1024,
                system=system or "",
                messages=_to_anthropic_messages(messages),
                **kwargs,
            )
        except anthropic.APIError as exc:
            mensaje = f"anthropic: {causa(exc)}"
            if _no_disponible(exc):
                raise AnthropicNoDisponible(mensaje, _espera(exc)) from None
            raise ErrorProveedor(mensaje) from None

        text = "".join(b.text for b in response.content if b.type == "text")
        tool_calls = [
            ToolCall(name=b.name, arguments=b.input, id=b.id)
            for b in response.content
            if b.type == "tool_use"
        ]
        uso = getattr(response, "usage", None)
        consumo = construir_consumo(
            "anthropic", self._model, inicio,
            getattr(uso, "input_tokens", None), getattr(uso, "output_tokens", None),
            len(json.dumps(kwargs.get("tools", []))) + len(system or "")
            + len(json.dumps(_to_anthropic_messages(messages), default=str)), len(text))
        return ModelReply(text=text.strip(), tool_calls=tool_calls, consumo=consumo)
