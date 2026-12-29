from abc import ABC, abstractmethod
from datetime import datetime

from app.domain.models import RegistroConsumo, TotalConsumo


class ConsumoRepository(ABC):
    """Dónde queda el consumo de cada llamada al modelo (tabla consumo_llm)."""

    @abstractmethod
    def registrar(self, registro: RegistroConsumo) -> None:
        raise NotImplementedError

    @abstractmethod
    def ultima_conversacion(self, usuario: str, desde: datetime) -> str | None:
        """La conversación más reciente de ``usuario`` con alguna llamada desde ``desde``."""
        raise NotImplementedError

    @abstractmethod
    def total(self, desde: datetime, hasta: datetime, origen: str) -> TotalConsumo:
        """Suma de las llamadas de ``origen`` en [desde, hasta)."""
        raise NotImplementedError

    @abstractmethod
    def por_conversacion(self, desde: datetime, hasta: datetime, origen: str, limite: int) -> list[TotalConsumo]:
        """Suma por conversación en [desde, hasta), de la más costosa a la menos (hasta ``limite``)."""
        raise NotImplementedError
