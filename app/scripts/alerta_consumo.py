"""Alerta diaria del consumo del modelo en producción (tabla consumo_llm).

Suma las llamadas con origen «produccion» de un día (cortado en
CONSUMO_ZONA_HORARIA) y lo compara con CONSUMO_UMBRAL_DIARIO_USD y
CONSUMO_UMBRAL_DIARIO_TOKENS (0 = sin umbral). Si supera alguno, deja un WARNING
en el log con las conversaciones que más gastaron y sale con código 2; si no, sale
con 0. Las filas de otros orígenes (p. ej. «evaluacion») no cuentan.

Uso, dentro del contenedor del asistente:

    python -m app.scripts.alerta_consumo              # el día de hoy, hasta ahora
    python -m app.scripts.alerta_consumo --dia ayer   # el día anterior completo
    python -m app.scripts.alerta_consumo --dia 2026-12-09 --umbral-usd 5

Quién y cuándo lo corre (cron del servidor, el bot, a mano) lo decide quien opera
el servicio: el script solo revisa y avisa.
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.config import settings
from app.domain.ports.consumo_repository import ConsumoRepository
from app.domain.services.consumo import ORIGEN_PRODUCCION, revisar_consumo_diario

SUPERADA = 2


def _dia(valor: str, hoy: date) -> date:
    if valor == "hoy":
        return hoy
    if valor == "ayer":
        return hoy - timedelta(days=1)
    try:
        return date.fromisoformat(valor)
    except ValueError:
        raise argparse.ArgumentTypeError(f"día inválido: {valor!r} (usa hoy, ayer o AAAA-MM-DD)")


def main(argv: list[str] | None = None, repo: ConsumoRepository | None = None,
         ahora: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.scripts.alerta_consumo",
                                     description="Alerta diaria del consumo del modelo en producción.")
    parser.add_argument("--dia", default="hoy", help="hoy (por defecto), ayer o AAAA-MM-DD")
    parser.add_argument("--umbral-usd", type=float, default=settings.consumo_umbral_diario_usd)
    parser.add_argument("--umbral-tokens", type=int, default=settings.consumo_umbral_diario_tokens)
    parser.add_argument("--top", type=int, default=5, help="conversaciones a listar si se supera")
    args = parser.parse_args(argv)

    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    zona = ZoneInfo(settings.consumo_zona_horaria)
    hoy = (ahora or datetime.now(zona)).astimezone(zona).date()
    try:
        dia = _dia(args.dia, hoy)
    except argparse.ArgumentTypeError as exc:
        parser.error(str(exc))
    if args.umbral_usd <= 0 and args.umbral_tokens <= 0:
        print("Aviso: no hay umbral configurado (CONSUMO_UMBRAL_DIARIO_USD / _TOKENS); solo se informa el total.")
    if repo is None:
        from app.adapters.persistence.postgres_consumo_repo import PostgresConsumoRepository
        repo = PostgresConsumoRepository()

    alerta = revisar_consumo_diario(repo, dia, zona, args.umbral_usd, args.umbral_tokens, args.top)
    t = alerta.total
    print(f"{dia.isoformat()} ({settings.consumo_zona_horaria}, origen {ORIGEN_PRODUCCION}): "
          f"{t.llamadas} llamadas, {t.tokens_entrada} tokens de entrada, {t.tokens_salida} de salida, "
          f"{t.costo_usd:.4f} USD ({t.sin_precio} llamadas sin precio configurado).")
    if not alerta.superada:
        print("Dentro del umbral.")
        return 0
    print("UMBRAL SUPERADO: " + "; ".join(alerta.motivos))
    for c in alerta.conversaciones:
        print(f"  {c.conversacion_id}: {c.llamadas} llamadas, {c.tokens} tokens, {c.costo_usd:.4f} USD")
    return SUPERADA


if __name__ == "__main__":
    sys.exit(main())
