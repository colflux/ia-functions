"""Cómo se le declaran las herramientas al modelo.

Las declaraciones viajan en cada vuelta. Con las descripciones cortas del agente cambia solo el
texto y se quita del esquema lo que no aporta: nombres, tipos, obligatorios y valores permitidos
quedan igual. Sin ellas se declaran tal como las publica cada herramienta.
"""
import logging
from dataclasses import replace
from typing import Any

from app.domain.arquitectura.definicion import DescripcionCorta, Herramientas
from app.domain.models import ToolSpec

logger = logging.getLogger("uvicorn.error")

# Claves de un esquema que llevan dentro otros esquemas: por nombre, uno solo o en lista.
_POR_NOMBRE = ("properties", "$defs")
_UNO = ("items", "additionalProperties")
_VARIOS = ("anyOf", "oneOf", "allOf")


def declarar(tools: list[ToolSpec], definidas: Herramientas | None) -> list[ToolSpec]:
    """Las mismas herramientas, en el mismo orden, con el texto que pide el agente. La que no tiene
    descripción corta va con la original y queda un aviso en el registro."""
    if definidas is None or definidas.descripciones is None:
        return tools
    declaradas = []
    for tool in tools:
        corta = definidas.descripciones.get(tool.name)
        if corta is None:
            logger.warning("HERRAMIENTA %s sin descripción corta en «%s»: se declara con la original",
                           tool.name, definidas.archivo_descripciones)
            declaradas.append(tool)
        else:
            declaradas.append(_acortar(tool, corta))
    return declaradas


def _acortar(tool: ToolSpec, corta: DescripcionCorta) -> ToolSpec:
    esquema = _limpiar(tool.parameters)
    propiedades = esquema.get("properties", {})
    for nombre, texto in corta.parametros.items():
        if nombre not in propiedades:
            logger.warning("HERRAMIENTA %s no tiene el parámetro «%s» que describe su texto corto", tool.name, nombre)
        elif texto:
            propiedades[nombre]["description"] = texto
        else:
            propiedades[nombre].pop("description", None)
    return replace(tool, description=corta.descripcion, parameters=esquema)


def _limpiar(esquema: Any) -> Any:
    """Una copia sin los `title` generados ni los valores por defecto vacíos. El original no se toca:
    lo comparten todas las preguntas."""
    if not isinstance(esquema, dict):
        return esquema
    limpio = {}
    for clave, valor in esquema.items():
        if clave == "title" or (clave == "default" and (valor is None or valor is False or valor == "")):
            continue
        if clave in _POR_NOMBRE:
            limpio[clave] = {nombre: _limpiar(uno) for nombre, uno in valor.items()}
        elif clave in _UNO:
            limpio[clave] = _limpiar(valor)
        elif clave in _VARIOS:
            limpio[clave] = [_limpiar(uno) for uno in valor]
        else:
            limpio[clave] = valor
    return limpio
