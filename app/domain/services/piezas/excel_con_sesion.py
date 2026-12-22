"""El Excel con la regla de roles: todos consultan, y solo con sesión se descarga.

`canales_sin_sesion` son los canales donde se entrega sin ella; los decide el YAML. Con sesión, o en uno de
esos canales, es la oferta de siempre. La regla es solo del Excel: registrar una medición la exige siempre."""
import logging
from collections.abc import Iterable
from typing import Any

from app.domain.ports.user_directory import UserDirectory
from app.domain.services.contexto import autorizacion_actual
from app.domain.services.piezas.frases import quitar_frases
from app.domain.services.piezas.oferta_excel import OfertaExcel, pide_excel
from app.domain.services.piezas.turno import Turno

logger = logging.getLogger("uvicorn.error")

SIN_SESION = "Para descargar los datos en Excel tienes que iniciar sesión en la plataforma."
SESION_VENCIDA = ("Tu sesión no es válida o expiró. Para descargar los datos en Excel, vuelve a iniciar sesión en la "
                  "plataforma.")
SIN_VERIFICAR = "No pude verificar tu sesión para preparar el Excel; intenta de nuevo más tarde."
NOTA_SIN_EXCEL = ("No se preparó el Excel: hace falta iniciar sesión. Da los datos en el texto y no hables del Excel ni "
                  "de un botón de descarga: el chat agrega cómo obtenerlo.")


class ExcelConSesion(OfertaExcel):
    def __init__(self, usuarios: UserDirectory | None, canales_sin_sesion: Iterable[str]) -> None:
        if usuarios is None:
            raise ValueError("La pieza «excel_con_sesion» necesita con qué verificar la sesión")
        self._usuarios = usuarios
        self._canales = frozenset(canales_sin_sesion)

    def al_usar_herramienta(self, turno: Turno, nombre: str, argumentos: dict[str, Any],
                            resultado: dict[str, Any]) -> None:
        super().al_usar_herramienta(turno, nombre, argumentos, resultado)
        if not resultado.get("exportar") or turno.canal in self._canales:
            return
        turno.sin_excel = turno.sin_excel or self._impedimento()
        if turno.sin_excel:
            del resultado["exportar"]  # sin las filas no hay hoja, y sin hoja no hay archivo
            resultado["excel"] = NOTA_SIN_EXCEL

    def aplicar(self, turno: Turno, respuesta: str) -> str:
        if turno.canal in self._canales or (turno.con_sesion and not turno.sin_excel):
            return super().aplicar(turno, respuesta)
        turno.hojas_excel.clear()
        limpia = quitar_frases(respuesta, _habla_del_excel)
        if not (turno.hubo_datos or turno.acepta_excel or pide_excel(turno.texto)):
            return limpia or respuesta
        return f"{limpia}\n\n{turno.sin_excel or SIN_SESION}".strip()

    def _impedimento(self) -> str | None:
        """Por qué no se puede entregar; None si la sesión vale. Se pregunta solo cuando hay algo que
        descargar: que llegue una sesión no dice que siga vigente."""
        autorizacion = autorizacion_actual.get()
        if not autorizacion:
            return SIN_SESION
        try:
            return SESION_VENCIDA if self._usuarios.usuario_por_token(autorizacion) is None else None
        except Exception as exc:
            logger.warning("EXCEL no se pudo verificar la sesión (%s)", type(exc).__name__)
            return SIN_VERIFICAR


def _habla_del_excel(frase: str) -> bool:
    frase = frase.lower()
    return "excel" in frase or "xlsx" in frase or "botón de descarga" in frase
