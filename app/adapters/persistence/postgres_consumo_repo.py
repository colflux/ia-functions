"""Registro de consumo del modelo en la tabla consumo_llm (la crea db/session.py::init_schema)."""

from datetime import datetime

from app.db.session import get_connection
from app.domain.models import RegistroConsumo, TotalConsumo
from app.domain.ports.consumo_repository import ConsumoRepository

_SUMAS = """
    count(*),
    coalesce(sum(tokens_entrada), 0),
    coalesce(sum(tokens_salida), 0),
    coalesce(sum(costo_usd), 0),
    count(*) FILTER (WHERE costo_usd IS NULL)
"""


def _total(fila, conversacion_id: str | None = None) -> TotalConsumo:
    llamadas, entrada, salida, costo, sin_precio = fila
    return TotalConsumo(int(llamadas), int(entrada), int(salida), float(costo), int(sin_precio), conversacion_id)


class PostgresConsumoRepository(ConsumoRepository):
    def registrar(self, r: RegistroConsumo) -> None:
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO consumo_llm (origen, componente, conversacion_id, usuario, proveedor, modelo,
                                         tokens_entrada, tokens_salida, latencia_s, costo_usd, estimado, saturado)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (r.origen, r.componente, r.conversacion_id, r.usuario, r.proveedor, r.modelo,
                 r.tokens_entrada, r.tokens_salida, r.latencia_s, r.costo_usd, r.estimado, r.saturado),
            )

    def ultima_conversacion(self, usuario: str, desde: datetime) -> str | None:
        with get_connection() as conn:
            fila = conn.execute(
                """
                SELECT conversacion_id FROM consumo_llm
                WHERE usuario = %s AND conversacion_id IS NOT NULL AND creado_en >= %s
                ORDER BY creado_en DESC LIMIT 1
                """,
                (usuario, desde),
            ).fetchone()
        return str(fila[0]) if fila else None

    def total(self, desde: datetime, hasta: datetime, origen: str) -> TotalConsumo:
        with get_connection() as conn:
            fila = conn.execute(
                f"SELECT {_SUMAS} FROM consumo_llm WHERE origen = %s AND creado_en >= %s AND creado_en < %s",
                (origen, desde, hasta),
            ).fetchone()
        return _total(fila)

    def por_conversacion(self, desde: datetime, hasta: datetime, origen: str, limite: int) -> list[TotalConsumo]:
        with get_connection() as conn:
            filas = conn.execute(
                f"""
                SELECT conversacion_id, {_SUMAS} FROM consumo_llm
                WHERE origen = %s AND creado_en >= %s AND creado_en < %s AND conversacion_id IS NOT NULL
                GROUP BY conversacion_id
                ORDER BY coalesce(sum(costo_usd), 0) DESC, sum(tokens_entrada + tokens_salida) DESC
                LIMIT %s
                """,
                (origen, desde, hasta, max(1, limite)),
            ).fetchall()
        return [_total(fila[1:], str(fila[0])) for fila in filas]
