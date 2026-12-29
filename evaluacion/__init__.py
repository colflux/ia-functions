"""Banco de evaluación del asistente: cargador, chequeos automáticos y formato de resultados.

Al importar el paquete (antes de que cualquier módulo importe app.config) se carga el ``.env`` de
la raíz del repositorio, el mismo de producción (``docker-compose.yml`` con ``env_file: .env`` y
``app/config.py`` con ``env_file = ".env"``): las llaves de la evaluación (bloque «Evaluación» de
``.env.example``) viven ahí. Solo se agregan las variables que el entorno no trae: el entorno real
manda sobre el archivo (como en pydantic-settings y en compose). Sin el archivo no hace nada (p. ej.
dentro del contenedor, donde compose ya pasó el ``.env`` como ``env_file``). ``EVAL_ARCHIVO_ENV``
cambia el archivo; vacía, no se carga ninguno (las pruebas la dejan vacía para no leer nunca el
``.env`` real).

Los precios no se piden aquí ni en la corrida ni en el juez: se ponen en el informe.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import MutableMapping

# python-dotenv: dependencia de pydantic-settings (requirements.txt), el mismo lector de .env de app/config.py.
from dotenv import dotenv_values

RAIZ_REPO = Path(__file__).resolve().parent.parent
ARCHIVO_ENV = RAIZ_REPO / ".env"
VARIABLE_ARCHIVO_ENV = "EVAL_ARCHIVO_ENV"
# Guardias que solo valen si vienen del entorno (compose de la evaluación o la línea de comandos),
# nunca del archivo: el .env es el mismo del stack local y de producción, y una
# EVAL_BASE_DESECHABLE=1 pegada ahí daría por desechable la base de ese .env.
SOLO_DEL_ENTORNO = frozenset({"EVAL_BASE_DESECHABLE", VARIABLE_ARCHIVO_ENV})


def ruta_env(entorno: MutableMapping[str, str] | None = None) -> Path | None:
    """El ``.env`` que se carga: el de ``EVAL_ARCHIVO_ENV`` si está definida (None si vacía) o el de
    la raíz del repositorio."""
    entorno = os.environ if entorno is None else entorno
    if VARIABLE_ARCHIVO_ENV in entorno:
        valor = entorno[VARIABLE_ARCHIVO_ENV].strip()
        return Path(valor) if valor else None
    return ARCHIVO_ENV


def cargar_env(ruta: Path | None, entorno: MutableMapping[str, str] | None = None) -> list[str]:
    """Agrega al entorno las variables del ``.env`` que el entorno no trae (el entorno manda) y
    devuelve sus nombres. Sin archivo, no hace nada. Las de ``SOLO_DEL_ENTORNO`` nunca se toman
    del archivo."""
    entorno = os.environ if entorno is None else entorno
    if ruta is None or not ruta.is_file():
        return []
    cargadas = []
    for nombre, valor in dotenv_values(ruta, interpolate=False).items():
        if valor is not None and nombre not in entorno and nombre not in SOLO_DEL_ENTORNO:
            entorno[nombre] = valor
            cargadas.append(nombre)
    return cargadas


cargar_env(ruta_env())
