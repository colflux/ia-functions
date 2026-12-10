"""Banco de evaluación del asistente: cargador, chequeos automáticos y formato de resultados.

Al importar el paquete (antes de que cualquier módulo importe app.config) se valida PRECIOS_LLM,
si está definida: con un valor que no es JSON (p. ej. «COMPLETAR» de la plantilla) la
configuración de la app fallaría con una traza larga. En su lugar se explica qué corregir y se
sale con código 2. Sin la variable no hace nada.

El mensaje depende de quién corre: el juez (``python -m evaluacion.juez``) carga
~/colflux-eval/juez.env, con el precio de JEV; los demás módulos, ~/colflux-eval/eval.env, con
el precio del modelo del bot. Si no se puede saber qué módulo corre, menciona ambos.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

VARIABLE_PRECIOS = "PRECIOS_LLM"
MODULO_JUEZ = "evaluacion.juez"
_INICIO = "No se pudo empezar: PRECIOS_LLM no es un JSON válido (¿quedó «COMPLETAR»?)."
_EJEMPLO_BOT = "PRECIOS_LLM='{\"gpt-oss-120b\": [0.35, 0.75]}'"
_EJEMPLO_JUEZ = "PRECIOS_LLM='{\"jev-1.13.0\": [<precio de entrada>, 0]}'"
_UNIDAD = "USD por millón de tokens, [entrada, salida], con punto decimal"
MENSAJE_PRECIOS_BOT = (f"{_INICIO} Ejemplo: {_EJEMPLO_BOT} ({_UNIDAD}). Corrige ~/colflux-eval/eval.env.")
MENSAJE_PRECIOS_JUEZ = (f"{_INICIO} Forma: {_EJEMPLO_JUEZ} ({_UNIDAD}; la salida de JEV va en 0). "
                        "Corrige ~/colflux-eval/juez.env.")
MENSAJE_PRECIOS = (f"{_INICIO} Para el bot: {_EJEMPLO_BOT} en ~/colflux-eval/eval.env. Para el juez: "
                   f"{_EJEMPLO_JUEZ} en ~/colflux-eval/juez.env ({_UNIDAD}; la salida de JEV va en 0). "
                   "Corrige el archivo que cargaste.")

# Opciones del intérprete que llevan su valor en el elemento siguiente (p. ej. «-W ignore»).
_OPCIONES_CON_VALOR = frozenset({"-W", "-X", "-Q"})


def _es_numero(valor: object) -> bool:
    return isinstance(valor, (int, float)) and not isinstance(valor, bool) and valor >= 0


def precios_validos(valor: str) -> bool:
    """El texto de PRECIOS_LLM tiene la forma ``{"modelo": [entrada, salida]}`` (USD por millón de
    tokens, números no negativos)."""
    try:
        datos = json.loads(valor)
    except ValueError:
        return False
    return isinstance(datos, dict) and all(
        isinstance(modelo, str) and modelo.strip() and isinstance(par, list) and len(par) == 2
        and all(_es_numero(x) for x in par)
        for modelo, par in datos.items()
    )


def modulo_en_ejecucion(orig_argv: list[str] | None = None, argv: list[str] | None = None) -> str | None:
    """El módulo que corre (p. ej. «evaluacion.juez»), o None si no se puede saber.

    Este paquete se importa mientras Python todavía busca el módulo de ``-m`` (``sys.argv[0]``
    vale «-m» en ese momento y ``__main__`` aún no es el módulo), así que se lee la línea de
    comandos original (``sys.orig_argv``). Con un archivo («python evaluacion/juez.py») se
    deduce de su ruta; con ``-c``, la consola o pytest no se sabe."""
    orig = list(getattr(sys, "orig_argv", None) or []) if orig_argv is None else list(orig_argv)
    argv = list(sys.argv) if argv is None else list(argv)
    i = 1
    while i < len(orig):
        a = orig[i]
        if a == "-m":
            return orig[i + 1] if i + 1 < len(orig) else None
        if a.startswith("-m") and not a.startswith("--"):
            return a[2:] or None
        if a == "-c" or a == "-" or not a.startswith("-"):
            break
        i += 2 if a in _OPCIONES_CON_VALOR else 1
    script = argv[0] if argv else ""
    if script and script not in ("-c", "-m", "-") and script.endswith(".py"):
        ruta = Path(script)
        if ruta.parent.name == "evaluacion":
            return f"evaluacion.{ruta.stem}"
    return None


def mensaje_precios(modulo: str | None) -> str:
    """El mensaje para PRECIOS_LLM inválida según quién corre: el juez (juez.env, ejemplo de JEV),
    otro módulo de la evaluación (eval.env, ejemplo del bot) o, si no se sabe, ambos."""
    if modulo == MODULO_JUEZ:
        return MENSAJE_PRECIOS_JUEZ
    if modulo and modulo.startswith("evaluacion.") and modulo != "evaluacion.__main__":
        return MENSAJE_PRECIOS_BOT
    return MENSAJE_PRECIOS


def validar_precios_del_entorno(entorno: dict[str, str] | None = None, modulo: str | None = None) -> str | None:
    """El mensaje de error si PRECIOS_LLM está definida y no sirve; None si sirve o no está.
    ``modulo``: quién corre (ver ``mensaje_precios``)."""
    entorno = os.environ if entorno is None else entorno
    if VARIABLE_PRECIOS not in entorno:
        return None
    return None if precios_validos(entorno[VARIABLE_PRECIOS]) else mensaje_precios(modulo)


_error_precios = validar_precios_del_entorno(modulo=modulo_en_ejecucion())
if _error_precios:
    print(_error_precios, file=sys.stderr)
    raise SystemExit(2)
