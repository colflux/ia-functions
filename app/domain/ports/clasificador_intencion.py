from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType

from app.domain.models import Consumo

TEMAS = ("datos", "documentos", "campo", "carga")


@dataclass(frozen=True)
class Clasificacion:
    """Qué tan probable es que la pregunta sea de COLFLUX y que toque cada tema, de 0 a 1.
    Cada probabilidad es independiente: dos temas altos son una pregunta mixta. Decidir
    con qué umbral es «sí» le toca a quien la usa.

    Sin probabilidades es «no disponible», y ``causa`` dice por qué, sin la pregunta ni
    textos del proveedor. ``consumo`` es None si no se llamó a nadie."""
    es_del_tema: float | None = None
    temas: Mapping[str, float] = field(default_factory=lambda: MappingProxyType({}))
    causa: str = ""
    consumo: Consumo | None = None

    @property
    def disponible(self) -> bool:
        return self.es_del_tema is not None


@dataclass(frozen=True)
class RevisionGuias:
    """Qué tan probable es que cada texto explique cómo hacer lo que pide la persona, en el orden en
    que se entregaron. Sin probabilidades es «no disponible»: no hay revisiones a medias."""
    probabilidades: tuple[float, ...] = ()
    causa: str = ""
    consumo: Consumo | None = None  # el de todos los textos juntos

    @property
    def disponible(self) -> bool:
        return bool(self.probabilidades)


class ClasificadorIntencion(ABC):
    @abstractmethod
    def clasificar(self, pregunta: str, anterior: str | None = None) -> Clasificacion:
        """Clasifica la pregunta. ``anterior`` es la pregunta previa de la misma persona y
        solo da contexto a un seguimiento. No recibe usuario ni sesión. Nunca lanza una
        excepción: si no puede clasificar a tiempo, responde «no disponible»."""
        raise NotImplementedError

    def revisar_guias(self, pregunta: str, textos: Sequence[str], anterior: str | None = None) -> RevisionGuias:
        """Revisa si cada texto explica cómo hacer lo que pide la pregunta. Tampoco lanza. El
        clasificador que no sepa hacerlo responde «no disponible»."""
        return RevisionGuias(causa="el clasificador no revisa guías")
