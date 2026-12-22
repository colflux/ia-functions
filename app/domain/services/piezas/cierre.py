"""Terminar siempre con una respuesta: las opciones `no_repetir_consultas` y `cierre_obligado` de un agente, y
`busquedas_despues` de la pieza documentos_previos.

«Háblame del sitio 105» gastó siete vueltas repitiendo consultas y no respondió nada. Aquí está lo que
se le dice al modelo en esos casos y cómo se reconoce que lo que escribió no es una respuesta. El
bucle lo lleva el orquestador.
"""
import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

from app.domain.arquitectura.catalogo import HERRAMIENTAS, HERRAMIENTAS_OCULTAS
from app.domain.models import ModelReply, ToolSpec
from app.domain.services.piezas.varios_agentes import leer_hallazgos

NOTA_REPETIDA = ("Ya tienes el resultado de esta misma consulta más arriba: no se repitió. Responde con lo que tienes "
                 "o consulta con otros argumentos.")
NOTA_SIN_MAS_BUSQUEDAS = ("No se ejecutó: en esta pregunta ya se buscó en los documentos y no se puede buscar más, "
                          "tampoco con otras palabras. Responde con lo que ya tienes y di qué no encontraste.")
INDICACION_CIERRE = """\
Ya no puedes pedir más herramientas: responde ahora, en el formato que se te pidió y solo con los resultados que ya \
tienes en esta conversación. Di qué no encontraste o no alcanzaste a consultar. No inventes datos ni escribas \
llamadas a herramientas."""

# Lo que escribe un modelo que imita el protocolo de herramientas, según de cuál lo haya aprendido.
_PROTOCOLO = re.compile(
    r"<\|\w+\|>|</?(?:\w+:)?(?:tool_calls?|tool_use|function_calls?|function=|invoke\b)|\[/?TOOL_CALLS?\]"
    r"|\bfunctions\.\w|```\s*tool_code|\"(?:tool_calls|function_call)\"\s*:", re.IGNORECASE)
_NOMBRE_EN_JSON = re.compile(
    r"\"(?:name|tool|tool_name|function|recipient_name|nombre|herramienta)\"\s*:\s*[\"{]", re.IGNORECASE)
_ARGUMENTOS_EN_JSON = re.compile(
    r"\"(?:arguments|parameters|args|input|tool_input|argumentos|parametros|parámetros)\"\s*:", re.IGNORECASE)
_CERCO = re.compile(r"^```\w*\s*|\s*```$")


def es_respuesta(reply: ModelReply, disponibles: Iterable[ToolSpec]) -> bool:
    """Si lo que devolvió el modelo se puede entregar: hay texto y no es una llamada, ni de verdad ni
    escrita. El texto que acompaña una llamada tampoco sirve: anuncia lo que iba a consultar."""
    texto = (reply.text or "").strip()
    return bool(texto) and not reply.tool_calls and not llamada_escrita(texto, disponibles)


def llamada_escrita(texto: str, disponibles: Iterable[ToolSpec]) -> bool:
    """El texto trae una llamada a una herramienta en vez de una respuesta, o además de ella."""
    if "texto_sin_formato" not in leer_hallazgos(texto):
        return False  # lo que entrega un agente de una mixta: puede citar una consulta como fuente
    disponibles = list(disponibles)
    plano = texto.replace("\\_", "_")  # en Markdown, el guion bajo a veces va escapado
    if _PROTOCOLO.search(plano) or (_NOMBRE_EN_JSON.search(plano) and _ARGUMENTOS_EN_JSON.search(plano)):
        return True
    nombres = "|".join(map(re.escape, {*HERRAMIENTAS, *HERRAMIENTAS_OCULTAS, *(t.name for t in disponibles)}))
    return bool(re.search(rf"\b(?:{nombres})(?:\(|\W{{0,3}}\s*\{{)|<(?:{nombres})\b"
                          rf"|\b(?:action|acción|tool|function)\W{{1,5}}(?:{nombres})\b", plano, re.IGNORECASE)
                ) or _solo_argumentos(plano, disponibles)


def _solo_argumentos(texto: str, disponibles: Iterable[ToolSpec]) -> bool:
    """Los argumentos de una llamada sin el nombre: un JSON cuyas claves son todas de una herramienta."""
    try:
        datos: Any = json.loads(_CERCO.sub("", texto))
    except (ValueError, RecursionError):
        return False
    return isinstance(datos, Mapping) and any(set(datos) <= set(t.parameters.get("properties") or {})
                                              for t in disponibles)
