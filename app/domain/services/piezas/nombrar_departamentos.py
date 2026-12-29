"""Nombra los departamentos si preguntaron por ellos y la respuesta solo dio el total de sitios.

A «¿en qué departamentos hay sitios?» el modelo contestó «hay 649 sitios en total», con los nombres a la vista."""
import re
from typing import Any

from app.domain.arquitectura.catalogo import HERRAMIENTA_SITIOS
from app.domain.services.piezas.dictado import plano
from app.domain.services.piezas.turno import PasoSalida, Turno

SIN_NOMBRE = "sin dato"  # así agrupa listar_sitios los que no tienen departamento registrado
_PREGUNTA_POR_ELLOS = re.compile(r"\bdepartamentos\b")


class NombrarDepartamentos(PasoSalida):
    def al_usar_herramienta(self, turno: Turno, nombre: str, argumentos: dict[str, Any],
                            resultado: dict[str, Any]) -> None:
        if nombre == HERRAMIENTA_SITIOS and resultado.get("nivel") == "departamento":
            turno.departamentos = resultado.get("elige_uno_de") or []

    def aplicar(self, turno: Turno, respuesta: str) -> str:
        con_nombre = [g for g in turno.departamentos if g["nombre"] != SIN_NOMBRE]
        if not con_nombre or not _PREGUNTA_POR_ELLOS.search(plano(turno.texto)):
            return respuesta
        dicho = plano(respuesta)
        if any(plano(g["nombre"]) in dicho for g in con_nombre):
            return respuesta  # los nombró: cuáles y cómo lo decide el modelo
        otros = sum(g["sitios"] for g in turno.departamentos if g["nombre"] == SIN_NOMBRE)
        aclara = f" Otros {otros} sitios no tienen el departamento registrado." if otros else ""
        return f"Hay sitios en {'; '.join(map(_con_sus_sitios, con_nombre))}.{aclara}\n\n{respuesta}"


def _con_sus_sitios(grupo: dict[str, Any]) -> str:
    sitios = f"{grupo['sitios']} {'sitio' if grupo['sitios'] == 1 else 'sitios'}"
    medidos = f", {grupo['con_mediciones']} con mediciones" if "con_mediciones" in grupo else ""
    return f"{grupo['nombre']} ({sitios}{medidos})"
