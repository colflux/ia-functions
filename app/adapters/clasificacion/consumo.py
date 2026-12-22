"""Deja una fila en el registro de consumo por cada llamada del clasificador, como los decoradores
de app/adapters/llm/registro_consumo.py. Si no se llamó a nadie (sin llave o en pausa), no hay fila."""
from app.adapters.llm.registro_consumo import _ConConsumo
from app.domain.ports.clasificador_intencion import Clasificacion, ClasificadorIntencion
from app.domain.ports.consumo_repository import ConsumoRepository
from app.domain.services.consumo import COMPONENTE_CLASIFICADOR


class ClasificadorConConsumo(_ConConsumo, ClasificadorIntencion):
    def __init__(self, interno: ClasificadorIntencion, repo: ConsumoRepository, origen: str) -> None:
        super().__init__(interno, COMPONENTE_CLASIFICADOR, repo, origen)

    def clasificar(self, pregunta: str, anterior: str | None = None) -> Clasificacion:
        clasificacion = self._interno.clasificar(pregunta, anterior)
        if clasificacion.consumo is not None:
            self._anotar(lambda: clasificacion)
        return clasificacion
