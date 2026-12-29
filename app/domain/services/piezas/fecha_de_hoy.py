"""Le dice al modelo qué día es hoy en Colombia y qué eventos de los documentos ya pasaron.

Sin la fecha, del curso de septiembre de 2026 decía en diciembre que «se realizará», y no podía decir de qué día
habla quien escribe «ayer». Va al final del mensaje de la persona: el prompt no cambia de un día a otro.

Qué va en pasado se dice evento por evento. Pedirlo en general («habla en pasado de lo que ya pasó») hacía que lo
usara para todo: «COLFLUX fue un proyecto»."""
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.domain.services.piezas.turno import Ajuste, PasoPrevio, Turno

_DIAS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
_MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
          "noviembre", "diciembre")
NOTA_YA_PASARON = ("Estos eventos ya pasaron, aunque la fuente los anuncie: di que se hicieron o estaban programados. Lo "
                   "demás (el proyecto, sus instituciones, los lugares) sigue vigente y va en presente.")
# Como guarda la wiki la fecha de cada tarjeta: «Fecha de Taller: 21 al 24 de agosto de 2026».
_FECHA_DE_EVENTO = re.compile(r"\bFecha de ([^:\n]+): *([^\n]+)")
_DIA_O_MES = re.compile(rf"(?:(\d{{1,2}}) de )?\b({'|'.join(_MESES)}) (?:de |del )?(\d{{4}})\b", re.IGNORECASE)


def hoy_en_colombia() -> date:
    return datetime.now(ZoneInfo("America/Bogota")).date()


def en_palabras(dia: date) -> str:
    return f"{dia.day} de {_MESES[dia.month - 1]} de {dia.year}"


class FechaDeHoy(PasoPrevio):
    def __init__(self, hoy: Callable[[], date] = hoy_en_colombia) -> None:
        self._hoy = hoy

    def preparar(self, turno: Turno) -> None:
        dia = self._hoy()
        aviso = f"\n\n(Hoy es {_DIAS[dia.weekday()]} {en_palabras(dia)}.)"
        ultimo = max(i for i, m in enumerate(turno.mensajes) if m.role == "user")
        turno.mensajes[ultimo] = replace(turno.mensajes[ultimo], text=turno.mensajes[ultimo].text + aviso)


class EventosPasados(Ajuste):
    """Señala en lo que devuelve la búsqueda los eventos con fecha ya cumplida."""

    def __init__(self, hoy: Callable[[], date] = hoy_en_colombia) -> None:
        self._hoy = hoy

    def ajustar(self, herramienta: str, resultado: dict[str, Any],
                argumentos: dict[str, Any] | None = None) -> dict[str, Any]:
        if herramienta != "buscar_documentos":
            return resultado
        hoy = self._hoy()
        pasados = [f"{titulo.strip()} ({fecha.strip()})" for r in resultado.get("resultados") or []
                   for titulo, fecha in _FECHA_DE_EVENTO.findall(str(r.get("content") or "")) if _ya_paso(fecha, hoy)]
        if not pasados:
            return resultado
        return {**resultado, "eventos_que_ya_pasaron": list(dict.fromkeys(pasados)), "nota_eventos": NOTA_YA_PASARON}


def _ya_paso(fecha: str, hoy: date) -> bool:
    """Si ya terminó. Cuenta la última fecha escrita; sin día, el mes tiene que haber acabado. Sin fecha, no."""
    escritas = _DIA_O_MES.findall(fecha)
    if not escritas:
        return False
    dia, mes, anio = escritas[-1]
    ultima = (int(anio), _MESES.index(mes.lower()) + 1, int(dia) if dia else 31)
    return ultima < (hoy.year, hoy.month, hoy.day)
