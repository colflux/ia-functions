"""El Excel con la regla de roles: todos consultan, y solo con sesión se descarga.

`canales_sin_sesion` son los canales donde se entrega sin ella; los decide el YAML. Con sesión, o en uno de
esos canales, es la oferta de siempre. La regla es solo del Excel: registrar una medición la exige siempre."""
import logging
import re
from collections.abc import Iterable
from datetime import date
from typing import Any

from app.domain.ports.user_directory import UserDirectory
from app.domain.services.contexto import autorizacion_actual
from app.domain.services.piezas.fecha_de_hoy import en_palabras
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

_COMO_DESCARGAR = re.compile(r"desc[aá]rg|\bexporta|\binici\w+ (?:la |tu )?sesi[oó]n", re.IGNORECASE)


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
        aviso = turno.sin_excel or SIN_SESION
        if turno.acepta_excel or pide_excel(turno.texto):  # es lo que preguntó: va primero
            # Cómo se descarga ya lo dice el aviso; el modelo agregaba pasos que la plataforma no tiene.
            limpia = quitar_frases(limpia, _dice_como_descargar)
            if not re.search(r"\d", limpia) and (hay := _lo_que_hay(turno)):
                limpia = hay  # al quitar lo del Excel quedaba solo «Fuente: mediciones de COLFLUX»
            return f"{aviso}\n\n{limpia}".strip()
        if not turno.hubo_datos:
            return limpia or respuesta
        return f"{quitar_frases(limpia, _dice_como_descargar)}\n\n{aviso}".strip()  # lo dice una vez: el aviso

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


def _lo_que_hay(turno: Turno) -> str:
    """Cuántas mediciones hay de lo que pidió descargar y de qué fechas, según lo que se consultó."""
    frases = []
    for r in (m.tool_result for m in turno.mensajes if m.role == "tool" and m.tool_name == "consultar_mediciones"):
        if r.get("total_mediciones") and r.get("ambito"):
            fechas = ""
            if r.get("desde") and r.get("hasta"):
                desde, hasta = (en_palabras(date.fromisoformat(r[k][:10])) for k in ("desde", "hasta"))
                fechas = f", entre el {desde} y el {hasta}"
            nivel, _, nombre = r["ambito"].partition(" ")
            lugar = f"{nivel} {nombre.title()}" if nivel in ("municipio", "vereda", "departamento") else r["ambito"]
            frases.append(f"Hay {r['total_mediciones']} mediciones de {r['gas']} ({lugar}){fechas}.")
    return "\n".join(dict.fromkeys(frases))


def _dice_como_descargar(frase: str) -> bool:
    return bool(_COMO_DESCARGAR.search(frase))


def _habla_del_excel(frase: str) -> bool:
    frase = frase.lower()
    return "excel" in frase or "xlsx" in frase or "botón de descarga" in frase
