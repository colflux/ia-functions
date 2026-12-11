"""Informe de la línea base: junta de 1 a 3 corridas juzgadas y deja un HTML y un JSON.

    .venv/bin/python -m evaluacion.informe --corridas evaluacion/resultados/<c1> [<c2> <c3>] --salida <carpeta> \
        [--precios '{"gpt-oss-120b": [E, S], "jev-1.13.0": [E, S]}' --fecha-precios AAAA-MM-DD]

(E y S: USD por millón de tokens de entrada y de salida, consultados en la página de precios de
cada proveedor el día de --fecha-precios.)

Cada corrida es la carpeta de evaluacion/resultados/<id>/ (o su corrida.json) con el juicio al
lado (corrida.juez.json). Las corridas tienen que ser repeticiones de la misma configuración: el
mismo banco, las mismas preguntas (--solo/--max), prompt, copia de la API, wiki, corpus (huella y
fragmentos por colección), registro de herramientas, herramientas auxiliares, proveedor y modelo,
embeddings, top_k, parecido mínimo (min_score) y demás parámetros de «configuracion», y el mismo
juez (con su huella, umbral, confianza y largo máximo). Del banco se compara la huella sin las
preguntas puntuales del juez (sha256_sin_puntuales: agregar o corregir puntuales no cambia lo que
se mide); si alguna corrida no la guarda, la huella completa. Si no, el informe no se arma
(código 2). Las preguntas que el juez juzgó con cambios aceptados en lo que se mide
(--aceptar-cambios del juez) van marcadas en el detalle y en las alertas.

El commit del código (git) puede cambiar entre repeticiones solo si no cambió lo que se mide: el
informe compara los commits con git diff --name-only y no se arma si cambiaron app/,
evaluacion/*.py o los requirements*.txt (de la raíz o de evaluacion/); si solo cambió
documentación, o si git no está o no conoce el commit, avisa. Las versiones que devolvió el
proveedor del juez (modelos_devueltos) pueden cambiar: solo se avisa.

Tampoco se arma si hay juicios más viejos que su corrida: el juez dice SATURADO o ERROR_CORRIDA de
una pregunta que en la corrida ya tiene respuesta (se repitió con --repetir-saturadas), o la huella
de la respuesta que juzgó (respuesta_sha256) no es la de la respuesta actual. Hay que volver a
juzgar esa repetición.

Deja en --salida (fuera del repositorio o dentro de evaluacion/resultados/ o evaluacion/datos/, que
git ignora):

- informe.json: todos los números (esquema ESQUEMA_INFORME), con el vector por pregunta para
  comparar después otra configuración de forma pareada.
- informe.html: los mismos números para leer o imprimir, autocontenido (sin recursos externos;
  funciona sin red). Trae los tokens de cada componente y un JS en línea que recalcula el costo
  al editar los precios de la sección «Costo» (y los guarda en la dirección, tras #, para
  compartirla). Solo lleva ids, resultados y motivos cortos: nunca las respuestas del bot. Arriba va
  lo que se pega en el informe mensual, en lenguaje del lector; los comandos, los códigos HTTP y
  las causas técnicas van en «Avisos técnicos», en el anexo (y en la consola). Las rutas van
  relativas a la raíz del repositorio o con ~ (nunca con la carpeta personal completa).

Cifra principal (precisión: respuestas correctas): se toman las preguntas calificadas por el juez
en TODAS las repeticiones (la intersección); cada pregunta tiene un puntaje = fracción de
repeticiones en que fue correcta, y la precisión es el promedio de esos puntajes. El intervalo de
confianza del 95 % sale de remuestrear preguntas (bootstrap de percentiles, semilla fija). El
mínimo y el máximo entre repeticiones se dan solo como estabilidad. Las respuestas fallidas del
bot (fallos_bot: el proveedor rechazó la petición del bot, o al repetirla volvió a no responder a
tiempo) cuentan como incorrectas.

Fuera de la precisión y reportado aparte (cada pregunta con un solo motivo por repetición): falta
de insumo, no ejecutadas, errores del banco, SATURADO y fallas técnicas (infraestructura), FAILED
del juez, sin respuesta de referencia, preguntas «en prueba» (provisional en el banco) y las que
no se calificaron en todas las repeticiones. Con --solo solo cuentan las preguntas elegidas. No
llama a ningún modelo ni usa la red.

Cifras provisionales: sin segunda opinión, con una concordancia estimada bajo la meta, con la
segunda opinión sin terminar o anterior al último juicio de su repetición (candidatas_sha256 de
segunda_opinion.json distinta de la del juicio actual), sin una verificación de la copia de la API
hecha después de todas las repeticiones que diga que los datos no cambiaron, o con preguntas
saturadas o con falla técnica sin repetir en alguna repetición.

Verificación de la copia de la API: basta UNA verificación hecha después de la última repetición,
sobre la misma copia (misma huella y mismo servidor), guardada en la carpeta de cualquiera de las
repeticiones (verificacion_copia.json o su historial verificaciones_copia.jsonl): vale para todas
las repeticiones que terminaron antes de ella. Si alguna verificación de esa copia encontró datos
cambiados, el informe no es válido.

Costo: las corridas y los juicios guardan solo tokens. El consumo pagado sale del libro de consumo
de cada carpeta (consumo_bot.jsonl, consumo_juez.jsonl) o, si no está, del total pagado que
registra la corrida o el juicio; el costo es tokens × precio de cada modelo (USD por millón de
tokens). Con --precios (y --fecha-precios, el día en que se consultaron) el costo queda en
informe.json y prellenado en el HTML; sin ellos el JSON lleva solo tokens y el HTML muestra «sin
precio» hasta que se pongan los precios en sus campos. Sin el precio de un modelo con tokens, el
costo es «sin precio», nunca 0. La precisión no depende de los precios.

Código de salida:
  0  informe listo. Puede tener cifras provisionales por algo que todavía falta hacer (la segunda
     opinión o la verificación de la copia): complétalo y ármalo de nuevo.
  1  informe armado pero NO listo para publicar: hay que repetir algo ya hecho. Los datos de la API
     cambiaron (NO VÁLIDO), quedan preguntas saturadas o con falla técnica sin repetir, o la
     segunda opinión es anterior al último juicio.
  2  no se pudo armar (dice por qué).
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import html
import inspect
import json
import math
import random
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from evaluacion import concordancia as conc
from evaluacion.rubrica import describir_unidades
from evaluacion.capturar_api import ErrorCaptura, validar_salida
from evaluacion.esquema import (ARCHIVO_CONSUMO_BOT, ARCHIVO_CORRIDA, clases_llamadas, entorno_git, escribir_atomico,
                                leer_corrida, motivo_error_so, sumar_libro, tokens_por_modelo)

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        ZONA_COLOMBIA: Any = ZoneInfo("America/Bogota")
    except ZoneInfoNotFoundError:  # sin base de zonas: Colombia no tiene horario de verano
        ZONA_COLOMBIA = timezone(timedelta(hours=-5), "COT")
except ImportError:  # pragma: no cover
    ZONA_COLOMBIA = timezone(timedelta(hours=-5), "COT")

ESQUEMA_INFORME = "colflux-eval-informe/2"
ARCHIVO_JSON = "informe.json"
ARCHIVO_HTML = "informe.html"
ARCHIVO_JUEZ = "corrida.juez.json"
ARCHIVO_VERIFICACION = "verificacion_copia.json"
ARCHIVO_HISTORIAL_VERIFICACION = "verificaciones_copia.jsonl"
ARCHIVO_SEGUNDA_CSV = "segunda_opinion.csv"
ARCHIVO_SEGUNDA_JSON = "segunda_opinion.json"
ARCHIVO_LIBRO_BOT = ARCHIVO_CONSUMO_BOT
ARCHIVO_LIBRO_JUEZ = "consumo_juez.jsonl"
MAX_REPETICIONES = 3
MAX_NOTA = 160
TITULO = "Línea base del asistente de COLFLUX"
REMUESTREOS = 2000
SEMILLA = 20261201
# Opción del ejecutor que vuelve a correr las saturadas y las fallas técnicas de una corrida.
OPCION_REPETIR = "--repetir-saturadas"
RAIZ_REPO = Path(__file__).resolve().parent.parent
TIEMPO_GIT_S = 10
# Lo que, si cambia entre commits, cambia lo que se mide (rutas relativas a la raíz del repo): el
# código del bot, el de la evaluación y las dependencias que fijan sus versiones.
CODIGO_MEDIDO = re.compile(r"app/.+|evaluacion/[^/]+\.py|(?:evaluacion/)?requirements[^/]*\.txt")
CODIGO_MEDIDO_TEXTO = "app/, evaluacion/*.py ni los requirements*.txt"
# Comandos con la forma de evaluacion/GUIA_CORRIDA.txt, desde la raíz del repositorio: el ejecutor
# corre en el contenedor api; el juez y el resto, con el .venv (las llaves salen del .env de la raíz).
PYTHON = ".venv/bin/python"
CONTENEDOR = ("docker compose --env-file .env -f evaluacion/compose.eval.yml run --rm --no-deps "
              "-e EVAL_BASE_DESECHABLE=1 -e WIKI_URL= api")
# En el contenedor el repositorio está en /app: una ruta absoluta de ahí se muestra relativa a la raíz.
RAIZ_DOCKER = "/app/"

JUZGADA, FAILED, SATURADO = "JUZGADA", "FAILED", "SATURADO"
ERROR_CORRIDA, NO_REFERENCE, FALTA_INSUMO = "ERROR_CORRIDA", "NO_REFERENCE", "FALTA_INSUMO"
CORRECTA, PARCIAL, INCORRECTA = "correcta", "parcial", "incorrecta"
CRITERIOS = ("exactitud", "herramienta", "unidades", "alcance", "claridad")
AUSENTE = "no_corrio"

# Lo que debe ser igual en todas las repeticiones (camino dentro de corrida.json), con su artículo.
CLAVES_CORRIDA = [
    (("corrida", "opciones", "solo"), "la lista de preguntas elegidas con --solo"),
    (("corrida", "opciones", "max_preguntas"), "el máximo de preguntas (--max)"),
    (("copia_api", "sha256"), "la huella de la copia de la API"),
    (("entorno", "llm", "proveedor"), "el proveedor del modelo"),
    (("entorno", "llm", "modelo"), "el modelo del bot"),
    (("entorno", "llm", "respaldo"), "el proveedor de respaldo"),
    (("entorno", "embeddings", "modelo"), "el modelo de embeddings"),
    (("entorno", "embeddings", "dimension"), "la dimensión de los embeddings"),
    (("entorno", "sesion"), "el modo de sesión"),
    (("entorno", "wiki", "search_index", "sha256"), "la huella de la wiki"),
    (("entorno", "anexos"), "los anexos cargados"),
]
# De «configuracion» se comparan todas las claves menos estas: las primeras no cambian lo que se
# mide (la huella del prompt y el top_k/modelo efectivos ya se comparan); «git» se compara con git
# (``_comparar_commits``); «precios» y «precios_fecha» (de corridas viejas) no se usan; el corpus y el registro de
# herramientas se comparan aparte (``_corpus`` y
# ``_registro_mcp``), porque la corrida los guarda también en ``entorno``.
CONFIGURACION_IGNORADA = {"prompt_ruta", "prompt_origen", "top_k_inyectado", "modelo_inyectado", "origen_consumo",
                          "git", "precios", "precios_fecha", "corpus_sha256", "corpus_fragmentos",
                          "herramientas_registro"}
NOMBRE_CONFIGURACION = {
    "prompt_sha256": "la huella del prompt (prompt_sha256)",
    "top_k": "el número de fragmentos del RAG (top_k)",
    "min_score": "el parecido mínimo del RAG (min_score)",
    "modelo": "el modelo efectivo del bot (modelo)",
    "herramientas_auxiliares": "la lista de herramientas auxiliares (herramientas_auxiliares)",
}
CLAVES_JUEZ = [
    (("rubrica_sha256",), "la huella del juez (rúbrica y parámetros)"),
    (("juez", "proveedor"), "el proveedor del juez"),
    (("juez", "modelo"), "la versión del juez"),
    (("umbral",), "el umbral del juez"),
    (("confianza_min",), "la confianza mínima del juez"),
    (("max_chars",), "el tope de caracteres del juez (max_chars)"),
    (("max_palabras",), "el largo máximo de la respuesta (max_palabras)"),
]
# Nombres de la configuración para el umbral de parecido del RAG (el primero que exista).
CLAVES_UMBRAL_RAG = ("min_score", "umbral", "retrieval_min_score", "umbral_rag")

CATEGORIAS = {"proyecto": "Proyecto", "datos": "Datos", "herramienta": "Herramientas", "mixta": "Mixtas",
              "limite": "Límites", "fuera_de_alcance": "Fuera de alcance"}
NOMBRE_CRITERIO = {
    "exactitud": "Exactitud (datos y hechos correctos)",
    "herramienta": "Herramienta adecuada",
    "unidades": "Unidades bien puestas",
    "alcance": "Alcance (se niega solo cuando debe)",
    "claridad": "Claridad y largo",
}
CRITERIO_CORTO = {"exactitud": "exactitud", "herramienta": "herramienta", "unidades": "unidades",
                  "alcance": "alcance", "claridad": "claridad o largo"}
ORIGEN_PROMPT = {"produccion": "el de producción", "archivo": "de un archivo"}
NOMBRE_ESTADO = {
    CORRECTA: "correcta", PARCIAL: "parcial", INCORRECTA: "incorrecta",
    FAILED: "el juez no pudo", SATURADO: "saturada", ERROR_CORRIDA: "falla técnica",
    NO_REFERENCE: "sin referencia", FALTA_INSUMO: "falta de insumo", AUSENTE: "no se corrió",
}
# Motivos de «Fuera de la precisión», en orden de prioridad: cada pregunta va en uno solo.
MOTIVOS_FUERA = [
    ("falta_insumo_no_corrio", "Falta de insumo: no se corrió"),
    ("falta_insumo_corrio", "Falta de insumo: corrió, pero no se califica"),
    ("error_banco", "Error del banco de preguntas (hay que corregir la pregunta)"),
    ("no_ejecutada", "No se ejecutó por otro motivo"),
    ("saturada", "Saturada: el proveedor no atendió"),
    ("falla_tecnica", "Falla técnica en la corrida"),
    ("juez_fallo", "El juez no pudo calificarla"),
    ("sin_referencia", "Sin respuesta de referencia en el banco"),
    ("sin_juicio", "Corrió, pero no está en el juicio"),
    ("provisional", "En prueba: pregunta nueva del banco (se califica aparte)"),
]
NOMBRE_MOTIVO_COSTO = {
    "consumo_perdido": "hubo llamadas cuyo consumo no quedó registrado (una pregunta que falló a mitad o un "
                       "juicio que no se completó)",
    "libro_ilegible": "el libro de consumo tiene líneas que no se pudieron leer",
}
PIEZAS_LEGIBLES = {"datos_api": "los datos de la API", "wiki": "la wiki", "diccionario": "el diccionario",
                   "sesion_reportador": "la sesión de reportador", "telegram_grupo": "un grupo de Telegram"}


class ErrorInforme(Exception):
    """Algo que impide armar el informe (se muestra a la persona, sin traza)."""


@dataclass
class Repeticion:
    """Una corrida con su juicio y los archivos opcionales que la acompañan."""
    corrida: dict[str, Any]
    juez: dict[str, Any]
    verificacion: dict[str, Any] | None = None   # verificacion_copia.json de su carpeta
    verificaciones: list[dict[str, Any]] = field(default_factory=list)  # su historial (jsonl)
    segunda_muestra: dict[str, bool | str] | None = None
    segunda_info: dict[str, Any] | None = None
    nombre: str = ""
    carpeta: str = ""
    segunda_pesos: dict[str, float] | None = None
    libro_bot: list[dict[str, Any]] | None = None
    libro_juez: list[dict[str, Any]] | None = None
    libro_bot_ilegibles: int = 0
    libro_juez_ilegibles: int = 0
    tipos_banco: dict[str, str] = field(default_factory=dict)

    @property
    def id(self) -> str:
        return str((self.corrida.get("corrida") or {}).get("id") or self.nombre)


# ---------------------------------------------------------------- utilidades

def _toma(datos: Any, camino: tuple[str, ...]) -> Any:
    for clave in camino:
        datos = datos.get(clave) if isinstance(datos, dict) else None
    return datos


def _r(valor: float | None, decimales: int = 6) -> float | None:
    return None if valor is None else round(valor, decimales)


def _tasa(parte: float, total: int) -> float | None:
    return _r(parte / total) if total else None


def agregar(valores: list[float | None]) -> dict[str, Any]:
    """Promedio, mínimo y máximo de una lista (sin los None), sin redondear antes de promediar."""
    v = [x for x in valores if x is not None]
    if not v:
        return {"promedio": None, "minimo": None, "maximo": None, "repeticiones": 0}
    return {"promedio": _r(sum(v) / len(v)), "minimo": _r(min(v)), "maximo": _r(max(v)), "repeticiones": len(v)}


def percentil(valores: list[float], q: float) -> float | None:
    """Percentil con interpolación lineal (el mismo método del ejecutor)."""
    if not valores:
        return None
    orden = sorted(valores)
    k = (len(orden) - 1) * q
    abajo, arriba = math.floor(k), math.ceil(k)
    if abajo == arriba:
        return orden[int(k)]
    return orden[abajo] + (orden[arriba] - orden[abajo]) * (k - abajo)


def bootstrap(puntajes: list[float], *, remuestreos: int = REMUESTREOS, semilla: int = SEMILLA) -> list[float] | None:
    """Intervalo de confianza del 95 % del promedio, remuestreando preguntas con reemplazo
    (bootstrap de percentiles). Determinista: el mismo generador con semilla fija en cada llamada."""
    if not puntajes:
        return None
    n = len(puntajes)
    rng = random.Random(semilla)
    medias = [sum(rng.choices(puntajes, k=n)) / n for _ in range(remuestreos)]
    return [_r(percentil(medias, 0.025)), _r(percentil(medias, 0.975))]


def _corto(texto: Any, largo: int = MAX_NOTA) -> str:
    texto = " ".join(str(texto or "").split())
    return texto if len(texto) <= largo else texto[: largo - 1].rstrip() + "…"


def _plural(n: int, singular: str, plural: str | None = None) -> str:
    return f"{_num(n)} {singular if n == 1 else (plural or singular + 's')}"


def _motivo_omision(motivo: Any) -> str:
    """«falta anexo:x.txt, falta datos_api» → «falta el anexo x.txt, faltan los datos de la API»."""
    partes = []
    for parte in str(motivo or "").split(", "):
        if parte.startswith("falta anexo:"):
            partes.append(f"falta el anexo {parte[len('falta anexo:'):]}")
        elif parte.startswith("falta ") and parte[6:] in PIEZAS_LEGIBLES:
            pieza = PIEZAS_LEGIBLES[parte[6:]]
            partes.append(("faltan " if pieza.startswith("los ") else "falta ") + pieza)
        else:
            partes.append(parte)
    return _corto(", ".join(p for p in partes if p))


def ruta_legible(ruta: str | Path | None) -> str:
    """Una ruta para mostrar (anexo, informe.json y consola) sin la carpeta personal completa:
    relativa a la raíz del repositorio (los comandos de la guía corren desde ahí), con ``~`` si
    está en la carpeta personal, y una ruta del contenedor (``/app/...``) relativa a la raíz.
    Si no es ninguna de esas, tal cual."""
    texto = str(ruta or "")
    if not texto or texto.startswith("~"):
        return texto
    if texto.startswith(RAIZ_DOCKER):
        return texto[len(RAIZ_DOCKER):]
    try:
        absoluta = Path(texto).resolve()
    except (OSError, RuntimeError):
        return texto
    try:
        return absoluta.relative_to(RAIZ_REPO).as_posix()
    except ValueError:
        pass
    try:
        return "~/" + absoluta.relative_to(Path.home()).as_posix()
    except (ValueError, RuntimeError, KeyError):
        return str(absoluta)


def arg_ruta(ruta: str | Path | None, si_falta: str = "<carpeta>") -> str:
    """``ruta_legible`` lista para pegar en la terminal (entre comillas si hace falta, sin perder
    el ``~`` del comienzo, que la terminal tiene que expandir)."""
    texto = ruta_legible(ruta)
    if not texto:
        return si_falta
    if texto.startswith("~/"):
        return "~/" + shlex.quote(texto[2:])
    return shlex.quote(texto)


def comando_juez(carpeta: str | Path | None, si_falta: str = "<carpeta>") -> str:
    """El juez como en la guía, fuera de Docker (paso 12; la llave sale del .env)."""
    return f"{PYTHON} -m evaluacion.juez --judge {arg_ruta(carpeta, si_falta)}"


def comando_repetir(carpeta: str | Path | None, si_falta: str = "<carpeta>") -> str:
    """El ejecutor en el contenedor, repitiendo saturadas y fallas técnicas (paso 10)."""
    return (f"{CONTENEDOR} python -m evaluacion.ejecutar --reanudar {arg_ruta(carpeta, si_falta)} "
            f"{OPCION_REPETIR}")


def comando_segunda(carpeta: str | Path | None, *, rehacer: bool = False) -> str:
    """La segunda opinión fuera de Docker (paso 13)."""
    return (f"{PYTHON} -m evaluacion.segunda_opinion --corrida {arg_ruta(carpeta, '<carpeta de la Rep. 1>')}"
            + (" --rehacer" if rehacer else ""))


def _nota_juez(juicio: dict[str, Any]) -> str:
    """Motivo del juez en palabras: «exactitud no cumple, claridad no cumple» → «falla en exactitud y
    claridad o largo»; los demás estados con su explicación."""
    outcome, motivo = juicio.get("outcome"), " ".join(str(juicio.get("motivo") or "").split())
    if outcome == JUZGADA:
        fallan = [CRITERIO_CORTO.get(n, n) for n in CRITERIOS
                  if ((juicio.get("criterios") or {}).get(n) or {}).get("aplica")
                  and not ((juicio.get("criterios") or {}).get(n) or {}).get("cumple")]
        if fallan:
            return "falla en " + (" y ".join(fallan) if len(fallan) <= 2 else ", ".join(fallan[:-1]) + " y " + fallan[-1])
        return _corto(motivo)
    if outcome == FAILED:  # el motivo técnico va al anexo («Causas técnicas»)
        return "el juez no pudo calificarla"
    if outcome == SATURADO:
        return "el proveedor del modelo no atendió (saturado)"
    if outcome == ERROR_CORRIDA:
        return "falla técnica en la corrida"
    if outcome == NO_REFERENCE:
        return "el banco no tiene respuesta esperada"
    if outcome == FALTA_INSUMO:
        resto = motivo.removeprefix("falta de insumo:").strip()
        return _corto(f"falta de insumo: {resto}" if resto else "falta de insumo")
    return _corto(motivo)


# ---------------------------------------------------------------- comparabilidad

def _normal(valor: Any) -> str:
    if isinstance(valor, list):
        valor = sorted(valor, key=lambda x: json.dumps(x, sort_keys=True))
    return json.dumps(valor, sort_keys=True)


def _corto_valor(valor: Any) -> str:
    if valor is None:
        return "sin dato"
    if isinstance(valor, str) and len(valor) >= 32 and all(c in "0123456789abcdef" for c in valor):
        return valor[:12]  # huella
    return _corto(json.dumps(valor, ensure_ascii=False) if not isinstance(valor, str) else valor, 80)


def _corpus(corrida: dict[str, Any]) -> dict[str, Any]:
    """Huella y fragmentos por colección del corpus que consultó el bot. La corrida los guarda en
    ``configuracion.corpus_sha256``/``corpus_fragmentos`` y en ``entorno.corpus`` (con ``motivo``
    si la huella no se pudo calcular); manda la configuración."""
    conf = corrida.get("configuracion") or {}
    ent = _toma(corrida, ("entorno", "corpus"))
    ent = ent if isinstance(ent, dict) else {}
    fragmentos = conf.get("corpus_fragmentos") or ent.get("por_coleccion")
    total = ent.get("fragmentos")
    if total is None and isinstance(fragmentos, dict):
        total = sum(int(n or 0) for n in fragmentos.values())
    return {"sha256": conf.get("corpus_sha256") or ent.get("sha256"), "por_coleccion": fragmentos,
            "fragmentos": total, "motivo": ent.get("motivo")}


def _registro_mcp(corrida: dict[str, Any]) -> Any:
    """Herramientas del registro MCP (``configuracion.herramientas_registro`` o, en corridas que no
    la traen, ``entorno.mcp.herramientas_registro``)."""
    conf = corrida.get("configuracion") or {}
    valor = conf.get("herramientas_registro")
    return valor if valor is not None else _toma(corrida, ("entorno", "mcp", "herramientas_registro"))


def ids_ejecutados(corrida: dict[str, Any]) -> list[str]:
    """Preguntas que la corrida corrió más las que marcó con falta de insumo."""
    ids = {str(r.get("id")) for r in corrida.get("resultados") or [] if r.get("id")}
    ids |= {str(x["id"]) for x in corrida.get("falta_insumo") or [] if isinstance(x, dict) and x.get("id")}
    return sorted(ids)


class ErrorGit(Exception):
    """No se pudo comparar dos commits con git (se avisa; no impide armar el informe)."""


def archivos_cambiados(desde: str, hasta: str) -> list[str]:
    """Archivos que cambian entre dos commits (``git diff --name-only -z``, sin shell y con tiempo
    límite). Con ``-z`` y ``core.quotePath=false`` git no cita ni escapa los nombres con letras
    fuera de ASCII (tildes, eñes), que así se comparan tal cual con ``CODIGO_MEDIDO``. Lanza
    ``ErrorGit`` si git no está, no responde o no conoce alguno de los commits."""
    for commit in (desde, hasta):
        if not re.fullmatch(r"[0-9a-f]{7,40}", str(commit or "")):
            raise ErrorGit(f"«{_corto(commit, 20)}» no es un commit de git")
    try:
        r = subprocess.run(["git", "-c", "core.quotePath=false", "diff", "--name-only", "-z", desde, hasta],
                           cwd=RAIZ_REPO, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=TIEMPO_GIT_S, check=False, env=entorno_git())  # sin las llaves del .env
    except FileNotFoundError:
        raise ErrorGit("git no está instalado") from None
    except subprocess.TimeoutExpired:
        raise ErrorGit(f"git no respondió en {TIEMPO_GIT_S} s") from None
    except OSError as exc:
        raise ErrorGit(f"no se pudo ejecutar git ({type(exc).__name__})") from None
    if r.returncode != 0:
        raise ErrorGit("git no encuentra alguno de los commits en este repositorio")
    return [x for x in r.stdout.split("\0") if x.strip()]


def _comparar_commits(commits: list[Any], describir: Any) -> tuple[list[str], list[str]]:
    """(errores, avisos) por el commit del código entre repeticiones: error si entre dos commits
    seguidos cambió lo que se mide (``CODIGO_MEDIDO``); aviso si solo cambió otra cosa
    (documentación) o si no se pudo comparar."""
    conocidos = [str(c) for c in commits if c]
    pares = [(a, b) for a, b in zip(conocidos, conocidos[1:]) if a != b]
    if not pares:
        return [], []
    medido: list[str] = []
    fallas: list[str] = []
    for a, b in pares:
        try:
            medido += [x for x in archivos_cambiados(a, b) if CODIGO_MEDIDO.fullmatch(x) and x not in medido]
        except ErrorGit as exc:
            fallas.append(str(exc))
    lista = describir(commits)
    if medido:
        muestra = ", ".join(sorted(medido)[:6]) + (f" y {len(medido) - 6} más" if len(medido) > 6 else "")
        return [f"cambia el código que se mide entre repeticiones ({lista}): cambiaron {muestra}. Repite las "
                "corridas con el mismo commit"], []
    if fallas:
        return [], [f"cambia el commit del código entre repeticiones ({lista}) y no se pudo comprobar qué cambió "
                    f"({fallas[0]}): revisa con git diff --name-only que no cambiaron {CODIGO_MEDIDO_TEXTO}"]
    return [], [f"cambia el commit del código entre repeticiones ({lista}), pero solo en archivos que no cambian lo "
                "que se mide (documentación u otros fuera de app/, evaluacion/*.py y los requirements*.txt)"]


def _huella_respuesta(fila: dict[str, Any]) -> str:
    """La huella de lo que el juez califica de una fila (la respuesta, ``fallo_bot`` y
    ``falta_insumo``), calculada igual que ``juez.huella_respuesta``. Se repite aquí para no
    importar el juez (carga la configuración de la app y el SDK de TypeSafe); una prueba comprueba
    que las dos den lo mismo."""
    contenido = json.dumps({"respuesta": fila.get("respuesta") or "", "fallo_bot": fila.get("fallo_bot") or None,
                            "falta_insumo": fila.get("falta_insumo") or None}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(contenido.encode("utf-8")).hexdigest()


def juicios_viejos(rep: Repeticion) -> list[str]:
    """Preguntas cuyo juicio es más viejo que la corrida: el juez dice SATURADO o ERROR_CORRIDA y
    la fila ya no está saturada ni con error (o ahora es una falla del bot), o el juicio trae la
    huella de una respuesta que ya no es la actual."""
    filas = _filas_corrida(rep)
    saturados = {str(i) for i in rep.corrida.get("saturados") or []}
    errores = {str(i) for i in (rep.corrida.get("errores") or {})}
    fallidas = fallos_bot(rep.corrida)
    viejos = []
    for j in rep.juez.get("resultados") or []:
        i = str(j.get("id"))
        fila = filas.get(i)
        if fila is None:
            continue
        if j.get("outcome") in (SATURADO, ERROR_CORRIDA):
            sigue = (fila.get("saturado") or fila.get("error") or i in saturados or i in errores) and i not in fallidas
            if not sigue:
                que = "saturada" if j.get("outcome") == SATURADO else "falla técnica"
                viejos.append(f"{i}: el juicio dice «{que}» y la corrida ya tiene otro resultado")
                continue
        huella = j.get("respuesta_sha256")
        if huella and huella != _huella_respuesta(fila):
            viejos.append(f"{i}: la respuesta cambió después del juicio")
    return viejos


def diferencias(reps: list[Repeticion], *, permitir_incompletas: bool = False) -> tuple[list[str], list[str]]:
    """(lo que impide comparar, avisos). Vacío si las corridas son repeticiones de lo mismo."""
    errores: list[str] = []
    avisos: list[str] = []
    ids = [r.id for r in reps]
    if len(set(ids)) != len(ids):
        errores.append(f"la misma corrida aparece más de una vez ({', '.join(ids)})")

    def distinto(valores: list[Any]) -> bool:
        return len({_normal(v) for v in valores}) > 1

    def describir(valores: list[Any]) -> str:
        return "; ".join(f"Rep. {k + 1}: {_corto_valor(v)}" for k, v in enumerate(valores))

    # El banco: sin las preguntas puntuales del juez si todas las corridas guardan esa huella.
    sin_puntuales = [_toma(r.corrida, ("corrida", "banco", "sha256_sin_puntuales")) for r in reps]
    if all(sin_puntuales):
        if distinto(sin_puntuales):
            errores.append("cambia lo que se mide del banco de preguntas (la huella sin las preguntas puntuales: "
                           f"{describir(sin_puntuales)})")
    else:
        completas = [_toma(r.corrida, ("corrida", "banco", "sha256")) for r in reps]
        if distinto(completas):
            errores.append(f"cambia la huella del banco de preguntas ({describir(completas)})")
    for camino, nombre in CLAVES_CORRIDA:
        valores = [_toma(r.corrida, camino) for r in reps]
        if distinto(valores):
            errores.append(f"cambia {nombre} ({describir(valores)})")
    corpus = [_corpus(r.corrida) for r in reps]
    for clave, nombre in (("sha256", "la huella del corpus que consulta el bot"),
                          ("por_coleccion", "los fragmentos del corpus por colección")):
        valores = [c[clave] for c in corpus]
        if distinto(valores):
            errores.append(f"cambia {nombre} ({describir(valores)})")
    if all(c["sha256"] is None for c in corpus):
        motivo = next((c["motivo"] for c in corpus if c["motivo"]), None)
        avisos.append("la corrida no registra la huella del corpus" + (f" ({motivo})" if motivo else "")
                      + ": no se puede comprobar que el bot consultó los mismos documentos")
    registros = [_registro_mcp(r.corrida) for r in reps]
    if distinto(registros):
        errores.append(f"cambia el registro de herramientas MCP ({describir(registros)})")
    claves_conf = sorted({k for r in reps for k in (r.corrida.get("configuracion") or {})} - CONFIGURACION_IGNORADA)
    for clave in claves_conf:
        valores = [(r.corrida.get("configuracion") or {}).get(clave) for r in reps]
        if distinto(valores):
            nombre = NOMBRE_CONFIGURACION.get(clave, f"el parámetro «{clave}» de la configuración")
            errores.append(f"cambia {nombre} ({describir(valores)})")
    for camino, nombre in CLAVES_JUEZ:
        valores = [_toma(r.juez, camino) for r in reps]
        if distinto(valores):
            errores.append(f"cambia {nombre} ({describir(valores)})")
    # Mismas preguntas: lo ejecutado más la falta de insumo.
    conjuntos = [set(ids_ejecutados(r.corrida)) for r in reps]
    if len(reps) > 1 and any(c != conjuntos[0] for c in conjuntos):
        todas = set().union(*conjuntos)
        detalle = "; ".join(f"Rep. {k + 1} no tiene {', '.join(sorted(todas - c))}"
                            for k, c in enumerate(conjuntos) if todas - c)
        texto = f"cambian las preguntas ejecutadas entre repeticiones ({detalle})"
        incompleta = any((r.corrida.get("corrida") or {}).get("estado") != "completa" for r in reps)
        if permitir_incompletas and incompleta:
            avisos.append(texto + "; la cifra principal usa solo las calificadas en todas")
        else:
            errores.append(texto)
    # El commit del código: error solo si cambió lo que se mide.
    gits = [(r.corrida.get("configuracion") or {}).get("git") for r in reps]
    for k, g in enumerate(gits):
        if isinstance(g, dict) and g.get("sucio"):
            avisos.append(f"Rep. {k + 1}: el código tenía cambios sin guardar en git (commit "
                          f"{str(g.get('commit') or 'sin dato')[:12]}); no se puede reconstruir exactamente")
    commits = [g.get("commit") if isinstance(g, dict) else None for g in gits]
    if distinto(commits):
        e, a = _comparar_commits(commits, describir)
        errores += e
        avisos += a
    if any(g is None for g in gits):
        avisos.append("alguna corrida no registra el commit del código (git)")
    # Lo que no impide comparar pero se avisa.
    devueltos = [_toma(r.juez, ("juez", "modelos_devueltos")) for r in reps]
    if distinto([d for d in devueltos if d is not None]):
        avisos.append(f"el proveedor del juez respondió con versiones distintas del modelo entre repeticiones "
                      f"({describir(devueltos)}): revisa que la versión fijada sea la misma")
    for k, r in enumerate(reps):
        juzgada = (r.juez.get("corrida") or {}).get("id")
        if juzgada is not None and juzgada != r.id:
            errores.append(f"el juicio de Rep. {k + 1} ({r.id}) es de otra corrida ({juzgada})")
        juicio = r.juez.get("corrida") or {}
        if juicio.get("banco_coincide") is False and not juicio.get("banco_distinto_permitido") \
                and not juicio.get("banco_cambios_aceptados"):
            avisos.append(f"Rep. {k + 1}: el banco cambió entre la corrida y el juicio")
    return errores, avisos


def error_juicios_viejos(reps: list[Repeticion]) -> str | None:
    """El mensaje (con su propio encabezado) si alguna repetición tiene un juicio más viejo que su
    corrida, con el comando del juez por repetición; None si no hay."""
    partes = []
    for k, r in enumerate(reps):
        viejos = juicios_viejos(r)
        if viejos:
            comando = comando_juez(r.carpeta, f"<carpeta de Rep. {k + 1}>")
            partes.append(f"Rep. {k + 1}: el juicio es más viejo que la corrida ({'; '.join(viejos)}). Vuelve a "
                          f"juzgar esa repetición (solo juzga lo que cambió):\n      {comando}")
    if not partes:
        return None
    return ("hay juicios más viejos que su corrida (se repitieron preguntas después de juzgar):\n  - "
            + "\n  - ".join(partes) + "\n  Después arma de nuevo el informe con el mismo comando.")


def incompletas(reps: list[Repeticion]) -> list[str]:
    """Corridas o juicios que no terminaron."""
    faltas = []
    for k, r in enumerate(reps):
        estado = (r.corrida.get("corrida") or {}).get("estado")
        if estado != "completa":
            faltas.append(f"la corrida de Rep. {k + 1} está «{estado or 'sin estado'}», no completa")
        if not r.juez.get("completa"):
            faltas.append(f"el juicio de Rep. {k + 1} no está completo (faltan preguntas o hay FAILED)")
    return faltas


# ---------------------------------------------------------------- clasificación por repetición

def _falta_insumo_corrida(corrida: dict[str, Any]) -> list[dict[str, Any]]:
    filas = []
    for x in corrida.get("falta_insumo") or []:
        if isinstance(x, dict) and x.get("id"):
            filas.append({"id": str(x["id"]), "motivo": _corto(x.get("motivo")), "corrio": bool(x.get("corrio"))})
    return filas


def _errores_banco(corrida: dict[str, Any]) -> dict[str, str]:
    """``{id: motivo legible}`` de ``errores_banco`` (``[{id, pieza, motivo}]``)."""
    salida = {}
    for x in corrida.get("errores_banco") or []:
        if isinstance(x, dict) and x.get("id"):
            motivo = _corto(x.get("motivo") or x.get("error") or "")
            pieza = PIEZAS_LEGIBLES.get(str(x.get("pieza") or ""), str(x.get("pieza") or ""))
            salida[str(x["id"])] = f"{motivo} · pieza: {pieza}" if motivo and pieza else (motivo or pieza)
        elif isinstance(x, str):
            i, _, motivo = x.partition(":")
            salida[i.strip()] = _corto(motivo.strip())
    return salida


A_TIEMPO = "el proveedor no respondió a tiempo"
SIN_TIEMPO = "sin respuesta a tiempo"  # la causa que ya escribe el ejecutor (medicion.CAUSA_SIN_TIEMPO)
# El ejecutor antepone esto a la causa si pasó en un turno previo de la conversación.
PREFIJO_TURNO_PREVIO = "turno previo:"
TURNO_ANTERIOR = "en un turno anterior: "
# En la causa técnica, que ya lleva «HTTP 400: …», con raya para no encadenar dos «:».
TURNO_ANTERIOR_TECNICO = "en un turno anterior — "


def _sin_turno_previo(causa: Any) -> tuple[bool, str]:
    """(pasó en un turno previo, la causa sin el prefijo «turno previo: »)."""
    texto = " ".join(str(causa or "").split())
    if texto.lower().startswith(PREFIJO_TURNO_PREVIO):
        return True, texto[len(PREFIJO_TURNO_PREVIO):].strip()
    return False, texto


def _significado(causa: Any, saturado: bool = False) -> str | None:
    """Lo que quiere decir una causa técnica, sin el código; None si no se reconoce."""
    baja = _sin_turno_previo(causa)[1].lower()
    if baja.startswith("timeout") or baja.startswith(SIN_TIEMPO):
        return A_TIEMPO
    if baja.startswith("conexi"):
        return "no hubo conexión con el proveedor"
    if baja.startswith("http "):
        codigo = baja[5:].strip()
        if codigo == "429":
            return "el proveedor limitó el uso"
        if codigo in ("408", "504"):
            return A_TIEMPO
        if codigo.startswith("5"):
            return "error del proveedor"
        return "el proveedor rechazó la petición" + ("" if saturado else " del bot")
    return None


def causa_legible(causa: Any, saturado: bool = False) -> str:
    """Para el anexo y la consola: «HTTP 422» → «HTTP 422: el proveedor rechazó la petición del
    bot»; «timeout» → «timeout: el proveedor no respondió a tiempo»; «sin respuesta a tiempo» ya se
    entiende y va sola; «turno previo: HTTP 400» → «en un turno anterior — HTTP 400: …»; otra
    causa, tal cual (corta)."""
    previo, texto = _sin_turno_previo(causa)
    if not texto:
        return TURNO_ANTERIOR_TECNICO + "sin causa registrada" if previo else "sin causa registrada"
    significado = _significado(texto, saturado)
    if significado is None or texto.lower().startswith(SIN_TIEMPO):
        legible = _corto(texto, 80)
    elif texto.lower().startswith("http "):
        legible = f"HTTP {_corto(texto[5:].strip(), 10)}: {significado}"
    else:
        legible = f"{_corto(texto, 40)}: {significado}"
    return TURNO_ANTERIOR_TECNICO + legible if previo else legible


def causa_lectora(causa: Any, saturado: bool = False) -> str:
    """Para el cuerpo del informe: lo que pasó, sin códigos HTTP ni mensajes técnicos («» si no se
    reconoce: el detalle queda en el anexo)."""
    significado = _significado(causa, saturado)
    if not significado:
        return ""
    return TURNO_ANTERIOR + significado if _sin_turno_previo(causa)[0] else significado


def fallos_bot(corrida: dict[str, Any]) -> dict[str, str]:
    """Respuestas fallidas del bot ``{id: causa}``: de ``corrida.fallos_bot`` y de las filas."""
    salida = {str(i): str(c or "") for i, c in (corrida.get("fallos_bot") or {}).items()} \
        if isinstance(corrida.get("fallos_bot"), dict) else {}
    for r in corrida.get("resultados") or []:
        if r.get("id") and r.get("fallo_bot") and str(r["id"]) not in salida:
            salida[str(r["id"])] = "" if r["fallo_bot"] is True else str(r["fallo_bot"])
    return salida


def causas_saturado(corrida: dict[str, Any]) -> dict[str, str]:
    """Causa de cada SATURADO ``{id: causa}`` (``corrida.causas_saturado`` o la fila)."""
    registradas = corrida.get("causas_saturado") if isinstance(corrida.get("causas_saturado"), dict) else {}
    filas = {str(r.get("id")): r for r in corrida.get("resultados") or []}
    return {str(i): str(registradas.get(i) or (filas.get(str(i)) or {}).get("causa_saturado") or "")
            for i in corrida.get("saturados") or []}


def _juicios(rep: Repeticion) -> list[dict[str, Any]]:
    """Juicios que cuentan: lo que la corrida marcó con falta de insumo nunca entra, aunque el
    juez lo haya calificado."""
    fuera = {x["id"] for x in _falta_insumo_corrida(rep.corrida)}
    filas = []
    for x in rep.juez.get("resultados") or []:
        if x.get("id") in fuera and x.get("outcome") == JUZGADA:
            x = {**x, "outcome": FALTA_INSUMO, "resultado": None}
        filas.append(x)
    return filas


def _filas_corrida(rep: Repeticion) -> dict[str, dict[str, Any]]:
    return {str(r["id"]): r for r in rep.corrida.get("resultados") or [] if r.get("id")}


def elegidas(corrida: dict[str, Any]) -> set[str] | None:
    """Las preguntas elegidas con --solo (None si se corrió el banco entero). El ejecutor anota la
    falta de insumo y las omisiones (p. ej. la prueba manual de Telegram) de todo el banco, aunque
    no estén en --solo: esas no son parte de la medición."""
    solo = _toma(corrida, ("corrida", "opciones", "solo"))
    if isinstance(solo, str):
        solo = [x.strip() for x in solo.split(",")]
    return {str(x) for x in solo if str(x).strip()} if isinstance(solo, list) and solo else None


def clasificar(rep: Repeticion) -> dict[str, Any]:
    """Cada pregunta de la repetición en un solo grupo: calificada (firme), o un motivo de
    ``MOTIVOS_FUERA``. Devuelve ``{"firmes": {id: juicio}, "provisionales": {id: juicio},
    "fuera": {motivo: {id: nota}}}``."""
    juicios = {x["id"]: x for x in _juicios(rep)}
    filas = _filas_corrida(rep)
    falta = {x["id"]: x for x in _falta_insumo_corrida(rep.corrida)}
    banco_mal = _errores_banco(rep.corrida)
    omitidas = {str(i): _motivo_omision(m) for i, m in (rep.corrida.get("motivos_omision") or {}).items()}
    saturados = {str(i) for i in rep.corrida.get("saturados") or []}
    errores = {str(i) for i in (rep.corrida.get("errores") or {})}
    fallidas = fallos_bot(rep.corrida)
    causas = causas_saturado(rep.corrida)
    fuera: dict[str, dict[str, str]] = {clave: {} for clave, _ in MOTIVOS_FUERA}
    firmes: dict[str, dict[str, Any]] = {}
    provisionales: dict[str, dict[str, Any]] = {}
    todos = [*filas, *[i for i in juicios if i not in filas], *[i for i in falta if i not in filas],
             *[i for i in banco_mal if i not in filas], *[i for i in omitidas if i not in filas]]
    solo = elegidas(rep.corrida)
    vistos: set[str] = set()
    for i in todos:
        if i in vistos or (solo is not None and i not in solo):
            continue
        vistos.add(i)
        j, fila = juicios.get(i), filas.get(i) or {}
        outcome = (j or {}).get("outcome")
        if i in falta:
            clave = "falta_insumo_corrio" if falta[i]["corrio"] else "falta_insumo_no_corrio"
            fuera[clave][i] = falta[i]["motivo"]
        elif outcome == FALTA_INSUMO:
            fuera["falta_insumo_corrio"][i] = _nota_juez(j)
        elif i in banco_mal:
            fuera["error_banco"][i] = ""  # el motivo técnico va al anexo
        elif i not in filas and j is None:
            fuera["no_ejecutada"][i] = omitidas.get(i, "")
        elif outcome == SATURADO or (outcome is None and i in saturados and i not in fallidas):
            fuera["saturada"][i] = causa_lectora(causas.get(i), saturado=True)
        elif outcome == ERROR_CORRIDA or (outcome is None and i in errores and i not in fallidas):
            fuera["falla_tecnica"][i] = causa_lectora((rep.corrida.get("errores") or {}).get(i), saturado=True)
        elif outcome == FAILED:
            fuera["juez_fallo"][i] = ""
        elif outcome == NO_REFERENCE:
            fuera["sin_referencia"][i] = ""
        elif j is None:
            fuera["sin_juicio"][i] = ""
        elif j.get("provisional"):
            provisionales[i] = j
            fuera["provisional"][i] = NOMBRE_ESTADO.get(j.get("resultado") or "", "")
        elif outcome == JUZGADA:
            firmes[i] = j
        else:
            fuera["juez_fallo"][i] = _nota_juez(j)
    return {"firmes": firmes, "provisionales": provisionales, "fuera": fuera}


def calificacion(juicios: list[dict[str, Any]]) -> dict[str, Any]:
    juzgadas = [x for x in juicios if x.get("outcome") == JUZGADA]
    n = len(juzgadas)
    cuenta = {k: sum(1 for x in juzgadas if x.get("resultado") == k) for k in (CORRECTA, PARCIAL, INCORRECTA)}
    return {"juzgadas": n, **cuenta, "tasa_correctas": _tasa(cuenta[CORRECTA], n),
            "tasa_aceptables": _tasa(cuenta[CORRECTA] + cuenta[PARCIAL], n)}


def correcta_sin_herramienta(juicio: dict[str, Any]) -> bool:
    """Sería correcta si no se tuviera en cuenta el criterio «herramienta»."""
    criterios = juicio.get("criterios")
    if not isinstance(criterios, dict) or not criterios:
        return juicio.get("resultado") == CORRECTA
    return not [n for n, c in criterios.items()
                if n != "herramienta" and isinstance(c, dict) and c.get("aplica") and not c.get("cumple")]


# ---------------------------------------------------------------- costo
#
# Las corridas y los juicios guardan solo tokens (por llamada y por modelo): el costo lo pone este
# informe con los precios que se le dan (--precios) y el HTML lo recalcula al editar los precios.
# Sin precio de un modelo que tiene tokens, el costo es None («sin precio»), nunca 0.

FORMA_PRECIOS = ("un JSON como '{\"gpt-oss-120b\": [E, S], \"jev-1.13.0\": [E, S]}', con E y S en USD por "
                 "millón de tokens de entrada y de salida (números desde 0, con punto decimal)")


def validar_precios(valor: Any) -> dict[str, list[float]]:
    """``{"modelo": [entrada, salida]}`` (USD por millón de tokens, números no negativos), como texto
    JSON o ya leído. Lanza ``ErrorInforme`` con lo que está mal (y la forma esperada)."""
    def error(detalle: str) -> ErrorInforme:
        return ErrorInforme(f"--precios no tiene la forma esperada: {detalle}. Va {FORMA_PRECIOS}")
    datos = valor
    if isinstance(valor, str):
        try:
            datos = json.loads(valor)
        except ValueError:
            raise error("no es un JSON válido (¿coma decimal o comillas?)") from None
    if not isinstance(datos, dict):
        raise error("no es un objeto {modelo: [entrada, salida]}")
    for modelo, par in datos.items():
        if not isinstance(modelo, str) or not modelo.strip():
            raise error("hay un modelo sin nombre")
        if not isinstance(par, list) or len(par) != 2:
            raise error(f"el de «{modelo}» no es [entrada, salida]")
        for x, lado in zip(par, ("entrada", "salida")):
            if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
                raise error(f"el precio de {lado} de «{modelo}» no es un número ({json.dumps(x)})")
            if x < 0:
                raise error(f"el precio de {lado} de «{modelo}» es negativo ({json.dumps(x)})")
    return {m.strip(): [float(par[0]), float(par[1])] for m, par in sorted(datos.items())}


def modelos_con_tokens(por_modelo: dict[str, list[int]]) -> list[str]:
    return sorted(m for m, (entrada, salida) in por_modelo.items() if entrada or salida)


def aviso_precios(por_modelo: dict[str, list[int]], precios: dict[str, list[float]] | None) -> str:
    """Por qué un costo dice «sin precio» con los precios dados: modelos con tokens sin precio y
    modelos con precio sin tokens (un nombre mal escrito). Vacío si no hay precios o no falta nada.
    Es el mismo texto que ``avisoPrecios`` del JS del HTML."""
    if not precios:
        return ""
    con_tokens = modelos_con_tokens(por_modelo)
    faltan = [m for m in con_tokens if m not in precios]
    sobran = sorted(m for m in precios if m not in con_tokens)
    partes = []
    if faltan:
        partes.append(f"Falta el precio de {', '.join(faltan)}.")
    if sobran:
        partes.append(f"{', '.join(sobran)} {'tiene' if len(sobran) == 1 else 'tienen'} precio pero no tokens en "
                      "esta medición: ¿el nombre está bien escrito?")
    if partes:
        partes.append(f"Modelos de esta medición: {', '.join(con_tokens) or 'ninguno'}.")
    return " ".join(partes)


def costo_tokens(por_modelo: dict[str, list[int]], precios: dict[str, list[float]] | None) -> float | None:
    """USD de unos tokens por modelo: Σ (entrada × precio de entrada + salida × precio de salida) / 10⁶.
    None sin precios o si a un modelo con tokens le falta el precio. Es la misma cuenta que
    ``costoTokens`` del JS del HTML."""
    if precios is None:
        return None
    total = 0.0
    for modelo, (entrada, salida) in sorted(por_modelo.items()):
        if not (entrada or salida):
            continue
        if modelo not in precios:
            return None
        total += (entrada * precios[modelo][0] + salida * precios[modelo][1]) / 1_000_000
    return round(total, 8)


def _por_modelo(modelo: Any, entrada: int, salida: int) -> dict[str, list[int]]:
    return {str(modelo or "desconocido"): [int(entrada), int(salida)]} if (entrada or salida) else {}


def _juntar_modelos(lista: list[dict[str, list[int]]]) -> dict[str, list[int]]:
    junto: dict[str, list[int]] = {}
    for por in lista:
        for modelo, (entrada, salida) in por.items():
            par = junto.setdefault(modelo, [0, 0])
            par[0] += int(entrada)
            par[1] += int(salida)
    return dict(sorted(junto.items()))


def modelo_bot(corrida: dict[str, Any]) -> str | None:
    """El modelo del bot de la corrida (el efectivo de ``configuracion`` o el del entorno)."""
    return ((corrida.get("configuracion") or {}).get("modelo")
            or ((corrida.get("entorno") or {}).get("llm") or {}).get("modelo"))


def modelo_juez(juez: dict[str, Any]) -> str | None:
    return (juez.get("juez") or {}).get("modelo")


def _consumo_de(d: dict[str, Any], modelo: str | None) -> dict[str, Any]:
    """Un total registrado (``totales_bot``, ``totales_bot.pagado`` o el consumo del juicio). Las
    llamadas van por clase, como en ``esquema.sumar_libro``: cobradas (las pagadas), rechazadas
    sin cobro y de consumo desconocido; un total viejo sin esa separación da cobradas = todas
    menos las otras dos. Sin tokens por modelo, todos son de ``modelo``."""
    llamadas = int(d.get("llamadas") or d.get("llamadas_llm") or 0)
    rechazadas = int((d["llamadas_rechazadas"] if "llamadas_rechazadas" in d else d.get("llamadas_fallidas")) or 0)
    perdido = d.get("llamadas_consumo_desconocido", d.get("consumo_perdido"))
    desconocidas = int(perdido) if isinstance(perdido, int) and not isinstance(perdido, bool) else (
        len(perdido) if isinstance(perdido, list) else 0)
    cobradas = d.get("llamadas_cobradas")
    entrada, salida = int(d.get("tokens_entrada") or 0), int(d.get("tokens_salida") or 0)
    por = d.get("por_modelo")
    return {"llamadas": llamadas,
            "llamadas_cobradas": (int(cobradas) if cobradas is not None
                                  else max(0, llamadas - rechazadas - desconocidas)),
            "llamadas_rechazadas": rechazadas,
            "llamadas_consumo_desconocido": desconocidas,
            "tokens_entrada": entrada,
            "tokens_salida": salida,
            "por_modelo": (dict(sorted((str(m), [int(p[0]), int(p[1])]) for m, p in por.items()))
                           if isinstance(por, dict) and por else _por_modelo(modelo, entrada, salida)),
            "costo_incompleto": False,
            "motivos_incompleto": []}


def consumo_libro(lineas: list[dict[str, Any]], ilegibles: int = 0, modelo: str | None = None) -> dict[str, Any]:
    """Total pagado según un libro de consumo (una línea por llamada, cada intento), sumado con
    ``esquema.sumar_libro``; los tokens por modelo, con ``modelo`` para las líneas que no lo
    traen. Motivos de incompleto: ``consumo_perdido`` (llamadas cuyo consumo no se conoce) y
    ``libro_ilegible``."""
    t = sumar_libro(lineas)
    motivos = [m for m, si in (("consumo_perdido", t["consumo_perdido"]), ("libro_ilegible", ilegibles)) if si]
    return {"llamadas": t["llamadas"], "llamadas_cobradas": t.get("llamadas_cobradas", t["llamadas"]),
            "llamadas_rechazadas": t["llamadas_rechazadas"],
            "llamadas_consumo_desconocido": int(t.get("llamadas_consumo_desconocido") or 0),
            "tokens_entrada": t["tokens_entrada"], "tokens_salida": t["tokens_salida"],
            "por_modelo": tokens_por_modelo(lineas, modelo),
            "costo_incompleto": bool(motivos), "motivos_incompleto": motivos}


def _motivos(c: dict[str, Any], perdido: bool) -> dict[str, Any]:
    c["motivos_incompleto"] = ["consumo_perdido"] if perdido else []
    c["costo_incompleto"] = bool(perdido)
    return c


def _perdidas_bot(corrida: dict[str, Any]) -> bool:
    """Alguna pregunta del bot con consumo desconocido (``totales_bot.consumo_perdido`` o las filas)."""
    totales = corrida.get("totales_bot") if isinstance(corrida.get("totales_bot"), dict) else {}
    if isinstance(totales.get("consumo_perdido"), list) and totales["consumo_perdido"]:
        return True
    return any(r.get("consumo_perdido") for r in corrida.get("resultados") or [])


def consumo_bot(corrida: dict[str, Any]) -> dict[str, Any]:
    """Consumo del bot de lo que quedó en las respuestas (provisionales incluidas). Usa el total
    que registra la corrida en ``totales_bot`` (con los turnos previos de las conversaciones); en
    una corrida que no lo trae, lo suma pregunta por pregunta."""
    filas = corrida.get("resultados") or []
    registrado = corrida.get("totales_bot")
    if isinstance(registrado, dict) and ("llamadas_llm" in registrado or "llamadas" in registrado):
        if "llamadas_cobradas" not in registrado:
            # Corrida anterior a las clases en ``totales_bot``: se sacan de las filas (un rechazo
            # HTTP 400 no es una llamada cobrada).
            registrado = {**registrado, **clases_llamadas(filas)}
        c = _consumo_de({k: v for k, v in registrado.items() if k != "por_modelo"}, modelo_bot(corrida))
    else:
        llamadas = sum(r.get("llamadas_llm") or 0 for r in filas)
        clases = clases_llamadas([{**r, "llamadas_llm_previas": 0} for r in filas])
        c = _consumo_de({"llamadas": llamadas, **clases,
                         "tokens_entrada": sum(r.get("tokens_entrada") or 0 for r in filas),
                         "tokens_salida": sum(r.get("tokens_salida") or 0 for r in filas)}, modelo_bot(corrida))
    return _motivos(c, _perdidas_bot(corrida))


def consumo_juez(juez: dict[str, Any]) -> dict[str, Any]:
    c = _consumo_de((juez.get("resumen") or {}).get("consumo") or {}, modelo_juez(juez))
    return _motivos(c, any(r.get("consumo_perdido") for r in juez.get("resultados") or []))


def _pagado(vigente: dict[str, Any], libro: list[dict[str, Any]] | None, ilegibles: int,
            registrado: Any, perdido_sin_libro: bool, modelo: str | None) -> tuple[dict[str, Any], str]:
    """(consumo pagado, de dónde sale): el libro de consumo de la carpeta (``libro``); si no está,
    el total pagado que registra la corrida o el juicio (``corrida``); si tampoco, lo que quedó en
    las respuestas (``respuestas``). ``perdido_sin_libro``: sin libro ni total registrado, hay
    llamadas cuyo consumo puede faltar."""
    if libro is not None:
        return consumo_libro(libro, ilegibles, modelo), "libro"
    if isinstance(registrado, dict) and "llamadas" in registrado:
        c = _motivos(_consumo_de(registrado, modelo), bool(registrado.get("consumo_perdido")))
        if int(registrado.get("lineas_ilegibles") or 0):
            c["costo_incompleto"] = True
            c["motivos_incompleto"].append("libro_ilegible")
        return c, "corrida"
    c = {**vigente, "motivos_incompleto": list(vigente["motivos_incompleto"])}
    if perdido_sin_libro and "consumo_perdido" not in c["motivos_incompleto"]:
        c["motivos_incompleto"].append("consumo_perdido")
        c["costo_incompleto"] = True
    return c, "respuestas"


def _sumar(consumos: list[dict[str, Any]]) -> dict[str, Any]:
    motivos: list[str] = []
    for c in consumos:
        motivos += [m for m in c["motivos_incompleto"] if m not in motivos]
    return {"llamadas": sum(c["llamadas"] for c in consumos),
            "llamadas_cobradas": sum(c.get("llamadas_cobradas", c["llamadas"]) for c in consumos),
            "llamadas_rechazadas": sum(c.get("llamadas_rechazadas") or 0 for c in consumos),
            "llamadas_consumo_desconocido": sum(c.get("llamadas_consumo_desconocido") or 0 for c in consumos),
            "tokens_entrada": sum(c["tokens_entrada"] for c in consumos),
            "tokens_salida": sum(c["tokens_salida"] for c in consumos),
            "por_modelo": _juntar_modelos([c["por_modelo"] for c in consumos]),
            "costo_incompleto": any(c["costo_incompleto"] for c in consumos),
            "motivos_incompleto": motivos}


def _con_costo(c: dict[str, Any], precios: dict[str, list[float]] | None) -> dict[str, Any]:
    c["costo_usd"] = costo_tokens(c["por_modelo"], precios)
    return c


def costo_repeticion(rep: Repeticion, precios: dict[str, list[float]] | None = None) -> dict[str, Any]:
    """Consumo (y costo, con ``precios``) de una repetición. Bot pagado: ``consumo_bot.jsonl`` o, si
    no está, ``totales_bot.pagado``; juez pagado: ``consumo_juez.jsonl`` o ``resumen.consumo_pagado``."""
    m_bot, m_juez = modelo_bot(rep.corrida), modelo_juez(rep.juez)
    bot_v, juez_v = consumo_bot(rep.corrida), consumo_juez(rep.juez)
    totales = rep.corrida.get("totales_bot") or {}
    bot_p, fuente_bot = _pagado(bot_v, rep.libro_bot, rep.libro_bot_ilegibles,
                                totales.get("pagado") if isinstance(totales, dict) else None,
                                _perdidas_bot(rep.corrida), m_bot)
    juez_p, fuente_juez = _pagado(juez_v, rep.libro_juez, rep.libro_juez_ilegibles,
                                  (rep.juez.get("resumen") or {}).get("consumo_pagado"),
                                  any(r.get("outcome") == FAILED for r in rep.juez.get("resultados") or []), m_juez)
    total = _sumar([bot_p, juez_p])
    en_respuestas = _sumar([bot_v, juez_v])
    for c in (bot_v, juez_v, bot_p, juez_p, total, en_respuestas):
        _con_costo(c, precios)
    return {"bot": {"pagado": bot_p, "en_respuestas": bot_v, "fuente": fuente_bot, "modelo": m_bot},
            "juez": {"pagado": juez_p, "en_respuestas": juez_v, "fuente": fuente_juez, "modelo": m_juez},
            "total": total, "en_respuestas": en_respuestas,
            "preguntas": len(rep.corrida.get("resultados") or []),
            "total_usd": total["costo_usd"],
            "total_en_respuestas_usd": en_respuestas["costo_usd"],
            "incompleto": total["costo_incompleto"], "motivos_incompleto": total["motivos_incompleto"]}


def resumen_costo(costos: list[dict[str, Any]], precios: dict[str, list[float]] | None,
                  fecha: str | None) -> dict[str, Any]:
    """El costo de todas las repeticiones: tokens por componente y modelo y, con ``precios``, los
    dólares; ``por_pregunta_usd`` es el total pagado dividido entre las preguntas que corrieron
    (todas las repeticiones)."""
    bot_p = _con_costo(_sumar([c["bot"]["pagado"] for c in costos]), precios)
    juez_p = _con_costo(_sumar([c["juez"]["pagado"] for c in costos]), precios)
    bot_v = _con_costo(_sumar([c["bot"]["en_respuestas"] for c in costos]), precios)
    juez_v = _con_costo(_sumar([c["juez"]["en_respuestas"] for c in costos]), precios)
    total = _con_costo(_sumar([bot_p, juez_p]), precios)
    en_respuestas = _con_costo(_sumar([bot_v, juez_v]), precios)
    preguntas = sum(c["preguntas"] for c in costos)
    modelos = sorted({m for c in (total, en_respuestas) for m in c["por_modelo"]} | set(precios or {}))
    return {"precios": precios, "precios_fecha": fecha, "modelos": modelos,
            "aviso_precios": aviso_precios(total["por_modelo"], precios),
            "por_repeticion": costos,
            "bot": {"pagado": bot_p, "en_respuestas": bot_v},
            "juez": {"pagado": juez_p, "en_respuestas": juez_v},
            "total": total, "en_respuestas": en_respuestas,
            "preguntas_corridas": preguntas,
            "total_usd": total["costo_usd"],
            "total_en_respuestas_usd": en_respuestas["costo_usd"],
            "por_pregunta_usd": (round(total["costo_usd"] / preguntas, 8)
                                 if total["costo_usd"] is not None and preguntas else None),
            "incompleto": total["costo_incompleto"],
            "motivos_incompleto": total["motivos_incompleto"]}


# ---------------------------------------------------------------- verificación y concordancia

def _momento(valor: Any) -> datetime | None:
    try:
        m = datetime.fromisoformat(str(valor or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return m if m.tzinfo else m.replace(tzinfo=timezone.utc)


def _estado_doc(v: dict[str, Any]) -> str:
    """``cambio`` (alguna ruta cambió), ``errores_de_red`` (no concluyente) u ``ok``."""
    if v.get("rutas_cambiadas") or (not v.get("sin_cambios") and not v.get("rutas_con_error")):
        return "cambio"
    return "errores_de_red" if v.get("rutas_con_error") else "ok"


def _de_la_copia(v: dict[str, Any], copia: dict[str, Any]) -> bool:
    """La verificación es de la copia que usó la corrida: misma huella y mismo servidor."""
    return (bool(v.get("sha256_copia")) and v.get("sha256_copia") == copia.get("sha256")
            and (v.get("base_url") or "") == (copia.get("base_url") or ""))


def _verificaciones(reps: list[Repeticion]) -> list[dict[str, Any]]:
    """Todas las verificaciones guardadas en las carpetas de las repeticiones (la vigente y el
    historial), sin repetir, cada una con la repetición en cuya carpeta está (``_origen``)."""
    vistas: set[str] = set()
    salida = []
    for k, r in enumerate(reps):
        for v in [*r.verificaciones, *([r.verificacion] if isinstance(r.verificacion, dict) else [])]:
            if not isinstance(v, dict):
                continue
            clave = json.dumps(v, sort_keys=True, default=str)
            if clave in vistas:
                continue
            vistas.add(clave)
            salida.append({**v, "_origen": k + 1})
    return salida


def verificacion_copia(reps: list[Repeticion]) -> list[dict[str, Any]]:
    """Estado de la verificación de la copia de cada repetición.

    Una verificación vale para una repetición si es de la misma copia (huella y servidor) y se
    hizo después de que la repetición terminó (``fin``; sin fin, después del inicio), venga de
    la carpeta que venga: una sola verificación después de la última repetición vale para todas.
    Estados: ``cambio`` (alguna verificación de esa copia encontró datos cambiados, sin importar
    la fecha: la copia ya no es fiel y gana sobre un ``ok``), ``ok``, ``errores_de_red`` (solo hay
    verificaciones posteriores no concluyentes), ``anterior`` (solo hay verificaciones hechas antes
    de que terminara), ``otra_copia`` (en su carpeta hay una verificación de otra copia u otro
    servidor y ninguna que sirva) o ``falta``."""
    docs = _verificaciones(reps)
    ultima = reps[-1]
    copia_ultima = ultima.corrida.get("copia_api") or {}
    comando = (f"{PYTHON} -m evaluacion.verificar_copia --copia {arg_ruta(copia_ultima.get('ruta'), '<copia>')} "
               f"--corrida {arg_ruta(ultima.carpeta, '<carpeta de la última repetición>')}")
    salida = []
    for k, rep in enumerate(reps):
        copia = rep.corrida.get("copia_api") or {}
        datos = rep.corrida.get("corrida") or {}
        limite = _momento(datos.get("fin")) or _momento(datos.get("inicio"))
        base = {"repeticion": k + 1, "id": rep.id, "comando": comando}
        propias = [v for v in docs if _de_la_copia(v, copia)]
        posteriores = [v for v in propias if _momento(v.get("fecha"))
                       and (limite is None or _momento(v.get("fecha")) > limite)]
        cambios = [v for v in propias if _estado_doc(v) == "cambio"]
        oks = [v for v in posteriores if _estado_doc(v) == "ok"]
        if cambios:
            elegida, estado = cambios[-1], "cambio"
        elif oks:
            elegida, estado = max(oks, key=lambda v: _momento(v.get("fecha"))), "ok"
        elif posteriores:
            elegida, estado = posteriores[-1], "errores_de_red"
        elif propias:
            elegida, estado = propias[-1], "anterior"
        else:
            otra = [v for v in docs if v["_origen"] == k + 1]
            elegida, estado = (otra[-1], "otra_copia") if otra else (None, "falta")
        if elegida is None:
            salida.append({**base, "estado": estado})
            continue
        salida.append({**base, "estado": estado, "fecha": elegida.get("fecha"), "guardada_en": elegida["_origen"],
                       "servidor": urlparse(elegida.get("base_url") or "").netloc or None,
                       "sin_cambios": bool(elegida.get("sin_cambios")),
                       "rutas_cambiadas": [str(x) for x in elegida.get("rutas_cambiadas") or []],
                       "rutas_con_error": [str(x) for x in elegida.get("rutas_con_error") or []],
                       "coincide_con_la_corrida": estado != "otra_copia"})
    return salida


def _modelo_segunda(rep: Repeticion) -> str | None:
    """Nombre de la segunda opinión sin el prefijo «Segunda opinión» (el informe lo pone una vez)."""
    info = rep.segunda_info or {}
    datos = info.get("segunda_opinion") or {}
    nombre = str(datos.get("nombre") or datos.get("modelo") or info.get("modelo") or "").strip()
    nombre = re.sub(r"^segunda opini[oó]n\s*(con|de|:|-)?\s*", "", nombre, flags=re.I).strip()
    return nombre or None


def _llamar_concordancia(juez: dict[str, Any], muestra: dict[str, Any], meta: float,
                         pesos: dict[str, float] | None) -> dict[str, Any]:
    """Tolera la versión de ``concordancia`` sin pesos (corridas y módulos viejos)."""
    try:
        if pesos and "pesos" in inspect.signature(conc.concordancia).parameters:
            return conc.concordancia(juez, muestra, meta, pesos=pesos)
        return conc.concordancia(juez, muestra, meta)
    except ValueError as exc:
        raise ErrorInforme(f"no se pudo calcular la concordancia: {exc}") from exc


def _resumen_concordancia(c: dict[str, Any], meta: float) -> dict[str, Any]:
    ponderada = c.get("ponderada")
    estimada = c.get("concordancia_estimada", ponderada)
    decision = estimada if estimada is not None else c.get("concordancia")
    binario = c.get("acuerdo_binario") if isinstance(c.get("acuerdo_binario"), dict) else None
    return {"comparadas": c["comparadas"], "acuerdos": c["acuerdos"], "concordancia": c["concordancia"],
            "ponderada": ponderada, "estimada": decision, "ic95": c.get("ic95"), "por_estrato": c.get("por_estrato"),
            "sesgo_neto": c.get("sesgo_neto"), "acuerdo_binario": binario,
            "meta": meta, "cumple_meta": decision is not None and bool(c.get("cumple_meta")),
            "desacuerdos": [{"id": d["id"], "juez": d["juez"], "segunda_opinion": d["segunda_opinion"],
                             "dudosa": d["dudosa"]} for d in c.get("desacuerdos") or []]}


def concordancias(reps: list[Repeticion], meta: float) -> dict[str, Any]:
    """Concordancia de cada repetición con segunda opinión y, si hay varias, la global (todas
    las comparaciones juntas). ``estado``: ``cumple``, ``no_cumple`` o ``sin_control``."""
    por_rep = []
    juez_global: dict[str, Any] = {"resultados": []}
    muestra_global: dict[str, Any] = {}
    pesos_global: dict[str, float] | None = {}
    for k, r in enumerate(reps):
        if r.segunda_muestra is None:
            continue
        c = _llamar_concordancia(r.juez, r.segunda_muestra, meta, r.segunda_pesos)
        por_rep.append({"repeticion": k + 1, "id": r.id, "modelo": _modelo_segunda(r),
                        "muestra": len(r.segunda_muestra), **_resumen_concordancia(c, meta)})
        prefijo = f"{k + 1}:"
        juez_global["resultados"] += [{**x, "id": prefijo + str(x.get("id"))} for x in r.juez.get("resultados") or []]
        muestra_global.update({prefijo + i: v for i, v in r.segunda_muestra.items()})
        if r.segunda_pesos is None or pesos_global is None:
            pesos_global = None
        else:
            pesos_global.update({prefijo + i: p for i, p in r.segunda_pesos.items()})
    glob = None
    if len(por_rep) == 1:
        glob = {k: v for k, v in por_rep[0].items() if k not in ("repeticion", "id", "modelo", "muestra")}
    elif por_rep:
        c = _llamar_concordancia(juez_global, muestra_global, meta, pesos_global or None)
        glob = _resumen_concordancia(c, meta)
        for d in glob["desacuerdos"]:
            rep, _, i = d["id"].partition(":")
            d["id"], d["repeticion"] = i, int(rep)
    estado = "sin_control" if glob is None or not glob["comparadas"] else (
        "cumple" if glob["cumple_meta"] else "no_cumple")
    completa = all((r.segunda_info or {}).get("completa") is not False
                   and (r.segunda_info or {}).get("veredicto") != "muestra_incompleta"
                   for r in reps if r.segunda_muestra is not None)
    nombre = next((_modelo_segunda(r) for r in reps if r.segunda_muestra is not None and _modelo_segunda(r)), None)
    return {"por_repeticion": por_rep, "global": glob, "estado": estado, "meta": meta, "muestra_completa": completa,
            "nombre": nombre}


def segundas_opiniones_viejas(reps: list[Repeticion]
                              ) -> tuple[list[tuple[int, Repeticion]], list[tuple[int, Repeticion]]]:
    """(anteriores al último juicio, sin huella) entre las repeticiones con segunda opinión.

    ``segunda_opinion.json`` guarda ``candidatas_sha256``: la huella de las respuestas que podía
    revisar (``concordancia.huella_candidatas``: las JUZGADA que no están en prueba, con su
    ``dudosa`` y su ``respuesta_sha256``). Si el juicio actual da otra huella, se volvió a juzgar
    después de la segunda opinión y su muestra ya no corresponde. Sin esa clave no se puede
    comprobar."""
    viejas, sin_huella = [], []
    for k, r in enumerate(reps):
        if r.segunda_muestra is None:
            continue
        guardada = (r.segunda_info or {}).get("candidatas_sha256")
        if not guardada:
            sin_huella.append((k, r))
        elif guardada != conc.huella_candidatas(list(r.juez.get("resultados") or [])):
            viejas.append((k, r))
    return viejas, sin_huella


# ---------------------------------------------------------------- informe completo

def _estado(juicio: dict[str, Any] | None) -> str:
    if juicio is None:
        return AUSENTE
    if juicio.get("outcome") == JUZGADA:
        return juicio.get("resultado") or INCORRECTA
    return juicio.get("outcome") or AUSENTE


def _tipo(i: str, reps: list[Repeticion]) -> str:
    for r in reps:
        for x in r.juez.get("resultados") or []:
            if x.get("id") == i and x.get("tipo"):
                return str(x["tipo"])
        fila = _filas_corrida(r).get(i)
        if fila and fila.get("tipo"):
            return str(fila["tipo"])
    for r in reps:
        if r.tipos_banco.get(i):
            return r.tipos_banco[i]
    return ""


def detalle_preguntas(reps: list[Repeticion], clases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Una fila por pregunta: resultado en cada repetición, criterios que fallan y una nota corta."""
    por_rep = [{x["id"]: x for x in _juicios(r)} for r in reps]
    faltas = [{x["id"]: x for x in _falta_insumo_corrida(r.corrida)} for r in reps]
    fallidas = [fallos_bot(r.corrida) for r in reps]
    ids: list[str] = []
    for r, mapa, falta, clase in zip(reps, por_rep, faltas, clases):
        otros = [i for ids_m in clase["fuera"].values() for i in ids_m]
        solo = elegidas(r.corrida)
        for i in [*_filas_corrida(r), *mapa, *falta, *otros]:
            if i not in ids and (solo is None or i in solo):
                ids.append(i)
    filas = []
    for i in ids:
        juicios = [m.get(i) for m in por_rep]
        estados = []
        for juicio, falta in zip(juicios, faltas):
            estados.append(FALTA_INSUMO if i in falta else _estado(juicio))
        base = next((j for j in juicios if j), {})
        fallan: dict[str, int] = {}
        puntuales: dict[str, dict[str, Any]] = {}
        for j in juicios:
            for nombre, c in ((j or {}).get("criterios") or {}).items():
                if j.get("outcome") == JUZGADA and c.get("aplica") and not c.get("cumple"):
                    fallan[nombre] = fallan.get(nombre, 0) + 1
            if (j or {}).get("outcome") == JUZGADA:
                # Qué pregunta puntual falló (juicios desde la versión 4 del juez), con su texto.
                for x in describir_unidades(j.get("puntuales") or [], list(j.get("puntuales_fallan") or [])):
                    puntual = puntuales.setdefault(x["id"], {"pregunta": x["pregunta"], "veces": 0})
                    puntual["veces"] += 1
        nota = next((f[i]["motivo"] for f in faltas if i in f), "")
        if not nota:
            con_fallo = [(k, f[i]) for k, f in enumerate(fallidas) if i in f]
            if con_fallo:
                nota = "respuesta fallida del bot, cuenta como incorrecta"
                if len(reps) > 1:
                    nota += f" ({_reps_texto([k + 1 for k, _ in con_fallo], len(reps))})"
        prohibidos = sorted({t for j in juicios for t in ((j or {}).get("prohibidos") or [])})
        if not nota and prohibidos:
            nota = f"nombra lo que no debe ({', '.join(prohibidos)}), cuenta como incorrecta"
            con = [k + 1 for k, j in enumerate(juicios) if (j or {}).get("prohibidos")]
            if len(reps) > 1:
                nota += f" ({_reps_texto(con, len(reps))})"
        if not nota:
            nota = next((_nota_juez(j) for j in juicios if j and j.get("outcome") not in (JUZGADA, None)), "")
        if not nota:
            nota = next((c["fuera"][m][i] for c in clases for m in ("no_ejecutada", "error_banco", "saturada",
                                                                    "falla_tecnica") if c["fuera"][m].get(i)), "")
        calificadas = {e for e in estados if e in (CORRECTA, PARCIAL, INCORRECTA)}
        filas.append({
            "id": i, "tipo": _tipo(i, reps), "provisional": bool(base.get("provisional")),
            "resultados": estados, "criterios_que_fallan": {n: fallan[n] for n in CRITERIOS if n in fallan},
            "puntuales_que_fallan": puntuales,
            "dudosa": any((j or {}).get("dudosa") for j in juicios),
            "banco_cambio": any(i in ((r.juez.get("corrida") or {}).get("banco_cambios_aceptados") or [])
                                for r in reps),
            "inestable": len(calificadas) > 1, "nota": _corto(nota), "prohibidos": prohibidos,
        })
    return filas


def _configuracion(rep: Repeticion) -> dict[str, Any]:
    c, conf, copia = rep.corrida, rep.corrida.get("configuracion") or {}, rep.corrida.get("copia_api") or {}
    umbral_rag = next((conf[k] for k in CLAVES_UMBRAL_RAG if conf.get(k) is not None), None)
    git = conf.get("git") if isinstance(conf.get("git"), dict) else {}
    return {
        "proveedor": _toma(c, ("entorno", "llm", "proveedor")),
        "modelo": conf.get("modelo") or _toma(c, ("entorno", "llm", "modelo")),
        "respaldo": _toma(c, ("entorno", "llm", "respaldo")) or "",
        "embeddings": _toma(c, ("entorno", "embeddings", "modelo")),
        "dimension_embeddings": _toma(c, ("entorno", "embeddings", "dimension")),
        "top_k": conf.get("top_k"),
        "umbral_rag": umbral_rag,
        "herramientas_auxiliares": conf.get("herramientas_auxiliares"),
        "prompt_origen": conf.get("prompt_origen"),
        "prompt_sha256": conf.get("prompt_sha256"),
        "banco_sha256": _toma(c, ("corrida", "banco", "sha256")),
        "preguntas_banco": _toma(c, ("corrida", "banco", "preguntas")),
        "opciones": {k: _toma(c, ("corrida", "opciones", k)) for k in ("solo", "max_preguntas")},
        "sesion": _toma(c, ("entorno", "sesion")),
        "wiki_sha256": _toma(c, ("entorno", "wiki", "search_index", "sha256")),
        "corpus": _corpus(c),
        "herramientas_mcp": _registro_mcp(c),
        "git": {"commit": git.get("commit"), "sucio": git.get("sucio")} if git else None,
        "copia_fecha": copia.get("fecha"),
        "copia_sha256": copia.get("sha256"),
        "copia_ruta": ruta_legible(copia.get("ruta")) or None,
        "copia_servidor": urlparse(copia.get("base_url") or "").netloc or None,
        "juez_proveedor": _toma(rep.juez, ("juez", "proveedor")),
        "juez_modelo": _toma(rep.juez, ("juez", "modelo")),
        "juez_umbral": rep.juez.get("umbral"),
        "juez_confianza_min": rep.juez.get("confianza_min"),
        "juez_max_chars": rep.juez.get("max_chars"),
        "juez_max_palabras": rep.juez.get("max_palabras"),
        "rubrica_sha256": rep.juez.get("rubrica_sha256"),
    }


def _bloque(ids: list[str], vector: dict[str, dict[str, Any]], nrep: int, con_ic_todo: bool = True) -> dict[str, Any]:
    """Cifras de un grupo de preguntas de la intersección."""
    n = len(ids)
    puntajes = [vector[i]["puntaje"] for i in ids]
    aceptables = [vector[i]["puntaje_aceptable"] for i in ids]
    sin_herr = [vector[i]["puntaje_sin_herramienta"] for i in ids]
    por_rep = []
    for k in range(nrep):
        res = [vector[i]["resultados"][k] for i in ids]
        cuenta = {e: res.count(e) for e in (CORRECTA, PARCIAL, INCORRECTA)}
        por_rep.append({"juzgadas": n, **cuenta, "tasa_correctas": _tasa(cuenta[CORRECTA], n),
                        "tasa_aceptables": _tasa(cuenta[CORRECTA] + cuenta[PARCIAL], n)})
    return {
        "n": n,
        "precision": {"valor": _tasa(sum(puntajes), n), "ic95": bootstrap(puntajes)},
        "aceptables": {"valor": _tasa(sum(aceptables), n), "ic95": bootstrap(aceptables) if con_ic_todo else None},
        "correctas_sin_herramienta": {"valor": _tasa(sum(sin_herr), n),
                                      "ic95": bootstrap(sin_herr) if con_ic_todo else None},
        "por_repeticion": por_rep,
        "estabilidad": agregar([c["tasa_correctas"] for c in por_rep]),
    }


def _frase_infra(respuestas: int, preguntas: int, nrep: int, como: tuple[str, str], porque: str) -> str:
    """«4 respuestas saturadas (2 preguntas): no se pudieron hacer porque …; no cuentan en la cifra.»
    Con una repetición, respuestas y preguntas son lo mismo: «2 preguntas no se pudieron hacer …»."""
    uno = respuestas == 1
    cola = (f"no se {'pudo' if uno else 'pudieron'} hacer {porque}; no {'cuenta' if uno else 'cuentan'} en la "
            "cifra.")
    if nrep == 1:
        return f"{_plural(preguntas, 'pregunta')} {cola}"
    return f"{_plural(respuestas, como[0], como[1])} ({_plural(preguntas, 'pregunta')}): {cola}"


def _procedimiento_repetir(reps: list[Repeticion], infra: list[dict[str, Any]]) -> str:
    """Aviso técnico: qué preguntas quedaron saturadas o con falla técnica y cómo recuperarlas."""
    partes, pasos = [], []
    for k, (r, x) in enumerate(zip(reps, infra)):
        ids = [f"{i} ({causa_legible(x['causas_saturado'].get(i), saturado=True)})" for i in x["saturados"]]
        ids += [f"{i} (falla técnica: {causa_legible((r.corrida.get('errores') or {}).get(i), saturado=True)})"
                for i in x["errores"]]
        if ids:
            falta = f"<carpeta de Rep. {k + 1}>"
            partes.append(f"Rep. {k + 1}: {', '.join(ids)}")
            pasos.append(f"Rep. {k + 1}: 1) en el contenedor, repite esas preguntas: "
                         f"{comando_repetir(r.carpeta, falta)}; 2) vuelve a juzgar esa repetición (solo juzga lo "
                         f"que cambió): {comando_juez(r.carpeta, falta)}")
    return (f"saturadas y fallas técnicas sin repetir ({'; '.join(partes)}). Repítelas antes de publicar, cuando "
            f"el proveedor se recupere. {'. '.join(pasos)}. Al final, arma de nuevo el informe con el comando del "
            "final de este anexo")


def causas_tecnicas(reps: list[Repeticion]) -> list[dict[str, Any]]:
    """Para el anexo: cada pregunta con causa técnica (saturada, falla técnica, falla del bot o
    juicio que no se completó), con la causa tal como quedó registrada."""
    filas = []
    for k, r in enumerate(reps):
        fallidas = fallos_bot(r.corrida)
        causas = causas_saturado(r.corrida)
        for i in sorted(str(x) for x in r.corrida.get("saturados") or [] if str(x) not in fallidas):
            filas.append({"repeticion": k + 1, "id": i, "que": "saturada",
                          "causa": causa_legible(causas.get(i), saturado=True)})
        for i, e in sorted((r.corrida.get("errores") or {}).items()):
            if str(i) not in fallidas:
                filas.append({"repeticion": k + 1, "id": str(i), "que": "falla técnica",
                              "causa": causa_legible(e, saturado=True)})
        for i, c in sorted(fallidas.items()):
            filas.append({"repeticion": k + 1, "id": i, "que": "respuesta fallida del bot", "causa": causa_legible(c)})
        for j in r.juez.get("resultados") or []:
            if j.get("outcome") == FAILED:
                filas.append({"repeticion": k + 1, "id": str(j.get("id")), "que": "el juez no pudo calificarla",
                              "causa": _corto(j.get("motivo") or "sin causa registrada", 120)})
    return filas


def construir_informe(reps: list[Repeticion], *, titulo: str = TITULO, permitir_incompletas: bool = False,
                      meta: float = conc.META, generado: str | None = None, comando: str | None = None,
                      precios: dict[str, list[float]] | None = None, precios_fecha: str | None = None
                      ) -> dict[str, Any]:
    """Arma el informe (función pura: no lee ni escribe archivos). Lanza ``ErrorInforme`` si las
    corridas no son comparables o, sin ``permitir_incompletas``, si alguna no terminó. ``precios``
    (USD por millón de tokens, ``{"modelo": [entrada, salida]}``) y ``precios_fecha`` son opcionales:
    sin ellos el informe lleva solo tokens y el costo queda «sin precio» (el HTML deja ponerlos)."""
    precios = validar_precios(precios) if precios is not None else None
    if not 1 <= len(reps) <= MAX_REPETICIONES:
        raise ErrorInforme(f"el informe junta de 1 a {MAX_REPETICIONES} corridas (llegaron {len(reps)})")
    if not 0 < meta <= 1:
        raise ErrorInforme(f"la meta de concordancia va entre 0 y 1 (por ejemplo 0.85 para 85 %); llegó {meta}")
    errores, avisos = diferencias(reps, permitir_incompletas=permitir_incompletas)
    viejos = error_juicios_viejos(reps)
    if errores:
        raise ErrorInforme("las corridas no son repeticiones de la misma configuración:\n  - "
                           + "\n  - ".join(errores) + (f"\nAdemás, {viejos}" if viejos else ""))
    if viejos:
        raise ErrorInforme(viejos)
    faltas = incompletas(reps)
    if faltas and not permitir_incompletas:
        raise ErrorInforme("hay corridas o juicios sin terminar (usa --permitir-incompletas para armar el "
                           "informe igual, marcado como incompleto):\n  - " + "\n  - ".join(faltas))
    nrep = len(reps)
    alertas: list[str] = []
    for k, r in enumerate(reps):
        if (r.juez.get("corrida") or {}).get("banco_distinto_permitido"):
            alertas.append(f"El juicio de la repetición {k + 1} se hizo con un banco de preguntas distinto al de la "
                           "medición: las respuestas esperadas pueden no ser las mismas.")
            avisos.append(f"Rep. {k + 1}: se juzgó con --permitir-banco-distinto (la huella del banco del juicio no es "
                          "la de la corrida)")
        aceptados = (r.juez.get("corrida") or {}).get("banco_cambios_aceptados") or []
        if aceptados:
            juzgadas = _plural(len(aceptados), "pregunta se juzgó", "preguntas se juzgaron")
            alertas.append(f"En la repetición {k + 1}, {juzgadas} "
                           "con un banco en el que cambió lo que se mide después de la medición (respuesta esperada, "
                           f"valores u otro campo): {', '.join(aceptados)}. Su resultado compara la respuesta de "
                           "entonces con lo esperado ahora; van marcadas en el detalle.")
            avisos.append(f"Rep. {k + 1}: se juzgó con --aceptar-cambios {','.join(aceptados)}")
        if r.segunda_info is not None and r.segunda_info.get("completa") is False:
            avisos.append(f"Rep. {k + 1}: la segunda opinión no terminó (la concordancia es sobre una muestra parcial)")
    config = _configuracion(reps[0])
    if config["umbral_rag"] is None:
        avisos.append("la corrida no registra el parecido mínimo del RAG (min_score): no se pudo comprobar que "
                      "sea el mismo")
    if not any(r.tipos_banco for r in reps):
        sin_tipo = [i for i in ids_ejecutados(reps[0].corrida) if not _tipo(i, reps)]
        if sin_tipo:
            avisos.append("no se encontró el banco de la corrida: la categoría de las preguntas que no corrieron "
                          "queda sin dato (indícalo con --banco)")

    # Clasificación y cifra principal sobre la intersección.
    clases = [clasificar(r) for r in reps]
    interseccion = sorted(set.intersection(*[set(c["firmes"]) for c in clases]))
    excluidas = []
    for k, c in enumerate(clases):
        lista = []
        for i in sorted(set(c["firmes"]) - set(interseccion)):
            donde = []
            for j, otra in enumerate(clases):
                if i in otra["firmes"]:
                    continue
                motivo = next((nombre for clave, nombre in MOTIVOS_FUERA if i in otra["fuera"][clave]),
                              "no está en esa repetición")
                donde.append(f"Rep. {j + 1}: {motivo.lower() if motivo[0].isupper() else motivo}")
            lista.append({"id": i, "motivo": "; ".join(donde)})
        excluidas.append(lista)
    vector: dict[str, dict[str, Any]] = {}
    for i in interseccion:
        juicios = [c["firmes"][i] for c in clases]
        res = [j.get("resultado") or INCORRECTA for j in juicios]
        vector[i] = {"tipo": _tipo(i, reps), "resultados": res,
                     "puntaje": _r(res.count(CORRECTA) / nrep),
                     "puntaje_aceptable": _r((res.count(CORRECTA) + res.count(PARCIAL)) / nrep),
                     "puntaje_sin_herramienta": _r(sum(correcta_sin_herramienta(j) for j in juicios) / nrep)}
    glob = _bloque(interseccion, vector, nrep)
    categorias = sorted({v["tipo"] for v in vector.values()})
    por_categoria = {t: _bloque([i for i in interseccion if vector[i]["tipo"] == t], vector, nrep, False)
                     for t in categorias}

    # Por criterio, sobre la intersección.
    criterios = {}
    for nombre in CRITERIOS:
        por_rep = []
        for c in clases:
            aplican = [((c["firmes"][i].get("criterios") or {}).get(nombre) or {}) for i in interseccion]
            aplican = [x for x in aplican if x.get("aplica")]
            cumplen = sum(1 for x in aplican if x.get("cumple"))
            por_rep.append({"aplica": len(aplican), "cumple": cumplen, "tasa": _tasa(cumplen, len(aplican))})
        aplica, cumple = sum(x["aplica"] for x in por_rep), sum(x["cumple"] for x in por_rep)
        criterios[nombre] = {"por_repeticion": por_rep, "aplica": aplica, "cumple": cumple,
                             "tasa": _tasa(cumple, aplica)}

    # Chequeo automático (secundario) y tiempos (todas las latencias juntas).
    enr_rep = []
    for r in reps:
        g = r.corrida.get("global") or {}
        aciertos_r, con_r = g.get("enrutamiento_ok"), g.get("con_chequeo")
        tasa_r = _tasa(aciertos_r, con_r) if isinstance(aciertos_r, int) and isinstance(con_r, int) \
            else g.get("precision_enrutamiento")
        enr_rep.append({"precision": tasa_r, "aciertos": aciertos_r, "con_chequeo": con_r})
    aciertos = sum(x["aciertos"] or 0 for x in enr_rep)
    con_chequeo = sum(x["con_chequeo"] or 0 for x in enr_rep)
    latencias_rep = []
    for r in reps:
        lat = [float(x["latencia_s"]) for x in r.corrida.get("resultados") or []
               if not x.get("error") and not x.get("saturado") and not x.get("provisional")
               and not x.get("falta_insumo") and isinstance(x.get("latencia_s"), (int, float)) and x["latencia_s"] > 0]
        latencias_rep.append(lat)
    todas = [x for lat in latencias_rep for x in lat]

    # Infraestructura: SATURADO y errores que no son una falla del bot.
    infra = []
    for r in reps:
        fallidas = fallos_bot(r.corrida)
        causas = causas_saturado(r.corrida)
        saturados = [str(i) for i in r.corrida.get("saturados") or [] if str(i) not in fallidas]
        infra.append({"saturados": saturados,
                      "causas_saturado": {i: causas.get(i) or None for i in saturados},
                      "errores": sorted(str(i) for i in (r.corrida.get("errores") or {}) if str(i) not in fallidas),
                      "fallos_bot": sorted(fallidas),
                      "causas_fallo_bot": {i: fallidas[i] or None for i in sorted(fallidas)}})
    n_sat = sum(len(x["saturados"]) for x in infra)
    n_err = sum(len(x["errores"]) for x in infra)
    ids_sat = sorted({i for x in infra for i in x["saturados"]})
    ids_err = sorted({i for x in infra for i in x["errores"]})
    if n_sat:
        alertas.append(_frase_infra(n_sat, len(ids_sat), nrep, ("respuesta saturada", "respuestas saturadas"),
                                    "porque el proveedor del modelo no respondió"))
    if n_err:
        alertas.append(_frase_infra(n_err, len(ids_err), nrep, ("respuesta con falla técnica",
                                                               "respuestas con falla técnica"),
                                    "por un problema de la medición, no del bot"))
    pendientes: list[str] = []  # lo que hay que repetir antes de publicar (código de salida 1)
    if n_sat or n_err:
        avisos.append(_procedimiento_repetir(reps, infra))
        sin_hacer = len(set(ids_sat) | set(ids_err))
        porque = "el proveedor no respondió" if not n_err else "el proveedor no respondió o hubo una falla técnica"
        pendientes.append(f"{_plural(sin_hacer, 'pregunta')} no se {'pudo' if sin_hacer == 1 else 'pudieron'} "
                          f"hacer ({porque}); {'repítela' if sin_hacer == 1 else 'repítelas'} antes de publicar")
    banco_mal: dict[str, str] = {}
    for r in reps:
        for i, motivo in _errores_banco(r.corrida).items():
            banco_mal.setdefault(i, motivo)
    if banco_mal:
        k = len(banco_mal)
        alertas.append(f"{_plural(k, 'pregunta del banco está mal escrita', 'preguntas del banco están mal escritas')} "
                       f"y no se {'corrió' if k == 1 else 'corrieron'}; no {'cuenta' if k == 1 else 'cuentan'} en la "
                       "cifra.")
        detalle = "; ".join(f"{i}: {m}" if m else i for i, m in sorted(banco_mal.items()))
        avisos.append(f"errores del banco ({detalle}): corrígelos en el banco antes de la próxima medición")

    # Verificación de la copia: una sola, después de la última repetición, vale para todas.
    verificaciones = verificacion_copia(reps)
    motivos_no_valido = []
    motivos_provisional: list[str] = []
    vistos_cambio: set[tuple[Any, Any]] = set()
    for v in verificaciones:
        if v["estado"] == "cambio" and (v.get("fecha"), v.get("guardada_en")) not in vistos_cambio:
            vistos_cambio.add((v.get("fecha"), v.get("guardada_en")))
            motivos_no_valido.append(
                f"la verificación de la copia del {fecha_legible(v.get('fecha'))} (guardada en Rep. "
                f"{v['guardada_en']}) encontró que los datos de la API cambiaron "
                f"({_plural(len(v['rutas_cambiadas']), 'ruta cambiada', 'rutas cambiadas')}): los valores esperados "
                "pueden no valer")
        elif v["estado"] == "otra_copia":
            avisos.append(f"la verificación de la copia guardada en Rep. {v['repeticion']} es de otra copia u otro "
                          f"servidor: no sirve para esta medición. Verifica de nuevo: {v['comando']}")
    comando_verificar = verificaciones[-1]["comando"]
    sin_ok = [v for v in verificaciones if v["estado"] != "ok"]
    if sin_ok and not motivos_no_valido:
        motivos_provisional.append("no se comprobó que los datos de la API siguieran iguales al terminar")
        if len(sin_ok) == nrep:
            avisos.append("no se verificó la copia de la API después de la última repetición: no se sabe si los "
                          f"datos cambiaron mientras se corría. Basta una verificación al final: {comando_verificar}")
        else:
            faltan = [f"Rep. {v['repeticion']}" for v in sin_ok]
            avisos.append(f"sin verificación válida de la copia después de {', '.join(faltan)}. Basta una "
                          f"verificación después de la última repetición: {comando_verificar}")

    # Fuera de la precisión: motivo × repetición.
    fuera = []
    for clave, nombre in MOTIVOS_FUERA:
        por_rep = [sorted(c["fuera"][clave]) for c in clases]
        if any(por_rep):
            fuera.append({"motivo": clave, "nombre": nombre, "por_repeticion": por_rep,
                          "notas": [{i: c["fuera"][clave][i] for i in sorted(c["fuera"][clave])
                                     if c["fuera"][clave][i]} for c in clases],
                          "total": sum(len(x) for x in por_rep)})
    if any(excluidas):
        fuera.append({"motivo": "no_calificada_en_todas",
                      "nombre": "Calificada en esta repetición, pero no en todas (fuera de la cifra principal)",
                      "por_repeticion": [[x["id"] for x in e] for e in excluidas],
                      "notas": [{x["id"]: x["motivo"] for x in e} for e in excluidas],
                      "total": sum(len(e) for e in excluidas)})
    total_fuera = [sum(len(m["por_repeticion"][k]) for m in fuera) for k in range(nrep)]

    preguntas = detalle_preguntas(reps, clases)
    costo = resumen_costo([costo_repeticion(r, precios) for r in reps], precios, precios_fecha)
    segunda = [r for r in reps if r.segunda_muestra is not None]
    control = concordancias(reps, meta)
    viejas, sin_huella = segundas_opiniones_viejas(reps)
    control["vigente"] = not viejas
    for k, r in viejas:
        avisos.append(f"la segunda opinión de la Rep. {k + 1} es anterior al último juicio de esa repetición (las "
                      "respuestas que revisó ya no son las que calificó el juez): repítela con "
                      f"{comando_segunda(r.carpeta, rehacer=True)} y arma de nuevo el informe")
    for k, r in sin_huella:
        avisos.append(f"la segunda opinión de la Rep. {k + 1} no registra qué juicio revisó (candidatas_sha256 en "
                      "segunda_opinion.json): no se puede comprobar que sea posterior al último juicio. Si volviste a "
                      f"juzgar esa repetición después, repítela con {comando_segunda(r.carpeta, rehacer=True)}")
    if viejas:
        pendientes.append("la segunda opinión es anterior al último juicio: repítela")
    if control["estado"] == "sin_control":
        motivos_provisional.insert(0, "no hay segunda opinión, así que no se sabe si el juez acierta")
        avisos.append("sin control del juez: corre la segunda opinión sobre la Rep. 1 con "
                      f"{comando_segunda(reps[0].carpeta)} y arma de nuevo el informe")
    elif not control["muestra_completa"]:
        motivos_provisional.insert(0, "la segunda opinión no terminó y todavía no hay veredicto sobre el juez")
    elif control["estado"] == "no_cumple":
        motivos_provisional.insert(0, "la concordancia estimada del juez con la segunda opinión no llega a la meta")
    motivos_provisional = pendientes + motivos_provisional
    provisional = bool(motivos_provisional)
    motivo_provisional = "; ".join(motivos_provisional)
    ids_fuera = sorted({i for m in fuera for ids in m["por_repeticion"] for i in ids} - set(interseccion))
    return {
        "esquema": ESQUEMA_INFORME,
        "titulo": titulo,
        "generado": generado or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "comando": comando,
        "valido": not motivos_no_valido,
        "motivos_no_valido": motivos_no_valido,
        "incompleto": bool(faltas),
        "faltas": faltas,
        "alertas": alertas,
        "avisos": avisos,
        "repeticiones": [{"repeticion": k + 1, "id": r.id, "carpeta": ruta_legible(r.carpeta) or None,
                          "estado_corrida": (r.corrida.get("corrida") or {}).get("estado"),
                          "juicio_completo": bool(r.juez.get("completa")),
                          "inicio": (r.corrida.get("corrida") or {}).get("inicio"),
                          "fin": (r.corrida.get("corrida") or {}).get("fin"),
                          "git": _configuracion(r)["git"]} for k, r in enumerate(reps)],
        "configuracion": config,
        "verificacion_copia": verificaciones,
        "principal": {
            "preguntas_banco": config["preguntas_banco"],
            "calificadas_en_todas": len(interseccion),
            "repeticiones": nrep,
            "precision": glob["precision"],
            "aceptables": glob["aceptables"],
            "correctas_sin_herramienta": glob["correctas_sin_herramienta"],
            "estabilidad": glob["estabilidad"],
            "provisional": provisional,
            "motivo_provisional": motivo_provisional,
            "motivos_provisional": motivos_provisional,
            # Hay que repetir algo ya hecho antes de publicar (saturadas o fallas técnicas sin repetir,
            # segunda opinión anterior al último juicio): el comando sale con código 1.
            "repetir_antes_de_publicar": pendientes,
            "preguntas_medidas": len(set(interseccion) | set(ids_fuera)),
            "solo_una_parte": bool((config.get("opciones") or {}).get("solo")
                                   or (config.get("opciones") or {}).get("max_preguntas")),
            "metodo_ic": {"tipo": "bootstrap de percentiles sobre preguntas", "remuestreos": REMUESTREOS,
                          "semilla": SEMILLA},
        },
        "por_pregunta": vector,
        "calificacion": {"global": glob, "por_categoria": por_categoria},
        "por_criterio": criterios,
        "enrutamiento": {"por_repeticion": enr_rep, "aciertos": aciertos, "con_chequeo": con_chequeo,
                         "precision": _tasa(aciertos, con_chequeo)},
        "latencia": {"n": len(todas), "p50_s": _r(percentil(todas, 0.5), 3), "p95_s": _r(percentil(todas, 0.95), 3),
                     "por_repeticion": [{"n": len(lat), "p50_s": _r(percentil(lat, 0.5), 3),
                                         "p95_s": _r(percentil(lat, 0.95), 3)} for lat in latencias_rep]},
        "infraestructura": infra,
        "saturadas": {"respuestas": n_sat, "preguntas": ids_sat},
        "fallas_tecnicas": {"respuestas": n_err, "preguntas": ids_err},
        "errores_banco": banco_mal,
        "causas_tecnicas": causas_tecnicas(reps),
        "fuera_de_la_precision": {"motivos": fuera, "total_por_repeticion": total_fuera},
        "excluidas_de_la_cifra_principal": excluidas,
        "provisionales": [{"ids": sorted(c["provisionales"]),
                           "calificacion": calificacion(list(c["provisionales"].values()))} for c in clases],
        "dudosas": [sorted(x["id"] for x in _juicios(r) if x.get("dudosa")) for r in reps],
        "inestables": [{"id": p["id"], "tipo": p["tipo"], "resultados": p["resultados"]}
                       for p in preguntas if p["inestable"]],
        "costo": {
            **costo,
            "segunda_opinion": ({"pagado_usd": 0.0, "nota": "con la suscripción: sin costo por llamada",
                                 "modelo": next((_modelo_segunda(r) for r in segunda if _modelo_segunda(r)), None),
                                 "respuestas": sum(len(r.segunda_muestra or {}) for r in segunda)}
                                if segunda else None),
        },
        "concordancia": control,
        "preguntas": preguntas,
    }


# ---------------------------------------------------------------- formato

def _e(valor: Any) -> str:
    return html.escape("" if valor is None else str(valor), quote=True)


def _pct(valor: float | None, decimales: int = 1) -> str:
    if valor is None:
        return "—"
    return f"{valor * 100:.{decimales}f}".replace(".", ",") + " %"


def _pct_meta(valor: float) -> str:
    """«0.85» → «85 %» (sin decimales si no hacen falta)."""
    x = valor * 100
    return (f"{x:.0f}" if abs(x - round(x)) < 1e-9 else f"{x:.1f}".replace(".", ",")) + " %"


def _num(valor: Any, decimales: int = 2) -> str:
    if valor is None:
        return "—"
    if isinstance(valor, bool):
        return "sí" if valor else "no"
    if isinstance(valor, int):
        return f"{valor:,}".replace(",", ".")
    return f"{valor:,.{decimales}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _usd(valor: float | None) -> str:
    """Dinero: 2 decimales desde USD 0,10; por debajo, hasta 3 cifras significativas."""
    if valor is None:
        return "—"
    if valor == 0:
        return "USD 0,00"
    if abs(valor) >= 0.1:
        return "USD " + _num(float(valor), 2)
    decimales = max(2, 2 - math.floor(math.log10(abs(valor))))
    texto = f"{valor:.{decimales}f}".rstrip("0")
    if len(texto.split(".")[1]) < 2:
        texto = f"{valor:.2f}"
    return "USD " + texto.replace(".", ",")


MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
         "noviembre", "diciembre")


def fecha_legible(valor: Any, con_hora: bool = True) -> str:
    """«2026-12-01T15:00:00+00:00» → «1 de diciembre de 2026, 10:00 a. m.» (hora de Colombia)."""
    texto = str(valor or "")
    if not texto:
        return "—"
    try:
        momento = datetime.fromisoformat(texto.replace("Z", "+00:00"))
    except ValueError:
        return texto
    if len(texto) <= 10:  # solo la fecha (p. ej. la de los precios): no se cambia de zona
        return f"{momento.day} de {MESES[momento.month - 1]} de {momento.year}"
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=timezone.utc)
    local = momento.astimezone(ZONA_COLOMBIA)
    fecha = f"{local.day} de {MESES[local.month - 1]} de {local.year}"
    if not con_hora or (len(texto) <= 10):
        return fecha
    hora = local.hour % 12 or 12
    return f"{fecha}, {hora}:{local.minute:02d} {'a. m.' if local.hour < 12 else 'p. m.'}"


def fecha_precios(valor: Any) -> str | None:
    """La fecha de los precios (--fecha-precios) si es una fecha: vacía, «COMPLETAR» u otro texto
    que no es una fecha cuentan como sin fecha."""
    texto = str(valor or "").strip()
    try:
        datetime.fromisoformat(texto.replace("Z", "+00:00"))
    except ValueError:
        return None
    return texto


def _huella(valor: Any) -> str:
    return "—" if not valor else _e(str(valor)[:12])


def _ic(ic: list[float] | None) -> str:
    if not ic:
        return "—"
    if ic[0] == ic[1]:
        return _pct(ic[0])
    return f"{_pct(ic[0])} a {_pct(ic[1])}"


def _estabilidad(a: dict[str, Any]) -> str:
    """Mínimo y máximo entre repeticiones; con una sola repetición no hay rango."""
    if a["repeticiones"] < 2 or a["promedio"] is None:
        return "<span class=suave>una sola repetición</span>"
    if a["minimo"] == a["maximo"]:
        return f"igual en todas ({_pct(a['minimo'])})"
    return f"de {_pct(a['minimo'])} a {_pct(a['maximo'])}"


def _pct_entero(valor: float) -> str:
    """«0.521» → «52 %» (redondeo al entero más cercano, la mitad hacia arriba)."""
    return f"{math.floor(valor * 100 + 0.5):.0f} %"


def _rango(ic: list[float] | None) -> str:
    """El intervalo redondeado, para el lector: «entre 52 % y 70 %»."""
    if not ic:
        return ""
    a, b = _pct_entero(ic[0]), _pct_entero(ic[1])
    return f"cerca de {a}" if a == b else f"entre {a.removesuffix(' %')} % y {b}"


def _usd_exacto(valor: float | None) -> str:
    """El valor exacto, sin redondear a pocas cifras (el informe guarda hasta 8 decimales): al menos
    2 decimales y sin ceros sobrantes al final («USD 0,0079635», «USD 1.234,50»)."""
    if valor is None:
        return "—"
    entero, _, decimales = f"{float(valor):,.8f}".partition(".")
    decimales = decimales.rstrip("0").ljust(2, "0")
    return "USD " + entero.replace(",", ".") + "," + decimales


def rango_fechas(inicios: list[Any], fines: list[Any]) -> str:
    """«del 1 al 3 de diciembre de 2026», «el 1 de diciembre de 2026» o «» (hora de Colombia)."""
    momentos = [m.astimezone(ZONA_COLOMBIA) for m in map(_momento, [*inicios, *fines]) if m]
    if not momentos:
        return ""
    a, b = min(momentos), max(momentos)

    def dia(m: datetime, mes: bool = True, anio: bool = True) -> str:
        return f"{m.day}" + (f" de {MESES[m.month - 1]}" if mes else "") + (f" de {m.year}" if anio else "")

    if a.date() == b.date():
        return f"el {dia(a)}"
    if (a.year, a.month) == (b.year, b.month):
        return f"del {dia(a, False, False)} al {dia(b)}"
    if a.year == b.year:
        return f"del {dia(a, True, False)} al {dia(b)}"
    return f"del {dia(a)} al {dia(b)}"


def precios_legibles(precios: Any) -> str | None:
    """``{"gpt-oss-120b": [0.35, 0.75]}`` → «gpt-oss-120b: USD 0,35 entrada · USD 0,75 salida»."""
    if not isinstance(precios, dict) or not precios:
        return None
    partes = []
    for modelo, v in sorted(precios.items()):
        if isinstance(v, (list, tuple)) and len(v) >= 2:
            entrada, salida = v[0], v[1]
        elif isinstance(v, dict):
            entrada, salida = v.get("entrada"), v.get("salida")
        else:
            partes.append(f"{modelo}: {_corto(v, 40)}")
            continue
        try:
            partes.append(f"{modelo}: {_usd(float(entrada))} entrada · {_usd(float(salida))} salida")
        except (TypeError, ValueError):
            partes.append(f"{modelo}: {_corto(json.dumps(v, ensure_ascii=False), 60)}")
    return "; ".join(partes)


def _reps_texto(ks: list[int], nrep: int) -> str:
    """«en las 3 repeticiones», «en la Rep. 2» o «en Rep. 1 y Rep. 3»."""
    if nrep > 1 and len(ks) == nrep:
        return "en las 2 repeticiones" if nrep == 2 else f"en las {nrep} repeticiones"
    if len(ks) == 1:
        return f"en la Rep. {ks[0]}"
    return "en " + ", ".join(f"Rep. {k}" for k in ks[:-1]) + f" y Rep. {ks[-1]}"


def _tabla(encabezados: list[str], filas: list[list[Any]], clase: str = "") -> str:
    """Tabla HTML. Una celda puede ser ``(html, columnas)`` para ocupar varias columnas."""
    def celda(c: Any) -> str:
        if isinstance(c, tuple):
            return f"<td colspan={int(c[1])}>{c[0]}</td>"
        return f"<td class=num>{c}</td>" if isinstance(c, Num) else f"<td>{c}</td>"
    cabeza = "".join(f"<th>{h}</th>" for h in encabezados)
    cuerpo = "".join("<tr>" + "".join(celda(c) for c in f) + "</tr>" for f in filas)
    return f"<table class='{clase}'><thead><tr>{cabeza}</tr></thead><tbody>{cuerpo}</tbody></table>"


def _lista_ids(ids: list[str]) -> str:
    return ", ".join(_e(i) for i in ids) if ids else "<span class=suave>ninguna</span>"


def _cat(tipo: str) -> str:
    return _e(CATEGORIAS.get(tipo, tipo or "—"))


def _seg(valor: float | None) -> str:
    return "<span class=suave>sin datos</span>" if valor is None else f"{_num(float(valor), 1)} s"


_ESTILO = """
:root{--tinta:#1d2733;--suave:#5b6673;--linea:#d5dbe1;--fondo:#f5f7f9;--bien:#1f7a4d;--medio:#9a6a00;--mal:#b3261e}
*{box-sizing:border-box}
body{font-family:system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif;color:var(--tinta);margin:0 auto;
max-width:1100px;padding:24px;line-height:1.45;font-size:15px}
h1{font-size:26px;margin:0 0 4px}h2{font-size:19px;margin:32px 0 8px;border-bottom:2px solid var(--linea);
padding-bottom:4px}h3{font-size:16px;margin:20px 0 6px}
p{margin:6px 0}.suave{color:var(--suave);font-size:.92em}
.conclusion{font-size:17px;background:var(--fondo);border:1px solid var(--linea);border-radius:8px;padding:12px 16px}
.resumen{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:12px;margin:16px 0}
.cifra{background:var(--fondo);border:1px solid var(--linea);border-radius:8px;padding:12px 14px}
.cifra .valor{font-size:26px;font-weight:700}.cifra .que{font-weight:600}
.aviso{border-left:5px solid var(--medio);background:#fff7e0;padding:10px 14px;margin:12px 0;border-radius:4px}
.alerta{border-left:5px solid var(--mal);background:#fdecea;padding:10px 14px;margin:12px 0;border-radius:4px}
.grande{font-size:17px;border-left-width:8px}
.ok{border-left:5px solid var(--bien);background:#e8f5ee;padding:10px 14px;margin:12px 0;border-radius:4px}
table{border-collapse:collapse;width:100%;margin:8px 0 12px;font-size:14px}
th,td{border:1px solid var(--linea);padding:5px 8px;text-align:left;vertical-align:top}
th{background:var(--fondo)}tbody tr:nth-child(even){background:#fafbfc}
.r-correcta{color:var(--bien);font-weight:600}.r-parcial{color:var(--medio);font-weight:600}
.r-incorrecta{color:var(--mal);font-weight:600}.r-otro{color:var(--suave)}
code{font-size:.9em;background:var(--fondo);padding:0 3px;border-radius:3px;word-break:break-all}
dl{margin:6px 0}dt{font-weight:600;margin-top:6px}dd{margin:0 0 0 18px}
ul{margin:6px 0 6px 20px;padding:0}
.precios{background:var(--fondo);border:1px solid var(--linea);border-radius:8px;padding:8px 14px;margin:8px 0}
.precios table{width:auto}.precios input{font:inherit;padding:2px 6px}
.precios input.precio{text-align:right;font-variant-numeric:tabular-nums}
input[aria-invalid=true]{outline:2px solid var(--mal)}
.aviso-precios{color:var(--medio);font-weight:600}.aviso-precios:empty{display:none}
td.num,td:has(> .costo),td:has(> strong > .costo){text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.costo{font-variant-numeric:tabular-nums}[hidden]{display:none !important}
@media print{button,.precios .instrucciones,.precios table,.precios .controles,.aviso-precios,
[data-sin-precio]{display:none !important}body{padding:0;font-size:11pt;max-width:none}h2{page-break-after:avoid}
tr,.cifra{page-break-inside:avoid}.resumen{grid-template-columns:repeat(2,1fr)}}
"""


# JS en línea del HTML (sin red ni recursos externos): recalcula cada ``span.costo`` con los precios
# de los campos de la sección «Costo» y los guarda en la dirección (#precios=…&fecha=…). Las cuentas
# y los formatos son los de ``costo_tokens``, ``_usd``, ``_usd_exacto`` y ``_frase_precios``
# (tests/test_informe.py los compara con node). Sin JS, el HTML queda con lo calculado en Python.
JS_COSTO = r"""
(function () {
  "use strict";
  var MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
               "octubre", "noviembre", "diciembre"];
  function costoTokens(tokens, precios) {
    if (!precios) return null;
    var total = 0, modelos = Object.keys(tokens).sort();
    for (var i = 0; i < modelos.length; i++) {
      var t = tokens[modelos[i]];
      if (!t[0] && !t[1]) continue;
      var p = precios[modelos[i]];
      if (!p) return null;
      total += (t[0] * p[0] + t[1] * p[1]) / 1e6;
    }
    return Math.round(total * 1e8) / 1e8;
  }
  function miles(entero) { return entero.replace(/\B(?=(\d{3})+(?!\d))/g, "."); }
  function usd(v) {
    if (v === null) return "sin precio";
    if (v === 0) return "USD 0,00";
    if (Math.abs(v) >= 0.1) { var p = v.toFixed(2).split("."); return "USD " + miles(p[0]) + "," + p[1]; }
    var d = Math.max(2, 2 - Math.floor(Math.log10(Math.abs(v))));
    var t = v.toFixed(d).replace(/0+$/, "");
    if ((t.split(".")[1] || "").length < 2) t = v.toFixed(2);
    return "USD " + t.replace(".", ",");
  }
  function exacto(v) {
    if (v === null) return "sin precio";
    var p = v.toFixed(8).split("."), d = p[1].replace(/0+$/, "");
    while (d.length < 2) d += "0";
    return "USD " + miles(p[0]) + "," + d;
  }
  function textoCosto(datos, precios) {
    var v = costoTokens(datos.t, precios);
    if (v !== null && datos.d) v = Math.round(v / datos.d * 1e8) / 1e8;
    return datos.x ? exacto(v) : usd(v);
  }
  function fechaLegible(f) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(f || "");
    return m ? (+m[3]) + " de " + MESES[+m[2] - 1] + " de " + m[1] : "";
  }
  function frasePrecios(precios, fecha) {
    var modelos = Object.keys(precios || {}).sort();
    if (!modelos.length) return "Sin precios: los costos dicen «sin precio».";
    var partes = modelos.map(function (m) {
      return m + ": " + usd(precios[m][0]) + " entrada · " + usd(precios[m][1]) + " salida";
    });
    var f = fechaLegible(fecha);
    return "Precios usados: " + partes.join("; ") + (f ? " (consultados el " + f + ")." : " (sin fecha de consulta).");
  }
  // Igual que aviso_precios de Python: modelos con tokens sin precio y con precio sin tokens.
  function avisoPrecios(tokens, precios) {
    var dados = Object.keys(precios || {});
    if (!dados.length) return "";
    var conTokens = Object.keys(tokens).filter(function (m) { return tokens[m][0] || tokens[m][1]; }).sort();
    var faltan = conTokens.filter(function (m) { return !(m in precios); });
    var sobran = dados.filter(function (m) { return conTokens.indexOf(m) < 0; }).sort();
    var partes = [];
    if (faltan.length) partes.push("Falta el precio de " + faltan.join(", ") + ".");
    if (sobran.length) {
      partes.push(sobran.join(", ") + (sobran.length === 1 ? " tiene" : " tienen")
                  + " precio pero no tokens en esta medición: ¿el nombre está bien escrito?");
    }
    if (partes.length) partes.push("Modelos de esta medición: " + (conTokens.join(", ") || "ninguno") + ".");
    return partes.join(" ");
  }
  // Un precio escrito en un campo: número desde 0 con punto o coma decimal (nada de «1e3» ni
  // «0x10»). null si está vacío, NaN si no vale.
  function numero(texto) {
    texto = String(texto == null ? "" : texto).trim();
    if (texto === "") return null;
    return /^\d+([.,]\d+)?$/.test(texto) ? Number(texto.replace(",", ".")) : NaN;
  }
  // Un precio para el campo: con coma decimal y sin ceros sobrantes, como _num_entrada de Python.
  function numEntrada(x) {
    return x.toFixed(8).replace(/0+$/, "").replace(/\.$/, "").replace(".", ",");
  }
  // Lee «#precios=…&fecha=…». Un par roto (mal codificado o con un JSON que no es
  // {modelo: [entrada, salida]}) no se usa y deja roto en true; nunca lanza.
  function leerHash(hash) {
    var leido = {precios: null, fecha: null, roto: false};
    String(hash || "").replace(/^#/, "").split("&").forEach(function (par) {
      var i = par.indexOf("=");
      if (i <= 0) return;
      var clave = par.slice(0, i), valor;
      if (clave !== "precios" && clave !== "fecha") return;
      try { valor = decodeURIComponent(par.slice(i + 1)); } catch (e) { leido.roto = true; return; }
      if (clave === "fecha") {
        if (/^\d{4}-\d{2}-\d{2}$/.test(valor)) leido.fecha = valor; else leido.roto = true;
        return;
      }
      try {
        var p = JSON.parse(valor), ok = p !== null && typeof p === "object" && !Array.isArray(p);
        if (ok) {
          Object.keys(p).forEach(function (m) {
            var v = p[m];
            if (!Array.isArray(v) || v.length !== 2 || v.some(function (x) {
              return typeof x !== "number" || !isFinite(x) || x < 0;
            })) ok = false;
          });
        }
        if (ok) leido.precios = p; else leido.roto = true;
      } catch (e) { leido.roto = true; }
    });
    return leido;
  }
  function canonico(p) {
    return JSON.stringify(Object.keys(p || {}).sort().map(function (m) { return [m, p[m]]; }));
  }
  var api = {costoTokens: costoTokens, usd: usd, exacto: exacto, textoCosto: textoCosto, frasePrecios: frasePrecios,
             avisoPrecios: avisoPrecios, numero: numero, numEntrada: numEntrada, leerHash: leerHash};
  if (typeof module !== "undefined") { module.exports = api; return; }

  var seccion, origen = "informe";  // de dónde salen los precios: informe, enlace o enlace roto
  function leerCampos() {
    var precios = {}, malos = 0, incompletos = [], porModelo = {};
    var campos = document.querySelectorAll("input.precio");
    for (var i = 0; i < campos.length; i++) {
      var c = campos[i], x = numero(c.value);
      c.setAttribute("aria-invalid", isNaN(x) ? "true" : "false");
      if (isNaN(x)) malos++;
      (porModelo[c.dataset.modelo] = porModelo[c.dataset.modelo] || [null, null])[+c.dataset.lado] = x;
    }
    Object.keys(porModelo).forEach(function (m) {
      var p = porModelo[m];
      if (isNaN(p[0]) || isNaN(p[1])) return;
      if (p[0] !== null && p[1] !== null) precios[m] = p;
      else if (p[0] !== null || p[1] !== null) incompletos.push(m);
    });
    return {precios: precios, malos: malos, incompletos: incompletos.sort()};
  }
  function recalcular() {
    var leido = leerCampos(), fecha = document.getElementById("precios-fecha").value;
    var tokens = JSON.parse(seccion.getAttribute("data-tokens"));
    var spans = document.querySelectorAll("span.costo");
    for (var i = 0; i < spans.length; i++) {
      spans[i].textContent = textoCosto(JSON.parse(spans[i].getAttribute("data-costo")), leido.precios);
    }
    var conPrecio = costoTokens(tokens, leido.precios) !== null;
    document.querySelectorAll("[data-con-precio]").forEach(function (e) { e.hidden = !conPrecio; });
    document.querySelectorAll("[data-sin-precio]").forEach(function (e) { e.hidden = conPrecio; });
    document.getElementById("precios-texto").textContent = frasePrecios(leido.precios, fecha);
    var originales = JSON.parse(seccion.getAttribute("data-originales"));
    var distintos = canonico(leido.precios) !== canonico(originales)
      || fecha !== seccion.getAttribute("data-fecha-original");
    var avisos = [];
    if (origen === "enlace" && distintos) avisos.push("Precios tomados del enlace, no los del informe generado.");
    if (origen === "roto") avisos.push("El enlace traía precios ilegibles: se usan los del informe.");
    if (leido.malos) avisos.push("Hay precios que no son válidos (números desde 0, con punto o coma decimal): no se usan.");
    if (leido.incompletos.length) {
      avisos.push("A " + leido.incompletos.join(", ") + " le falta el precio de entrada o el de salida: no se usa.");
    }
    var falta = avisoPrecios(tokens, leido.precios);
    if (falta) avisos.push(falta);
    document.getElementById("precios-aviso").textContent = avisos.join(" ");
    var nota = document.getElementById("comando-nota");
    if (nota) nota.hidden = !distintos;
    // Los precios quedan en la dirección (tras #) para compartirla; sin precios ni fecha, sin #.
    var hash = Object.keys(leido.precios).length || fecha
      ? "#precios=" + encodeURIComponent(JSON.stringify(leido.precios))
        + (fecha ? "&fecha=" + encodeURIComponent(fecha) : "")
      : location.pathname + location.search;
    if (history.replaceState) history.replaceState(null, "", hash);
  }
  function desdeDireccion() {
    var h = leerHash(location.hash);
    if (h.roto) { origen = "roto"; return; }  // un enlace dañado no cambia nada: quedan los del informe
    if (h.precios) {
      origen = "enlace";
      document.querySelectorAll("input.precio").forEach(function (c) {
        var p = h.precios[c.dataset.modelo];
        c.value = p ? numEntrada(p[+c.dataset.lado]) : "";
      });
      // La fecha es la del enlace: sin ella, no se deja la del informe junto a otros precios.
      document.getElementById("precios-fecha").value = h.fecha || "";
    } else if (h.fecha) {
      document.getElementById("precios-fecha").value = h.fecha;
    }
  }
  document.addEventListener("DOMContentLoaded", function () {
    seccion = document.getElementById("precios");
    if (!seccion) return;
    desdeDireccion();
    document.querySelectorAll("input.precio, #precios-fecha").forEach(function (c) {
      c.addEventListener("input", function () { origen = "editado"; recalcular(); });
    });
    document.getElementById("precios-enlace").addEventListener("click", function () {
      recalcular();
      var aviso = document.getElementById("precios-aviso");
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(location.href).then(function () {
          aviso.textContent = "Enlace copiado.";
        }, function () { aviso.textContent = "Copia la dirección de la barra del navegador."; });
      } else {
        aviso.textContent = "Copia la dirección de la barra del navegador.";
      }
    });
    recalcular();
  });
})();
"""


def _script_costo(costo: dict[str, Any]) -> str:
    """El JS del costo, solo si el informe tiene la sección de precios."""
    if not costo.get("modelos"):
        return ""
    return "<script>" + JS_COSTO.replace("</", "<\\/") + "</script>"

def _corpus_html(corpus: dict[str, Any]) -> str:
    partes = []
    if corpus.get("sha256"):
        partes.append(f"huella <code>{_huella(corpus['sha256'])}</code>")
    if corpus.get("fragmentos") is not None:
        partes.append(_plural(int(corpus["fragmentos"]), "fragmento"))
    if isinstance(corpus.get("por_coleccion"), dict) and corpus["por_coleccion"]:
        partes.append(_e(", ".join(f"{k}: {_num(v)}" for k, v in sorted(corpus["por_coleccion"].items()))))
    if not corpus.get("sha256"):
        partes.append("<strong>sin huella</strong>" + (f" ({_e(corpus['motivo'])})" if corpus.get("motivo") else ""))
    return " · ".join(partes) if corpus.get("sha256") or corpus.get("fragmentos") is not None else \
        "<span class=suave>no registrado en la corrida</span>"


def _estado_html(estado: str) -> str:
    clase = f"r-{estado}" if estado in (CORRECTA, PARCIAL, INCORRECTA) else "r-otro"
    return f"<span class='{clase}'>{_e(NOMBRE_ESTADO.get(estado, estado))}</span>"


def texto_costo(valor: float | None, exacto: bool = False) -> str:
    """Un costo para leer: «sin precio» si no se pudo calcular (nunca 0); si no, con el formato del
    informe (``_usd``) o exacto (``_usd_exacto``). El JS del HTML usa la misma regla."""
    if valor is None:
        return "sin precio"
    return _usd_exacto(valor) if exacto else _usd(valor)


def costo_html(por_modelo: dict[str, list[int]], precios: dict[str, list[float]] | None, *,
               exacto: bool = False, dividir: int | None = None) -> str:
    """El costo de unos tokens por modelo, en un ``<span>`` que el JS del HTML recalcula al cambiar los
    precios (``data-costo``: tokens, divisor y formato). El texto inicial sale de ``precios``."""
    valor = costo_tokens(por_modelo, precios)
    if dividir:
        valor = None if valor is None else round(valor / dividir, 8)
    datos: dict[str, Any] = {"t": por_modelo}
    if dividir:
        datos["d"] = dividir
    if exacto:
        datos["x"] = 1
    return (f"<span class=costo data-costo='{_e(json.dumps(datos, sort_keys=True))}'>"
            f"{_e(texto_costo(valor, exacto))}</span>")


def _costo_celda(c: dict[str, Any], precios: dict[str, list[float]] | None, exacto: bool = False) -> str:
    return costo_html(c["por_modelo"], precios, exacto=exacto) + (
        " <strong>(incompleto)</strong>" if c["costo_incompleto"] else "")


def _num_entrada(valor: float | None) -> str:
    """Un precio para el campo editable: con coma decimal, como el resto del informe, y sin ceros
    sobrantes («0,35», «0»). Es ``numEntrada`` del JS."""
    if valor is None:
        return ""
    return ((f"{float(valor):.8f}".rstrip("0").rstrip(".")) or "0").replace(".", ",")


class Num(str):
    """Celda numérica de ``_tabla``: alineada a la derecha y con cifras de ancho fijo."""


def _atributo_json(datos: Any) -> str:
    return _e(json.dumps(datos, sort_keys=True, ensure_ascii=False))


def precios_html(costo: dict[str, Any]) -> str:
    """La sección de precios: por modelo, los tokens pagados de la medición (a los que se aplica el
    precio) y un par de campos (USD por millón de tokens, entrada y salida), más la fecha de
    consulta. Al editarlos, el JS recalcula todos los costos, explica en ``#precios-aviso`` por qué
    alguno dice «sin precio» y deja los precios en la dirección (tras #) para compartirla. Al
    imprimir solo quedan la frase de los precios usados y los costos."""
    precios = costo.get("precios") or {}
    tokens = costo["total"]["por_modelo"]
    con_tokens = modelos_con_tokens(tokens)
    filas = []
    for modelo in [*con_tokens, *(m for m in costo["modelos"] if m not in con_tokens)]:
        par = precios.get(modelo) or [None, None]
        campos = [f"<input class=precio type=text inputmode=decimal size=10 data-modelo='{_e(modelo)}' "
                  f"data-lado={lado} aria-label='{_e(modelo)}, precio de {nombre}' "
                  f"value='{_e(_num_entrada(par[lado]))}' placeholder='sin precio'>"
                  for lado, nombre in ((0, "entrada"), (1, "salida"))]
        if modelo in con_tokens:
            uso: list[Any] = [Num(_num(tokens[modelo][0])), Num(_num(tokens[modelo][1]))]
        else:
            uso = [("<span class=suave>sin tokens en esta medición</span>", 2)]
        filas.append([f"<code>{_e(modelo)}</code>", *uso, *campos])
    fecha = costo.get("precios_fecha") or ""
    texto = precios_legibles(precios) if precios else None
    return (f"<div class=precios id=precios data-tokens='{_atributo_json(tokens)}' "
            f"data-originales='{_atributo_json(precios)}' data-fecha-original='{_e(fecha)}'>"
            "<h3>Precios (USD por millón de tokens)</h3>"
            "<p class='suave instrucciones'>El costo es cada token pagado por el precio de su modelo. Cambia "
            "los precios y las cifras se recalculan al instante; la dirección de la página guarda los precios "
            "para compartirla. Usa punto o coma decimal; un campo vacío es «sin precio».</p>"
            + _tabla(["Modelo", "Tokens de entrada", "Tokens de salida", "Precio de entrada", "Precio de salida"],
                     filas)
            + f"<p class=controles><label>Consultados el <input type=date id=precios-fecha value='{_e(fecha)}'>"
            "</label> <button type=button id=precios-enlace>Copiar enlace con estos precios</button></p>"
            f"<p id=precios-aviso class=aviso-precios role=status>{_e(costo.get('aviso_precios') or '')}</p>"
            f"<p id=precios-texto>{_e(_frase_precios(texto, fecha))}</p></div>")


PISTA_PRECIOS = "faltan los precios: ponlos en la sección <a href='#precios'>Costo</a>"


def _frase_precios(texto: str | None, fecha: str | None) -> str:
    if not texto:
        return "Sin precios: los costos dicen «sin precio»."
    return (f"Precios usados: {texto}"
            + (f" (consultados el {fecha_legible(fecha, False)})." if fecha else " (sin fecha de consulta)."))


def _lista_motivos_costo(motivos: list[str]) -> str:
    return "; ".join(NOMBRE_MOTIVO_COSTO.get(m, m) for m in motivos)


def _marca(inf: dict[str, Any]) -> str:
    """Lo que acompaña a las cifras: « (no válido)», « (provisional)» o nada."""
    if not inf["valido"]:
        return " (no válido)"
    return " (provisional)" if inf["principal"]["provisional"] else ""


def conclusion(inf: dict[str, Any], html_costo: bool = False) -> str:
    """La frase de arriba del informe, en lenguaje del lector: texto plano (consola) o, con
    ``html_costo``, HTML escapado con el costo en un ``<span>`` que el JS recalcula."""
    p = inf["principal"]
    n, nrep = p["calificadas_en_todas"], p["repeticiones"]
    banco = p["preguntas_banco"]
    partes = []
    if not inf["valido"]:
        partes.append("Informe NO válido: los datos de la API cambiaron durante la medición; estas cifras no se "
                      "deben usar.")
    donde = "en la única repetición" if nrep == 1 else f"en las {nrep} repeticiones"
    if isinstance(banco, int) and p.get("solo_una_parte") and p.get("preguntas_medidas", banco) < banco:
        inicio = (f"De las {_num(p['preguntas_medidas'])} preguntas del banco elegidas para esta medición "
                  f"(de {_num(banco)}), ")
        total = p["preguntas_medidas"]
    elif isinstance(banco, int):
        inicio, total = f"De las {_num(banco)} preguntas del banco, ", banco
    else:
        inicio, total = "De las preguntas del banco, ", p.get("preguntas_medidas", n)
    if not n:
        partes.append(inicio + f"ninguna se pudo calificar {donde}.")
    else:
        verbo = "se calificó" if n == 1 else "se calificaron"
        frase = inicio + f"{verbo} {_num(n)} {donde}. El bot respondió bien el {_pct(p['precision']['valor'])} de ellas"
        rango = _rango(p["precision"]["ic95"])
        frase += f"; lo más probable es que el valor real esté {rango}." if rango else "."
        otras = (total or 0) - n
        if otras == 1:
            frase += " La otra pregunta no cuenta; ver «Fuera de la precisión»."
        elif otras > 1:
            frase += f" Las otras {_num(otras)} preguntas no cuentan; ver «Fuera de la precisión»."
        partes.append(frase)
    costo = inf["costo"]
    cola = "; está incompleto, así que el real puede ser mayor." if costo["incompleto"] else "."
    if not html_costo and costo["total_usd"] is None:
        faltan = [m for m in modelos_con_tokens(costo["total"]["por_modelo"]) if m not in (costo["precios"] or {})]
        cola = (" (pon los precios con --precios o en la sección «Costo» del HTML)" if not costo["precios"]
                else f" (falta el precio de {', '.join(faltan)}; ver el aviso de precios)") + cola
    marca, pista = "\x00costo\x00", "\x00pista\x00"
    partes.append("Costo total de la medición (bot y juez): "
                  + (marca + pista if html_costo else texto_costo(costo["total_usd"])) + cola)
    if p["provisional"] and inf["valido"]:
        partes.append(texto_provisional(p["motivos_provisional"]))
    texto = " ".join(partes)
    if not html_costo:
        return texto
    oculto = " hidden" if costo["total_usd"] is not None else ""
    return (_e(texto).replace(marca, costo_html(costo["total"]["por_modelo"], costo.get("precios")))
            .replace(pista, f"<span data-sin-precio{oculto}> ({PISTA_PRECIOS})</span>"))


def _frase(texto: str) -> str:
    """Una oración: mayúscula al comienzo y punto al final."""
    texto = texto.strip().rstrip(".")
    return (texto[:1].upper() + texto[1:] + ".") if texto else ""


def texto_provisional(motivos: list[str]) -> str:
    """«Cifras provisionales. Motivo uno. Motivo dos.» (cada motivo es una oración: así un motivo
    con dos puntos no queda pegado a otros dos puntos)."""
    return " ".join(["Cifras provisionales.", *(_frase(m) for m in motivos)])


def _zona_gris(inf: dict[str, Any]) -> str:
    """«0,35 y 0,65»: la zona gris del juez con su confianza mínima (|2p − 1| < confianza_min)."""
    confianza = (inf.get("configuracion") or {}).get("juez_confianza_min")
    confianza = 0.3 if confianza is None else float(confianza)
    return f"{_num((1 - confianza) / 2)} y {_num((1 + confianza) / 2)}"


def _glosario(inf: dict[str, Any]) -> str:
    nrep = inf["principal"]["repeticiones"]
    meta = _pct_meta(inf["concordancia"]["meta"])
    fracciones = {2: "1, 1/2 o 0", 3: "1, 2/3, 1/3 o 0"}.get(nrep, "")
    if nrep == 1:
        precision = ("La cifra principal: de las preguntas que el juez calificó, la parte que el bot respondió "
                     "bien.")
    else:
        precision = ("La cifra principal. Se toman las preguntas que el juez calificó en todas las repeticiones; "
                     f"cada una vale la fracción de repeticiones en que fue correcta ({fracciones}) y la precisión "
                     "es el promedio. Así todas las repeticiones miden las mismas preguntas.")
    items = [
        ("Precisión (respuestas correctas)", precision),
        ("Correcta, parcial, incorrecta", "Correcta: cumple todos los criterios que le aplican. Parcial: solo falla "
         "en claridad o largo. Incorrecta: falla en algo más (también cuando el bot no respondió por una falla "
         "suya)."),
        ("Aceptables", "Correctas más parciales."),
        ("Correctas sin contar la herramienta", "Las que serían correctas si no importara qué herramienta usó el "
         "bot (en el anexo)."),
        ("«Lo más probable es que el valor real esté entre…»", "El intervalo de confianza del 95 %: el rango donde "
         "probablemente está la precisión real si se preguntara mucho más. Con pocas preguntas es ancho: una sola "
         "pregunta mueve mucho el porcentaje."),
        ("n", "Cuántas preguntas sostienen el porcentaje."),
    ]
    if nrep > 1:
        items.append(("Repetición (Rep.)", "Una corrida completa del banco con la misma configuración. La tabla "
                      "«Estabilidad entre repeticiones» muestra la precisión de cada una: dice qué tan estable es el "
                      "bot."))
    items += [
        ("Concordancia estimada (control del juez)", "Qué tanto coincide el juez con una segunda opinión, "
         "estimada para todas las respuestas a partir de una muestra. Si no llega a la meta "
         f"({meta}), las cifras son provisionales. La meta se decide sobre la estimación, no sobre el límite "
         "inferior del rango."),
        ("Sesgo neto del juez", "Si el juez da por correctas más respuestas que la segunda opinión (es más "
         "generoso) o menos (es más estricto)."),
        ("Cifras provisionales", "Pueden cambiar: falta el control del juez, no llega a la meta o es anterior al "
         "último juicio; no se comprobó que los datos de la API siguieran iguales al terminar; o quedaron "
         "preguntas sin hacer porque el proveedor no respondió."),
        ("Informe no válido", "Los datos de la API cambiaron durante la medición: las respuestas esperadas pueden "
         "no valer y las cifras no se deben usar."),
        ("Fuera de la precisión", "Preguntas que no cuentan ni como acierto ni como error del bot: falta de "
         "insumo (no hay con qué responderlas), errores del banco (la pregunta está mal escrita y no se pudo "
         "correr), saturadas o fallas técnicas (problemas de infraestructura), las que el juez no pudo calificar, "
         "sin respuesta de referencia y las preguntas en prueba."),
        ("Pregunta en prueba", "Pregunta nueva del banco que todavía se está afinando: se califica aparte y no "
         "cuenta en la precisión."),
        ("Saturada", "El proveedor del modelo no atendió (estaba ocupado o no respondió a tiempo). Se puede "
         "repetir; no cuenta en la cifra."),
        ("Respuesta fallida del bot", "El proveedor rechazó la petición que armó el bot, o al repetirla volvió a "
         "no responder a tiempo. No es un problema de infraestructura: el usuario se habría quedado sin "
         "respuesta, así que cuenta como incorrecta."),
        ("Dudosa", "El juez dudó en sus preguntas puntuales (probabilidad de «sí» entre "
         f"{_zona_gris(inf)}) y esa duda, en una sola o en todas a la vez, cambiaría el resultado; conviene "
         "revisarla."),
    ]
    if nrep > 1:
        items.append(("Inestable", "Cambió de resultado entre repeticiones."))
    items += [
        ("Chequeo automático", "Revisión sin juez: si el bot usó la herramienta esperada, se negó cuando debía "
         "y trajo los valores y fuentes esperados."),
        ("p50 y p95", "La mitad de las respuestas tardó el p50 o menos; 95 de cada 100, el p95 o menos."),
        ("Huella", "Un código que identifica un archivo o dato exacto: si cambia una letra, cambia la huella."),
    ]
    return "<dl>" + "".join(f"<dt>{_e(a)}</dt><dd>{_e(b)}</dd>" for a, b in items) + "</dl>"


def _texto_sesgo(sesgo: float | None) -> str | None:
    texto = getattr(conc, "texto_sesgo", None)
    if texto is not None:
        return texto(sesgo)
    if sesgo is None:
        return None
    puntos = f"{abs(sesgo) * 100:.1f}".replace(".", ",")
    if puntos == "0,0":
        return "El juez califica como correctas la misma proporción de respuestas que la segunda opinión."
    return (f"El juez califica como correctas {puntos} {'punto' if puntos == '1,0' else 'puntos'} "
            f"{'más' if sesgo > 0 else 'menos'} que la segunda opinión.")


def _sesgo_llano(sesgo: float | None) -> str | None:
    """El sesgo neto con la palabra que lo resume (más generoso o más estricto)."""
    base = _texto_sesgo(sesgo)
    if base is None:
        return None
    if f"{abs(sesgo) * 100:.1f}" == "0.0":
        return base + " No se inclina hacia ningún lado."
    lado = "más generoso" if sesgo > 0 else "más estricto"
    return f"{base} Es decir, el juez es {lado} que la segunda opinión."


def _fila_por_reps(ids_por_rep: list[list[str]], notas: list[dict[str, str]], nrep: int) -> list[Any]:
    """Celdas por repetición; si todas son iguales, una sola celda que dice «En todas»."""
    def lista(ids: list[str], nota: dict[str, str]) -> str:
        if not ids:
            return "<span class=suave>0</span>"
        return f"<strong>{len(ids)}</strong>: " + ", ".join(
            _e(i) + (f" <span class=suave>({_e(nota[i])})</span>" if nota.get(i) else "") for i in ids)
    if nrep > 1 and all(x == ids_por_rep[0] for x in ids_por_rep) and all(x == notas[0] for x in notas):
        return [(f"<span class=suave>En todas:</span> {lista(ids_por_rep[0], notas[0])}", nrep)]
    return [lista(ids, nota) for ids, nota in zip(ids_por_rep, notas)]


def html_informe(inf: dict[str, Any]) -> str:
    """El informe en HTML autocontenido. Todo texto que viene de las corridas va escapado.

    El cuerpo (hasta «Detalle por pregunta») va en lenguaje del lector, sin comandos, códigos HTTP
    ni causas técnicas; eso va en el anexo («Avisos técnicos» y «Causas técnicas»)."""
    reps = inf["repeticiones"]
    n = len(reps)
    nombres = [f"Rep. {r['repeticion']}" for r in reps]
    p = inf["principal"]
    g = inf["calificacion"]["global"]
    costo = inf["costo"]
    conf = inf["configuracion"]
    control = inf["concordancia"]
    partes: list[str] = []
    w = partes.append
    marca = _marca(inf)
    en_todas = " en todas las repeticiones" if n > 1 else ""

    w(f"<h1>{_e(inf['titulo'])}</h1>")
    rango = rango_fechas([r.get("inicio") for r in reps], [r.get("fin") for r in reps])
    cabeza = (f"{_plural(n, 'repetición', 'repeticiones')} de la misma configuración" if n > 1
              else f"Una repetición (la línea base son {MAX_REPETICIONES})")
    if rango:
        cabeza += f", {'corridas' if n > 1 else 'corrida'} {rango}"
    w(f"<p class=suave>{_e(cabeza)} · informe generado el {_e(fecha_legible(inf['generado']))} "
      "(hora de Colombia)</p>")

    # Lo que cambia la lectura, arriba y en grande (en lenguaje del lector).
    if not inf["valido"]:
        w("<div class='alerta grande'><strong>Informe NO válido:</strong> los datos de la API cambiaron durante "
          "la medición; estas cifras no se deben usar. Hay que tomar una copia nueva de los datos y repetir la "
          "medición (detalle en el anexo).</div>")
    if inf["incompleto"]:
        w("<div class='alerta grande'><strong>Informe incompleto.</strong> Algunas corridas o juicios no "
          "terminaron; las cifras son parciales.</div>")
    if p["provisional"] and inf["valido"]:
        w("<div class='alerta grande'><strong>Cifras provisionales.</strong> "
          + " ".join(_e(_frase(m)) for m in p["motivos_provisional"]) + "</div>")
    for a in inf["alertas"]:
        w(f"<div class='alerta grande'>{_e(a)}</div>")

    # Resumen
    w("<h2>Resumen: qué tan bien responde el bot hoy y cuánto costó medirlo</h2>")
    w(f"<p class=conclusion>{conclusion(inf, html_costo=True)}</p>")
    w("<div class=resumen>")
    rango_p = _rango(p["precision"]["ic95"])
    w(f"<div class=cifra><div class=que>Precisión: respuestas correctas{_e(marca)}</div><div class=valor>"
      f"{_pct(p['precision']['valor'])}</div><div class=suave>{_plural(p['calificadas_en_todas'], 'pregunta')} "
      f"calificada{'s' if p['calificadas_en_todas'] != 1 else ''}{en_todas}"
      + (f" · lo más probable: {_e(rango_p)}" if rango_p else "") + "</div></div>")
    w(f"<div class=cifra><div class=que>Respuestas aceptables{_e(marca)}</div><div class=valor>"
      f"{_pct(p['aceptables']['valor'])}</div><div class=suave>correctas más parciales (solo fallan en claridad "
      f"o largo) · {_plural(p['calificadas_en_todas'], 'pregunta')}</div></div>")
    precios = costo.get("precios")
    por_pregunta = (f" · {costo_html(costo['total']['por_modelo'], precios, dividir=costo['preguntas_corridas'])}"
                    f" por pregunta ({_plural(costo['preguntas_corridas'], 'pregunta corrida', 'preguntas corridas')})"
                    if costo["preguntas_corridas"] else "")
    con_precio = costo["total_usd"] is not None
    oculto_con, oculto_sin = ("", " hidden") if con_precio else (" hidden", "")
    w(f"<div class=cifra><div class=que>Costo total de la medición</div><div class=valor>"
      f"{costo_html(costo['total']['por_modelo'], precios)}</div>"
      f"<div class=suave data-con-precio{oculto_con}>bot {costo_html(costo['bot']['pagado']['por_modelo'], precios)}"
      f" + juez {costo_html(costo['juez']['pagado']['por_modelo'], precios)}{por_pregunta}</div>"
      f"<div class=suave data-sin-precio{oculto_sin}>{PISTA_PRECIOS[:1].upper() + PISTA_PRECIOS[1:]}.</div>"
      + ("<div class=suave>Segunda opinión: sin costo por llamada (suscripción).</div>"
         if costo["segunda_opinion"] else "")
      + ("<div><strong>Incompleto:</strong> " + _e(_lista_motivos_costo(costo["motivos_incompleto"]))
         + "; el real puede ser mayor.</div>"
         if costo["incompleto"] else "") + "</div>")
    w("</div>")
    if inf["inestables"]:
        k = len(inf["inestables"])
        w(f"<p>{_plural(k, 'pregunta cambió', 'preguntas cambiaron')} de resultado entre repeticiones "
          "(ver «Preguntas inestables»).</p>")
    if inf["avisos"]:
        w(f"<p class=suave>{_plural(len(inf['avisos']), 'aviso técnico', 'avisos técnicos')} para quien corre la "
          "medición: ver «Avisos técnicos» en el anexo.</p>")

    # Cómo leer
    w("<h2>Cómo leer este informe</h2>" + _glosario(inf))

    # Calificación
    w(f"<h2>Calificación{_e(marca)}</h2><p class=suave>Sobre las {_plural(p['calificadas_en_todas'], 'pregunta')} "
      f"calificadas{en_todas}.</p>")
    filas = []
    for nombre_fila, b in [("Todas las categorías", g), *[(CATEGORIAS.get(t, t or "—"), b)
                                                           for t, b in inf["calificacion"]["por_categoria"].items()]]:
        filas.append([_e(nombre_fila), _num(b["n"]), f"<strong>{_pct(b['precision']['valor'])}</strong>",
                      _ic(b["precision"]["ic95"]), _pct(b["aceptables"]["valor"])])
    w(_tabla(["Categoría", "n", "Precisión", "Intervalo 95 %", "Aceptables"], filas))
    if n > 1:
        w("<h3>Estabilidad entre repeticiones</h3><p class=suave>La precisión de cada repetición por separado, "
          f"sobre las mismas preguntas: {_estabilidad(p['estabilidad'])}.</p>")
        w(_tabla(nombres, [[f"{_pct(c['tasa_correctas'])} <span class=suave>({c[CORRECTA]}/{c['juzgadas']})</span>"
                            for c in g["por_repeticion"]]]))
    fallidas: dict[str, list[int]] = {}
    for k, x in enumerate(inf["infraestructura"]):
        for i in x["fallos_bot"]:
            fallidas.setdefault(i, []).append(k + 1)
    if fallidas:
        w("<div class=aviso><strong>Respuestas fallidas del bot</strong> (cuentan como incorrectas: el proveedor "
          "rechazó la petición del bot o no respondió a tiempo, así que el usuario no habría recibido "
          "respuesta): " + "; ".join(f"{_e(i)} <span class=suave>({_e(_reps_texto(ks, n))})</span>"
                                     if n > 1 else _e(i) for i, ks in fallidas.items()) + ".</div>")

    w("<h3>Por criterio de la rúbrica</h3><p class=suave>De las veces en que el criterio aplica"
      f"{' (sumando repeticiones)' if n > 1 else ''}, en cuántas se cumple.</p>")
    filas = []
    for crit, b in inf["por_criterio"].items():
        celdas = [f"{_pct(c['tasa'])} <span class=suave>({c['cumple']}/{c['aplica']})</span>" if c["aplica"]
                  else "<span class=suave>no aplica</span>" for c in b["por_repeticion"]] if n > 1 else []
        total = (f"{_pct(b['tasa'])} <span class=suave>({b['cumple']}/{b['aplica']})</span>" if b["aplica"]
                 else "<span class=suave>no aplica</span>")
        filas.append([_e(NOMBRE_CRITERIO.get(crit, crit)), total, *celdas])
    w(_tabla(["Criterio", "Se cumple", *nombres] if n > 1 else ["Criterio", "Se cumple"], filas))

    enr = inf["enrutamiento"]
    por_rep_enr = (" <span class=suave>(" + " · ".join(
        f"{nombres[k]}: {_pct(x['precision'])}" for k, x in enumerate(enr["por_repeticion"])) + ")</span>") \
        if n > 1 else ""
    w(f"<h3>Chequeo automático</h3><p>Pasó el {_pct(enr['precision'])} "
      f"<span class=suave>({_num(enr['aciertos'])} de {_plural(enr['con_chequeo'], 'chequeo')})</span>"
      f"{por_rep_enr}. Es una cifra secundaria: revisa solo herramienta, negativa, valores y fuentes.</p>")

    # Control del juez
    w("<h2>Control del juez</h2>")
    glob = control["global"]
    if glob is None:
        w("<div class=aviso>No hay segunda opinión: no se sabe si el juez acierta. Las cifras son "
          "provisionales.</div>")
    else:
        quien = "todas las repeticiones juntas" if len(control["por_repeticion"]) > 1 else \
            f"la Rep. {control['por_repeticion'][0]['repeticion']}"
        muestra = sum(c["muestra"] for c in control["por_repeticion"])
        nombre = control.get("nombre")
        w(f"<p>Segunda opinión{' con ' + _e(nombre) if nombre else ''}, sobre una muestra de "
          f"{_plural(muestra, 'respuesta')} de {_e(quien)}.</p>")
        estimada = glob.get("estimada", glob.get("ponderada", glob.get("concordancia")))
        rango_c = _rango(glob.get("ic95"))
        if not control.get("vigente", True):
            veredicto, clase = ("la segunda opinión es anterior al último juicio, así que hay que repetirla antes de "
                                "dar un veredicto"), "alerta"
        elif not control.get("muestra_completa", True):
            veredicto, clase = "la muestra está incompleta: todavía no hay veredicto", "aviso"
        elif glob["cumple_meta"]:
            veredicto, clase = "cumple", "ok"
        else:
            veredicto, clase = "NO cumple: las cifras son provisionales", "alerta"
        w(f"<div class={clase}>Concordancia estimada del juez con la segunda opinión: <strong>{_pct(estimada)}"
          f"</strong>" + (f" (lo más probable: {_e(rango_c)})" if rango_c else "")
          + f", frente a la meta de {_pct_meta(control['meta'])}: {_e(veredicto)}.</div>")
        nota_meta = getattr(conc, "NOTA_META", "La meta se decide sobre la estimación, no sobre el límite inferior "
                                               "del intervalo.")
        w(f"<p class=suave>{_e(nota_meta)} "
          f"Sin ponderar: coinciden {_num(glob['acuerdos'])} de {_num(glob['comparadas'])}.</p>")
        sesgo = _sesgo_llano(glob.get("sesgo_neto"))
        if sesgo:
            w(f"<p><strong>Sesgo neto:</strong> {_e(sesgo)}</p>")
        binario = glob.get("acuerdo_binario") or {}
        if binario.get("valor") is not None:
            r_b = _rango(binario.get("ic95"))
            w(f"<p>Si solo se mira si la respuesta es correcta o no, coinciden en el {_pct(binario['valor'])}"
              + (f" (lo más probable: {_e(r_b)})" if r_b else "") + ".</p>")
        if len(control["por_repeticion"]) > 1:
            w(_tabla(["Repetición", "Concordancia estimada", "Cumple"],
                     [[f"Rep. {c['repeticion']}", f"{_pct(c.get('estimada'))} <span class=suave>({_e(_ic(c.get('ic95')))})"
                       "</span>", "sí" if c["cumple_meta"] else "no"] for c in control["por_repeticion"]]))
        if glob.get("por_estrato"):
            filas = []
            for estrato, d in glob["por_estrato"].items():
                d = d or {}
                filas.append([_e({"dudosas": "Dudosas", "no_dudosas": "No dudosas"}.get(estrato, estrato)),
                              _pct(d.get("valor", d.get("concordancia"))),
                              _e(f"{d.get('acuerdos', '—')}/{d.get('comparadas', '—')}")])
            w(_tabla(["Grupo (sin ponderar)", "Coinciden", "Acuerdos"], filas))
        desacuerdos = [(c, d) for c in control["por_repeticion"] for d in c["desacuerdos"]]
        if desacuerdos:
            w("<h3>Desacuerdos con la segunda opinión</h3>")
            w(_tabla(["Repetición", "Pregunta", "Juez", "Segunda opinión", "Dudosa"],
                     [[f"Rep. {c['repeticion']}", _e(d["id"]), _e(d["juez"]),
                       _e(d["segunda_opinion"] if isinstance(d["segunda_opinion"], str)
                          else ("aceptable" if d["segunda_opinion"] else "no aceptable")),
                       "sí" if d["dudosa"] else "no"] for c, d in desacuerdos]))

    # Fuera de la precisión
    w("<h2>Fuera de la precisión</h2><p class=suave>Estas preguntas no cuentan como acierto ni como error del "
      f"bot. Cada pregunta aparece una sola vez{' por repetición' if n > 1 else ''}.</p>")
    fuera = inf["fuera_de_la_precision"]
    if not fuera["motivos"]:
        w(f"<p>Ninguna: todas las preguntas se calificaron{en_todas}.</p>")
    else:
        filas = []
        for m in fuera["motivos"]:
            fila = [_e(m["nombre"]), *_fila_por_reps(m["por_repeticion"], m["notas"], n)]
            filas.append(fila + ([f"<strong>{_num(m['total'])}</strong>"] if n > 1 else []))
        if n > 1:
            filas.append(["<strong>Total</strong>", *[f"<strong>{_num(t)}</strong>" for t in fuera["total_por_repeticion"]],
                          f"<strong>{_num(sum(fuera['total_por_repeticion']))}</strong>"])
            distintas = {i for m in fuera["motivos"] for ids in m["por_repeticion"] for i in ids}
            filas.append(["Preguntas distintas", ("<span class=suave>la misma pregunta puede estar en varias "
                                                  "repeticiones</span>", n), f"<strong>{_num(len(distintas))}</strong>"])
            w(_tabla(["Motivo", *nombres, "Casos (todas las repeticiones)"], filas))
        else:
            filas.append(["<strong>Total</strong>", f"<strong>{_num(fuera['total_por_repeticion'][0])}</strong>"])
            w(_tabla(["Motivo", "Preguntas"], filas))
    prueba = [x["calificacion"] for x in inf["provisionales"]]
    if any(c["juzgadas"] for c in prueba):
        def frase_prueba(c: dict[str, Any]) -> str:
            return (f"{_num(c[CORRECTA])} de {_num(c['juzgadas'])} "
                    f"{'fue correcta' if c[CORRECTA] == 1 else 'fueron correctas'}")
        if n > 1 and all((c["juzgadas"], c[CORRECTA]) == (prueba[0]["juzgadas"], prueba[0][CORRECTA]) for c in prueba):
            w(f"<p class=suave>Preguntas en prueba, calificadas aparte: {frase_prueba(prueba[0])} en cada "
              "repetición.</p>")
        else:
            for k, c in enumerate(prueba):
                if c["juzgadas"]:
                    w(f"<p class=suave>Preguntas en prueba{' de ' + nombres[k] if n > 1 else ''}, calificadas "
                      f"aparte: {frase_prueba(c)}.</p>")
    dudosas = inf["dudosas"]
    if any(dudosas):
        if n > 1 and all(d == dudosas[0] for d in dudosas):
            w(f"<p><strong>Dudosas en todas las repeticiones</strong> (el juez dudó; conviene revisarlas): "
              f"{_lista_ids(dudosas[0])}</p>")
        else:
            for k, ids in enumerate(dudosas):
                if ids:
                    w(f"<p><strong>Dudosas{' en ' + nombres[k] if n > 1 else ''}</strong> (el juez dudó; conviene "
                      f"revisarlas): {_lista_ids(ids)}</p>")

    # Inestables
    if n > 1:
        w("<h2>Preguntas inestables</h2>")
        if not inf["inestables"]:
            w("<p>Ninguna pregunta cambió de resultado entre repeticiones.</p>")
        else:
            w("<p class=suave>Preguntas calificadas distinto en al menos dos repeticiones.</p>")
            w(_tabla(["Pregunta", "Categoría", *nombres],
                     [[_e(x["id"]), _cat(x["tipo"]), *[_estado_html(e) for e in x["resultados"]]]
                      for x in inf["inestables"]]))

    # Costo (el detalle va al anexo)
    w("<h2>Costo</h2><p class=suave>Lo pagado incluye cada intento (reintentos y llamadas fallidas): son sus "
      "tokens por el precio de cada modelo. El detalle (llamadas, tokens y de dónde sale cada cifra) está en el "
      "anexo.</p>")
    w(precios_html(costo))
    por = costo["por_repeticion"]
    so = costo["segunda_opinion"]

    def fuerte(c: dict[str, Any], dividir: int | None = None) -> str:
        return (f"<strong>{costo_html(c['por_modelo'], precios, dividir=dividir)}</strong>"
                + (" <strong>(incompleto)</strong>" if c["costo_incompleto"] else ""))
    if n > 1:
        filas = [["Bot pagado", *[_costo_celda(c["bot"]["pagado"], precios) for c in por],
                  _costo_celda(costo["bot"]["pagado"], precios)],
                 ["Juez pagado", *[_costo_celda(c["juez"]["pagado"], precios) for c in por],
                  _costo_celda(costo["juez"]["pagado"], precios)]]
        if so:
            filas.append(["Segunda opinión", ("<span class=suave>con la suscripción</span>", n),
                          f"sin costo por llamada ({_plural(so['respuestas'], 'respuesta')})"])
        filas.append(["<strong>Total</strong>", *[fuerte(c["total"]) for c in por], fuerte(costo["total"])])
        filas.append(["Por pregunta corrida", *[fuerte(c["total"], c["preguntas"] or None) for c in por],
                      fuerte(costo["total"], costo["preguntas_corridas"] or None)])
        w(_tabla(["Componente", *nombres, "Total"], filas))
    else:
        filas = [["Bot pagado", _costo_celda(costo["bot"]["pagado"], precios)],
                 ["Juez pagado", _costo_celda(costo["juez"]["pagado"], precios)]]
        if so:
            filas.append(["Segunda opinión", f"sin costo por llamada ({_plural(so['respuestas'], 'respuesta')})"])
        filas.append(["<strong>Total</strong>", fuerte(costo["total"])])
        filas.append(["Por pregunta corrida", fuerte(costo["total"], costo["preguntas_corridas"] or None)])
        w(_tabla(["Componente", "Costo"], filas))
    w(f"<p class=suave>Por pregunta corrida: el total dividido entre las "
      f"{_plural(costo['preguntas_corridas'], 'pregunta que corrió', 'preguntas que corrieron')}"
      f"{' (todas las repeticiones)' if n > 1 else ''}.</p>")
    if costo["incompleto"]:
        w(f"<div class=aviso>El costo está <strong>incompleto</strong>: "
          f"{_e(_lista_motivos_costo(costo['motivos_incompleto']))}. El valor real puede ser mayor que el "
          "mostrado.</div>")

    # Tiempos
    w("<h2>Tiempos de respuesta</h2>")
    lat = inf["latencia"]
    if lat["n"]:
        w(f"<p>Sobre {_plural(lat['n'], 'respuesta')}{' de todas las repeticiones' if n > 1 else ''}: la mitad "
          f"tardó {_seg(lat['p50_s'])} o menos (p50) y 95 de cada 100 tardaron {_seg(lat['p95_s'])} o menos "
          "(p95).</p>")
    else:
        w("<p class=suave>Sin datos de tiempo.</p>")
    if n > 1:
        w(_tabla(["Repetición", "Respuestas", "p50", "p95"],
                 [[nombres[k], _num(x["n"]), _seg(x["p50_s"]), _seg(x["p95_s"])]
                  for k, x in enumerate(lat["por_repeticion"])]))

    # Detalle
    w("<h2>Detalle por pregunta</h2><p class=suave>Sin las respuestas del bot: solo el resultado"
      f"{' de cada repetición' if n > 1 else ''}, los criterios que fallaron"
      f"{' (y en cuántas repeticiones)' if n > 1 else ''}, debajo la pregunta puntual del juez que falló "
      "(«d» lo que debe traer, «n» lo que no debe hacer, «g_» una general) y una nota corta.</p>")
    filas = []
    for q in inf["preguntas"]:
        marcas = [m for m, si in (("en prueba", q["provisional"]), ("dudosa", q["dudosa"]),
                                  ("inestable", q["inestable"]),
                                  ("banco cambió después de medir", q.get("banco_cambio"))) if si]
        fallan = ", ".join(_e(CRITERIO_CORTO.get(k, k)) + (f" ({v}/{n})" if n > 1 else "")
                           for k, v in q["criterios_que_fallan"].items())
        puntuales = [f"{_e(k)}: {_e(_corto(v['pregunta'], 110))}" + (f" ({v['veces']}/{n})" if n > 1 else "")
                     for k, v in (q.get("puntuales_que_fallan") or {}).items()]
        if puntuales:
            fallan += "<br><span class=suave>" + "<br>".join(puntuales) + "</span>"
        filas.append([_e(q["id"]) + (f"<br><span class=suave>{_e(', '.join(marcas))}</span>" if marcas else ""),
                      _cat(q["tipo"]), *[_estado_html(e) for e in q["resultados"]],
                      fallan or "<span class=suave>—</span>", _e(q["nota"])])
    w(_tabla(["Pregunta", "Categoría", *(nombres if n > 1 else ["Resultado"]), "Criterios que fallan", "Nota"],
             filas, "detalle"))

    # Anexo técnico
    w("<h2>Anexo técnico</h2><p class=suave>Para quien corre la medición: comandos, causas técnicas y "
      "configuración.</p>")
    w("<h3>Avisos técnicos</h3>")
    tecnicos = [*(f"No válido: {m}" for m in inf["motivos_no_valido"]),
                *(f"Sin terminar: {f}" for f in inf["faltas"]), *inf["avisos"]]
    if tecnicos:
        w("<ul>" + "".join(f"<li>{_e(a[0].upper() + a[1:])}</li>" for a in tecnicos) + "</ul>")
    else:
        w("<p>Ninguno.</p>")
    causas = inf.get("causas_tecnicas") or []
    if causas:
        w("<h3>Causas técnicas por pregunta</h3>")
        w(_tabla(["Repetición", "Pregunta", "Qué pasó", "Causa registrada"],
                 [[f"Rep. {c['repeticion']}", _e(c["id"]), _e(c["que"]), _e(c["causa"])] for c in causas]))

    w("<h3>Configuración evaluada</h3>")
    opciones = conf.get("opciones") or {}
    filas = [
        ["Modelo del bot", f"{_e(conf['modelo'])} <span class=suave>({_e(conf['proveedor'])}"
                           f"{', respaldo ' + _e(conf['respaldo']) if conf['respaldo'] else ', sin respaldo'})</span>"],
        ["Embeddings", f"{_e(conf['embeddings'])} <span class=suave>({_e(conf['dimension_embeddings'])} "
                       "dimensiones)</span>"],
        ["Fragmentos del RAG (top_k)", _e(conf["top_k"])],
        ["Parecido mínimo del RAG (min_score)", _num(conf["umbral_rag"]) if conf["umbral_rag"] is not None
         else "<span class=suave>no registrado en la corrida</span>"],
        ["Herramientas auxiliares", _e(", ".join(conf["herramientas_auxiliares"]))
         if isinstance(conf.get("herramientas_auxiliares"), list) else _e(conf.get("herramientas_auxiliares") or "—")],
        ["Prompt", f"{_e(ORIGEN_PROMPT.get(conf['prompt_origen'], conf['prompt_origen']))} · huella "
                   f"<code>{_huella(conf['prompt_sha256'])}</code>"],
        ["Banco de preguntas", f"{_e(conf['preguntas_banco'])} preguntas · huella <code>{_huella(conf['banco_sha256'])}"
                               "</code>"
         + (f" · solo {_e(', '.join(opciones['solo']) if isinstance(opciones['solo'], list) else opciones['solo'])}"
            if opciones.get("solo") else "")
         + (f" · máximo {_e(opciones['max_preguntas'])}" if opciones.get("max_preguntas") else "")],
        ["Copia de la API", f"tomada el {_e(fecha_legible(conf['copia_fecha']))} · {_e(conf['copia_servidor'])} · "
                            f"huella <code>{_huella(conf['copia_sha256'])}</code>"],
        ["Wiki", f"huella <code>{_huella(conf['wiki_sha256'])}</code>"],
        ["Corpus que consulta el bot", _corpus_html(conf.get("corpus") or {})],
        ["Herramientas MCP en el registro", _e(f"{len(conf['herramientas_mcp'])}: " + ", ".join(conf["herramientas_mcp"]))
         if isinstance(conf.get("herramientas_mcp"), list) else "<span class=suave>no registrado</span>"],
        ["Sesión", _e(conf["sesion"])],
        ["Juez", " · ".join(x for x in [
            f"{_e(conf['juez_modelo'])} <span class=suave>({_e(conf['juez_proveedor'])})</span>",
            f"umbral {_num(conf['juez_umbral'])}" if conf["juez_umbral"] is not None else "",
            f"confianza mínima {_num(conf['juez_confianza_min'])}" if conf["juez_confianza_min"] is not None else "",
            f"máximo {_num(conf['juez_max_palabras'])} palabras" if conf["juez_max_palabras"] is not None else "",
            f"tope de {_num(conf['juez_max_chars'])} caracteres por texto" if conf["juez_max_chars"] is not None else "",
            f"huella <code>{_huella(conf['rubrica_sha256'])}</code>"] if x)],
    ]
    w(_tabla(["Qué", "Valor"], filas))

    w("<h3>Calificación por categoría y repetición</h3><p class=suave>Con las correctas sin contar la "
      "herramienta" + (" y la precisión de cada repetición" if n > 1 else "") + ".</p>")
    filas = []
    for nombre_fila, b in [("Todas las categorías", g), *[(CATEGORIAS.get(t, t or "—"), b)
                                                           for t, b in inf["calificacion"]["por_categoria"].items()]]:
        celdas_rep = [f"{_pct(c['tasa_correctas'])} <span class=suave>({c[CORRECTA]}/{c['juzgadas']})</span>"
                      for c in b["por_repeticion"]] if n > 1 else []
        filas.append([_e(nombre_fila), _num(b["n"]), _pct(b["precision"]["valor"]),
                      _pct(b["correctas_sin_herramienta"]["valor"]), *celdas_rep])
    w(_tabla(["Categoría", "n", "Precisión", "Correctas sin contar la herramienta", *nombres[:n if n > 1 else 0]],
             filas))

    w("<h3>Costo en detalle</h3><p class=suave>Cifras exactas. «En las respuestas» es solo lo que quedó en los "
      "resultados vigentes, sin reintentos.</p>")
    por_rep = por if n > 1 else []

    def exacto(c: dict[str, Any]) -> str:  # con la misma marca de incompleto que la tabla del cuerpo
        return _costo_celda(c, precios, exacto=True)
    filas = [
        ["Bot pagado", *[exacto(c["bot"]["pagado"]) for c in por_rep], exacto(costo["bot"]["pagado"])],
        ["Juez pagado", *[exacto(c["juez"]["pagado"]) for c in por_rep], exacto(costo["juez"]["pagado"])],
        ["Total pagado", *[exacto(c["total"]) for c in por_rep], exacto(costo["total"])],
        ["En las respuestas (bot + juez)", *[exacto(c["en_respuestas"]) for c in por_rep],
         exacto(costo["en_respuestas"])],
    ]
    w(_tabla(["Componente", *(nombres if n > 1 else []), "Total"], filas))
    w("<p class=suave>Tokens pagados por modelo (entrada / salida): "
      + _e("; ".join(f"{m}: {_num(e)} / {_num(sal)}" for m, (e, sal) in costo["total"]["por_modelo"].items())
           or "ninguno") + ".</p>")
    fuentes = {"libro": "libro de consumo", "corrida": "total registrado en la corrida o el juicio",
               "respuestas": "solo las respuestas vigentes (sin libro)"}
    filas = []
    for etiqueta, clave in (("Bot", "bot"), ("Juez", "juez")):
        c = costo[clave]["pagado"]
        origen = sorted({fuentes.get(x[clave]["fuente"], x[clave]["fuente"]) for x in por})
        filas.append([etiqueta, _num(c.get("llamadas_cobradas", c["llamadas"])),
                      _num(c.get("llamadas_rechazadas") or 0), _num(c.get("llamadas_consumo_desconocido") or 0),
                      _num(c["tokens_entrada"]), _num(c["tokens_salida"]), _e("; ".join(origen))])
    w("<p class=suave>Llamadas pagadas: las que el modelo atendió, con su consumo conocido (los tokens son de "
      "estas). Rechazadas: el proveedor no las atendió y no las cobró. Consumo desconocido: pudieron cobrarse, "
      "pero no se sabe cuánto (por eso el costo queda incompleto).</p>")
    w(_tabla(["Componente", "Llamadas pagadas", "Rechazadas sin cobro", "Consumo desconocido", "Tokens de entrada",
              "Tokens de salida", "De dónde sale"], filas))

    w("<h3>Repeticiones</h3>")
    filas = []
    for k, r in enumerate(reps):
        git = r.get("git") or {}
        filas.append([nombres[k], f"<code>{_e(r['id'])}</code>", _e(r["estado_corrida"]),
                      "completo" if r["juicio_completo"] else "<strong>incompleto</strong>",
                      _e(fecha_legible(r["inicio"])), _e(fecha_legible(r["fin"])),
                      (f"<code>{_huella(git.get('commit'))}</code>"
                       + (" <strong>con cambios sin guardar</strong>" if git.get("sucio") else ""))
                      if git else "<span class=suave>no registrado</span>"])
    w(_tabla(["Repetición", "Corrida", "Estado", "Juicio", "Inicio", "Fin", "Código (git)"], filas))
    w("<h3>Verificación de la copia de la API</h3>")
    filas = []
    textos = {"ok": "los datos no cambiaron", "cambio": "<strong>los datos cambiaron</strong>",
              "errores_de_red": "incompleta: algunas rutas no respondieron",
              "anterior": "solo hay verificaciones hechas antes de que terminara esta repetición",
              "otra_copia": "<strong>es de otra copia u otro servidor</strong>", "falta": "sin verificar"}
    for v in inf["verificacion_copia"]:
        detalle = ""
        if v.get("rutas_cambiadas"):
            detalle += f" · rutas cambiadas: {_lista_ids(v['rutas_cambiadas'])}"
        if v.get("rutas_con_error"):
            detalle += f" · sin respuesta: {_lista_ids(v['rutas_con_error'])}"
        cuando = (f"verificada el {_e(fecha_legible(v['fecha']))}"
                  + (f" (guardada en Rep. {v['guardada_en']})" if v.get("guardada_en") else "") + ": "
                  if v.get("fecha") else "")
        servidor = f" · servidor {_e(v['servidor'])}" if v.get("servidor") else ""
        filas.append([f"Rep. {v['repeticion']}", cuando + textos[v["estado"]] + servidor + detalle,
                      f"<code>{_e(v['comando'])}</code>" if v["estado"] != "ok" else ""])
    w("<p class=suave>Basta una verificación de la misma copia hecha después de la última repetición: vale "
      "para todas.</p>")
    w(_tabla(["Repetición", "Resultado", "Comando para (re)verificar"], filas))
    if inf.get("comando"):
        w(f"<h3>Comando que generó este informe</h3><p><code>{_e(inf['comando'])}</code></p>")
        if costo.get("modelos"):
            w("<p class=suave id=comando-nota hidden><strong>Precios cambiados en esta página:</strong> los costos "
              "que se ven usan los precios de la sección «Costo»; este comando e informe.json tienen los que se "
              "usaron al armar el informe.</p>")
    m = p["metodo_ic"]
    w(f"<p class=suave>Intervalo de confianza: {_e(m['tipo'])}, {_num(m['remuestreos'])} remuestreos, semilla "
      f"{_e(m['semilla'])}. Esquema del JSON: {_e(inf['esquema'])}.</p>")

    return ("<!DOCTYPE html>\n<html lang=es-CO><head><meta charset=utf-8>"
            "<meta name=viewport content='width=device-width, initial-scale=1'>"
            f"<title>{_e(inf['titulo'])}</title><style>{_ESTILO}</style></head><body>"
            + "\n".join(partes) + _script_costo(costo) + "</body></html>\n")


# ---------------------------------------------------------------- archivos

def motivo_lectura(exc: Exception) -> str:
    """Por qué no se pudo leer un archivo, en español: el error del sistema operativo («no existe»,
    «no hay permiso»…), un JSON roto (con la línea) o el mensaje de la validación."""
    if isinstance(exc, OSError):
        return motivo_error_so(exc)
    if isinstance(exc, json.JSONDecodeError):
        return f"no es un JSON válido (línea {exc.lineno}, columna {exc.colno}); puede haber quedado cortado"
    if isinstance(exc, UnicodeDecodeError):
        return "no es un archivo de texto en UTF-8"
    return str(exc)


def _leer_json(ruta: Path, que: str) -> dict[str, Any]:
    try:
        datos = json.loads(ruta.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ErrorInforme(f"no se pudo leer {que} {ruta_legible(ruta)}: {motivo_lectura(exc)}") from exc
    if not isinstance(datos, dict):
        raise ErrorInforme(f"{que} {ruta_legible(ruta)} no tiene el formato esperado")
    return datos


def leer_libro(ruta: Path, componente: str | None = None) -> tuple[list[dict[str, Any]], int]:
    """Libro de consumo (JSON por línea). Devuelve (líneas, cuántas no se pudieron leer). A
    diferencia de ``esquema.leer_libro``, cuenta las líneas ilegibles (una cortada por una
    interrupción, o de otro ``componente``): el costo queda incompleto (``libro_ilegible``)."""
    lineas, malas = [], 0
    try:
        texto = ruta.read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        raise ErrorInforme(f"no se pudo leer el libro de consumo {ruta_legible(ruta)}: {motivo_lectura(exc)}") \
            from exc
    for linea in texto.splitlines():
        if not linea.strip():
            continue
        try:
            dato = json.loads(linea)
        except ValueError:
            malas += 1
            continue
        if isinstance(dato, dict) and (componente is None or dato.get("componente", componente) == componente):
            lineas.append(dato)
        else:
            malas += 1
    return lineas, malas


def _leer_historial(ruta: Path) -> list[dict[str, Any]]:
    """Verificaciones del historial ``verificaciones_copia.jsonl`` (las líneas ilegibles se saltan:
    una verificación que no se lee no puede validar nada)."""
    try:
        texto = ruta.read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        raise ErrorInforme(f"no se pudo leer el historial de verificaciones {ruta_legible(ruta)}: "
                           f"{motivo_lectura(exc)}") from exc
    salida = []
    for linea in texto.splitlines():
        try:
            dato = json.loads(linea)
        except ValueError:
            continue
        if isinstance(dato, dict):
            salida.append(dato)
    return salida


def _leer_pesos(ruta: Path) -> dict[str, float] | None:
    """Pesos de la muestra (columna «peso» de segunda_opinion.csv), si los hay."""
    leer = getattr(conc, "leer_pesos", None)
    if leer is not None:
        pesos = leer(ruta)
        return dict(pesos) if pesos else None
    with open(ruta, encoding="utf-8", newline="") as f:
        lector = csv.DictReader(f)
        if not lector.fieldnames or "peso" not in {c.strip() for c in lector.fieldnames}:
            return None
        pesos = {}
        for fila in lector:
            fila = {k.strip(): (v or "").strip() for k, v in fila.items() if k}
            if fila.get("id") and fila.get("peso"):
                pesos[fila["id"]] = float(fila["peso"].replace(",", "."))
    return pesos or None


def _tipos_banco(corrida: dict[str, Any], banco: Path | None) -> tuple[dict[str, str], str | None]:
    """Categoría de cada pregunta según el banco (el de --banco o el que registra la corrida),
    solo si su huella es la de la corrida (sin las preguntas puntuales, si la corrida la guarda)."""
    from evaluacion.banco import cargar_banco, huella_sin_puntuales, sha256_banco

    info = (corrida.get("corrida") or {}).get("banco") or {}
    ruta = banco or (Path(info["ruta"]) if info.get("ruta") else None)
    if ruta is None or not ruta.exists():
        return {}, None
    try:
        if info.get("sha256_sin_puntuales"):
            distinto = huella_sin_puntuales(ruta).sha256 != info["sha256_sin_puntuales"]
        else:
            distinto = bool(info.get("sha256")) and sha256_banco(ruta) != info["sha256"]
        if distinto:
            return {}, (f"el banco {ruta_legible(ruta)} no es el de la corrida (otra huella): no se usa para las "
                        "categorías")
        return {p.id: p.tipo for p in cargar_banco(ruta).preguntas}, None
    except (OSError, ValueError) as exc:
        return {}, f"no se pudo leer el banco {ruta_legible(ruta)}: {motivo_lectura(exc)}"


def cargar_repeticion(ruta: str | Path, banco: str | Path | None = None) -> Repeticion:
    """Lee una corrida (carpeta o corrida.json) con su juicio y los archivos opcionales."""
    ruta = Path(ruta).expanduser()
    if not ruta.exists():
        raise ErrorInforme(f"no existe la corrida {ruta_legible(ruta)}: revisa la ruta (cada corrida queda en "
                           "evaluacion/resultados/<id>/)")
    carpeta = ruta if ruta.is_dir() else ruta.parent
    archivo = carpeta / ARCHIVO_CORRIDA if ruta.is_dir() else ruta
    if not archivo.is_file():
        raise ErrorInforme(f"la carpeta {ruta_legible(carpeta)} no tiene {ARCHIVO_CORRIDA}: no es la carpeta de una "
                           "corrida (cada corrida queda en evaluacion/resultados/<id>/)")
    try:
        corrida = leer_corrida(archivo)
    except (OSError, ValueError) as exc:
        raise ErrorInforme(f"no se pudo leer la corrida {ruta_legible(archivo)}: {motivo_lectura(exc)}") from exc
    ruta_juez = archivo.with_suffix(".juez.json")
    if not ruta_juez.is_file():
        raise ErrorInforme(f"la corrida {ruta_legible(carpeta)} no tiene juicio ({ruta_juez.name}): júzgala "
                           f"primero con {comando_juez(carpeta)}")
    juez = _leer_json(ruta_juez, "el juicio")
    rep = Repeticion(corrida=corrida, juez=juez, nombre=carpeta.name, carpeta=str(carpeta))
    if (carpeta / ARCHIVO_VERIFICACION).is_file():
        rep.verificacion = _leer_json(carpeta / ARCHIVO_VERIFICACION, "la verificación de la copia")
    if (carpeta / ARCHIVO_HISTORIAL_VERIFICACION).is_file():
        rep.verificaciones = _leer_historial(carpeta / ARCHIVO_HISTORIAL_VERIFICACION)
    if (carpeta / ARCHIVO_SEGUNDA_CSV).is_file():
        try:
            rep.segunda_muestra = conc.leer_muestra(carpeta / ARCHIVO_SEGUNDA_CSV)
            rep.segunda_pesos = _leer_pesos(carpeta / ARCHIVO_SEGUNDA_CSV)
        except (OSError, ValueError) as exc:
            raise ErrorInforme(f"no se pudo leer la segunda opinión de {ruta_legible(carpeta)} "
                               f"({ARCHIVO_SEGUNDA_CSV}): {motivo_lectura(exc)}") from exc
        if (carpeta / ARCHIVO_SEGUNDA_JSON).is_file():
            rep.segunda_info = _leer_json(carpeta / ARCHIVO_SEGUNDA_JSON, "la segunda opinión")
    if (carpeta / ARCHIVO_LIBRO_BOT).is_file():
        rep.libro_bot, rep.libro_bot_ilegibles = leer_libro(carpeta / ARCHIVO_LIBRO_BOT, "bot")
    if (carpeta / ARCHIVO_LIBRO_JUEZ).is_file():
        rep.libro_juez, rep.libro_juez_ilegibles = leer_libro(carpeta / ARCHIVO_LIBRO_JUEZ, "juez")
    rep.tipos_banco, _ = _tipos_banco(corrida, Path(banco) if banco else None)
    return rep


def escribir_informe(informe: dict[str, Any], salida: str | Path) -> tuple[Path, Path]:
    salida = Path(salida)
    salida.mkdir(parents=True, exist_ok=True)
    ruta_json, ruta_html = salida / ARCHIVO_JSON, salida / ARCHIVO_HTML
    escribir_atomico(ruta_json, json.dumps(informe, ensure_ascii=False, indent=2))
    escribir_atomico(ruta_html, html_informe(informe))
    return ruta_json, ruta_html


def _comando(a: argparse.Namespace) -> str:
    """El comando que generó el informe, para repetirlo desde la raíz del repositorio (rutas con
    ``ruta_legible``: relativas al repositorio o con ``~``)."""
    partes = [PYTHON, "-m", "evaluacion.informe", "--corridas", *[arg_ruta(c) for c in a.corridas],
              "--salida", arg_ruta(a.salida)]
    if a.titulo != TITULO:
        partes += ["--titulo", shlex.quote(a.titulo)]
    if a.meta != conc.META:
        partes += ["--meta", shlex.quote(str(a.meta))]
    if a.banco:
        partes += ["--banco", arg_ruta(a.banco)]
    if a.permitir_incompletas:
        partes.append("--permitir-incompletas")
    if a.precios is not None:
        partes += ["--precios", shlex.quote(json.dumps(a.precios, separators=(", ", ": ")))]
    if a.fecha_precios:
        partes += ["--fecha-precios", shlex.quote(a.fecha_precios)]
    return " ".join(partes)


def _ayuda() -> str:
    """El docstring del módulo para --help, sin las marcas de formato (``…``, **…**)."""
    return re.sub(r"``|\*\*", "", __doc__ or "")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=_ayuda(), formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--corridas", type=Path, nargs="+", required=True,
                        help=f"de 1 a {MAX_REPETICIONES} carpetas de corridas juzgadas (repeticiones de lo mismo)")
    parser.add_argument("--salida", type=Path, required=True,
                        help="carpeta donde quedan informe.html e informe.json (fuera del repositorio o dentro de "
                             "evaluacion/resultados/ o evaluacion/datos/, que git ignora)")
    parser.add_argument("--titulo", default=TITULO, help="título del informe")
    parser.add_argument("--meta", type=float, default=conc.META,
                        help="meta de concordancia del juez, entre 0 y 1 (por defecto 0.85, es decir 85 %%)")
    parser.add_argument("--banco", type=Path,
                        help="banco de preguntas (por defecto, el que registra la corrida); da la categoría de las "
                             "preguntas que no corrieron")
    parser.add_argument("--permitir-incompletas", action="store_true",
                        help="arma el informe aunque alguna corrida o juicio no haya terminado (queda marcado)")
    parser.add_argument("--precios", metavar="JSON",
                        help="precios en USD por millón de tokens, '{\"gpt-oss-120b\": [E, S], "
                             "\"jev-1.13.0\": [E, S]}' (E entrada, S salida): prellenan el HTML y dejan el "
                             "costo en informe.json (sin ellos, solo tokens)")
    parser.add_argument("--fecha-precios", metavar="AAAA-MM-DD", help="día en que se consultaron los precios")
    a = parser.parse_args(argv)
    try:
        a.precios = validar_precios(a.precios) if a.precios is not None else None
        if a.fecha_precios is not None and not (re.fullmatch(r"\d{4}-\d{2}-\d{2}", a.fecha_precios)
                                                and fecha_precios(a.fecha_precios)):
            raise ErrorInforme(f"--fecha-precios va como AAAA-MM-DD (p. ej. 2026-12-10); llegó {a.fecha_precios!r}")
    except ErrorInforme as exc:
        print(f"No se pudo armar el informe: {exc}", file=sys.stderr)
        return 2
    try:
        a.salida = validar_salida(a.salida)
    except ErrorCaptura:
        print(f"No se pudo armar el informe: el informe no puede quedar dentro del repositorio ({a.salida}), que es "
              "público: usa una carpeta fuera de él o dentro de evaluacion/resultados/ o evaluacion/datos/ (git las "
              "ignora)", file=sys.stderr)
        return 2
    try:
        reps = [cargar_repeticion(r, a.banco) for r in a.corridas]
        informe = construir_informe(reps, titulo=a.titulo, permitir_incompletas=a.permitir_incompletas, meta=a.meta,
                                    comando=_comando(a), precios=a.precios, precios_fecha=a.fecha_precios)
        ruta_json, ruta_html = escribir_informe(informe, a.salida)
    except ErrorInforme as exc:
        print(f"No se pudo armar el informe: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        donde = f" en {ruta_legible(exc.filename)}" if exc.filename else ""
        print(f"No se pudo escribir el informe{donde}: {motivo_error_so(exc)}. Revisa que la carpeta de --salida "
              "exista o se pueda crear y que tu usuario pueda escribir en ella.", file=sys.stderr)
        return 2
    p, costo = informe["principal"], informe["costo"]
    estado = []
    if not informe["valido"]:
        estado.append("NO VÁLIDO")
    if informe["incompleto"]:
        estado.append("INCOMPLETO")
    if p["provisional"]:
        estado.append("cifras provisionales")
    if p["repetir_antes_de_publicar"]:
        estado.append("hay que repetir algo antes de publicar")
    print(f"Informe de {_plural(len(reps), 'repetición', 'repeticiones')}"
          + (f" ({', '.join(estado)})" if estado else ""))
    print("  " + conclusion(informe))
    for alerta in informe["alertas"]:
        print(f"  Alerta: {alerta}")
    for motivo in informe["motivos_no_valido"]:
        print(f"  No válido: {motivo}")
    for k, x in enumerate(informe["infraestructura"]):
        if x["fallos_bot"]:
            print(f"  Respuestas fallidas del bot en Rep. {k + 1} (cuentan como incorrectas): "
                  + ", ".join(f"{i} ({causa_legible(c)})" for i, c in x["causas_fallo_bot"].items()))
    if informe["avisos"]:
        print("  Avisos técnicos (también en el anexo del informe):")
        for aviso in informe["avisos"]:
            print(f"  Aviso: {aviso}")
    if costo["incompleto"]:
        print(f"  Costo incompleto: {_lista_motivos_costo(costo['motivos_incompleto'])}")
    if costo.get("aviso_precios"):
        print(f"  Aviso de precios (--precios): {costo['aviso_precios']}")
    print(f"  Abre el informe: {ruta_html.resolve()}")
    print(f"  Números en JSON: {ruta_json.resolve()}")
    return 0 if informe["valido"] and not p["repetir_antes_de_publicar"] else 1


if __name__ == "__main__":
    sys.exit(main())
