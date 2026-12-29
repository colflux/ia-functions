"""Terminar siempre con una respuesta: las opciones `no_repetir_consultas` y `cierre_obligado` de un agente, y
`busquedas_despues` de la pieza documentos_previos.

«Háblame del sitio 105» gastó siete vueltas repitiendo consultas y no respondió nada. Aquí está lo que
se le dice al modelo en esos casos y cómo se reconoce que lo que escribió no es una respuesta. El
bucle lo lleva el orquestador.
"""
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import replace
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

INDICACION_ESCRITAS = """\
Escribiste consultas y resultados dentro de la respuesta: no se ejecutaron y esos datos no son reales. Si te falta un \
dato, llama a la herramienta. Si no, responde solo con los resultados que ya tienes en esta conversación, sin escribir \
llamadas ni JSON."""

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
    if consultas_escritas(texto) or _PROTOCOLO.search(plano) \
            or (_NOMBRE_EN_JSON.search(plano) and _ARGUMENTOS_EN_JSON.search(plano)):
        return True
    nombres = "|".join(map(re.escape, {*HERRAMIENTAS, *HERRAMIENTAS_OCULTAS, *(t.name for t in disponibles)}))
    return bool(re.search(rf"\b(?:{nombres})(?:\(|\W{{0,3}}\s*\{{)|<(?:{nombres})\b"
                          rf"|\b(?:action|acción|tool|function)\W{{1,5}}(?:{nombres})\b", plano, re.IGNORECASE)
                ) or _solo_argumentos(plano, disponibles)


def consultas_escritas(texto: str) -> bool:
    """Dos JSON pegados al empezar una línea: `{"limit": 1}{"mediciones": […]}`. El modelo escribió la consulta y
    se inventó el resultado. Quitar el JSON no basta: lo que sigue cuenta como cierto lo inventado."""
    decodificador = json.JSONDecoder()
    for llave in _LLAVE_AL_EMPEZAR.finditer(texto):
        inicio = llave.start(1)
        try:
            datos, largo = decodificador.raw_decode(texto[inicio:inicio + _MAX_ARGUMENTOS])
        except (ValueError, RecursionError):
            continue
        if datos and _OTRO_JSON.match(texto, inicio + largo):
            return True
    return False


def sin_restos(reply: ModelReply | None, disponibles: Iterable[ToolSpec]) -> ModelReply | None:
    """La respuesta sin los argumentos de llamadas que escribió antes, después o en medio del texto. Lo que
    sigue sin ser de un agente de mixta (su formato de hallazgos no se toca)."""
    if reply is None or reply.saturado or not reply.text or "texto_sin_formato" not in leer_hallazgos(reply.text):
        return reply
    limpio = quitar_argumentos(reply.text, disponibles)
    return reply if limpio is reply.text else replace(reply, text=limpio)


def _solo_argumentos(texto: str, disponibles: Iterable[ToolSpec]) -> bool:
    """Los argumentos de una llamada sin el nombre: un JSON cuyas claves son todas de una herramienta."""
    try:
        datos: Any = json.loads(_CERCO.sub("", texto))
    except (ValueError, RecursionError):
        return False
    return _es_argumentos(datos, disponibles)


def _es_argumentos(datos: Any, disponibles: Iterable[ToolSpec]) -> bool:
    """Un objeto no vacío cuyas claves son todas parámetros de alguna herramienta disponible."""
    return (isinstance(datos, Mapping) and bool(datos)
            and any(set(datos) <= set(t.parameters.get("properties") or {}) for t in disponibles))


# Una línea que empieza con el cerco de un bloque de código (```json), o nada: el JSON va en su propia línea.
_ABRE = re.compile(r"(?:^|\n)[ \t]*(?P<cerco>```[\w-]*[ \t]*\n[ \t]*)?\Z")
_LLAVE_AL_EMPEZAR = re.compile(r"^[ \t]*(\{)", re.MULTILINE)  # un JSON solo en su línea empieza así
_OTRO_JSON = re.compile(r'[ \t]*\{\s*"')
_MAX_ARGUMENTOS = 2000  # los argumentos de una llamada son cortos: no se lee más allá
_CIERRA = re.compile(r"[ \t]*(?P<cerco>\n[ \t]*```)?[ \t]*(?=\n|\Z)")


def quitar_argumentos(texto: str, disponibles: Iterable[ToolSpec]) -> str:
    """El texto sin los JSON de argumentos que van solos en una línea (con o sin su cerco de código). Un JSON
    metido en una frase, o cuyas claves no son de ninguna herramienta, se queda: puede ser un ejemplo. Si no
    quitó nada, devuelve el texto tal cual."""
    disponibles = list(disponibles)
    decodificador = json.JSONDecoder()
    partes: list[str] = []
    cortado = 0  # hasta dónde ya se copió el texto
    for llave in _LLAVE_AL_EMPEZAR.finditer(texto):
        inicio = llave.start(1)
        if inicio < cortado:
            continue
        try:
            datos, largo = decodificador.raw_decode(texto[inicio:inicio + _MAX_ARGUMENTOS])
        except (ValueError, RecursionError):
            continue
        fin = inicio + largo
        # El cerco, si lo hay, está en la línea de antes: no hace falta mirar más atrás.
        linea_anterior = texto.rfind("\n", 0, max(llave.start() - 1, 0))
        abre = _ABRE.search(texto, max(linea_anterior, 0), inicio)
        cierra = _CIERRA.match(texto, fin)
        if not abre or not cierra or not _es_argumentos(datos, disponibles):
            continue  # en una frase, con texto antes en la línea: se deja
        if bool(abre.group("cerco")) != bool(cierra.group("cerco")):
            continue  # un cerco sin el otro no es un bloque de código: se deja
        ini = abre.start() if abre.group("cerco") else inicio
        partes.append(texto[cortado:ini])
        cortado = cierra.end()
    if not partes:
        return texto
    partes.append(texto[cortado:])
    return re.sub(r"\n{3,}", "\n\n", "".join(partes)).strip()
