"""Cálculo del consumo de una llamada al modelo: tokens, latencia y costo.

Los precios salen de ``settings.precios_llm`` (USD por millón de tokens,
[entrada, salida]) y se leen en cada llamada, así que cambiarlos no toca código."""

import time

from app.config import settings
from app.domain.models import Consumo


def _entero(valor) -> int | None:
    return valor if isinstance(valor, int) and not isinstance(valor, bool) and valor >= 0 else None


def costo_usd(modelo: str, entrada: int, salida: int) -> float | None:
    precio = settings.precios_llm.get(modelo)
    if not precio or len(precio) != 2:
        return None
    return (entrada * precio[0] + salida * precio[1]) / 1_000_000


def construir_consumo(proveedor: str, modelo: str, inicio: float, entrada, salida,
                      caracteres_entrada: int = 0, caracteres_salida: int = 0) -> Consumo:
    """``entrada``/``salida`` son los tokens del usage del proveedor (o None si
    faltan). Si falta alguno se estima por caracteres/4 y se marca ``estimado``."""
    ent, sal = _entero(entrada), _entero(salida)
    estimado = ent is None or sal is None
    if ent is None:
        ent = caracteres_entrada // 4
    if sal is None:
        sal = caracteres_salida // 4
    return Consumo(proveedor=proveedor, modelo=modelo, tokens_entrada=ent, tokens_salida=sal,
                   latencia_s=round(time.monotonic() - inicio, 3),
                   costo_usd=costo_usd(modelo, ent, sal), estimado=estimado)
