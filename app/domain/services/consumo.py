"""Registro de consumo del modelo: a qué conversación se carga cada llamada y la
alerta diaria de producción.

- ``conversacion_id`` lo genera el servidor, no el chat: una conversación es la
  serie de mensajes de un mismo ``usuario`` sin una pausa mayor que la ventana de
  inactividad (CONSUMO_VENTANA_MIN). Los anónimos («anonimo», el valor por
  defecto de /chat, y «anonimo-…») comparten historial, así que no se les asigna
  conversación: su consumo queda con ``conversacion_id`` nulo.
- La alerta diaria suma solo las llamadas con origen «produccion»: las de una
  corrida de evaluación (origen «evaluacion») no la disparan.
"""

from __future__ import annotations

import logging
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Callable, Iterator

from app.domain.models import TotalConsumo
from app.domain.ports.consumo_repository import ConsumoRepository
from app.domain.services.contexto import ContextoConsumo, consumo_actual

logger = logging.getLogger("uvicorn.error")

ORIGEN_PRODUCCION = "produccion"
ORIGEN_EVALUACION = "evaluacion"  # las corridas de evaluacion/: la alerta diaria no las suma
USUARIO_ANONIMO = "anonimo"
COMPONENTE_CLASIFICADOR = "clasificador"  # el de tema e intención; suma en la alerta como los demás


def es_anonimo(usuario: str | None) -> bool:
    """«anonimo», «anonimo-…» o vacío: sin conversación propia."""
    u = (usuario or "").strip().lower()
    return not u or u == USUARIO_ANONIMO or u.startswith(USUARIO_ANONIMO + "-")


class AsignadorConversaciones:
    """Da el ``conversacion_id`` de cada mensaje según el usuario y la ventana de
    inactividad. Guarda en memoria la última conversación de cada usuario; si no la
    tiene (el proceso se reinició u otro proceso atendió antes), la recupera del
    registro para no partir una conversación en dos. Nunca lanza excepción: si el
    registro falla, empieza una conversación nueva."""

    MAX_EN_MEMORIA = 5000

    def __init__(self, repo: ConsumoRepository, ventana_min: int,
                 reloj: Callable[[], datetime] | None = None) -> None:
        self._repo = repo
        self._ventana = timedelta(minutes=max(1, int(ventana_min)))
        self._reloj = reloj or (lambda: datetime.now(timezone.utc))
        self._activas: dict[str, tuple[str, datetime]] = {}
        self._candado = threading.Lock()

    def asignar(self, usuario: str | None) -> str | None:
        if es_anonimo(usuario):
            return None
        ahora = self._reloj()
        with self._candado:
            activa = self._vigente(usuario, ahora)
            conocida = usuario in self._activas
        if activa is None:
            # Si estaba en memoria y venció, la conversación terminó: no hace falta consultar.
            activa = (None if conocida else self._recuperar(usuario, ahora)) or str(uuid.uuid4())
        with self._candado:
            # Otra petición del mismo usuario pudo asignar una mientras tanto: gana esa.
            activa = self._vigente(usuario, ahora) or activa
            self._activas[usuario] = (activa, ahora)
            if len(self._activas) > self.MAX_EN_MEMORIA:
                self._podar(ahora)
        return activa

    def _vigente(self, usuario: str, ahora: datetime) -> str | None:
        guardada = self._activas.get(usuario)
        if guardada and ahora - guardada[1] <= self._ventana:
            return guardada[0]
        return None

    def _recuperar(self, usuario: str, ahora: datetime) -> str | None:
        try:
            return self._repo.ultima_conversacion(usuario, ahora - self._ventana)
        except Exception:
            logger.warning("CONSUMO no se pudo recuperar la conversación; se empieza una nueva", exc_info=True)
            return None

    def _podar(self, ahora: datetime) -> None:
        for usuario in [u for u, (_, visto) in self._activas.items() if ahora - visto > self._ventana]:
            del self._activas[usuario]


@contextmanager
def en_conversacion(conversacion_id: str | None, usuario: str | None,
                    origen: str | None = None) -> Iterator[ContextoConsumo]:
    """Carga las llamadas al modelo hechas dentro del bloque a esa conversación."""
    contexto = ContextoConsumo(conversacion_id, None if es_anonimo(usuario) else usuario, origen)
    marca = consumo_actual.set(contexto)
    try:
        yield contexto
    finally:
        consumo_actual.reset(marca)


# ── alerta diaria ─────────────────────────────────────────────────────────


@dataclass
class AlertaConsumo:
    dia: date
    total: TotalConsumo
    umbral_usd: float = 0.0   # 0: sin umbral de costo
    umbral_tokens: int = 0    # 0: sin umbral de tokens
    conversaciones: list[TotalConsumo] = field(default_factory=list)

    @property
    def motivos(self) -> list[str]:
        motivos = []
        if self.umbral_usd > 0 and self.total.costo_usd > self.umbral_usd:
            motivos.append(f"costo {self.total.costo_usd:.4f} USD > umbral {self.umbral_usd:.4f} USD")
        if self.umbral_tokens > 0 and self.total.tokens > self.umbral_tokens:
            motivos.append(f"tokens {self.total.tokens} > umbral {self.umbral_tokens}")
        return motivos

    @property
    def superada(self) -> bool:
        return bool(self.motivos)


def limites_del_dia(dia: date, zona: tzinfo) -> tuple[datetime, datetime]:
    """[inicio, fin) del día en esa zona horaria, en UTC."""
    inicio = datetime.combine(dia, time.min, tzinfo=zona)
    fin = datetime.combine(dia + timedelta(days=1), time.min, tzinfo=zona)
    return inicio.astimezone(timezone.utc), fin.astimezone(timezone.utc)


def revisar_consumo_diario(repo: ConsumoRepository, dia: date, zona: tzinfo, umbral_usd: float,
                           umbral_tokens: int, top: int = 5) -> AlertaConsumo:
    """Suma el consumo de producción del día y, si supera algún umbral, deja un
    WARNING con las conversaciones que más gastaron."""
    desde, hasta = limites_del_dia(dia, zona)
    alerta = AlertaConsumo(dia, repo.total(desde, hasta, ORIGEN_PRODUCCION), max(0.0, umbral_usd),
                           max(0, umbral_tokens))
    if alerta.superada:
        alerta.conversaciones = repo.por_conversacion(desde, hasta, ORIGEN_PRODUCCION, top)
        logger.warning(
            "CONSUMO alerta diaria %s (produccion): %s; %d llamadas, %d tokens, %.4f USD (%d sin precio)",
            dia.isoformat(), "; ".join(alerta.motivos), alerta.total.llamadas, alerta.total.tokens,
            alerta.total.costo_usd, alerta.total.sin_precio,
        )
    return alerta
