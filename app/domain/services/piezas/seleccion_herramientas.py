"""Qué herramientas tiene un agente y cuáles se declaran en la primera vuelta."""
from collections.abc import Iterable

from app.domain.arquitectura.catalogo import HERRAMIENTAS_OCULTAS
from app.domain.arquitectura.definicion import Herramientas
from app.domain.models import ToolSpec
from app.domain.services.piezas.oferta_excel import pide_excel
from app.domain.services.piezas.turno import Turno


def agregar(elegidas: list[ToolSpec], disponibles: list[ToolSpec], nombres: Iterable[str]) -> list[ToolSpec]:
    """Las elegidas y, al final, las disponibles con esos nombres que faltaban."""
    nombres, ya = set(nombres), {t.name for t in elegidas}
    return [*elegidas, *[t for t in disponibles if t.name in nombres and t.name not in ya]]


class SeleccionHerramientas:
    def __init__(self, definidas: Herramientas | None, enrutador=None) -> None:
        self._definidas = definidas
        self._enrutador = enrutador

    def disponibles(self, registradas: list[ToolSpec]) -> list[ToolSpec]:
        """Las del agente que hay registradas; las ocultas, nunca."""
        if self._definidas is None:
            return []
        lista = self._definidas.disponibles
        return [t for t in registradas
                if t.name not in HERRAMIENTAS_OCULTAS and (lista is None or t.name in lista)]

    def primera_vuelta(self, turno: Turno) -> list[ToolSpec]:
        """Las más parecidas a la pregunta y las que la definición pide agregar."""
        primera = self._definidas.primera_vuelta if self._definidas else None
        if primera is None:
            return turno.disponibles
        elegidas = turno.disponibles
        if self._enrutador and primera.mas_parecidas is None:
            elegidas = self._enrutador.elegir(turno.texto, turno.disponibles)
        elif self._enrutador:
            elegidas = self._enrutador.elegir(turno.texto, turno.disponibles, primera.mas_parecidas)
        # Un nombre propio suelto («¿dónde queda Calostros?») no se parece a ninguna
        # descripción, y sin listar_sitios el modelo contestaba que no sabía.
        elegidas = agregar(elegidas, turno.disponibles, primera.siempre)
        if turno.con_sesion:
            # «los datos del grupo Guatavita-Monquentiva» tampoco se parece a la descripción de
            # la herramienta de los grupos: el modelo contestaba que no tenía acceso.
            elegidas = agregar(elegidas, turno.disponibles, primera.con_sesion)
        if turno.acepta_excel or pide_excel(turno.texto):
            # «dámelo en Excel» no se parece a ninguna herramienta.
            elegidas = agregar(elegidas, turno.disponibles, primera.si_pide_excel)
        return elegidas
