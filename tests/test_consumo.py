"""Consumo de tokens y costo con dobles: sin red ni proveedores reales."""

import types
from unittest.mock import MagicMock

import pytest

pytest.importorskip("openai")
pytest.importorskip("anthropic")
pytest.importorskip("pydantic_settings")

from app.adapters.llm import anthropic as anthropic_mod  # noqa: E402
from app.adapters.llm.cerebras import CerebrasProvider  # noqa: E402
from app.adapters.llm.failover import SATURADO, FailoverProvider  # noqa: E402
from app.adapters.llm.gemini import GeminiProvider  # noqa: E402
from app.adapters.llm.groq import GroqProvider  # noqa: E402
from app.adapters.llm.ollama import OllamaProvider  # noqa: E402
from app.config import settings  # noqa: E402
from app.domain.models import Message, ModelReply  # noqa: E402
from app.domain.ports.llm_provider import LLMProvider, ProveedorNoDisponible  # noqa: E402

MSGS = [Message(role="user", text="hola")]


def _openai_response(usage):
    msg = types.SimpleNamespace(content="respuesta", tool_calls=None)
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)], usage=usage)


def _groq(respuesta):
    p = GroqProvider()
    p._client = MagicMock()
    p._client.chat.completions.create.return_value = respuesta
    return p


def test_tokens_del_usage_no_estimados(monkeypatch):
    monkeypatch.setattr(settings, "precios_llm", {})
    uso = types.SimpleNamespace(prompt_tokens=1234, completion_tokens=56)
    c = _groq(_openai_response(uso)).converse(MSGS, [], "sys").consumo
    assert (c.tokens_entrada, c.tokens_salida) == (1234, 56)
    assert c.estimado is False and c.proveedor == "groq" and c.costo_usd is None


def test_sin_usage_se_estima_y_no_falla():
    r = _groq(_openai_response(None)).converse(MSGS, [], "sys")
    assert r.text == "respuesta" and r.consumo.estimado is True and r.consumo.tokens_entrada > 0


def test_precio_en_configuracion_cambia_el_costo(monkeypatch):
    uso = types.SimpleNamespace(prompt_tokens=1_000_000, completion_tokens=500_000)
    p = _groq(_openai_response(uso))
    monkeypatch.setattr(settings, "precios_llm", {settings.groq_model: [1.0, 2.0]})
    assert p.converse(MSGS, []).consumo.costo_usd == pytest.approx(2.0)
    monkeypatch.setattr(settings, "precios_llm", {settings.groq_model: [3.0, 4.0]})
    assert p.converse(MSGS, []).consumo.costo_usd == pytest.approx(5.0)


def test_anthropic_usage_y_estimado(monkeypatch):
    monkeypatch.setattr(anthropic_mod.anthropic, "Anthropic", MagicMock())
    monkeypatch.setattr(settings, "precios_llm", {"claude-x": [3.0, 15.0]})
    p = anthropic_mod.AnthropicProvider(modelo="claude-x")
    bloque = types.SimpleNamespace(type="text", text=" hola ")
    p._client.messages.create.return_value = types.SimpleNamespace(
        content=[bloque], usage=types.SimpleNamespace(input_tokens=1000, output_tokens=200))
    r = p.converse(MSGS, [], "sys")
    assert r.text == "hola" and (r.consumo.tokens_entrada, r.consumo.tokens_salida) == (1000, 200)
    assert r.consumo.estimado is False and r.consumo.modelo == "claude-x"
    assert r.consumo.costo_usd == pytest.approx((1000 * 3 + 200 * 15) / 1e6)
    p._client.messages.create.return_value = types.SimpleNamespace(content=[bloque])
    assert p.converse(MSGS, [], "sys").consumo.estimado is True


def test_ollama_usage(monkeypatch):
    from app.adapters.llm import ollama as ollama_mod
    resp = MagicMock()
    resp.json.return_value = {"message": {"content": "ok"}, "prompt_eval_count": 7, "eval_count": 3}
    monkeypatch.setattr(ollama_mod.requests, "post", MagicMock(return_value=resp))
    c = OllamaProvider(modelo="m").converse(MSGS, []).consumo
    assert (c.tokens_entrada, c.tokens_salida, c.estimado, c.modelo) == (7, 3, False, "m")


class _Doble(LLMProvider):
    def __init__(self, proveedor, falla=False):
        self.proveedor, self.falla = proveedor, falla

    def converse(self, messages, tools, system=None):
        if self.falla:
            raise ProveedorNoDisponible(f"{self.proveedor}: HTTP 429")
        from app.domain.models import Consumo
        return ModelReply(text="ok", consumo=Consumo(proveedor=self.proveedor, modelo="m2"))


def test_failover_informa_quien_respondio():
    r = FailoverProvider([_Doble("a", falla=True), _Doble("b")]).converse(MSGS, [])
    assert r.consumo.proveedor == "b" and r.consumo.modelo == "m2" and not r.saturado


def test_failover_marca_saturado():
    r = FailoverProvider([_Doble("a", True), _Doble("b", True)]).converse(MSGS, [])
    assert r.text == SATURADO and r.saturado is True and r.consumo is None


@pytest.mark.parametrize("clase,atributo", [
    (CerebrasProvider, "cerebras_model"), (GroqProvider, "groq_model"), (GeminiProvider, "gemini_model"),
    (OllamaProvider, "ollama_model")])
def test_modelo_opcional_por_constructor(clase, atributo):
    assert clase()._model == getattr(settings, atributo)
    assert clase(modelo="otro")._model == "otro"


def test_modelo_opcional_anthropic(monkeypatch):
    monkeypatch.setattr(anthropic_mod.anthropic, "Anthropic", MagicMock())
    assert anthropic_mod.AnthropicProvider()._model == settings.anthropic_model
    assert anthropic_mod.AnthropicProvider(modelo="z")._model == "z"
