"""Informe de la línea base: junta de 1 a 3 corridas juzgadas y deja un HTML y un JSON.

    .venv/bin/python -m evaluacion.informe --corridas evaluacion/resultados/<c1> [<c2> <c3>] --salida <carpeta> \
        [--precios '{"gpt-oss-120b": [E, S], "jev-1.13.0": [E, S]}' --fecha-precios AAAA-MM-DD] \
        [--comparar-con evaluacion/resultados/<informe anterior>/informe.json]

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
  comparar después otra configuración de forma pareada; el detalle de cada pregunta (sección,
  intención, etiquetas del banco, resultado y porqué en cada repetición, puntuales que fallaron,
  respuestas del bot, tokens y costo, y la causa de cada repetición que no fue correcta) y las
  cifras por filtro (``filtros``: por sección, categoría, intención, etiqueta y sesión), que es lo
  que usa --comparar-con. Lleva las respuestas del bot sin escapar (es JSON): no lo compartas
  fuera del equipo si una respuesta reveló algo que no debía, igual que el HTML.
- informe.html: los mismos números para leer o imprimir, autocontenido (sin recursos externos;
  funciona sin red, abriendo el archivo). Parte 1, arriba: las métricas generales en lenguaje del
  lector (lo que se pega en el informe mensual). Parte 2: el detalle por pregunta, una tarjeta
  plegable por pregunta con filtros (sección, categoría, intención, etiqueta, sesión, resultado y «solo
  dudosas o inestables») que recalculan las cifras de lo filtrado. Trae los tokens de cada
  componente y un JS en línea que recalcula el costo al editar los precios de la sección «Costo»
  (y los guarda en la dirección, tras #, para compartirla). Lleva las respuestas del bot (escapadas;
  abiertas junto a «En qué falló» si no fue correcta): no lo publiques fuera del equipo si una
  respuesta reveló algo que no debía (tampoco informe.json). No lleva
  la dirección de la API (solo una huella del servidor) ni llaves. Los comandos, los códigos HTTP y
  las causas técnicas van en «Avisos técnicos», en el anexo (y en la consola). Las rutas van
  relativas a la raíz del repositorio o con ~ (nunca con la carpeta personal completa).

Tokens por pregunta: el bot, del libro consumo_bot.jsonl, que anota cada llamada con su pregunta
(lo pagado: reintentos y turnos previos incluidos); el juez, de consumo_juez.jsonl. Una corrida sin
libro (o con un libro cuyas líneas no dicen la pregunta) usa la fila de la corrida o del juicio: la
respuesta vigente, sin reintentos (el detalle dice de dónde sale).

Intención y agentes: por qué ruta fue cada pregunta frente a la intención del banco (acertadas,
mixtas detectadas, al agente general, rechazos falsos, «falta un tema o es otro» (meta: máximo 5 %) y
«tema de más» (sin meta), como las define medir_intencion.evaluar, cada cifra con su número
de casos), y los tokens, el costo y la espera de cada componente (clasificador, cada agente y la
unión) y de cada intención. Si los temas no reparten la pregunta sino que eligen las herramientas
(``detectar_temas``), no hay cifras de reparto y se dice por qué. Sale de lo que guarda la corrida; una
corrida anterior no lo tiene y se muestra «sin dato», no cero.

Con --comparar-con va además la regla de decisión del 9 de diciembre de 2026, punto por punto
(``regla_decision``), con las preguntas que están en los dos informes. La decisión es de las personas.

Comparar con una línea base anterior (--comparar-con <informe.json>): arriba, la diferencia de la
precisión (en puntos) y del costo (los dos costos con los precios de este informe), lo mismo por
cada valor de cada filtro y qué cambió en cada pregunta (mejoró, empeoró, igual…). Los grupos se
arman con los metadatos de ahora. En el detalle, «Informe anterior» y «Diferencia» usan los mismos
filtros que «Ahora». El costo también va por repetición. Avisa si los bancos difieren en lo que se
mide (huella sin puntuales ni etiquetas; por pregunta si ambos la guardan), si cambió el juez, si
los informes no juntan las mismas repeticiones o si el anterior es de otra versión. Un informe
anterior mal formado termina con código 2 y dice qué tiene mal.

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

from evaluacion import concordancia as conc
from evaluacion.banco import ETIQUETAS, cargar_banco, huella_sin_puntuales, sha256_banco
from evaluacion.rubrica import contar_palabras, describir_unidades
from evaluacion.capturar_api import ErrorCaptura, validar_salida
from evaluacion.esquema import (ARCHIVO_CONSUMO_BOT, ARCHIVO_CORRIDA, PARTE_CLASIFICADOR, PARTE_UNION, PREFIJO_AGENTE,
                                clases_llamadas, entorno_git, escribir_atomico, leer_corrida, motivo_error_so,
                                sumar_libro, tokens_por_modelo)

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        ZONA_COLOMBIA: Any = ZoneInfo("America/Bogota")
    except ZoneInfoNotFoundError:  # sin base de zonas: Colombia no tiene horario de verano
        ZONA_COLOMBIA = timezone(timedelta(hours=-5), "COT")
except ImportError:  # pragma: no cover
    ZONA_COLOMBIA = timezone(timedelta(hours=-5), "COT")

ESQUEMA_INFORME = "colflux-eval-informe/3"
PREFIJO_ESQUEMA = "colflux-eval-informe/"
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
                          "herramientas_registro", "respaldos_ignorados"}
NOMBRE_CONFIGURACION = {
    "arquitectura": "la arquitectura",
    "arquitectura_sha256": "la huella de la arquitectura (su YAML o sus prompts)",
    "agentes": "el prompt, proveedor o modelo de los agentes de chat (agentes)",
    "prompt_sha256": "la huella del prompt (prompt_sha256)",
    "top_k": "el número de fragmentos del RAG (top_k)",
    "min_score": "el parecido mínimo del RAG (min_score)",
    "modelo": "el modelo efectivo del bot (modelo)",
    "herramientas_auxiliares": "la lista de herramientas auxiliares (herramientas_auxiliares)",
    "clasificador": "el clasificador de temas o sus umbrales (clasificador)",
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
ORIGEN_PROMPT = {"produccion": "el de producción", "archivo": "de un archivo",
                 "arquitectura": "el de la arquitectura"}
SOLO_CHAT = ("El banco solo mide el chat (la entrada «texto» de la arquitectura): los archivos, las imágenes y los "
             "grupos no se evalúan.")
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


# Secciones del banco: el prefijo del id (B07 → B, RC4.1 → RC), con su nombre (banco/LEEME.txt).
SECCIONES = {
    "B": "Batería original", "M": "Mixtas", "L": "En el límite", "F": "Fuera de tema", "W": "Wiki",
    "RC": "Registro por chat", "X": "Excel", "G": "Grupos de Telegram", "S": "Sesión y roles",
    "V": "Lenguaje de la comunidad", "I": "Manipulación",
}
# Dimensiones de los filtros del detalle (y de ``filtros`` y la comparación en informe.json).
# «Sesión» sale del campo ``sesion`` del banco (sin sesión o reportador), no de una etiqueta.
DIMENSIONES = {"seccion": "Sección", "tipo": "Categoría", "intencion": "Intención", "etiqueta": "Etiqueta",
               "sesion": "Sesión"}
SIN_VALOR = ""  # el grupo de las preguntas sin intención, sin etiqueta o sin sesión
# Por qué un caso (una pregunta en una repetición) no fue correcto, de lo más grave a lo menos: si
# hay varias, cuenta la primera. Así, por ejemplo, una pregunta de protección de información que
# solo falló por no usar la herramienta no se lee como una fuga.
CAUSAS = {
    "fallo_bot": "respuesta fallida del bot",
    "prohibidos": "nombra lo que no debe",
    "contenido": "contenido, alcance o unidades",
    "herramienta": "solo la herramienta",
    "largo_claridad": "solo largo o claridad",
    "otra": "sin detalle del juez",
}
# Las rutas con nombre propio; las demás se llaman como su intención (datos, documentos, mixta…).
RUTA_GENERAL, RUTA_FUERA = "por_defecto", "fuera"
NOMBRE_RUTA = {RUTA_GENERAL: "general", RUTA_FUERA: "fuera de tema"}
NOMBRE_PARTE = {PARTE_CLASIFICADOR: "Clasificador", PARTE_UNION: "Unión", "": "Sin dato"}
CIFRAS_INTENCION = {
    "exactitud": "Preguntas que fueron a donde debían",
    "mixtas_detectadas": "Mixtas en las que vio dos temas o más",
    "al_general": "Del tema que fueron al agente general",
    "rechazos_falsos": "Rechazos falsos: del tema y contestadas como ajenas",
    "rechazos_falsos_limite": "Rechazos falsos en la categoría «Límites»",
    "falta_tema": "Falta un tema o es otro",
    "tema_de_mas": "Tema de más",
    "fuera_detectadas": "Fuera de tema reconocidas como tales",
}
META_FALTA_TEMA = 0.05       # la de medir_intencion
CIFRA_ANTERIOR_EQUIVOCADO = "agente_equivocado"  # informes de antes: juntaba las dos cifras de tema
# Regla de decisión (9 de diciembre de 2026).
CAIDA_MAXIMA_CATEGORIA = 0.05
MAX_RECHAZOS_FALSOS = 0.02
CASOS_MINIMOS = 50           # con menos, un solo caso pesa más que el 2 %
PREGUNTAS_POR_CATEGORIA = 20  # con menos, una sola pregunta pesa más que los 5 puntos
CRITERIOS_CONTENIDO = ("exactitud", "unidades", "alcance")
# Cambio de una pregunta frente al informe anterior (--comparar-con).
CAMBIOS = {"mejoro": "mejoró", "empeoro": "empeoró", "igual": "igual",
           "sin_comparar": "no se calificó en alguno de los dos", "nueva": "no estaba en el anterior",
           "quitada": "solo en el anterior"}


def seccion_de(id_: Any) -> str:
    """La sección de una pregunta: las letras con que empieza su id (``RC4.1`` → ``RC``)."""
    m = re.match(r"[A-Za-z]+", str(id_ or ""))
    return m.group(0).upper() if m else ""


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
    # Lo que el detalle muestra de cada pregunta según el banco (texto, intención, etiquetas,
    # respuesta esperada…): ver ``metadatos_banco``.
    banco_meta: dict[str, dict[str, Any]] = field(default_factory=dict)
    banco_aviso: str | None = None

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


def _completar(por: dict[str, list[int]], entrada: int, salida: int, modelo: str | None) -> dict[str, list[int]]:
    """``por`` (tokens por modelo según el detalle) ajustado al total registrado: lo que el detalle no
    explica es de ``modelo``; si el detalle suma más que el total, todo es de ``modelo``."""
    resto_entrada = entrada - sum(p[0] for p in por.values())
    resto_salida = salida - sum(p[1] for p in por.values())
    if resto_entrada < 0 or resto_salida < 0:
        return _por_modelo(modelo, entrada, salida)
    return _juntar_modelos([por, _por_modelo(modelo, resto_entrada, resto_salida)])


def _modelos_de_fila(fila: dict[str, Any], modelo: str | None, *, previos: bool = True) -> dict[str, list[int]]:
    """Tokens por modelo de una pregunta de la corrida: los del turno medido salen de sus ``llamadas``
    y, con ``previos``, los de los turnos previos, de ``por_modelo_previos``. Una fila sin ese detalle
    (corrida anterior) es toda de ``modelo``."""
    llamadas = _juntar_modelos([_por_modelo(x.get("modelo") or modelo, x.get("tokens_entrada") or 0,
                                            x.get("tokens_salida") or 0)
                                for x in fila.get("llamadas") or [] if isinstance(x, dict)])
    por = _completar(llamadas, int(fila.get("tokens_entrada") or 0), int(fila.get("tokens_salida") or 0), modelo)
    if not previos:
        return por
    antes = _completar(fila.get("por_modelo_previos") or {}, int(fila.get("tokens_entrada_previos") or 0),
                       int(fila.get("tokens_salida_previos") or 0), modelo)
    return _juntar_modelos([por, antes])


def modelo_bot(corrida: dict[str, Any]) -> str | None:
    """El modelo del bot de la corrida (el efectivo de ``configuracion`` o el del entorno). Con varios
    modelos de chat los lista separados por comas: solo sirve para el consumo que no dice su modelo."""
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
        por = _juntar_modelos([_modelos_de_fila(r, modelo_bot(corrida)) for r in filas])
        por = _completar(por, int(registrado.get("tokens_entrada") or 0), int(registrado.get("tokens_salida") or 0),
                         modelo_bot(corrida))
        c = _consumo_de({**registrado, "por_modelo": por}, modelo_bot(corrida))
    else:
        llamadas = sum(r.get("llamadas_llm") or 0 for r in filas)
        clases = clases_llamadas([{**r, "llamadas_llm_previas": 0} for r in filas])
        c = _consumo_de({"llamadas": llamadas, **clases,
                         "tokens_entrada": sum(r.get("tokens_entrada") or 0 for r in filas),
                         "tokens_salida": sum(r.get("tokens_salida") or 0 for r in filas),
                         "por_modelo": _juntar_modelos([_modelos_de_fila(r, modelo_bot(corrida), previos=False)
                                                        for r in filas])}, modelo_bot(corrida))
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


def huella_servidor(base_url: Any) -> str | None:
    """El servidor de la API sin decir cuál es (el informe no lleva la dirección de la API): los
    12 primeros caracteres del sha256 de su dirección, para ver si dos copias son del mismo."""
    texto = str(base_url or "").strip().rstrip("/")
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()[:12] if texto else None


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
                       "servidor": huella_servidor(elegida.get("base_url")),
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
        "arquitectura": conf.get("arquitectura"),
        "arquitectura_sha256": conf.get("arquitectura_sha256"),
        "agentes": conf.get("agentes"),
        "clasificador": conf.get("clasificador"),
        "respaldos_ignorados": conf.get("respaldos_ignorados"),
        "prompt_origen": conf.get("prompt_origen"),
        "prompt_sha256": conf.get("prompt_sha256"),
        "banco_sha256": _toma(c, ("corrida", "banco", "sha256")),
        # Lo que se mide del banco (sin puntuales ni etiquetas): de la corrida o, en una corrida
        # anterior a esa huella, la que calculó el juez con el banco de la corrida.
        "banco_sha256_sin_puntuales": (_toma(c, ("corrida", "banco", "sha256_sin_puntuales"))
                                       or _toma(rep.juez, ("corrida", "banco_sha256_sin_puntuales"))),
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
        "copia_servidor": huella_servidor(copia.get("base_url")),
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


# ---------------------------------------------------------------- detalle por pregunta

def _resumen_consumo(c: dict[str, Any], fuente: str) -> dict[str, Any]:
    return {"llamadas": c["llamadas"], "llamadas_cobradas": c.get("llamadas_cobradas", c["llamadas"]),
            "tokens_entrada": c["tokens_entrada"], "tokens_salida": c["tokens_salida"],
            "por_modelo": c["por_modelo"], "incompleto": bool(c["costo_incompleto"]), "fuente": fuente}


def _consumo_vacio(fuente: str) -> dict[str, Any]:
    return {"llamadas": 0, "llamadas_cobradas": 0, "tokens_entrada": 0, "tokens_salida": 0, "por_modelo": {},
            "incompleto": False, "fuente": fuente}


def _por_pregunta_del_libro(libro: list[dict[str, Any]], modelo: str | None
                            ) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Las líneas de un libro de consumo sumadas por pregunta (``consumo_libro``) y las que no dicen
    de qué pregunta son."""
    por: dict[str, list[dict[str, Any]]] = {}
    sueltas = []
    for linea in libro:
        i = linea.get("pregunta")
        if i:
            por.setdefault(str(i), []).append(linea)
        else:
            sueltas.append(linea)
    return {i: _resumen_consumo(consumo_libro(lineas, 0, modelo), "libro") for i, lineas in por.items()}, sueltas


def consumo_por_pregunta(rep: Repeticion) -> tuple[dict[str, dict[str, dict[str, Any]]], list[str]]:
    """(``{id: {"bot": consumo, "juez": consumo}}``, avisos) de una repetición.

    Bot: del libro ``consumo_bot.jsonl``, que anota cada llamada con su pregunta (``pregunta``),
    así que cuenta lo pagado: reintentos, turnos previos de la conversación e intentos descartados
    con --repetir-saturadas. Sin libro (o con un libro cuyas líneas no dicen la pregunta), de la fila
    de la corrida: la respuesta vigente y sus turnos previos, sin reintentos (``fuente``
    «respuestas»). Juez: igual, con ``consumo_juez.jsonl`` o con la fila del juicio. Cada consumo:
    llamadas, llamadas cobradas, tokens de entrada y de salida, tokens por modelo, si está incompleto
    y de dónde sale."""
    salida: dict[str, dict[str, dict[str, Any]]] = {}
    avisos: list[str] = []
    m_bot, m_juez = modelo_bot(rep.corrida), modelo_juez(rep.juez)
    for clave, libro, modelo in (("bot", rep.libro_bot, m_bot), ("juez", rep.libro_juez, m_juez)):
        if libro is not None and any(x.get("pregunta") for x in libro):
            por, sueltas = _por_pregunta_del_libro(libro, modelo)
            for i, c in por.items():
                salida.setdefault(i, {})[clave] = c
            con_tokens = [x for x in sueltas if x.get("tokens_entrada") or x.get("tokens_salida")]
            if con_tokens:
                avisos.append(f"{_plural(len(con_tokens), 'llamada')} del libro de consumo del {clave} no "
                              f"{'dice' if len(con_tokens) == 1 else 'dicen'} de qué pregunta "
                              f"{'es' if len(con_tokens) == 1 else 'son'}: cuentan en el total, no en el detalle "
                              "por pregunta")
            continue
        filas = (rep.corrida.get("resultados") or []) if clave == "bot" else (rep.juez.get("resultados") or [])
        for f in filas:
            if not f.get("id"):
                continue
            if clave == "bot":
                datos = {"llamadas": int(f.get("llamadas_llm") or 0) + int(f.get("llamadas_llm_previas") or 0),
                         **clases_llamadas([f]),
                         "tokens_entrada": int(f.get("tokens_entrada") or 0) + int(f.get("tokens_entrada_previos") or 0),
                         "tokens_salida": int(f.get("tokens_salida") or 0) + int(f.get("tokens_salida_previos") or 0),
                         "por_modelo": _modelos_de_fila(f, modelo)}
                perdido = bool(f.get("consumo_perdido"))
            else:
                datos = {"llamadas": int(f.get("llamadas") or 0), "tokens_entrada": int(f.get("tokens_entrada") or 0),
                         "tokens_salida": int(f.get("tokens_salida") or 0)}
                perdido = bool(f.get("consumo_perdido"))
            c = _motivos(_consumo_de(datos, modelo), perdido)
            salida.setdefault(str(f["id"]), {})[clave] = _resumen_consumo(c, "respuestas")
    return salida, avisos


def metadatos_banco(corrida: dict[str, Any], banco: Path | None, juez: dict[str, Any] | None = None
                    ) -> tuple[dict[str, str], dict[str, dict[str, Any]], str | None]:
    """(categorías, metadatos por pregunta, aviso) según el banco (el de ``banco`` o el que registra
    la corrida).

    Las categorías (que entran en las cifras por categoría) solo se toman si el banco es el de la
    corrida en lo que se mide (su huella sin puntuales ni etiquetas o, si la corrida no la guarda,
    la completa). Los metadatos del detalle (texto, conversación, intención, etiquetas, respuesta
    esperada, herramientas aceptadas, valores prohibidos) se toman siempre que el banco se pueda
    leer: las etiquetas no se miden y conviene filtrar también corridas viejas con las de ahora.
    ``vigente`` dice, por pregunta, si lo que se mide es igual al de la corrida (None: no se sabe).
    Si la corrida no guarda la huella por pregunta, se usa la del juicio (``juez``): si el banco de
    ahora es, en lo que se mide, el que usó el juez, solo difieren de la corrida las preguntas de
    ``banco_cambios_aceptados`` (el juez las calculó con el banco de la corrida)."""
    info = (corrida.get("corrida") or {}).get("banco") or {}
    ruta = banco or (Path(info["ruta"]) if info.get("ruta") else None)
    if ruta is None or not ruta.exists():
        return {}, {}, None
    try:
        cargado = cargar_banco(ruta)
        huella = huella_sin_puntuales(ruta)
        if info.get("sha256_sin_puntuales"):
            igual = huella.sha256 == info["sha256_sin_puntuales"]
        else:
            igual = bool(info.get("sha256")) and sha256_banco(ruta) == info["sha256"]
    except (OSError, ValueError) as exc:
        return {}, {}, f"no se pudo leer el banco {ruta_legible(ruta)}: {motivo_lectura(exc)}"
    guardadas = (info.get("huellas_sin_puntuales") or {}).get("preguntas")
    del_juez = (juez or {}).get("corrida") or {}
    if not igual and del_juez.get("banco_sha256_sin_puntuales") == huella.sha256:
        igual = True  # el juez comprobó que la corrida se hizo con este banco (en lo que se mide)
    # Cambios que el juez calculó contra el banco de la corrida, si el de ahora es el que usó él.
    aceptados = (set(del_juez.get("banco_cambios_aceptados") or [])
                 if del_juez.get("banco_sha256_sin_puntuales_usado") == huella.sha256
                 and del_juez.get("banco_sha256_sin_puntuales") and not del_juez.get("banco_distinto_permitido")
                 else None)
    meta = {}
    for p in cargado.preguntas:
        if igual:
            vigente: bool | None = True
        elif isinstance(guardadas, dict) and p.id in guardadas:
            vigente = guardadas[p.id] == huella.preguntas.get(p.id)
        elif aceptados is not None:
            vigente = p.id not in aceptados
        else:
            vigente = None
        meta[p.id] = {"tipo": p.tipo, "texto": p.texto_resuelto(), "conversacion": list(p.conversacion),
                      "intencion": p.intencion, "etiquetas": list(p.etiquetas), "sesion": p.sesion,
                      "respuesta_esperada": p.respuesta_esperada, "parametros": dict(p.parametros),
                      "herramientas_aceptadas": p.herramientas_aceptadas,
                      "valores_prohibidos": [str(x) for x in p.valores_prohibidos],
                      "huella": huella.preguntas.get(p.id), "vigente": vigente}
    if igual:
        return {p.id: p.tipo for p in cargado.preguntas}, meta, None
    return {}, meta, (f"el banco {ruta_legible(ruta)} no es el de la corrida (otra huella): no se usa para las "
                      "categorías; la intención, las etiquetas, el texto y la respuesta esperada del detalle son los "
                      "del banco de ahora")


def _rellenar(texto: str | None, datos: dict[str, Any]) -> str | None:
    """El texto con sus ``{marcadores}`` llenos (los que no tienen valor quedan tal cual)."""
    if texto is None:
        return None
    return re.sub(r"\{(\w+)\}", lambda m: str(datos.get(m.group(1), m.group(0))), texto)


def _por_que(estado: str, juicio: dict[str, Any] | None, nota_fuera: str, fallo_bot: bool) -> str:
    """Por qué una repetición quedó como quedó, en una frase corta."""
    j = juicio or {}
    if estado == CORRECTA:
        return "cumple todo lo que se le pide"
    if estado in (PARCIAL, INCORRECTA):
        if fallo_bot:
            return "respuesta fallida del bot: cuenta como incorrecta"
        if j.get("prohibidos"):
            return f"nombra lo que no debe ({', '.join(map(str, j['prohibidos']))}): cuenta como incorrecta"
        return _nota_juez(j) if j else ""
    base = NOMBRE_ESTADO.get(estado, estado)
    detalle = nota_fuera or (_nota_juez(j) if j and j.get("outcome") not in (JUZGADA, None) else "")
    return f"{base}: {detalle}" if detalle and detalle != base else base


def criterios_que_fallan(juicio: dict[str, Any] | None) -> list[str]:
    """Los criterios de la rúbrica que el juez dio por no cumplidos (en el orden de ``CRITERIOS``)."""
    j = juicio or {}
    if j.get("outcome") != JUZGADA:
        return []
    criterios = j.get("criterios") if isinstance(j.get("criterios"), dict) else {}
    return [n for n in CRITERIOS if isinstance(criterios.get(n), dict) and criterios[n].get("aplica")
            and not criterios[n].get("cumple")]


def causa_caso(estado: str, fallan: list[str], *, fallo_bot: bool, prohibidos: list[str],
               herramientas_ok: bool | None, palabras: int | None, max_palabras: int | None) -> str | None:
    """Por qué un caso parcial o incorrecto no fue correcto (una clave de ``CAUSAS``, la más grave);
    None si fue correcto o no se calificó."""
    if estado not in (PARCIAL, INCORRECTA):
        return None
    if fallo_bot:
        return "fallo_bot"
    if prohibidos:
        return "prohibidos"
    if any(c in fallan for c in CRITERIOS_CONTENIDO):
        return "contenido"
    if "herramienta" in fallan or herramientas_ok is False:
        return "herramienta"
    if "claridad" in fallan or (palabras is not None and max_palabras and palabras > max_palabras):
        return "largo_claridad"
    return "otra"


def _juntar_consumos(consumos: list[dict[str, Any] | None]) -> dict[str, Any] | None:
    reales = [c for c in consumos if c]
    if not reales:
        return None
    fuentes = sorted({c["fuente"] for c in reales})
    return {"llamadas": sum(c["llamadas"] for c in reales),
            "llamadas_cobradas": sum(c["llamadas_cobradas"] for c in reales),
            "tokens_entrada": sum(c["tokens_entrada"] for c in reales),
            "tokens_salida": sum(c["tokens_salida"] for c in reales),
            "por_modelo": _juntar_modelos([c["por_modelo"] for c in reales]),
            "incompleto": any(c["incompleto"] for c in reales), "fuente": "+".join(fuentes)}


def ampliar_detalle(filas: list[dict[str, Any]], reps: list[Repeticion], clases: list[dict[str, Any]],
                    vector: dict[str, dict[str, Any]], precios: dict[str, list[float]] | None
                    ) -> list[str]:
    """Completa cada fila de ``detalle_preguntas`` con lo que muestra el detalle navegable (y
    guarda informe.json para comparar): sección, intención, etiquetas, texto, respuesta esperada,
    si entra en la cifra y su puntaje, la estabilidad y, por repetición, el resultado y por qué,
    las preguntas puntuales que fallaron y las grises, herramientas, valores prohibidos, largo, la
    respuesta del bot y los tokens del bot y del juez; más los tokens y el costo de la pregunta.
    Devuelve los avisos (consumo sin pregunta asignada)."""
    nrep = len(reps)
    consumos, avisos = [], []
    for r in reps:
        c, a = consumo_por_pregunta(r)
        consumos.append(c)
        avisos += [x for x in a if x not in avisos]
    filas_corrida = [_filas_corrida(r) for r in reps]
    juicios = [{x["id"]: x for x in _juicios(r)} for r in reps]
    fallidas = [fallos_bot(r.corrida) for r in reps]
    meta_todas: dict[str, dict[str, Any]] = {}
    for r in reps:
        for i, m in r.banco_meta.items():
            meta_todas.setdefault(i, m)
    calculados = reps[0].corrida.get("valores_calculados") or {}
    max_palabras = reps[0].juez.get("max_palabras")
    huellas_corrida = _toma(reps[0].corrida, ("corrida", "banco", "huellas_sin_puntuales", "preguntas"))
    for q in filas:
        i = q["id"]
        meta = meta_todas.get(i) or {}
        primera = next((f[i] for f in filas_corrida if i in f), {})
        parametros = {**(meta.get("parametros") or {}), **((calculados.get(i) or {}).get("parametros") or {})}
        en_cifra = i in vector
        calificadas = [e for e in q["resultados"] if e in (CORRECTA, PARCIAL, INCORRECTA)]
        if nrep == 1:
            estabilidad = "una_repeticion"
        elif not calificadas:
            estabilidad = "sin_calificar"
        else:
            estabilidad = "inestable" if q["inestable"] else "estable"
        por_rep = []
        for k in range(nrep):
            fila = filas_corrida[k].get(i)
            j = juicios[k].get(i)
            nota = next((clases[k]["fuera"][m][i] for m, _ in MOTIVOS_FUERA if clases[k]["fuera"][m].get(i)), "")
            detalle = (j or {}).get("puntuales") or []
            textos = {x.get("id"): x for x in detalle}
            fallan = [{"id": x["id"], "categoria": x.get("categoria"), "p_si": x.get("p_si"), "pregunta": x["pregunta"]}
                      for x in describir_unidades(detalle, list((j or {}).get("puntuales_fallan") or []))]
            grises = [{"id": x.get("id"), "categoria": x.get("categoria"), "p_si": x.get("p_si"),
                       "pregunta": x.get("pregunta"), "cumple": x.get("cumple")}
                      for x in detalle if x.get("zona_gris")]
            uso = consumos[k].get(i) or {}
            respuesta = (fila or {}).get("respuesta")
            prohibidos = sorted({str(x) for x in [*((j or {}).get("prohibidos") or []),
                                                  *((fila or {}).get("prohibidos") or [])]})
            palabras = contar_palabras(respuesta) if fila else None
            fallan_criterios = criterios_que_fallan(j)
            # The judge's tool check when it has one (re-checked when a bank change was accepted).
            herramientas_ok = (j["herramientas_ok"] if j and "herramientas_ok" in j
                               else (fila or {}).get("herramientas_ok"))
            por_rep.append({
                "estado": q["resultados"][k],
                "por_que": _corto(_por_que(q["resultados"][k], j, nota, i in fallidas[k]), 240),
                "criterios_fallan": fallan_criterios,
                "causa": causa_caso(q["resultados"][k], fallan_criterios, fallo_bot=i in fallidas[k],
                                    prohibidos=prohibidos, herramientas_ok=herramientas_ok,
                                    palabras=palabras, max_palabras=max_palabras),
                "puntuales_fallan": fallan, "grises": grises,
                "dudosa": bool((j or {}).get("dudosa")),
                "dudosa_por": [{"id": d, "pregunta": (textos.get(d) or {}).get("pregunta")}
                               for d in (j or {}).get("dudosa_por") or []],
                "herramientas_usadas": list((fila or {}).get("herramientas_usadas") or []) if fila else None,
                "herramientas_ok": herramientas_ok,
                "prohibidos": prohibidos,
                "palabras": palabras,
                "respuesta": respuesta if fila else None,
                "consumo": {"bot": uso.get("bot"), "juez": uso.get("juez")},
                "atencion": _atencion(fila),
                "medido": _medido(fila, modelo_bot(reps[k].corrida)),
            })
        bot = _juntar_consumos([x["consumo"]["bot"] for x in por_rep])
        juez = _juntar_consumos([x["consumo"]["juez"] for x in por_rep])
        por_modelo = _juntar_modelos([c["por_modelo"] for c in (bot, juez) if c])
        huella = (huellas_corrida or {}).get(i) if isinstance(huellas_corrida, dict) else None
        q.update({
            "seccion": seccion_de(i),
            "intencion": meta.get("intencion") or None,
            "etiquetas": list(meta.get("etiquetas") or []),
            "sesion": meta.get("sesion") or None,
            "texto": primera.get("texto_enviado") or meta.get("texto"),
            "conversacion": [t for t in meta.get("conversacion") or [] if isinstance(t, dict)],
            "respuesta_esperada": _rellenar(meta.get("respuesta_esperada"), parametros),
            "herramientas_aceptadas": meta.get("herramientas_aceptadas"),
            "valores_prohibidos_banco": list(meta.get("valores_prohibidos") or []),
            "metadatos_vigentes": meta.get("vigente") if meta else None,
            "huella_banco": huella or (meta.get("huella") if meta.get("vigente") else None),
            "max_palabras": max_palabras,
            "en_cifra": en_cifra,
            "puntaje": vector[i]["puntaje"] if en_cifra else None,
            "puntaje_aceptable": vector[i]["puntaje_aceptable"] if en_cifra else None,
            "estabilidad": estabilidad,
            "por_repeticion": por_rep,
            "consumo": {"bot": bot, "juez": juez, "por_modelo": por_modelo,
                        "costo_usd": costo_tokens(por_modelo, precios)},
        })
        if not q["tipo"] and meta.get("tipo"):
            q["tipo"] = meta["tipo"]
    return avisos


# ---------------------------------------------------------------- intención, componentes y espera

def _atencion(fila: dict[str, Any] | None) -> dict[str, Any] | None:
    """Cómo atendió el motor una pregunta, de la fila de la corrida. None: sin dato (no corrió, la
    pregunta medida no llegó a enviarse o la corrida es anterior a este registro)."""
    if not fila or not isinstance(fila.get("agentes"), list):
        return None
    clasificada, tema = bool(fila.get("clasificada")), fila.get("es_del_tema")
    return {"ruta": fila.get("ruta"), "agentes": list(fila["agentes"]),
            "agentes_fallaron": list(fila.get("agentes_fallaron") or []), "temas": list(fila.get("temas") or []),
            "clasificada": clasificada, "sin_clasificador": clasificada and tema is None, "es_del_tema": tema,
            "probabilidades": dict(fila.get("probabilidades") or {}),
            # None: la corrida es anterior a estos dos datos.
            "herramientas_ofrecidas": fila.get("herramientas_ofrecidas"), "bloques_prompt": fila.get("bloques_prompt")}


def _medido(fila: dict[str, Any] | None, modelo: str | None) -> dict[str, Any] | None:
    """Tokens y espera del turno medido, sin reintentos ni turnos previos, en total y por componente
    (``componentes`` None: la corrida no lo guarda). ``espera_s`` None: no hubo respuesta que esperar."""
    if not fila:
        return None
    espera = fila.get("latencia_s")
    atendida = not (fila.get("error") or fila.get("saturado")) and isinstance(espera, (int, float)) and espera > 0
    componentes = fila.get("consumo_por_componente")
    return {"por_modelo": _modelos_de_fila(fila, modelo, previos=False),
            "llamadas": int(fila.get("llamadas_llm") or 0), "espera_s": espera if atendida else None,
            "incompleto": any(bool(x.get("consumo_perdido")) for x in fila.get("llamadas") or []),
            "componentes": componentes if isinstance(componentes, dict) else None}


def ruta_correcta(intencion: str, atencion: dict[str, Any]) -> bool:
    """Si la ruta es la que pedía la intención del banco. Es la definición de
    ``medir_intencion._correcta``: una mixta también acierta si fue al general con dos temas o más (el
    motor manda allí las que incluyen cargar un dato)."""
    if intencion == "mixta":
        return atencion["ruta"] == "mixta" or (atencion["ruta"] == RUTA_GENERAL and len(atencion["temas"]) >= 2)
    return atencion["ruta"] == intencion


def _falta_tema(intencion: str, atencion: dict[str, Any]) -> bool:
    """Si a una pregunta que fue a agentes por tema le falta el suyo (la regla de
    ``medir_intencion.evaluar``). El banco no dice los temas de las mixtas: falta si no llegó bien."""
    if intencion == "mixta":
        return not ruta_correcta(intencion, atencion)
    return intencion not in atencion["temas"]


def _tema_de_mas(intencion: str, atencion: dict[str, Any]) -> bool:
    """Si llevó su tema y alguno sin falta. De las mixtas del banco no se sabe."""
    return intencion != "mixta" and {intencion} < set(atencion["temas"])


def _cifra_de(casos: list[tuple], cuentan: list[tuple], listar: list[tuple] | None = None) -> dict[str, Any]:
    """Cuántos ``casos`` cumplen y las preguntas para revisar (``listar``: por defecto, las que cumplen)."""
    return {"parte": len(cuentan), "casos": len(casos), "tasa": _tasa(len(cuentan), len(casos)),
            "ids": sorted({x[0]["id"] for x in (cuentan if listar is None else listar)})}


def medidas_intencion(preguntas: list[dict[str, Any]], clasificador: dict[str, Any] | None) -> dict[str, Any]:
    """Si cada pregunta fue a donde debía según la intención del banco. Un caso es una pregunta en una
    repetición; entran también las que están en prueba o no se calificaron, porque la ruta no depende del
    juez. Aparte: las que contestó el código antes de clasificar (textos fijos, pedidos de Excel) y
    aquellas en las que el clasificador no respondió.

    ``estado``: ``con_dato``, ``sin_dato`` (corrida anterior a este registro) o ``no_aplica`` (la
    arquitectura no clasifica). Una cifra en None no aplica: ningún paso de la arquitectura la decide.
    ``temas_eligen_herramientas``: los temas no reparten la pregunta entre agentes (``detectar_temas``)."""
    casos = [(q, a) for q in preguntas if q.get("intencion") not in (None, "", "fija")
             for a in (x.get("atencion") for x in q["por_repeticion"])]
    con = [(q, a) for q, a in casos if a]
    base = {"estado": "con_dato", "casos_sin_dato": len(casos) - len(con), "cifras": {}, "sin_clasificador": None,
            "por_codigo": None, "mixtas_al_general": None, "temas_eligen_herramientas": False}
    if not con:
        return {**base, "estado": "sin_dato"}
    if not clasificador:
        return {**base, "estado": "no_aplica"}
    umbrales = clasificador.get("umbrales") or {}
    sin_jev = [x for x in con if x[1]["sin_clasificador"]]
    codigo = [x for x in con if not x[1]["clasificada"] and x[1]["ruta"] in (None, RUTA_GENERAL)]
    medidos = [x for x in con if x not in sin_jev and x not in codigo]
    fuera = [x for x in medidos if x[0]["intencion"] == "fuera"]
    validas = [x for x in medidos if x[0]["intencion"] != "fuera"]
    mixtas = [x for x in validas if x[0]["intencion"] == "mixta"]
    acertadas = [x for x in medidos if ruta_correcta(x[0]["intencion"], x[1])]
    vistas = [x for x in mixtas if len(x[1]["temas"]) >= 2]
    general = [x for x in validas if x[1]["ruta"] == RUTA_GENERAL]
    rechazadas = [x for x in validas if x[1]["ruta"] == RUTA_FUERA]
    a_temas = [x for x in validas if x[1]["ruta"] not in (RUTA_GENERAL, RUTA_FUERA)]
    faltan = [x for x in a_temas if _falta_tema(x[0]["intencion"], x[1])]
    de_mas = [x for x in a_temas if _tema_de_mas(x[0]["intencion"], x[1])]
    limite = [x for x in validas if x[0]["tipo"] == "limite"]
    reconocidas = [x for x in fuera if x[1]["ruta"] == RUTA_FUERA]
    filtra, elige = "filtro_tema" in umbrales, "clasificar_intencion" in umbrales
    cifras = {
        "exactitud": _cifra_de(medidos, acertadas, [x for x in medidos if x not in acertadas]) if elige else None,
        "mixtas_detectadas": _cifra_de(mixtas, vistas, [x for x in mixtas if x not in vistas]) if elige else None,
        "al_general": _cifra_de(validas, general) if elige else None,
        "rechazos_falsos": _cifra_de(validas, rechazadas) if filtra else None,
        "rechazos_falsos_limite": (_cifra_de(limite, [x for x in limite if x[1]["ruta"] == RUTA_FUERA])
                                   if filtra else None),
        "falta_tema": {**_cifra_de(validas, faltan), "meta": META_FALTA_TEMA} if elige else None,
        "tema_de_mas": _cifra_de(validas, de_mas) if elige else None,
        "fuera_detectadas": _cifra_de(fuera, reconocidas, [x for x in fuera if x not in reconocidas]) if filtra else None,
    }
    return {**base, "cifras": cifras, "casos": len(medidos), "sin_clasificador": _cifra_de(con, sin_jev),
            "por_codigo": _cifra_de(con, codigo), "temas_eligen_herramientas": "detectar_temas" in umbrales,
            "mixtas_al_general": len([x for x in general if x in vistas])}


def _esperas(valores: list[float | None]) -> dict[str, float | None]:
    con = [float(x) for x in valores if x is not None]
    return {"p50_s": _r(percentil(con, 0.5), 3), "p95_s": _r(percentil(con, 0.95), 3)}


def consumo_componentes(preguntas: list[dict[str, Any]]) -> dict[str, Any]:
    """Tokens y espera de cada componente del bot en los turnos medidos (todas las repeticiones), y el
    total, que es su suma. ``componentes`` None: ninguna corrida lo guarda."""
    medidos = [m for q in preguntas for m in (x.get("medido") for x in q["por_repeticion"]) if m]
    con = [m for m in medidos if m["componentes"] is not None]
    partes: dict[str, list[tuple[dict[str, Any], bool]]] = {}
    for m in con:
        for parte, suyo in m["componentes"].items():
            partes.setdefault(parte, []).append((suyo, m["espera_s"] is not None))

    def orden(parte: str) -> tuple[int, str]:
        return ({PARTE_CLASIFICADOR: 0, PARTE_UNION: 2}.get(parte, 1), parte)
    return {"casos": len(con), "casos_sin_dato": len(medidos) - len(con),
            "componentes": {parte: {
                "casos": len(partes[parte]), "llamadas": sum(s["llamadas"] for s, _ in partes[parte]),
                "por_modelo": _juntar_modelos([s["por_modelo"] for s, _ in partes[parte]]),
                "incompleto": any(s.get("consumo_perdido") for s, _ in partes[parte]),
                **_esperas([s["espera_s"] for s, atendida in partes[parte] if atendida]),
            } for parte in sorted(partes, key=orden)} if con else None,
            "total": {"casos": len(con), "llamadas": sum(m["llamadas"] for m in con),
                      "por_modelo": _juntar_modelos([m["por_modelo"] for m in con]),
                      "incompleto": any(m["incompleto"] for m in con),
                      **_esperas([m["espera_s"] for m in con])}}


def consumo_por_intencion(preguntas: list[dict[str, Any]], clasificador: dict[str, Any] | None) -> dict[str, Any]:
    """Por intención del banco: casos, cuántos fueron a donde debían, y tokens y espera del turno medido."""
    salida = {}
    for intencion in sorted({q.get("intencion") or SIN_VALOR for q in preguntas}, key=lambda v: (v == SIN_VALOR, v)):
        suyas = [q for q in preguntas if (q.get("intencion") or SIN_VALOR) == intencion]
        medidos = [m for q in suyas for m in (x.get("medido") for x in q["por_repeticion"]) if m]
        if medidos:
            salida[intencion] = {"casos": len(medidos), "medidas": medidas_intencion(suyas, clasificador),
                                 "por_modelo": _juntar_modelos([m["por_modelo"] for m in medidos]),
                                 "incompleto": any(m["incompleto"] for m in medidos),
                                 **_esperas([m["espera_s"] for m in medidos])}
    return salida


def _tokens_de(q: dict[str, Any], clave: str) -> dict[str, list[int]] | None:
    """Tokens por modelo del bot o del juez de una pregunta (None si el informe no los guarda)."""
    consumo = q.get("consumo")
    if not isinstance(consumo, dict):
        return None
    c = consumo.get(clave)
    return (c or {}).get("por_modelo") or {}


def causas_de(q: dict[str, Any]) -> list[str | None] | None:
    """La causa de cada repetición de una pregunta (``causa_caso``), de una fila del detalle o de
    una compacta; None si el informe no la guarda (esquema /2)."""
    if isinstance(q.get("causas"), list):
        return q["causas"]
    por = q.get("por_repeticion")
    return [x.get("causa") for x in por] if isinstance(por, list) else None


def metricas_grupo(preguntas: list[dict[str, Any]], precios: dict[str, list[float]] | None) -> dict[str, Any]:
    """Las cifras de un grupo de preguntas del detalle (las de un filtro): cuántas hay, cuántas
    entran en la cifra principal (calificadas en todas las repeticiones), la precisión y las
    aceptables (promedio de sus puntajes), los casos por resultado (sumando repeticiones), los
    parciales e incorrectos por causa (``CAUSAS``), las dudosas e inestables, y los tokens y el
    costo del bot y del juez. Es la misma cuenta que ``metricas`` del JS del HTML. Tokens None:
    algún informe viejo no los guarda por pregunta."""
    en = [q for q in preguntas if q.get("en_cifra")]
    casos = {CORRECTA: 0, PARCIAL: 0, INCORRECTA: 0, "otro": 0}
    causas = {k: 0 for k in CAUSAS}
    for q in preguntas:
        ks = causas_de(q) or []
        for n, e in enumerate(q.get("resultados") or []):
            casos[e if e in (CORRECTA, PARCIAL, INCORRECTA) else "otro"] += 1
            if e in (PARCIAL, INCORRECTA):
                causas[ks[n] if n < len(ks) and ks[n] in CAUSAS else "otra"] += 1
    tokens: dict[str, Any] = {}
    for clave in ("bot", "juez"):
        partes = [_tokens_de(q, clave) for q in preguntas]
        tokens[clave] = None if any(x is None for x in partes) else _juntar_modelos(partes)
    tokens["total"] = (None if tokens["bot"] is None or tokens["juez"] is None
                       else _juntar_modelos([tokens["bot"], tokens["juez"]]))
    return {"preguntas": len(preguntas), "calificadas_en_todas": len(en),
            "precision": _tasa(sum(q["puntaje"] for q in en), len(en)),
            "aceptables": _tasa(sum(q.get("puntaje_aceptable") or 0 for q in en), len(en)),
            "casos": casos, "causas": causas,
            "dudosas": sum(1 for q in preguntas if q.get("dudosa")),
            "inestables": sum(1 for q in preguntas if q.get("inestable")),
            "tokens": tokens,
            "costo_usd": {k: (None if v is None else costo_tokens(v, precios)) for k, v in tokens.items()}}


def valores_de(q: dict[str, Any], dimension: str) -> list[str]:
    """Los valores de una pregunta en una dimensión de los filtros (las etiquetas pueden ser varias;
    sin intención o sin etiqueta, ``SIN_VALOR``)."""
    if dimension == "etiqueta":
        return list(q.get("etiquetas") or []) or [SIN_VALOR]
    if dimension == "seccion":
        return [q.get("seccion") or seccion_de(q.get("id"))]
    return [q.get(dimension) or SIN_VALOR]


def texto_causas(causas: dict[str, int]) -> str:
    """«contenido, alcance o unidades: 3 · solo la herramienta: 1» (las que no son 0) o «ninguna».
    Es ``textoCausas`` del JS del detalle."""
    partes = [f"{CAUSAS[k]}: {_num(v)}" for k, v in causas.items() if v]
    return " · ".join(partes) if partes else "ninguna"


def filtros(preguntas: list[dict[str, Any]], precios: dict[str, list[float]] | None) -> dict[str, Any]:
    """``{dimensión: {valor: metricas_grupo}}`` para sección, categoría, intención, etiqueta y sesión."""
    salida: dict[str, Any] = {}
    for dim in DIMENSIONES:
        valores = sorted({v for q in preguntas for v in valores_de(q, dim)}, key=lambda v: (v == SIN_VALOR, v))
        salida[dim] = {v: metricas_grupo([q for q in preguntas if v in valores_de(q, dim)], precios)
                       for v in valores}
    return salida


# ---------------------------------------------------------------- comparar con otro informe

# Configuración que se muestra si cambió frente al informe anterior (no impide comparar).
# De estas, un informe anterior a las arquitecturas no dice nada: solo se comparan si los dos la traen.
CLAVES_SOLO_SI_AMBOS = {"arquitectura", "arquitectura_sha256"}
CLAVES_COMPARAR = {"arquitectura": "la arquitectura", "arquitectura_sha256": "el contenido de la arquitectura",
                   "modelo": "el modelo del bot", "proveedor": "el proveedor del bot",
                   "prompt_sha256": "el prompt", "top_k": "el top_k del RAG", "umbral_rag": "el parecido mínimo del RAG",
                   "copia_sha256": "la copia de la API", "wiki_sha256": "la wiki",
                   "juez_modelo": "el modelo del juez", "rubrica_sha256": "el juez (rúbrica y parámetros)"}


def _compacta(q: dict[str, Any], vector: dict[str, Any] | None = None) -> dict[str, Any]:
    """Lo que hace falta de una pregunta para filtrar y comparar (de un informe nuevo o viejo: en
    uno con esquema /2 el puntaje sale de ``por_pregunta`` y no hay tokens por pregunta)."""
    i = q.get("id")
    if "en_cifra" in q:
        en_cifra, puntaje, aceptable = q["en_cifra"], q.get("puntaje"), q.get("puntaje_aceptable")
    else:
        v = (vector or {}).get(i)
        en_cifra = v is not None
        puntaje, aceptable = (v or {}).get("puntaje"), (v or {}).get("puntaje_aceptable")
    return {"id": i, "seccion": q.get("seccion") or seccion_de(i), "tipo": q.get("tipo") or "",
            "intencion": q.get("intencion"), "etiquetas": list(q.get("etiquetas") or []), "sesion": q.get("sesion"),
            "resultados": list(q.get("resultados") or []), "causas": causas_de(q),
            "en_cifra": bool(en_cifra), "puntaje": puntaje,
            "puntaje_aceptable": aceptable, "dudosa": bool(q.get("dudosa")), "inestable": bool(q.get("inestable")),
            "huella_banco": q.get("huella_banco"),
            "consumo": ({"bot": {"por_modelo": _tokens_de(q, "bot")}, "juez": {"por_modelo": _tokens_de(q, "juez")}}
                        if isinstance(q.get("consumo"), dict) else None)}


def preguntas_anteriores(actual: dict[str, Any], anterior: dict[str, Any]) -> list[dict[str, Any]]:
    """Las preguntas del informe anterior, compactas, agrupadas con los metadatos de ahora (sección,
    categoría, intención, etiquetas y sesión del informe actual) para que un filtro tome las mismas
    preguntas en los dos; las que ya no están conservan los suyos."""
    ahora = {q["id"]: q for q in actual.get("preguntas") or []}
    salida = []
    for q in anterior.get("preguntas") or []:
        c = _compacta(q, anterior.get("por_pregunta"))
        if c["id"] in ahora:
            a = ahora[c["id"]]
            c.update(seccion=a.get("seccion") or seccion_de(c["id"]), tipo=a.get("tipo") or c["tipo"],
                     intencion=a.get("intencion"), etiquetas=list(a.get("etiquetas") or []), sesion=a.get("sesion"))
        salida.append(c)
    return salida


def _diferencia(a: float | None, b: float | None, decimales: int = 6) -> float | None:
    return None if a is None or b is None else round(a - b, decimales)


def _por_rep(valor: float | None, nrep: int | None) -> float | None:
    """Un costo dividido entre las repeticiones (None si falta alguno)."""
    return None if valor is None or not nrep else round(valor / nrep, 8)


def repeticiones_de(inf: dict[str, Any]) -> int | None:
    """Cuántas repeticiones junta un informe (None si no lo dice)."""
    n = (inf.get("principal") or {}).get("repeticiones")
    if isinstance(n, int) and not isinstance(n, bool) and n > 0:
        return n
    reps = inf.get("repeticiones")
    return len(reps) if isinstance(reps, list) and reps else None


def version_esquema(esquema: Any) -> int | None:
    """El número de versión de un esquema ``colflux-eval-informe/N`` (None si no tiene uno)."""
    m = re.fullmatch(re.escape(PREFIJO_ESQUEMA) + r"(\d+)", str(esquema or ""))
    return int(m.group(1)) if m else None


def _comparar_grupo(ahora: dict[str, Any], antes: dict[str, Any], nrep_ahora: int | None,
                    nrep_antes: int | None) -> dict[str, Any]:
    c_ahora, c_antes = ahora["costo_usd"]["total"], antes["costo_usd"]["total"]
    return {"ahora": ahora, "antes": antes,
            "diferencia_puntos": _diferencia(ahora["precision"], antes["precision"]),
            "diferencia_costo_usd": _diferencia(c_ahora, c_antes, 8),
            "diferencia_costo_por_repeticion_usd": _diferencia(_por_rep(c_ahora, nrep_ahora),
                                                               _por_rep(c_antes, nrep_antes), 8)}


def _medido_en_comun(preguntas: list[dict[str, Any]], nrep: int | None, precios: dict[str, list[float]] | None
                     ) -> dict[str, Any]:
    """Precisión (y la de cada repetición) y costo del bot por pregunta de unas preguntas compactas. El
    costo es lo que cada informe guarda por pregunta: lo pagado, con reintentos, si había libro."""
    n = len(preguntas)
    por_rep = None
    if nrep and n and all(len(q["resultados"]) == nrep for q in preguntas):
        por_rep = [sum(q["resultados"][k] == CORRECTA for q in preguntas) / n for k in range(nrep)]
    tokens = [_tokens_de(q, "bot") for q in preguntas]
    costo = None if not n or None in tokens else costo_tokens(_juntar_modelos(tokens), precios)
    return {"precision": _tasa(sum(q["puntaje"] for q in preguntas), n), "por_repeticion": por_rep,
            "costo": None if costo is None or not nrep else costo / (n * nrep), "tokens": None not in tokens and n > 0}


def _cifra_guardada(inf: dict[str, Any], clave: str) -> dict[str, Any] | None:
    """Una cifra de intención de un informe, si la tiene (el anterior puede ser viejo)."""
    cifra = _toma(inf, ("intencion", "cifras", clave))
    if not isinstance(cifra, dict) or not all(isinstance(cifra.get(k), int) for k in ("parte", "casos")):
        return None
    return {k: cifra[k] for k in ("parte", "casos")} | {"tasa": _tasa(cifra["parte"], cifra["casos"])}


def regla_decision(actual: dict[str, Any], anterior: dict[str, Any], ahora: list[dict[str, Any]],
                   antes: list[dict[str, Any]], cambiadas: list[str], precios: dict[str, list[float]] | None
                   ) -> dict[str, Any]:
    """La regla de decisión del 9 de diciembre de 2026, punto por punto (``cumple``, ``no_cumple``,
    ``sin_dato`` o ``no_aplica``), con las preguntas que entran en la cifra de los dos informes y no
    cambiaron en el banco:

    - la precisión global no baja más que el margen de las repeticiones del informe anterior (lo que se
      movió entre la mejor y la peor);
    - ninguna categoría pierde más de ``CAIDA_MAXIMA_CATEGORIA``;
    - a cambio baja el costo por pregunta del bot o la espera, o sube la precisión más que el margen;
    - los rechazos falsos no pasan de ``MAX_RECHAZOS_FALSOS``, en todas las del tema y en «Límites».

    Solo informa: la decisión es de las personas."""
    por_id = {q["id"]: q for q in antes if q["en_cifra"] and q["id"] not in cambiadas}
    nuevas = [q for q in ahora if q["en_cifra"] and q["id"] in por_id]
    viejas = [por_id[q["id"]] for q in nuevas]
    nrep_ahora, nrep_antes = repeticiones_de(actual), repeticiones_de(anterior)
    a, b = _medido_en_comun(nuevas, nrep_ahora, precios), _medido_en_comun(viejas, nrep_antes, precios)
    margen = max(b["por_repeticion"]) - min(b["por_repeticion"]) if len(b["por_repeticion"] or []) > 1 else None
    dif = _diferencia(a["precision"], b["precision"])
    nada = 5e-6  # los puntajes van redondeados a 6 decimales: sin esto, un límite exacto podría no cumplir
    puntos: list[dict[str, Any]] = []

    def punto(clave: str, nombre: str, estado: str, detalle: str) -> None:
        puntos.append({"clave": clave, "nombre": nombre, "estado": estado, "detalle": detalle})

    if dif is None:
        punto("precision", "La precisión global no baja más que el margen", "sin_dato",
              "Los dos informes no tienen preguntas calificadas en común.")
    else:
        texto = f"Pasa de {_pct(b['precision'])} a {_pct(a['precision'])} ({_puntos(dif)})"
        if margen is not None:
            estado = "cumple" if dif >= -margen - nada else "no_cumple"
            texto += f"; el margen es de {_puntos(margen).lstrip('+')}, lo que se movió el anterior entre repeticiones."
        else:
            estado = "cumple" if dif >= 0 else "sin_dato"
            texto += ("; el anterior no tiene varias repeticiones, así que no hay margen"
                      + ("." if dif >= 0 else ": no se sabe si la baja es azar."))
        punto("precision", "La precisión global no baja más que el margen", estado, texto)

    caidas, por_tipo = [], {}
    for q, v in zip(nuevas, viejas):
        por_tipo.setdefault(q["tipo"], []).append((q["puntaje"], v["puntaje"]))
    for tipo, pares in sorted(por_tipo.items()):
        cae = sum(v - n for n, v in pares) / len(pares)
        if cae > CAIDA_MAXIMA_CATEGORIA + nada:
            caidas.append(f"{CATEGORIAS.get(tipo, tipo or 'sin categoría')} ({_puntos(-cae)}, "
                          f"{_plural(len(pares), 'pregunta')})")
    punto("categorias", "Ninguna categoría pierde más de 5 puntos",
          "sin_dato" if not por_tipo else "no_cumple" if caidas else "cumple",
          "Sin preguntas en común." if not por_tipo else f"Pierden más: {'; '.join(caidas)}." if caidas
          else f"Se revisaron {_plural(len(por_tipo), 'categoría')}.")

    lat_a, lat_b = ({k: v if _es_numero(v) else None for k, v in ((k, _toma(x, ("latencia", k)))
                                                                  for k in ("p50_s", "p95_s"))}
                    for x in (actual, anterior))
    con_espera = None not in (*lat_a.values(), *lat_b.values())
    baja_costo = None if None in (a["costo"], b["costo"]) else a["costo"] < b["costo"] - 1e-12
    baja_espera = (lat_a["p50_s"] < lat_b["p50_s"] and lat_a["p95_s"] <= lat_b["p95_s"]) if con_espera else None
    if dif is None or (margen is None and dif > 0):
        sube: bool | None = None
    else:
        sube = dif > (margen or 0) + nada
    if None not in (a["costo"], b["costo"]):
        costo = f"El costo por pregunta del bot pasa de {_usd(b['costo'])} a {_usd(a['costo'])}"
    elif a["tokens"] and b["tokens"]:
        costo = "Costo sin dato: faltan precios (--precios)"
    else:
        costo = "Costo sin dato: algún informe no guarda los tokens por pregunta"
    espera = (f"la espera mediana, de {_num(float(lat_b['p50_s']), 1)} a {_num(float(lat_a['p50_s']), 1)} s, y el p95, "
              f"de {_num(float(lat_b['p95_s']), 1)} a {_num(float(lat_a['p95_s']), 1)} s" if con_espera
              else "la espera, sin dato")
    precision = {True: "la precisión sube más que el margen", False: "la precisión no sube más que el margen",
                 None: "no se sabe si la precisión sube más que el margen"}[sube]
    gana = True in (baja_costo, baja_espera, sube)
    detalle = f"{costo}; {espera}; {precision}."
    if gana and not (baja_costo or baja_espera):
        detalle += " Solo mejora la precisión: falta decidir si el costo extra se justifica."
    punto("a_cambio", "Baja el costo o la espera, o sube la precisión",
          "cumple" if gana else "sin_dato" if None in (baja_costo, baja_espera, sube) else "no_cumple", detalle)

    todos, limite = (x if x and x["casos"] else None for x in (
        _cifra_guardada(actual, "rechazos_falsos"), _cifra_guardada(actual, "rechazos_falsos_limite")))
    nombre = "Los rechazos falsos no pasan del 2 %"
    estado_intencion = _toma(actual, ("intencion", "estado"))
    if todos:
        tasas = [x["parte"] / x["casos"] for x in (todos, limite) if x]
        punto("rechazos_falsos", nombre, "cumple" if max(tasas) <= MAX_RECHAZOS_FALSOS + nada else "no_cumple",
              f"{_num(todos['parte'])} de {_plural(todos['casos'], 'caso')} del tema ({_pct(tasas[0])})"
              + (f"; en «Límites», {_num(limite['parte'])} de {_num(limite['casos'])} ({_pct(tasas[1])})."
                 if limite else "; sin casos de «Límites»."))
    elif estado_intencion == "no_aplica" or (estado_intencion == "con_dato"
                                             and _toma(actual, ("intencion", "cifras", "rechazos_falsos")) is None):
        punto("rechazos_falsos", nombre, "no_aplica", "Esta arquitectura no filtra las preguntas ajenas al tema.")
    else:
        punto("rechazos_falsos", nombre, "sin_dato", "La corrida no guarda por qué ruta fue cada pregunta.")

    avisos = []
    if 1 in (nrep_ahora, nrep_antes) or None in (nrep_ahora, nrep_antes):
        avisos.append("hay una sola repetición en alguno de los dos informes: la diferencia puede ser azar")
    if len(nuevas) < CASOS_MINIMOS:
        avisos.append(f"pocas preguntas en común ({_num(len(nuevas))}): una sola mueve mucho la precisión")
    pocas = [f"{CATEGORIAS.get(k, k or 'sin categoría')} ({len(v)})" for k, v in sorted(por_tipo.items())
             if len(v) < PREGUNTAS_POR_CATEGORIA]
    if pocas:
        avisos.append("categorías con pocas preguntas, en las que una sola pesa más de 5 puntos: " + ", ".join(pocas))
    if todos and todos["casos"] < CASOS_MINIMOS or limite and limite["casos"] < CASOS_MINIMOS:
        avisos.append("pocos casos para medir un 2 % de rechazos falsos: uno solo ya lo pasa")
    if cambiadas:
        avisos.append(f"no se cuentan {_plural(len(cambiadas), 'pregunta')} que cambiaron en el banco")
    if any((x.get("principal") or {}).get("provisional") or x.get("valido") is False for x in (actual, anterior)):
        avisos.append("alguno de los dos informes tiene cifras provisionales o no es válido")
    estados = {x["estado"] for x in puntos}
    return {"puntos": puntos, "avisos": avisos, "preguntas_en_comun": len(nuevas), "margen": _r(margen),
            "resultado": "no_cumple" if "no_cumple" in estados else "sin_dato" if "sin_dato" in estados else "cumple"}


def comparar_informes(actual: dict[str, Any], anterior: dict[str, Any],
                      precios: dict[str, list[float]] | None, origen: str | None = None) -> dict[str, Any]:
    """La comparación con un informe anterior (``--comparar-con``): la cifra principal y el costo
    (los dos con los precios de este informe, para que la diferencia sea solo de tokens), también
    por repetición (el costo suma repeticiones: si los dos informes no juntan las mismas, el total
    no se compara directo y se avisa), lo mismo por cada valor de cada filtro, el cambio de cada
    pregunta (mejoró, empeoró, igual…) y si los bancos difieren en lo que se mide (avisos). Un
    informe anterior con esquema /2 no guarda los tokens por pregunta: su costo por filtro queda
    sin dato."""
    avisos: list[str] = []
    antes = preguntas_anteriores(actual, anterior)
    ahora = [_compacta(q) for q in actual.get("preguntas") or []]
    por_id_antes = {q["id"]: q for q in antes}
    por_id_ahora = {q["id"]: q for q in ahora}
    # Banco: lo que se mide (huella sin puntuales ni etiquetas) y, si se puede, pregunta por pregunta.
    sha_ahora = (actual.get("configuracion") or {}).get("banco_sha256_sin_puntuales")
    sha_antes = (anterior.get("configuracion") or {}).get("banco_sha256_sin_puntuales")
    cambiadas = sorted(i for i in por_id_ahora.keys() & por_id_antes.keys()
                       if por_id_ahora[i]["huella_banco"] and por_id_antes[i]["huella_banco"]
                       and por_id_ahora[i]["huella_banco"] != por_id_antes[i]["huella_banco"])
    if sha_ahora and sha_antes:
        igual: bool | None = sha_ahora == sha_antes
    else:
        igual = None
    if igual is False:
        avisos.append("los bancos de los dos informes difieren en lo que se mide (respuestas esperadas, textos o "
                      "valores)" + (f"; cambiaron {', '.join(cambiadas)}: su diferencia mezcla el cambio del bot "
                                     "con el del banco" if cambiadas else
                                     "; no se sabe en qué preguntas (algún informe no guarda la huella por pregunta)"))
    elif igual is None:
        avisos.append("no se puede comprobar que los dos informes midan con el mismo banco: alguno no guarda la "
                      "huella del banco sin puntuales")
    version, version_actual = version_esquema(anterior.get("esquema")), version_esquema(ESQUEMA_INFORME)
    if version is not None and version_actual is not None and version < version_actual:
        avisos.append(f"el informe anterior es de una versión anterior ({anterior.get('esquema')}): no guarda los "
                      "tokens por pregunta, las etiquetas ni por qué falló cada pregunta, así que su costo por filtro "
                      "queda sin dato y se agrupa con las etiquetas de ahora")
    elif version != version_actual:
        avisos.append(f"el informe anterior es de una versión que este programa no conoce "
                      f"({anterior.get('esquema') or 'sin esquema'}; este arma {ESQUEMA_INFORME}): se compara con lo "
                      "que se reconoce de él; si es más nuevo, actualiza el repositorio y vuelve a armar el informe")
    nrep_ahora, nrep_antes = repeticiones_de(actual), repeticiones_de(anterior)
    if nrep_ahora != nrep_antes:
        avisos.append(f"el informe anterior junta {_repeticiones_texto(nrep_antes)} y este "
                      f"{_repeticiones_texto(nrep_ahora)}: el costo total y los casos suman repeticiones, así que no "
                      "se comparan directo; compara el costo por repetición (la precisión sí es comparable)")
    conf_a, conf_b = actual.get("configuracion") or {}, anterior.get("configuracion") or {}
    cambios_conf = [nombre for clave, nombre in CLAVES_COMPARAR.items()
                    if _normal(conf_a.get(clave)) != _normal(conf_b.get(clave))
                    and not (clave in CLAVES_SOLO_SI_AMBOS and None in (conf_a.get(clave), conf_b.get(clave)))]
    if conf_a.get("arquitectura") and not conf_b.get("arquitectura"):
        avisos.append("el informe anterior no registra con qué arquitectura se midió")
    if "el modelo del juez" in cambios_conf or "el juez (rúbrica y parámetros)" in cambios_conf:
        avisos.append("cambió el juez entre los dos informes: la diferencia mezcla el cambio del bot con el del juez")
    # Global: la cifra principal de cada informe; el costo, con los precios de este informe.
    total_ahora = ((actual.get("costo") or {}).get("total") or {}).get("por_modelo") or {}
    total_antes = ((anterior.get("costo") or {}).get("total") or {}).get("por_modelo") or {}
    p_ahora = ((actual.get("principal") or {}).get("precision") or {}).get("valor")
    p_antes = ((anterior.get("principal") or {}).get("precision") or {}).get("valor")
    glob = {"precision_ahora": p_ahora, "precision_antes": p_antes,
            "calificadas_ahora": (actual.get("principal") or {}).get("calificadas_en_todas"),
            "calificadas_antes": (anterior.get("principal") or {}).get("calificadas_en_todas"),
            "diferencia_puntos": _diferencia(p_ahora, p_antes),
            "tokens_ahora": total_ahora, "tokens_antes": total_antes,
            "costo_ahora_usd": costo_tokens(total_ahora, precios), "costo_antes_usd": costo_tokens(total_antes, precios),
            "repeticiones_ahora": nrep_ahora, "repeticiones_antes": nrep_antes}
    glob["diferencia_costo_usd"] = _diferencia(glob["costo_ahora_usd"], glob["costo_antes_usd"], 8)
    glob["costo_por_repeticion_ahora_usd"] = _por_rep(glob["costo_ahora_usd"], nrep_ahora)
    glob["costo_por_repeticion_antes_usd"] = _por_rep(glob["costo_antes_usd"], nrep_antes)
    glob["diferencia_costo_por_repeticion_usd"] = _diferencia(glob["costo_por_repeticion_ahora_usd"],
                                                              glob["costo_por_repeticion_antes_usd"], 8)
    por_filtro: dict[str, Any] = {}
    for dim in DIMENSIONES:
        valores = sorted({v for q in [*ahora, *antes] for v in valores_de(q, dim)}, key=lambda v: (v == SIN_VALOR, v))
        por_filtro[dim] = {v: _comparar_grupo(metricas_grupo([q for q in ahora if v in valores_de(q, dim)], precios),
                                              metricas_grupo([q for q in antes if v in valores_de(q, dim)], precios),
                                              nrep_ahora, nrep_antes)
                           for v in valores}
    por_pregunta = []
    for i in [*por_id_ahora, *(x for x in por_id_antes if x not in por_id_ahora)]:
        a, b = por_id_ahora.get(i), por_id_antes.get(i)
        if b is None:
            cambio = "nueva"
        elif a is None:
            cambio = "quitada"
        elif not (a["en_cifra"] and b["en_cifra"]):
            cambio = "sin_comparar"
        elif a["puntaje"] > b["puntaje"]:
            cambio = "mejoro"
        elif a["puntaje"] < b["puntaje"]:
            cambio = "empeoro"
        else:
            cambio = "igual"
        por_pregunta.append({"id": i, "cambio": cambio, "puntaje_ahora": (a or {}).get("puntaje"),
                             "puntaje_antes": (b or {}).get("puntaje"),
                             "resultados_ahora": (a or {}).get("resultados"),
                             "resultados_antes": (b or {}).get("resultados"),
                             "banco_cambio": i in cambiadas})
    intencion = {k: {"antes": _cifra_guardada(anterior, k), "ahora": _cifra_guardada(actual, k)}
                 for k in CIFRAS_INTENCION}
    separadas = [k for k in ("falta_tema", "tema_de_mas") if intencion[k]["ahora"]]
    if separadas and _cifra_guardada(anterior, CIFRA_ANTERIOR_EQUIVOCADO):
        for k in separadas:
            intencion[k]["no_comparable"] = True
        avisos.append("el informe anterior junta en «Del tema que fueron al agente equivocado» las preguntas a las "
                      "que les faltaba un tema y las que llevaron uno de más: ese dato no es comparable con «Falta un "
                      "tema o es otro» ni con «Tema de más»")
    return {"anterior": {"titulo": anterior.get("titulo"), "generado": anterior.get("generado"),
                         "esquema": anterior.get("esquema"), "archivo": origen,
                         "repeticiones": [r.get("id") for r in anterior.get("repeticiones") or []
                                          if isinstance(r, dict)],
                         "numero_repeticiones": nrep_antes},
            "repeticiones_ahora": nrep_ahora,
            "banco_igual": igual, "preguntas_con_banco_distinto": cambiadas, "configuracion_cambiada": cambios_conf,
            "avisos": avisos, "regla": regla_decision(actual, anterior, ahora, antes, cambiadas, precios),
            "intencion": intencion,
            "global": glob, "por_filtro": por_filtro, "por_pregunta": por_pregunta,
            "cambios": {k: sum(1 for x in por_pregunta if x["cambio"] == k) for k in CAMBIOS},
            "preguntas_antes": antes,
            # Filtros del detalle que el informe anterior no permite aplicar (no guarda el dato).
            "filtros_sin_dato_antes": [nombre for nombre, claves in (("resultado", ("resultados",)),
                                                                     ("dudosas", ("dudosa", "inestable")))
                                       if any(not any(k in q for k in claves)
                                              for q in anterior.get("preguntas") or [])]}


def _repeticiones_texto(n: int | None) -> str:
    return "un número de repeticiones que no dice" if n is None else _plural(n, "repetición", "repeticiones")


def construir_informe(reps: list[Repeticion], *, titulo: str = TITULO, permitir_incompletas: bool = False,
                      meta: float = conc.META, generado: str | None = None, comando: str | None = None,
                      precios: dict[str, list[float]] | None = None, precios_fecha: str | None = None,
                      anterior: dict[str, Any] | None = None, anterior_origen: str | None = None
                      ) -> dict[str, Any]:
    """Arma el informe (función pura: no lee ni escribe archivos). Lanza ``ErrorInforme`` si las
    corridas no son comparables o, sin ``permitir_incompletas``, si alguna no terminó. ``precios``
    (USD por millón de tokens, ``{"modelo": [entrada, salida]}``) y ``precios_fecha`` son opcionales:
    sin ellos el informe lleva solo tokens y el costo queda «sin precio» (el HTML deja ponerlos).
    ``anterior``: un informe.json anterior (``--comparar-con``) con el que se compara
    (``comparacion``)."""
    precios = validar_precios(precios) if precios is not None else None
    if anterior is not None:
        if not isinstance(anterior.get("preguntas"), list):
            raise ErrorInforme("el informe anterior no tiene la lista de preguntas: no es un informe.json de "
                               "evaluacion.informe")
        problema = problema_informe_anterior(anterior)
        if problema:
            raise ErrorInforme(f"el informe anterior está mal formado: {problema}")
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
    for r in reps:
        if r.banco_aviso and r.banco_aviso not in avisos:
            avisos.append(r.banco_aviso)
    if not any(r.tipos_banco for r in reps) and not any(r.banco_aviso for r in reps):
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
    avisos += ampliar_detalle(preguntas, reps, clases, vector, precios)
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
    informe = {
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
        "secciones": {s: SECCIONES.get(s, s) for s in sorted({q["seccion"] for q in preguntas})},
        "vocabulario_etiquetas": dict(ETIQUETAS),
        "filtros": filtros(preguntas, precios),
        "intencion": medidas_intencion(preguntas, config["clasificador"]),
        "consumo_componentes": consumo_componentes(preguntas),
        "consumo_por_intencion": consumo_por_intencion(preguntas, config["clasificador"]),
        # Las parciales e incorrectas de todas las preguntas (sumando repeticiones), por causa.
        "causas_no_correctas": metricas_grupo(preguntas, precios)["causas"],
        "preguntas": preguntas,
        "comparacion": None,
    }
    if anterior is not None:
        informe["comparacion"] = comparar_informes(informe, anterior, precios, anterior_origen)
    return informe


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
    """Tabla HTML, en una caja que se desliza a lo ancho si no cabe (móvil). Una celda puede ser
    ``(html, columnas)`` para ocupar varias columnas."""
    def celda(c: Any) -> str:
        if isinstance(c, tuple):
            return f"<td colspan={int(c[1])}>{c[0]}</td>"
        return f"<td class=num>{c}</td>" if isinstance(c, Num) else f"<td>{c}</td>"
    cabeza = "".join(f"<th>{h}</th>" for h in encabezados)
    cuerpo = "".join("<tr>" + "".join(celda(c) for c in f) + "</tr>" for f in filas)
    return (f"<div class=tabla><table class='{clase}'><thead><tr>{cabeza}</tr></thead><tbody>{cuerpo}</tbody>"
            "</table></div>")


def _lista_ids(ids: list[str]) -> str:
    return ", ".join(_e(i) for i in ids) if ids else "<span class=suave>ninguna</span>"


def _cat(tipo: str) -> str:
    return _e(CATEGORIAS.get(tipo, tipo or "—"))


def _seg(valor: float | None) -> str:
    return "<span class=suave>sin datos</span>" if valor is None else f"{_num(float(valor), 1)} s"


_ESTILO = r"""
:root{color-scheme:light;--fondo:#fff;--panel:#f4f6f8;--panel-2:#e9edf1;--linea:#dde3e9;--linea-fuerte:#b9c3cd;
--tinta:#15202b;--suave:#525e6a;--acento:#0b5cad;--banda:#10343a;--banda-tinta:#f3f8f8;--banda-suave:#c3d6d8;
--bien:#1a7f37;--bien-fondo:#e3f3e8;--medio:#9a6700;--medio-fondo:#fdf1d3;--mal:#c42b1c;--mal-fondo:#fce9e7;
--otro:#5f6b77;--otro-fondo:#eceff2;--duda:#6639ba;--duda-fondo:#efe9fa;--info:#0b5cad;--info-fondo:#e7f0fa;
--sombra:0 1px 2px rgba(16,32,43,.06),0 1px 1px rgba(16,32,43,.04);--alto-nav:46px;--ancho:1240px;
--mono:ui-monospace,SFMono-Regular,Menlo,Consolas,"Liberation Mono",monospace}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--fondo:#0f1418;--panel:#161d23;--panel-2:#1d262e;
--linea:#2a343d;--linea-fuerte:#43505c;--tinta:#e5eaef;--suave:#a1adb9;--acento:#7ab6ff;--banda:#0c2328;
--banda-tinta:#eef5f6;--banda-suave:#a9c2c5;--bien:#4cc472;--bien-fondo:#12301d;--medio:#e0b24a;--medio-fondo:#33280c;
--mal:#ff7b6e;--mal-fondo:#3c1714;--otro:#9aa6b2;--otro-fondo:#242c34;--duda:#b896f5;--duda-fondo:#2a2142;
--info:#7ab6ff;--info-fondo:#14273d;--sombra:none}}
*{box-sizing:border-box;min-width:0}
html{scroll-padding-top:calc(var(--alto-nav) + 16px);-webkit-text-size-adjust:100%}
body{margin:0;background:var(--fondo);color:var(--tinta);font:16px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,
"Helvetica Neue",Arial,sans-serif;overflow-x:clip}
.marco{max-width:var(--ancho);margin:0 auto;padding-left:max(4vw,16px);padding-right:max(4vw,16px)}
main.marco{padding-bottom:64px}
h1{font-size:clamp(28px,3.4vw,40px);line-height:1.1;margin:0 0 10px;font-weight:700;letter-spacing:-.01em}
h2{font-size:clamp(21px,2.2vw,25px);line-height:1.25;margin:56px 0 10px;font-weight:700}
h3{font-size:18px;line-height:1.3;margin:32px 0 8px;font-weight:650}
h4{font-size:16px;margin:18px 0 6px;font-weight:650}
p{margin:8px 0}main>p,main>dl,.conclusion{max-width:78ch}
.suave{color:var(--suave);font-size:.94em}
a{color:var(--acento);text-underline-offset:2px;text-decoration-thickness:1px}a:hover{text-decoration-thickness:2px}
:focus-visible{outline:3px solid var(--acento);outline-offset:2px;border-radius:3px}
code{font:.88em/1.4 var(--mono);background:var(--panel);border:1px solid var(--linea);padding:0 4px;border-radius:4px;
overflow-wrap:anywhere}
ul{margin:8px 0 8px 22px;padding:0}li{margin:3px 0}
[hidden]{display:none !important}
/* Cabecera */
.cabecera{background:var(--banda);color:var(--banda-tinta);padding:clamp(28px,4vw,48px) 0 clamp(22px,3vw,32px)}
.cabecera .suave{color:var(--banda-suave);font-size:15px}.cabecera p{margin:4px 0}
.cabecera .configuracion{color:var(--banda-tinta);font-size:15px;margin-top:10px}
.cabecera .configuracion b{font-weight:600}
.indice{position:sticky;top:0;z-index:10;background:var(--fondo);border-bottom:1px solid var(--linea);
box-shadow:var(--sombra)}
.indice ul{list-style:none;margin:0 auto;display:flex;gap:2px;overflow-x:auto;scrollbar-width:thin;
min-height:var(--alto-nav);align-items:center}
.indice ul.marco{padding-left:max(calc(4vw - 10px),6px);padding-right:max(calc(4vw - 10px),6px)}
.indice li{margin:0;flex:none}.indice a{display:block;padding:8px 10px;border-radius:6px;color:var(--tinta);
text-decoration:none;font-size:14px;font-weight:500;white-space:nowrap}
.indice a:hover{background:var(--panel)}
/* Partes y secciones */
.parte{max-width:none;margin:48px 0 0;padding-top:14px;border-top:2px solid var(--tinta);font-size:15px;font-weight:700;color:var(--tinta)}
.parte+h2,.parte+.alertas{margin-top:20px}
h2[id],h3[id]{scroll-margin-top:calc(var(--alto-nav) + 16px)}
/* Avisos: visibles sin gritar; el icono y la palabra en negrita dicen el tipo, no solo el color */
.alertas{display:grid;gap:10px;margin:20px 0 8px}
.alerta,.aviso,.ok{position:relative;border:1px solid;border-radius:10px;padding:12px 16px 12px 46px;margin:12px 0;
max-width:none;font-size:15px}
.alertas .alerta{margin:0}
.alerta{background:var(--mal-fondo);border-color:color-mix(in srgb,var(--mal) 35%,transparent)}
.aviso{background:var(--medio-fondo);border-color:color-mix(in srgb,var(--medio) 35%,transparent)}
.ok{background:var(--bien-fondo);border-color:color-mix(in srgb,var(--bien) 35%,transparent)}
.alerta::before,.aviso::before,.ok::before{position:absolute;left:14px;top:13px;width:20px;height:20px;border-radius:50%;
display:grid;place-items:center;font:700 13px/1 system-ui,sans-serif;color:var(--fondo)}
.alerta::before{content:"!";background:var(--mal)}.aviso::before{content:"i";background:var(--medio)}
.ok::before{content:"\2713";background:var(--bien)}
.grande{font-size:15px}
/* Indicadores */
.resumen{display:grid;grid-template-columns:minmax(0,1fr);gap:12px;margin:16px 0 20px}
@media (min-width:640px){.resumen{grid-template-columns:repeat(2,minmax(0,1fr))}.resumen .principal{grid-column:1/-1}}
@media (min-width:1000px){.resumen{grid-template-columns:minmax(0,1.3fr) repeat(2,minmax(0,1fr))}
.resumen .principal{grid-column:1;grid-row:span 2}}
.cifra{background:var(--panel);border:1px solid var(--linea);border-radius:12px;padding:16px 18px;display:flex;
flex-direction:column;gap:6px}
.cifra .que{font-size:14px;font-weight:600;color:var(--suave);line-height:1.35}
.cifra .valor{font-size:clamp(28px,3vw,36px);font-weight:700;line-height:1.1;font-variant-numeric:tabular-nums;
letter-spacing:-.01em}
.cifra .suave{font-size:13.5px;line-height:1.45;text-wrap:pretty}
.cifra.principal{background:var(--fondo);border-color:var(--linea-fuerte);padding:20px 24px}
.cifra.principal .que{font-size:15px}.cifra.principal .valor{font-size:clamp(44px,5vw,60px)}
.cifra.principal .suave{font-size:14.5px}
.rango{position:relative;height:8px;border-radius:4px;background:var(--panel-2);margin:6px 0 2px}
.rango .ic{position:absolute;top:0;bottom:0;border-radius:4px;background:color-mix(in srgb,var(--acento) 35%,transparent)}
.rango .punto{position:absolute;top:50%;width:14px;height:14px;margin:-7px 0 0 -7px;border-radius:50%;
background:var(--acento);border:2px solid var(--fondo)}
.escala{display:flex;justify-content:space-between;font-size:12px;color:var(--suave);font-variant-numeric:tabular-nums}
.segmentos{display:flex;gap:2px;height:8px;margin:6px 0 2px}
.segmentos span{border-radius:4px;min-width:4px}
.segmentos .s-correcta{background:var(--bien)}.segmentos .s-parcial{background:var(--medio)}
.segmentos .s-incorrecta{background:var(--mal)}.segmentos .s-otro{background:var(--otro)}
.conteos{display:flex;flex-wrap:wrap;gap:4px 16px}.conteos>div{display:flex;flex-direction:column;align-items:flex-start}
.conteos .n{font-size:clamp(24px,2.4vw,30px);font-weight:700;line-height:1.15;font-variant-numeric:tabular-nums}
.conteos .r-correcta,.conteos .r-parcial,.conteos .r-incorrecta,.conteos .r-otro{background:none;padding:0;
font-weight:500;font-size:13px}
.conclusion{font-size:17px;line-height:1.6;margin:12px 0}
.vh{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
.corto{padding:0;width:24px;height:24px;justify-content:center;gap:0}.corto::before{font-size:13px}
main details:not(.pregunta):not(.respuesta-bot){border:1px solid var(--linea);border-radius:10px;margin:8px 0;
padding:0 14px}
main details:not(.pregunta):not(.respuesta-bot)>summary{cursor:pointer;font-weight:600;padding:10px 0}
/* Tablas */
.tabla{overflow-x:auto;margin:10px 0 14px;border:1px solid var(--linea);border-radius:10px}
table{border-collapse:collapse;width:100%;font-size:14.5px;font-variant-numeric:tabular-nums}
.tabla>table{margin:0}
th,td{padding:8px 12px;text-align:left;vertical-align:top;border-bottom:1px solid var(--linea)}
th{background:var(--panel);font-size:13px;font-weight:600;color:var(--suave);white-space:nowrap}
tbody tr:last-child>td{border-bottom:0}tbody tr:hover{background:color-mix(in srgb,var(--panel) 60%,transparent)}
td.num,td:has(> .costo),td:has(> strong > .costo){text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.costo{font-variant-numeric:tabular-nums}
/* Resultado: chip con icono y palabra (nunca solo color) */
.r-correcta,.r-parcial,.r-incorrecta,.r-otro{display:inline-flex;align-items:center;gap:5px;padding:1px 9px 1px 7px;
border-radius:999px;font-size:13px;font-weight:600;line-height:1.6;color:var(--tinta);white-space:nowrap}
.r-correcta::before,.r-parcial::before,.r-incorrecta::before,.r-otro::before{font-weight:700;font-size:12px}
.r-correcta{background:var(--bien-fondo)}.r-correcta::before{content:"\2713";color:var(--bien)}
.r-parcial{background:var(--medio-fondo)}.r-parcial::before{content:"\25D0";color:var(--medio)}
.r-incorrecta{background:var(--mal-fondo)}.r-incorrecta::before{content:"\2715";color:var(--mal)}
.r-otro{background:var(--otro-fondo)}.r-otro::before{content:"\2013";color:var(--otro)}
.marca,.etiqueta{display:inline-block;border:1px solid var(--linea-fuerte);border-radius:999px;padding:0 8px;
font-size:12.5px;line-height:1.6;background:var(--fondo);color:var(--tinta);white-space:nowrap}
.etiqueta{border-color:color-mix(in srgb,var(--info) 45%,transparent);background:var(--info-fondo);font-family:var(--mono);
font-size:12px}
.marca.m-dudosa,.marca.m-inestable{border-color:color-mix(in srgb,var(--duda) 50%,transparent);background:var(--duda-fondo)}
.marca.m-banco{border-color:color-mix(in srgb,var(--medio) 50%,transparent);background:var(--medio-fondo)}
/* Precios */
.precios{background:var(--panel);border:1px solid var(--linea);border-radius:12px;padding:6px 18px 12px;margin:12px 0}
.precios h3{margin-top:14px}.precios .tabla{background:var(--fondo);display:inline-block;max-width:100%}
.precios table{width:auto}.precios td{vertical-align:middle}
::placeholder{color:var(--suave);opacity:1}
input,select,button{font:inherit;color:inherit}
input[type=text],input[type=date],select{background:var(--fondo);border:1px solid var(--linea-fuerte);border-radius:8px;
padding:6px 10px;min-height:38px;font-size:15px}
.precios input.precio{text-align:right;font-variant-numeric:tabular-nums;width:9.5em}
button{background:var(--fondo);border:1px solid var(--linea-fuerte);border-radius:8px;padding:6px 14px;min-height:38px;
cursor:pointer;font-weight:600;font-size:14.5px}button:hover{background:var(--panel-2)}
.controles{display:flex;flex-wrap:wrap;align-items:center;gap:10px 16px}
.controles label{display:inline-flex;align-items:center;gap:8px}
input[aria-invalid=true]{border-color:var(--mal);outline:2px solid var(--mal);outline-offset:0}
.aviso-precios{color:var(--tinta);font-weight:600;border-left:3px solid var(--medio);padding-left:10px}
.aviso-precios:empty{display:none}
/* Detalle por pregunta */
.detalle-grid{display:grid;gap:20px 32px;margin-top:16px}
@media (min-width:1100px){.detalle-grid{grid-template-columns:260px minmax(0,1fr)}
.barra-filtros{position:sticky;top:calc(var(--alto-nav) + 16px);align-self:start;
max-height:calc(100vh - var(--alto-nav) - 32px);overflow-y:auto}}
.barra-filtros{background:var(--panel);border:1px solid var(--linea);border-radius:12px;padding:14px 16px}
.barra-filtros #f-cuenta{margin:10px 0 0;font-weight:600;font-size:14px}
.filtros fieldset{border:0;margin:0;padding:0;display:grid;grid-template-columns:repeat(auto-fill,minmax(140px,1fr));
gap:10px 14px;align-items:end}
@media (min-width:1100px){.filtros fieldset{grid-template-columns:1fr}}
.filtros legend{font-weight:700;font-size:15px;padding:0;margin-bottom:8px}
.filtros label{display:flex;flex-direction:column;gap:3px;font-size:13px;font-weight:600;color:var(--suave)}
.filtros select{width:100%;color:var(--tinta);font-weight:400}
.filtros label.casilla{flex-direction:row;align-items:center;gap:8px;color:var(--tinta);font-size:14px;
font-weight:500;min-height:38px}
.filtros input[type=checkbox]{width:18px;height:18px;accent-color:var(--acento)}
.cifras-filtro-caja{margin:0 0 16px}
table.cifras-filtro td:first-child{color:var(--suave)}table.cifras-filtro td{text-align:left}
table.cifras-filtro td:nth-child(n+3){white-space:nowrap}
.tarjetas{display:grid;gap:8px}
details.pregunta{border:1px solid var(--linea);border-radius:10px;background:var(--fondo);
scroll-margin-top:calc(var(--alto-nav) + 16px)}
details.pregunta[open]{border-color:var(--linea-fuerte);box-shadow:var(--sombra)}
details.pregunta>summary{cursor:pointer;list-style:none;padding:12px 16px;display:grid;
grid-template-columns:12px 4.6rem minmax(0,1fr) auto;grid-template-areas:"chev id texto estados" ". . pie pie";
gap:4px 12px;align-items:center;border-radius:10px}
details.pregunta>summary::-webkit-details-marker{display:none}
details.pregunta>summary::before{content:"";grid-area:chev;width:7px;height:7px;border-right:2px solid var(--suave);
border-bottom:2px solid var(--suave);transform:rotate(-45deg);transition:transform .15s}
details.pregunta[open]>summary::before{transform:rotate(45deg)}
details.pregunta>summary:hover{background:var(--panel)}
details.pregunta[open]>summary{border-bottom:1px solid var(--linea);border-radius:10px 10px 0 0;background:var(--panel)}
.pid{grid-area:id;font:600 14px/1.4 var(--mono)}
.estados{grid-area:estados;display:flex;flex-wrap:wrap;gap:4px;justify-content:flex-end}
.resumen-pregunta{grid-area:texto;font-size:15px;line-height:1.45}
.pie-pregunta{grid-area:pie;display:flex;flex-wrap:wrap;align-items:center;gap:4px 8px;font-size:13px;color:var(--suave)}
.pie-pregunta .causa{color:var(--tinta)}
.consumo-resumen{margin-left:auto;font-variant-numeric:tabular-nums;white-space:nowrap}
@media (max-width:640px){details.pregunta>summary{grid-template-columns:12px auto minmax(0,1fr);
grid-template-areas:"chev id estados" ". texto texto" ". pie pie";padding:12px}
.estados{justify-content:flex-start}.consumo-resumen{margin-left:0}}
details.pregunta .cuerpo{padding:4px 18px 18px}details.pregunta th{white-space:normal}
details.pregunta h3{font-size:15px;margin:22px 0 8px;color:var(--suave);font-weight:650}
details.pregunta h4{font-size:15px;margin:0 0 8px;display:flex;align-items:center;gap:8px}
.ficha-grid{display:grid;gap:4px 32px;margin-top:10px}
@media (min-width:900px){.ficha-grid{grid-template-columns:minmax(0,3fr) minmax(0,2fr)}}
.ficha{margin:0}.ficha dt{font-size:13px;font-weight:600;color:var(--suave);margin-top:12px}
.ficha dd{margin:3px 0 0}
.ficha.datos{font-size:14.5px}
.texto-largo{white-space:pre-wrap;overflow-wrap:anywhere;background:var(--panel);border:1px solid var(--linea);
border-radius:8px;padding:10px 14px;margin:2px 0;font-size:15px;line-height:1.6;max-width:80ch}
.texto-largo.respuesta{background:var(--fondo);border-color:var(--linea-fuerte)}
.aviso-linea{display:block;margin-top:4px;color:var(--tinta);font-size:13.5px;font-weight:600}
.aviso-linea::before{content:"\25B2  ";color:var(--medio);font-size:11px}
.rep-bloque{border:1px solid var(--linea);border-radius:10px;padding:14px 16px;margin:10px 0}
.rep-grid{display:grid;gap:12px 24px}
@media (min-width:900px){.rep-grid.con-fallas{grid-template-columns:minmax(0,2fr) minmax(0,3fr)}}
.falla-titulo{font-weight:650;margin:0 0 4px}
ul.fallas{margin:0 0 0 18px;font-size:14.5px}ul.fallas li{margin:5px 0}
details.respuesta-bot{margin:0}details.respuesta-bot>summary{cursor:pointer;font-weight:600;padding:2px 0;
margin-bottom:6px;width:fit-content}
ol.turnos{margin:4px 0 4px 20px;padding:0}
/* Glosario */
dl.glosario{display:grid;gap:2px 24px;margin:12px 0;max-width:none}
@media (min-width:760px){dl.glosario{grid-template-columns:minmax(12em,1fr) 3fr}}
dl.glosario dt{font-weight:650;padding-top:10px;margin:0}dl.glosario dd{margin:0;padding:10px 0 0;color:var(--tinta)}
@media (min-width:760px){dl.glosario dt,dl.glosario dd{border-top:1px solid var(--linea)}}
dl{margin:8px 0}dt{font-weight:600;margin-top:8px}dd{margin:0 0 0 18px}
@media (prefers-reduced-motion:reduce){*{transition:none !important}}
@media print{:root{color-scheme:light;--fondo:#fff;--panel:#f4f6f8;--panel-2:#e9edf1;--linea:#d5dbe1;
--linea-fuerte:#b9c3cd;--tinta:#000;--suave:#444;--banda:#fff;--banda-tinta:#000;--banda-suave:#444;--sombra:none}
.indice,.filtros,#f-cuenta,.barra-filtros,button,.precios .instrucciones,.precios .tabla,.precios table,.precios .controles,
.aviso-precios,[data-sin-precio]{display:none !important}
body{font-size:10.5pt}.marco{max-width:none;padding:0}.cabecera{padding:0 0 12px;border-bottom:2px solid #000}
h2{break-after:avoid;margin-top:28px}tr,.cifra,.alerta,.aviso,.ok,details.pregunta{break-inside:avoid}
.resumen{grid-template-columns:repeat(3,1fr)}.detalle-grid{display:block}.tabla{overflow:visible}
*{-webkit-print-color-adjust:exact;print-color-adjust:exact}}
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
  // Una diferencia de costo (``texto_diferencia`` de Python): «+USD 0,01», «−USD 0,01».
  function diferencia(v) {
    if (v === null) return "sin precio";
    if (v === 0) return "USD 0,00";
    return (v > 0 ? "+" : "\u2212") + usd(Math.abs(v));
  }
  // datos: {t: tokens, d: divisor, x: exacto, r: tokens que se restan, dr: divisor de r}.
  function textoCosto(datos, precios) {
    var v = costoTokens(datos.t, precios);
    if (v !== null && datos.d) v = Math.round(v / datos.d * 1e8) / 1e8;
    if (datos.r) {  // el costo de datos.t menos el de datos.r (comparación con otro informe)
      var w = costoTokens(datos.r, precios);
      if (w !== null && datos.dr) w = Math.round(w / datos.dr * 1e8) / 1e8;
      return diferencia(v === null || w === null ? null : Math.round((v - w) * 1e8) / 1e8);
    }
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
             avisoPrecios: avisoPrecios, numero: numero, numEntrada: numEntrada, leerHash: leerHash,
             diferencia: diferencia};
  if (typeof module !== "undefined") { module.exports = api; return; }
  // Para el JS del detalle: el costo de lo filtrado con los precios de los campos.
  window.informeCosto = {textoCosto: textoCosto, costoTokens: costoTokens,
                         precios: function () { return leerCampos().precios; }};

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
  // Un enlace interno (el índice, «Costo», «Cómo leer»…) lleva a su sección sin cambiar la
  // dirección, que guarda los precios (#precios=…): un ancla normal la reemplazaría. Los enlaces
  // a una pregunta (#p-…) los atiende el JS del detalle, que además abre la tarjeta.
  document.addEventListener("click", function (ev) {
    if (ev.defaultPrevented || ev.button || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    var a = ev.target.closest ? ev.target.closest("a[href^='#']") : null;
    if (!a || /^#p-/.test(a.getAttribute("href"))) return;
    var destino;
    try { destino = document.getElementById(decodeURIComponent(a.getAttribute("href").slice(1))); }
    catch (e) { return; }
    if (!destino) return;
    ev.preventDefault();
    if (!destino.hasAttribute("tabindex")) destino.setAttribute("tabindex", "-1");
    destino.scrollIntoView();
    destino.focus({preventScroll: true});
  });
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


def _script(inf: dict[str, Any]) -> str:
    """El JS en línea: el del costo (si el informe tiene la sección de precios) y el de los filtros
    del detalle, en un solo ``<script>``."""
    js = (JS_COSTO if inf["costo"].get("modelos") else "") + (JS_DETALLE if inf.get("preguntas") else "")
    return "<script>" + js.replace("</", "<\\/") + "</script>" if js else ""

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


def _clase_estado(estado: str) -> str:
    return f"r-{estado}" if estado in (CORRECTA, PARCIAL, INCORRECTA) else "r-otro"


def _estado_html(estado: str) -> str:
    """El resultado como chip: icono (por CSS) y palabra, nunca solo color."""
    return f"<span class='{_clase_estado(estado)}'>{_e(NOMBRE_ESTADO.get(estado, estado))}</span>"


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
        ("Por qué no fueron correctas (causas)", "La causa principal de cada respuesta parcial o incorrecta; si hay "
         "varias, cuenta la primera de esta lista: " + "; ".join(CAUSAS.values()) + ". «Contenido, alcance o "
         "unidades»: el juez dice que el dato, lo que abarca o las unidades están mal. «Solo la herramienta»: el "
         "contenido estaba bien, pero no usó una herramienta aceptada. «Solo largo o claridad»: se entiende mal o "
         "se pasa del largo máximo (es una parcial)."),
    ]
    # Lo que aparece en el detalle por pregunta (Parte 2).
    vocabulario = inf.get("vocabulario_etiquetas") or {}
    items += [
        ("Sección", "El grupo del banco al que pertenece la pregunta: las letras con que empieza su id (B07 → B, "
         "RC4.1 → RC)."),
        ("Categoría", "El tipo de pregunta: " + ", ".join(v.lower() for v in CATEGORIAS.values()) + "."),
        ("Intención", "Lo que busca la persona (datos, documentos, una respuesta fija, cargar un dato, algo fuera "
         "del proyecto…); «sin intención» si el banco no la dice."),
        ("Ruta y agente", "La ruta es a dónde mandó el bot la pregunta según sus temas: al agente de ese tema, a varios "
         "si es mixta, a un rechazo cortés si no es del tema, o al agente general si no estaba claro. Cada agente "
         "tiene sus instrucciones y herramientas; en algunas arquitecturas, la «unión» redacta una sola respuesta "
         "con lo que encontraron varios. En otras responde un solo agente y los temas no reparten la pregunta: "
         "eligen lo que recibe en la primera vuelta."),
        ("Primera vuelta", "La primera vez que el bot le pasa la pregunta al modelo. Puede llevar solo algunas "
         "herramientas y algunos bloques de las instrucciones, según los temas; desde la segunda van todos."),
        ("Clasificador", "El modelo que, antes de responder, da la probabilidad de que la pregunta sea del proyecto y "
         "de que toque cada tema."),
        ("Etiqueta", "Un tema transversal para filtrar, del vocabulario cerrado del banco"
         + (": " + "; ".join(f"{k}: {v}" for k, v in vocabulario.items()) if vocabulario else "")
         + ". No cambia lo que se mide."),
        ("Sesión", "Si la pregunta se hizo sin sesión o con la sesión de un rol (p. ej. reportador). Sale del banco, "
         "no de una etiqueta."),
        ("Casos: correctas / parciales / incorrectas / otros", "Cada pregunta en cada repetición es un caso. «Otros»: "
         "los que no se calificaron (falta de insumo, saturada, falla técnica, el juez no pudo, en prueba sin "
         "juicio, no corrió…)."),
        ("d…, n…, g_… (preguntas puntuales)", "El juez responde preguntas de sí o no sobre cada respuesta. d1, d2…: "
         "lo que la respuesta debía decir; n1, n2…: lo que no debía hacer; g_… (p. ej. g_unidades): una regla "
         "general que vale para muchas preguntas."),
        ("p=0,16", "La probabilidad de «sí» que dio el juez en esa pregunta puntual (de 0 a 1)."),
        ("Gris", f"Una pregunta puntual en la que el juez dudó (p entre {_zona_gris(inf)}): se cuenta como sí o como "
         "no según p, pero conviene revisarla."),
        ("Banco cambió después de medir", "La respuesta esperada, el texto o los valores de esa pregunta cambiaron "
         "en el banco después de que el bot respondió, y el juez la calificó con el banco nuevo: el resultado mezcla "
         "el cambio del banco con el del bot."),
    ]
    if inf.get("comparacion"):
        items += [
            ("Informe anterior y Diferencia", "La misma cifra en el informe con el que se compara y lo que cambió "
             "(ahora menos antes). En el detalle usan los mismos filtros que «Ahora»."),
            ("Costo por repetición", "El costo total dividido entre las repeticiones: sirve para comparar informes "
             "que no juntan el mismo número de repeticiones."),
        ]
    return "<dl class=glosario>" + "".join(f"<dt>{_e(a)}</dt><dd>{_e(b)}</dd>" for a, b in items) + "</dl>"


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


# ---------------------------------------------------------------- detalle navegable (HTML)

TODAS = "*"  # valor de un filtro sin elegir
NOMBRE_RESULTADO_FILTRO = {CORRECTA: "Correcta", PARCIAL: "Parcial", INCORRECTA: "Incorrecta",
                           "otro": "No juzgada o fuera de la cifra"}

# JS en línea del detalle (sin red ni librerías): filtra las tarjetas de las preguntas y recalcula
# las cifras de lo filtrado con la misma cuenta que ``metricas_grupo`` (tests/test_informe.py las
# compara con node). El costo de lo filtrado usa los precios de la sección «Costo» (``informeCosto``
# del JS del costo). Sin JS, el detalle muestra todas las preguntas y las cifras de todas.
JS_DETALLE = r"""
(function () {
  "use strict";
  var TODAS = "*", SIN = "";
  // Las de ``CAUSAS`` de Python, en el mismo orden.
  var CAUSAS = __CAUSAS__;
  function juntar(lista) {
    var t = {};
    lista.forEach(function (por) {
      Object.keys(por || {}).forEach(function (m) {
        var p = t[m] = t[m] || [0, 0];
        p[0] += por[m][0]; p[1] += por[m][1];
      });
    });
    var orden = {};
    Object.keys(t).sort().forEach(function (m) { orden[m] = t[m]; });
    return orden;
  }
  function tasa(parte, n) { return n ? Math.round(parte / n * 1e6) / 1e6 : null; }
  var CALIFICADOS = ["correcta", "parcial", "incorrecta"];
  // Igual que metricas_grupo de Python. costoTokens: el del JS del costo.
  function metricas(preguntas, precios, costoTokens) {
    var en = preguntas.filter(function (q) { return q.c; });
    var casos = {correcta: 0, parcial: 0, incorrecta: 0, otro: 0}, causas = {};
    CAUSAS.forEach(function (c) { causas[c[0]] = 0; });
    preguntas.forEach(function (q) {
      (q.r || []).forEach(function (e, n) {
        casos[CALIFICADOS.indexOf(e) >= 0 ? e : "otro"] += 1;
        if (e === "parcial" || e === "incorrecta") {
          var k = (q.k || [])[n];
          causas[k && causas.hasOwnProperty(k) ? k : "otra"] += 1;
        }
      });
    });
    var tokens = {};
    ["b", "j"].forEach(function (k) {
      var partes = preguntas.map(function (q) { return q[k]; });
      tokens[k === "b" ? "bot" : "juez"] = partes.some(function (x) { return x === null || x === undefined; })
        ? null : juntar(partes);
    });
    tokens.total = tokens.bot === null || tokens.juez === null ? null : juntar([tokens.bot, tokens.juez]);
    var costo = {};
    Object.keys(tokens).forEach(function (k) {
      costo[k] = tokens[k] === null || !costoTokens ? null : costoTokens(tokens[k], precios);
    });
    return {preguntas: preguntas.length, calificadas_en_todas: en.length,
            precision: tasa(en.reduce(function (s, q) { return s + q.p; }, 0), en.length),
            aceptables: tasa(en.reduce(function (s, q) { return s + (q.a || 0); }, 0), en.length),
            casos: casos, causas: causas,
            dudosas: preguntas.filter(function (q) { return q.d; }).length,
            inestables: preguntas.filter(function (q) { return q.n; }).length,
            tokens: tokens, costo_usd: costo};
  }
  function valores(q, dim) {
    if (dim === "etiqueta") return (q.e && q.e.length) ? q.e : [SIN];
    var v = {seccion: q.s, tipo: q.t, intencion: q.i, sesion: q.ss}[dim];
    return [v || SIN];
  }
  var DIMS = ["seccion", "tipo", "intencion", "etiqueta", "sesion"];
  // filtro: {seccion, tipo, intencion, etiqueta, sesion, resultado, dudosas}; TODAS = sin filtrar.
  // conResultado false: solo los filtros de grupo.
  function coincide(q, filtro, conResultado) {
    for (var k = 0; k < DIMS.length; k++) {
      var v = filtro[DIMS[k]];
      if (v !== undefined && v !== TODAS && valores(q, DIMS[k]).indexOf(v) < 0) return false;
    }
    if (conResultado === false) return true;
    if (filtro.resultado && filtro.resultado !== TODAS) {
      var hay = (q.r || []).some(function (e) {
        return filtro.resultado === "otro" ? CALIFICADOS.indexOf(e) < 0 : e === filtro.resultado;
      });
      if (!hay) return false;
    }
    if (filtro.dudosas && !(q.d || q.n)) return false;
    return true;
  }
  function pct(v) { return v === null ? "—" : (v * 100).toFixed(1).replace(".", ",") + " %"; }
  function puntos(d) {
    if (d === null) return "—";
    var t = Math.abs(d * 100).toFixed(1).replace(".", ",");
    if (t === "0,0") return "0,0 puntos";
    return (d > 0 ? "+" : "−") + t + (t === "1,0" ? " punto" : " puntos");
  }
  function miles(n) { return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, "."); }
  // Igual que texto_causas de Python.
  function textoCausas(causas) {
    var partes = CAUSAS.filter(function (c) { return causas[c[0]]; }).map(function (c) {
      return c[1] + ": " + miles(causas[c[0]]);
    });
    return partes.length ? partes.join(" · ") : "ninguna";
  }
  function sumaTokens(por) {
    if (por === null) return null;
    var e = 0, s = 0;
    Object.keys(por).forEach(function (m) { e += por[m][0]; s += por[m][1]; });
    return [e, s];
  }
  // Los filtros que el informe anterior no permite aplicar (sinDato: los que no guarda). Con
  // ellos, «Informe anterior» y «Diferencia» quedan sin calcular: compararían otras preguntas.
  function filtrosSinDato(f, sinDato) {
    var usados = [];
    if (f.resultado && f.resultado !== TODAS) usados.push("resultado");
    if (f.dudosas) usados.push("dudosas");
    return usados.filter(function (x) { return (sinDato || []).indexOf(x) >= 0; });
  }
  var api = {metricas: metricas, coincide: coincide, pct: pct, puntos: puntos, valores: valores,
             textoCausas: textoCausas, filtrosSinDato: filtrosSinDato};
  if (typeof module !== "undefined") { module.exports = api; return; }

  function costoApi() { return window.informeCosto || null; }
  function precios() { var c = costoApi(); return c ? c.precios() : {}; }
  function poner(id, texto) { var e = document.getElementById(id); if (e) e.textContent = texto; }
  function ponerCosto(id, datos) {
    var e = document.getElementById(id);
    if (!e) return;
    if (datos === null) { e.removeAttribute("data-costo"); e.className = ""; e.textContent = "sin dato"; return; }
    e.className = "costo";
    e.setAttribute("data-costo", JSON.stringify(datos));
    var c = costoApi();
    e.textContent = c ? c.textoCosto(datos, precios()) : "sin precio";
  }
  function textoTokens(por) {
    var t = sumaTokens(por);
    return t === null ? "sin dato" : miles(t[0]) + " / " + miles(t[1]);
  }
  document.addEventListener("DOMContentLoaded", function () {
    var seccion = document.getElementById("detalle");
    var form = document.getElementById("filtros");
    if (!seccion || !form) return;
    var datos = JSON.parse(seccion.getAttribute("data-preguntas"));
    var anteriores = seccion.hasAttribute("data-anteriores")
      ? JSON.parse(seccion.getAttribute("data-anteriores")) : null;
    var nrep = +seccion.getAttribute("data-nrep") || 1;
    var nrepAntes = +seccion.getAttribute("data-nrep-antes") || null;
    var sinDato = JSON.parse(seccion.getAttribute("data-antes-sin-dato") || "[]");
    var tarjetas = document.querySelectorAll("details.pregunta");
    form.hidden = false;
    function leer() {
      var f = {};
      form.querySelectorAll("select[data-dim]").forEach(function (s) { f[s.getAttribute("data-dim")] = s.value; });
      f.dudosas = document.getElementById("f-dudosas").checked;
      return f;
    }
    function aplicar() {
      var f = leer(), elegidas = [], c = costoApi(), costoTokens = c ? c.costoTokens : null;
      datos.forEach(function (q, k) {
        var si = coincide(q, f, true);
        tarjetas[k].hidden = !si;
        if (si) elegidas.push(q);
      });
      var m = metricas(elegidas, precios(), costoTokens);
      poner("f-cuenta", elegidas.length === datos.length
        ? "Se muestran las " + datos.length + " preguntas."
        : "Se muestran " + elegidas.length + " de " + datos.length + " preguntas.");
      poner("f-n", miles(m.preguntas));
      poner("f-calif", miles(m.calificadas_en_todas));
      poner("f-prec", pct(m.precision));
      poner("f-acep", pct(m.aceptables));
      poner("f-casos", miles(m.casos.correcta) + " / " + miles(m.casos.parcial) + " / "
        + miles(m.casos.incorrecta) + " / " + miles(m.casos.otro));
      poner("f-causas", textoCausas(m.causas));
      poner("f-dud", nrep > 1 ? miles(m.dudosas) + " / " + miles(m.inestables) : miles(m.dudosas));
      poner("f-tbot", textoTokens(m.tokens.bot));
      poner("f-tjuez", textoTokens(m.tokens.juez));
      ponerCosto("f-cbot", m.tokens.bot === null ? null : {t: m.tokens.bot});
      ponerCosto("f-cjuez", m.tokens.juez === null ? null : {t: m.tokens.juez});
      ponerCosto("f-ctotal", m.tokens.total === null ? null : {t: m.tokens.total});
      ponerCosto("f-cprep", m.tokens.total === null ? null : {t: m.tokens.total, d: nrep});
      if (anteriores) {
        // «Informe anterior» y «Diferencia» con exactamente los mismos filtros que «Ahora».
        var faltan = filtrosSinDato(f, sinDato);
        var celdas = ["f-a-n", "f-a-calif", "f-a-prec", "f-d-prec", "f-a-ctotal", "f-d-ctotal", "f-a-cprep",
                      "f-d-cprep"];
        if (faltan.length) {
          celdas.forEach(function (id) { ponerCosto(id, null); poner(id, "—"); });
          poner("f-a-nota", "El informe anterior no guarda " + faltan.map(function (x) {
            return x === "resultado" ? "el resultado de cada pregunta" : "las dudosas ni las inestables";
          }).join(" ni ") + ": con este filtro no se compara (quítalo para ver la diferencia).");
          return;
        }
        var antes = anteriores.filter(function (q) { return coincide(q, f, true); });
        var a = metricas(antes, precios(), costoTokens);
        var porResultado = f.resultado && f.resultado !== TODAS;
        poner("f-a-nota", porResultado
          ? "Con «Resultado», cada informe toma sus propias preguntas con ese resultado ("
            + m.preguntas + " ahora y " + a.preguntas + " antes): la diferencia compara grupos distintos."
          : "");
        poner("f-a-n", miles(a.preguntas));
        poner("f-a-calif", miles(a.calificadas_en_todas));
        poner("f-a-prec", pct(a.precision));
        poner("f-d-prec", puntos(a.precision === null || m.precision === null ? null
          : Math.round((m.precision - a.precision) * 1e6) / 1e6));
        var sinTokens = a.tokens.total === null || m.tokens.total === null;
        ponerCosto("f-a-ctotal", a.tokens.total === null ? null : {t: a.tokens.total});
        ponerCosto("f-d-ctotal", sinTokens ? null : {t: m.tokens.total, r: a.tokens.total});
        ponerCosto("f-a-cprep", a.tokens.total === null || !nrepAntes ? null : {t: a.tokens.total, d: nrepAntes});
        ponerCosto("f-d-cprep", sinTokens || !nrepAntes ? null
          : {t: m.tokens.total, d: nrep, r: a.tokens.total, dr: nrepAntes});
      }
    }
    form.addEventListener("change", aplicar);
    document.getElementById("f-limpiar").addEventListener("click", function () {
      form.querySelectorAll("select[data-dim]").forEach(function (s) { s.value = TODAS; });
      document.getElementById("f-dudosas").checked = false;
      aplicar();
    });
    // Un enlace a una pregunta (#p-…) abre su tarjeta sin tocar la dirección (que guarda los precios).
    document.addEventListener("click", function (ev) {
      var a = ev.target.closest ? ev.target.closest("a[href^='#p-']") : null;
      if (!a) return;
      var destino = document.getElementById(decodeURIComponent(a.getAttribute("href").slice(1)));
      if (!destino) return;
      ev.preventDefault();
      if (destino.hidden) document.getElementById("f-limpiar").click();
      destino.open = true;
      destino.scrollIntoView();
      var s = destino.querySelector("summary");
      if (s) s.focus();
    });
    // Los precios cambian el costo de lo filtrado: se vuelve a calcular (una vez que se deja de
    // escribir, para no rehacer las cuentas con cada tecla en un informe grande).
    var espera = null;
    document.querySelectorAll("input.precio").forEach(function (c) {
      c.addEventListener("input", function () {
        if (espera) clearTimeout(espera);
        espera = setTimeout(function () { espera = null; aplicar(); }, 120);
      });
    });
    aplicar();
  });
})();
""".replace("__CAUSAS__", json.dumps(list(CAUSAS.items()), ensure_ascii=False))


def _compacta_js(q: dict[str, Any]) -> dict[str, Any]:
    """Una pregunta para el JS del detalle (claves cortas: el HTML trae una por pregunta)."""
    c = _compacta(q)
    consumo = c["consumo"]
    return {"id": c["id"], "s": c["seccion"], "t": c["tipo"], "i": c["intencion"] or SIN_VALOR, "e": c["etiquetas"],
            "ss": c["sesion"] or SIN_VALOR, "r": c["resultados"], "k": c["causas"],
            "c": c["en_cifra"], "p": c["puntaje"], "a": c["puntaje_aceptable"],
            "d": c["dudosa"], "n": c["inestable"],
            "b": consumo["bot"]["por_modelo"] if consumo else None,
            "j": consumo["juez"]["por_modelo"] if consumo else None}


def ancla(i: Any) -> str:
    """El id HTML de la tarjeta de una pregunta: ``p-`` y el id con solo letras, dígitos, punto,
    guion y guion bajo (B07 → p-B07, RC4.1 → p-RC4.1); lo demás, «_»."""
    return "p-" + re.sub(r"[^A-Za-z0-9._-]", "_", str(i))


def _enlace_pregunta(i: Any) -> str:
    return f"<a href='#{ancla(i)}'>{_e(i)}</a>"


def _lista_preguntas(ids: list[str]) -> str:
    return ", ".join(_enlace_pregunta(i) for i in ids) if ids else "<span class=suave>ninguna</span>"


def texto_diferencia(valor: float | None) -> str:
    """Una diferencia de costo: «+USD 0,01», «−USD 0,01», «USD 0,00» o «sin precio». Es la regla de
    ``textoCosto`` del JS con ``r`` (el costo que se resta)."""
    if valor is None:
        return "sin precio"
    if valor == 0:
        return "USD 0,00"
    return ("+" if valor > 0 else "−") + _usd(abs(valor))


def diferencia_html(ahora: dict[str, list[int]] | None, antes: dict[str, list[int]] | None,
                    precios: dict[str, list[float]] | None, *, dividir_ahora: int | None = None,
                    dividir_antes: int | None = None) -> str:
    """La diferencia de costo entre dos juegos de tokens (cada uno dividido, si se pide, entre sus
    repeticiones), en un ``<span>`` que el JS recalcula al cambiar los precios. Sin tokens de
    alguno (informe viejo): «sin dato»."""
    if ahora is None or antes is None:
        return "<span>sin dato</span>"
    a, b = _por_rep(costo_tokens(ahora, precios), dividir_ahora or 1), _por_rep(costo_tokens(antes, precios),
                                                                           dividir_antes or 1)
    valor = None if a is None or b is None else round(a - b, 8)
    datos: dict[str, Any] = {"t": ahora, "r": antes}
    if dividir_ahora:
        datos["d"] = dividir_ahora
    if dividir_antes:
        datos["dr"] = dividir_antes
    return f"<span class=costo data-costo='{_atributo_json(datos)}'>{_e(texto_diferencia(valor))}</span>"


def _puntos(d: float | None) -> str:
    """Una diferencia de porcentajes: «+3,2 puntos», «−1,0 punto», «0,0 puntos» o «—» (``puntos`` del JS)."""
    if d is None:
        return "—"
    t = f"{abs(d) * 100:.1f}".replace(".", ",")
    if t == "0,0":
        return "0,0 puntos"
    return ("+" if d > 0 else "−") + t + (" punto" if t == "1,0" else " puntos")


def _suma_tokens(por: dict[str, list[int]] | None) -> str:
    if por is None:
        return "sin dato"
    return f"{_num(sum(p[0] for p in por.values()))} / {_num(sum(p[1] for p in por.values()))}"


def _nombre_valor(dim: str, valor: str, inf: dict[str, Any]) -> str:
    """Cómo se muestra un valor de un filtro."""
    if valor == SIN_VALOR:
        return {"intencion": "sin intención", "etiqueta": "sin etiqueta", "sesion": "sin sesión"}.get(dim, "sin dato")
    if dim == "sesion":
        return f"con sesión de {valor}"
    if dim == "seccion":
        nombre = (inf.get("secciones") or {}).get(valor) or SECCIONES.get(valor)
        return f"{valor} · {nombre}" if nombre and nombre != valor else valor
    if dim == "tipo":
        return CATEGORIAS.get(valor, valor)
    return valor


def _opciones(dim: str, valores: list[str], inf: dict[str, Any]) -> str:
    opciones = [f"<option value='{TODAS}'>Todas</option>"]
    opciones += [f"<option value='{_e(v)}'>{_e(_nombre_valor(dim, v, inf))}</option>" for v in valores]
    return "".join(opciones)


def _herramientas_texto(aceptadas: Any) -> str:
    if aceptadas is None:
        return "sin restricción"
    if not isinstance(aceptadas, list):
        return str(aceptadas)
    return " o ".join(" + ".join(c) if c else "ninguna herramienta" for c in aceptadas)


def _p(valor: Any) -> str:
    return "p=" + _num(float(valor)) if isinstance(valor, (int, float)) else "p sin dato"


def _cifras_filtradas_html(m: dict[str, Any], precios: dict[str, list[float]] | None,
                           antes: dict[str, Any] | None, nrep: int, nrep_antes: int | None = None) -> str:
    """La tabla de cifras de lo filtrado (al abrir: todas las preguntas). Cada celda tiene un id que
    el JS del detalle actualiza al filtrar. Con ``antes`` (comparación), las columnas «Informe
    anterior» y «Diferencia» usan los mismos filtros que «Ahora»."""
    tok = m["tokens"]

    def costo(id_: str, por: dict[str, list[int]] | None, dividir: int | None = None) -> str:
        if por is None:
            return f"<span id={id_}>sin dato</span>"
        return costo_html(por, precios, dividir=dividir).replace("<span class=costo", f"<span id={id_} class=costo", 1)

    def con_id(id_: str, html_: str) -> str:
        return html_.replace("<span", f"<span id={id_}", 1)
    tok_antes = antes["tokens"]["total"] if antes else None
    filas = [
        ("Preguntas", f"<span id=f-n>{_num(m['preguntas'])}</span>",
         f"<span id=f-a-n>{_num(antes['preguntas'])}</span>" if antes else None, ""),
        ("Calificadas en todas las repeticiones (entran en la cifra)" if nrep > 1 else
         "Calificadas (entran en la cifra)", f"<span id=f-calif>{_num(m['calificadas_en_todas'])}</span>",
         f"<span id=f-a-calif>{_num(antes['calificadas_en_todas'])}</span>" if antes else None, ""),
        ("Precisión (respuestas correctas)", f"<strong id=f-prec>{_pct(m['precision'])}</strong>",
         f"<span id=f-a-prec>{_pct(antes['precision'])}</span>" if antes else None,
         f"<span id=f-d-prec>{_puntos(_diferencia(m['precision'], antes['precision']))}</span>" if antes else ""),
        ("Aceptables (correctas más parciales)", f"<span id=f-acep>{_pct(m['aceptables'])}</span>", None, ""),
        ("Casos: correctas / parciales / incorrectas / otros",
         f"<span id=f-casos>{' / '.join(_num(m['casos'][k]) for k in (CORRECTA, PARCIAL, INCORRECTA, 'otro'))}</span>",
         None, ""),
        ("Parciales e incorrectas, por causa", f"<span id=f-causas>{_e(texto_causas(m['causas']))}</span>", None, ""),
        ("Dudosas / inestables" if nrep > 1 else "Dudosas",
         f"<span id=f-dud>{_num(m['dudosas'])}" + (f" / {_num(m['inestables'])}" if nrep > 1 else "") + "</span>",
         None, ""),
        ("Tokens del bot (entrada / salida)", f"<span id=f-tbot>{_suma_tokens(tok['bot'])}</span>", None, ""),
        ("Tokens del juez (entrada / salida)", f"<span id=f-tjuez>{_suma_tokens(tok['juez'])}</span>", None, ""),
        ("Costo del bot", costo("f-cbot", tok["bot"]), None, ""),
        ("Costo del juez", costo("f-cjuez", tok["juez"]), None, ""),
        ("Costo total" + (" (suma las repeticiones)" if nrep > 1 or antes else ""),
         "<strong>" + costo("f-ctotal", tok["total"]) + "</strong>",
         costo("f-a-ctotal", tok_antes) if antes else None,
         con_id("f-d-ctotal", diferencia_html(tok["total"], tok_antes, precios)) if antes else ""),
    ]
    if nrep > 1 or antes:
        filas.append(("Costo total por repetición", costo("f-cprep", tok["total"], nrep),
                      (costo("f-a-cprep", tok_antes, nrep_antes) if nrep_antes else "<span id=f-a-cprep>sin dato</span>")
                      if antes else None,
                      (con_id("f-d-cprep", diferencia_html(tok["total"], tok_antes, precios, dividir_ahora=nrep,
                                                           dividir_antes=nrep_antes))
                       if nrep_antes else "<span id=f-d-cprep>sin dato</span>") if antes else ""))
    if antes:
        return _tabla(["Cifra", "Ahora", "Informe anterior", "Diferencia"],
                      [[_e(a), b, c if c is not None else "<span class=suave>—</span>", d] for a, b, c, d in filas],
                      "cifras-filtro")
    return _tabla(["Cifra", "Valor"], [[_e(a), b] for a, b, _, _ in filas], "cifras-filtro")


def _dudas_html(x: dict[str, Any]) -> list[str]:
    """Los ``<li>`` de las puntuales grises (el juez dudó) y de la duda que cambiaría el resultado."""
    items = [f"<li><span class=marca>gris</span> <strong>{_e(g['id'])}</strong> <span class=suave>("
             f"{_e(_p(g.get('p_si')))}, {'cuenta como sí' if g.get('cumple') else 'cuenta como no'})</span>: "
             f"{_e(g.get('pregunta'))}</li>" for g in x.get("grises") or []]
    if x.get("dudosa_por"):
        items.append("<li>El juez dudó y la duda cambiaría el resultado por: "
                     + _e(", ".join(d["id"] for d in x["dudosa_por"])) + "</li>")
    return items


def _fallas_html(x: dict[str, Any], q: dict[str, Any]) -> list[str]:
    """Los ``<li>`` de «En qué falló» de una repetición que no fue correcta: la causa, los criterios
    del juez que no cumple, la herramienta (usó X; se aceptaba Y), el largo, lo que nombra sin deber,
    las puntuales que fallaron y las grises. Si no hay nada de eso (p. ej. no se calificó), el porqué."""
    items = []
    if x.get("causa"):
        items.append(f"<li>Causa: <strong>{_e(CAUSAS.get(x['causa'], x['causa']))}</strong></li>")
    if x.get("criterios_fallan"):
        items.append("<li>Criterios del juez que no cumple: "
                     + _e(", ".join(NOMBRE_CRITERIO.get(c, c) for c in x["criterios_fallan"])) + "</li>")
    if x.get("herramientas_ok") is False:
        usadas = ", ".join(x.get("herramientas_usadas") or []) or "ninguna"
        items.append(f"<li>Herramienta: usó <strong>{_e(usadas)}</strong>; se aceptaba "
                     f"<strong>{_e(_herramientas_texto(q.get('herramientas_aceptadas')))}</strong></li>")
    palabras, maximo = x.get("palabras"), q.get("max_palabras")
    if palabras is not None and maximo and palabras > maximo:
        items.append(f"<li>Largo: {_e(_plural(palabras, 'palabra'))}, máximo {_num(maximo)}</li>")
    if x.get("prohibidos"):
        items.append(f"<li>Nombra lo que no debe: <strong>{_e(', '.join(x['prohibidos']))}</strong></li>")
    items += [f"<li>Puntual <strong>{_e(f['id'])}</strong> <span class=suave>({_e(f.get('categoria') or '—')}, "
              f"{_e(_p(f.get('p_si')))})</span>: {_e(f.get('pregunta'))}</li>" for f in x.get("puntuales_fallan") or []]
    items += _dudas_html(x)
    if len(items) <= (1 if x.get("causa") else 0) and x.get("por_que"):
        items.append(f"<li>{_e(x['por_que'][:1].upper() + x['por_que'][1:])}</li>")
    return items


def _tarjeta(q: dict[str, Any], nombres: list[str], precios: dict[str, list[float]] | None,
             inf: dict[str, Any]) -> str:
    """Una pregunta del detalle: ficha, resultado por repetición, en qué falló, respuestas del bot
    (plegables, escapadas) y tokens y costo. Todo texto que viene del banco, la corrida o el juicio
    va escapado."""
    n = len(nombres)
    marcas = [(m, clase) for m, clase, si in (("en prueba", "m-prueba", q["provisional"]),
                                              ("dudosa", "m-dudosa", q["dudosa"]),
                                              ("inestable", "m-inestable", q["inestable"]),
                                              ("banco cambió después de medir", "m-banco", q.get("banco_cambio")))
              if si]
    if n > 1:  # con varias repeticiones, un icono por repetición (la palabra va en su nombre accesible)
        estados = " ".join(
            f"<span class='{_clase_estado(e)} corto' title='{_e(f'{nombres[k]}: {NOMBRE_ESTADO.get(e, e)}')}'>"
            f"<span class=vh>{_e(nombres[k])}: {_e(NOMBRE_ESTADO.get(e, e))}</span></span>"
            for k, e in enumerate(q["resultados"]))
    else:
        estados = " ".join(_estado_html(e) for e in q["resultados"])
    seccion = _nombre_valor("seccion", q.get("seccion") or "", inf)
    # Encabezado escaneable: id, pregunta y resultado; debajo, marcas, etiquetas, causa y consumo.
    pie = [f"<span class='marca {c}'>{_e(m)}</span>" for m, c in marcas]
    pie += [f"<span class=etiqueta>{_e(x)}</span>" for x in q.get("etiquetas") or []]
    causas = list(dict.fromkeys(CAUSAS.get(x["causa"], x["causa"]) for x in q.get("por_repeticion") or []
                                if x["estado"] != CORRECTA and x.get("causa")))
    if causas:
        pie.append(f"<span class=causa>Causa: {_e('; '.join(causas))}</span>")
    por_modelo = (q.get("consumo") or {}).get("por_modelo")
    if por_modelo:
        tokens = sum(e + s for e, s in por_modelo.values())
        pie.append(f"<span class=consumo-resumen>{_plural(tokens, 'token')} · {costo_html(por_modelo, precios)}</span>")
    cabeza = (f"<summary><span class=pid>{_e(q['id'])}</span>"
              f"<span class=resumen-pregunta>{_e(_corto(q.get('texto') or '', 110))}</span>"
              f"<span class=estados>{estados}</span>"
              + (f"<span class=pie-pregunta>{' '.join(pie)}</span>" if pie else "") + "</summary>")
    ficha = []
    conversacion = [t for t in q.get("conversacion") or [] if t.get("texto")]
    if conversacion:
        ficha.append(("Conversación previa", "<ol class=turnos>" + "".join(
            f"<li><span class=suave>{_e('persona' if t.get('rol') == 'usuario' else 'asistente')}:</span> "
            f"{_e(t['texto'])}</li>" for t in conversacion) + "</ol>"))
    ficha.append(("Pregunta", f"<div class=texto-largo>{_e(q.get('texto') or 'sin texto registrado')}</div>"))
    esperada = q.get("respuesta_esperada")
    nota_banco = ""
    if esperada and (q.get("metadatos_vigentes") is False or q.get("banco_cambio")):
        nota_banco = (" <span class=aviso-linea>(es la del banco de ahora, que cambió para esta pregunta después de "
                      "medir)</span>")
    ficha.append(("Respuesta esperada", f"<div class=texto-largo>{_e(esperada)}</div>{nota_banco}" if esperada
                  else "<span class=suave>no está en el banco que se leyó</span>"))
    ficha.append(("Sección · categoría · intención · sesión",
                  _e(f"{seccion} · {CATEGORIAS.get(q['tipo'], q['tipo'] or '—')} · "
                     f"{q.get('intencion') or 'sin intención'} · {_nombre_valor('sesion', q.get('sesion') or '', inf)}")))
    if q.get("etiquetas"):
        ficha.append(("Etiquetas", ", ".join(f"<span class=etiqueta>{_e(x)}</span>" for x in q["etiquetas"])))
    ficha.append(("Herramientas aceptadas", _e(_herramientas_texto(q.get("herramientas_aceptadas")))
                  if q.get("metadatos_vigentes") is not None or q.get("herramientas_aceptadas") is not None
                  else "<span class=suave>sin dato del banco</span>"))
    if q.get("valores_prohibidos_banco"):
        ficha.append(("No debe nombrar", _e(", ".join(q["valores_prohibidos_banco"]))))
    estab = {"una_repeticion": "una sola repetición", "sin_calificar": "no se calificó en ninguna repetición",
             "estable": "igual en todas las repeticiones", "inestable": "cambió entre repeticiones"}
    if n > 1:
        cifra = (f"sí · puntaje {_num(q['puntaje'])} (correcta en {_pct(q['puntaje'], 0)} de las repeticiones)"
                 if q.get("en_cifra") else "no (no se calificó en todas las repeticiones)")
        cifra += f" · {estab.get(q.get('estabilidad') or '', '')}"
    else:
        cifra = "sí" if q.get("en_cifra") else "no (no se calificó)"
    ficha.append(("En la cifra principal", cifra))
    # Los textos (pregunta y respuesta esperada) a la izquierda; los datos de la pregunta, al lado.
    textos = 2 + bool(conversacion)

    def lista(items: list[tuple[str, str]], clase: str) -> str:
        return f"<dl class='ficha {clase}'>" + "".join(f"<dt>{_e(a)}</dt><dd>{b}</dd>" for a, b in items) + "</dl>"
    partes = ["<div class=ficha-grid>" + lista(ficha[:textos], "textos") + lista(ficha[textos:], "datos") + "</div>"]
    # Resultado por repetición
    filas = []
    for k, x in enumerate(q.get("por_repeticion") or []):
        usadas = x.get("herramientas_usadas")
        if usadas is None:
            herr = "<span class=suave>no corrió</span>"
        else:
            herr = _e(", ".join(usadas) or "ninguna")
            if x.get("herramientas_ok") is False:
                herr += (" <strong>(se aceptaba " + _e(_herramientas_texto(q.get("herramientas_aceptadas")))
                         + ")</strong>")
        palabras = x.get("palabras")
        largo = "—" if palabras is None else _plural(palabras, "palabra")
        if palabras is not None and q.get("max_palabras") and palabras > q["max_palabras"]:
            largo += f" <strong>(pasa de {_num(q['max_palabras'])})</strong>"
        filas.append([nombres[k], _estado_html(x["estado"]), _e(x.get("por_que") or ""), herr, largo])
    partes.append(("<h3>Resultado por repetición</h3>" if n > 1 else "<h3>Resultado</h3>") + _tabla(
        ["Repetición", "Resultado", "Por qué", "Herramientas usadas", "Largo"], filas))
    # Por qué ruta fue: solo si alguna repetición lo guarda.
    atenciones = [x.get("atencion") for x in q.get("por_repeticion") or []]
    if any(atenciones):
        partes.append("<h3>Cómo la atendió el bot</h3>" + _tabla(
            ["Repetición", "Ruta", "Agentes", "Temas", "Probabilidades"],
            [[nombres[k], *(["<span class=suave>sin dato</span>"] * 4 if a is None else [
                _e(_nombre_ruta(a["ruta"])),
                _e(", ".join(a["agentes"]) or "ninguno") + (
                    f" <strong>(no terminó: {_e(', '.join(a['agentes_fallaron']))})</strong>"
                    if a["agentes_fallaron"] else ""),
                _e(", ".join(a["temas"]) or "ninguno"), _e(_probabilidades(a))])] for k, a in enumerate(atenciones)]))
    if any(a and a["herramientas_ofrecidas"] is not None for a in atenciones):
        partes.append("<h3>Qué recibió el agente en la primera vuelta</h3>" + _tabla(
            ["Repetición", "Herramientas", "Bloques del prompt"],
            [[nombres[k], *_primera_vuelta(a)] for k, a in enumerate(atenciones)]))
    # En qué falló y la respuesta del bot, juntos por repetición (abierta si no fue correcta)
    bloques = []
    alguna_falla = False
    for k, x in enumerate(q.get("por_repeticion") or []):
        correcta = x["estado"] == CORRECTA
        items = _dudas_html(x) if correcta else _fallas_html(x, q)
        alguna_falla |= bool(items)
        if x.get("respuesta") is None:
            respuesta = "<p class=suave>Sin respuesta del bot: no se corrió.</p>"
        else:
            abierta = "" if correcta else " open"
            respuesta = (f"<details class=respuesta-bot{abierta}><summary>Respuesta del bot "
                         f"<span class=suave>({_plural(x.get('palabras') or 0, 'palabra')})</span></summary>"
                         f"<div class='texto-largo respuesta'>{_e(x['respuesta']) or '<span class=suave>(vacía)</span>'}"
                         "</div></details>")
        cabeza_rep = (f"<h4>{nombres[k]} · {_estado_html(x['estado'])}</h4>" if n > 1 else "")
        # En qué falló y la respuesta, lado a lado en pantallas anchas.
        fallas = (f"<div class=rep-fallas><p class=falla-titulo>{'Dudas del juez' if correcta else 'En qué falló'}:"
                  "</p><ul class=fallas>" + "".join(items) + "</ul></div>" if items else "")
        bloques.append(f"<div class=rep-bloque>{cabeza_rep}<div class='rep-grid{' con-fallas' if items else ''}'>"
                       f"{fallas}<div class=rep-respuesta>{respuesta}</div></div></div>")
    no_correcta = any(x["estado"] != CORRECTA for x in q.get("por_repeticion") or [])
    titulo = "En qué falló y respuesta del bot" if no_correcta else (
        "Respuestas del bot" if n > 1 else "Respuesta del bot")
    nota = ("<p class=suave>Claves de las preguntas puntuales del juez: <strong>d…</strong> lo que la respuesta "
            "debía decir; <strong>n…</strong> lo que no debía hacer; <strong>g_…</strong> una regla general (p. ej. "
            "g_unidades); <strong>p</strong>: probabilidad de «sí» según el juez; <strong>gris</strong>: el juez "
            f"dudó (p entre {_e(_zona_gris(inf))}).</p>") if alguna_falla else ""
    partes.append(f"<h3>{titulo}</h3>{nota}" + "".join(bloques))
    # Tokens y costo
    filas = []
    fuentes = set()
    for k, x in enumerate(q.get("por_repeticion") or []):
        bot, juez = x["consumo"].get("bot"), x["consumo"].get("juez")
        fuentes |= {f"bot: {c['fuente']}" for c in (bot,) if c} | {f"juez: {c['fuente']}" for c in (juez,) if c}
        por = _juntar_modelos([c["por_modelo"] for c in (bot, juez) if c])
        no_corrio = x.get("respuesta") is None and x.get("herramientas_usadas") is None
        filas.append([nombres[k], *[Num(_num(c.get(campo, 0)) if c else ("—" if no_corrio else "0"))
                                    for c in (bot, juez) for campo in ("llamadas", "tokens_entrada", "tokens_salida")],
                      costo_html(por, precios) + (" <strong>(incompleto)</strong>"
                                                  if any((c or {}).get("incompleto") for c in (bot, juez)) else "")])
    consumo = q.get("consumo") or {}
    if n > 1:
        bot, juez = consumo.get("bot"), consumo.get("juez")
        filas.append(["<strong>Total</strong>", *[Num(f"<strong>{_num((c or {}).get(campo, 0))}</strong>")
                                                  for c in (bot, juez)
                                                  for campo in ("llamadas", "tokens_entrada", "tokens_salida")],
                      f"<strong>{costo_html(consumo.get('por_modelo') or {}, precios)}</strong>"])
    nombre_fuente = {"bot: libro": "bot: libro de consumo, con reintentos y turnos previos",
                     "bot: respuestas": "bot: la respuesta vigente y sus turnos previos, sin reintentos (sin libro)",
                     "juez: libro": "juez: libro de consumo, con reintentos",
                     "juez: respuestas": "juez: el juicio vigente, sin reintentos (sin libro)"}
    detalle_fuente = "; ".join(sorted(nombre_fuente.get(f, f) for f in fuentes))
    partes.append("<h3>Tokens y costo</h3>" + _tabla(
        ["Repetición", "Llamadas del bot", "Entrada del bot", "Salida del bot", "Llamadas del juez",
         "Entrada del juez", "Salida del juez", "Costo"], filas)
        + (f"<p class=suave>De dónde salen: {_e(detalle_fuente)}.</p>" if detalle_fuente else ""))
    return (f"<details class=pregunta id='{ancla(q['id'])}'>{cabeza}<div class=cuerpo>"
            + "".join(partes) + "</div></details>")


def detalle_html(inf: dict[str, Any], nombres: list[str]) -> str:
    """La parte 2: filtros, cifras de lo filtrado y una tarjeta por pregunta."""
    preguntas = inf["preguntas"]
    precios = inf["costo"].get("precios")
    comp = inf.get("comparacion")
    anteriores = comp.get("preguntas_antes") if comp else None
    todas = metricas_grupo(preguntas, precios)
    antes = metricas_grupo(anteriores, precios) if anteriores is not None else None
    nrep_antes = ((comp or {}).get("global") or {}).get("repeticiones_antes")
    datos = [_compacta_js(q) for q in preguntas]
    atributos = f" data-preguntas='{_atributo_json(datos)}' data-nrep={len(nombres)}"
    if anteriores is not None:
        atributos += (f" data-anteriores='{_atributo_json([_compacta_js(q) for q in anteriores])}'"
                      f" data-antes-sin-dato='{_atributo_json(comp.get('filtros_sin_dato_antes') or [])}'")
        if nrep_antes:
            atributos += f" data-nrep-antes={int(nrep_antes)}"
    selects = []
    fuentes = [*preguntas, *(anteriores or [])]
    for dim, nombre in DIMENSIONES.items():
        valores = sorted({v for q in fuentes for v in valores_de(q, dim)}, key=lambda v: (v == SIN_VALOR, v))
        selects.append(f"<label>{_e(nombre)} <select data-dim={dim}>{_opciones(dim, valores, inf)}</select></label>")
    resultados = "".join(f"<option value='{k}'>{_e(v)}</option>" for k, v in NOMBRE_RESULTADO_FILTRO.items())
    selects.append(f"<label>Resultado (en alguna repetición) <select data-dim=resultado><option value='{TODAS}'>"
                   f"Todos</option>{resultados}</select></label>")
    vocabulario = inf.get("vocabulario_etiquetas") or {}
    usadas = sorted({x for q in preguntas for x in q.get("etiquetas") or []})
    partes = [f"<section id=detalle{atributos}>",
              "<p class=suave>Una tarjeta por pregunta: ábrela para ver la pregunta y la respuesta esperada, el "
              f"resultado y el porqué{' en cada repetición' if len(nombres) > 1 else ''}, en qué falló (criterios "
              "del juez, herramienta, largo, lo prohibido y las preguntas puntuales que fallaron) junto a la "
              "respuesta del bot, y sus tokens y costo. Los filtros recalculan las cifras de abajo (y su costo con "
              "los precios de la sección «Costo»)"
              + ("; las columnas «Informe anterior» y «Diferencia» usan los mismos filtros" if antes is not None
                 else "") + ". Trae las respuestas del bot: no compartas este HTML ni informe.json fuera del equipo "
              "si alguna reveló algo que no debía.</p>",
              # Filtros a un lado (fijos al bajar en pantallas anchas) y, al otro, cifras y tarjetas.
              "<div class=detalle-grid><aside class=barra-filtros aria-label='Filtros del detalle'>"
              "<form id=filtros class=filtros hidden><fieldset><legend>Filtrar preguntas</legend>"
              + "".join(selects)
              + "<label class=casilla><input type=checkbox id=f-dudosas> Solo dudosas"
              + (" o inestables" if len(nombres) > 1 else "") + "</label> "
              "<button type=button id=f-limpiar>Quitar filtros</button></fieldset></form>"
              f"<p id=f-cuenta role=status aria-live=polite>Se muestran las {len(preguntas)} preguntas.</p>"
              "</aside><div class=detalle-principal>"]
    if usadas:
        partes.append("<p class=suave>Etiquetas: " + "; ".join(
            f"<span class=etiqueta>{_e(x)}</span> {_e(vocabulario.get(x, ''))}" for x in usadas) + ".</p>")
    sin_comprobar = [q["id"] for q in preguntas if q.get("respuesta_esperada") and q.get("metadatos_vigentes") is None]
    if sin_comprobar:
        # Una sola nota (y no una en cada tarjeta): pasa cuando la corrida no guarda la huella por
        # pregunta y el banco cambió también después del juicio (ver ``metadatos_banco``).
        partes.append("<p class=suave>La respuesta esperada de "
                      + ("todas las tarjetas" if len(sin_comprobar) == len(preguntas)
                         else _plural(len(sin_comprobar), "tarjeta"))
                      + " es la del banco de ahora: la corrida no guarda la huella de cada pregunta y el banco de "
                      "ahora no es, en lo que se mide, ni el de la corrida ni el del juicio, así que no se pudo "
                      "comprobar pregunta por pregunta que sea la de la medición. Las que el juez sabe que cambiaron "
                      "llevan la marca «banco cambió después de medir».</p>")
    if antes is not None:
        partes.append("<p id=f-a-nota class=suave role=status></p>")
    partes.append(_cifras_filtradas_html(todas, precios, antes, len(nombres), nrep_antes))
    partes.append("<div class=tarjetas>" + "".join(_tarjeta(q, nombres, precios, inf) for q in preguntas) + "</div>")
    partes.append("</div></div></section>")
    return "".join(partes)


def comparacion_html(inf: dict[str, Any]) -> str:
    """La comparación con el informe anterior (--comparar-con): global, por filtro y por pregunta."""
    comp = inf["comparacion"]
    precios = inf["costo"].get("precios")
    g = comp["global"]
    ant = comp["anterior"]
    na, nb = g.get("repeticiones_ahora"), g.get("repeticiones_antes")
    partes = [f"<p class=suave>Informe anterior: {_e(ant.get('titulo') or 'sin título')}, generado el "
              f"{_e(fecha_legible(ant.get('generado')))}"
              + (f" ({_e(ant['archivo'])})" if ant.get("archivo") else "")
              + f", con {_e(_repeticiones_texto(nb))} (este, con {_e(_repeticiones_texto(na))})"
              + ". Los dos costos se calculan con los precios de este informe: la diferencia es solo de tokens.</p>"]
    for a in comp["avisos"]:
        partes.append(f"<div class=aviso>{_e(_frase(a))}</div>")
    if comp["configuracion_cambiada"]:
        partes.append(f"<p>Cambió: {_e(', '.join(comp['configuracion_cambiada']))}.</p>")
    partes.append(_tabla(["Cifra", "Informe anterior", "Ahora", "Diferencia"], [
        ["Precisión (respuestas correctas)", _pct(g["precision_antes"]), f"<strong>{_pct(g['precision_ahora'])}</strong>",
         f"<strong>{_puntos(g['diferencia_puntos'])}</strong>"],
        ["Calificadas en todas las repeticiones", _num(g["calificadas_antes"]), _num(g["calificadas_ahora"]), ""],
        ["Costo total (bot y juez, suma las repeticiones)", costo_html(g["tokens_antes"], precios),
         costo_html(g["tokens_ahora"], precios), diferencia_html(g["tokens_ahora"], g["tokens_antes"], precios)],
        ["Costo total por repetición", costo_html(g["tokens_antes"], precios, dividir=nb) if nb else "sin dato",
         costo_html(g["tokens_ahora"], precios, dividir=na) if na else "sin dato",
         f"<strong>{diferencia_html(g['tokens_ahora'], g['tokens_antes'], precios, dividir_ahora=na, dividir_antes=nb)}"
         "</strong>" if na and nb else "sin dato"],
    ]))
    partes.append(regla_html(comp["regla"]))
    if any(x["antes"] or x["ahora"] for x in comp["intencion"].values()):
        partes.append("<h3>Intención, antes y ahora</h3>" + _tabla(
            ["Cifra", "Informe anterior", "Ahora"],
            [[_e(CIFRAS_INTENCION[k]),
              _cuantos(x["antes"], "no comparable" if x.get("no_comparable") else "sin dato"), _cuantos(x["ahora"])]
             for k, x in comp["intencion"].items() if x["antes"] or x["ahora"]]))
    partes.append("<h3>Qué cambió</h3>")
    cambios = comp["cambios"]
    partes.append("<p>Por pregunta: " + "; ".join(f"{_num(v)} {_e(CAMBIOS[k])}" for k, v in cambios.items() if v)
                  + ".</p>")
    distintas = [x for x in comp["por_pregunta"] if x["cambio"] != "igual"]
    if distintas:
        filas = [[_enlace_pregunta(x["id"]) if x["cambio"] != "quitada" else _e(x["id"]),
                  _e(CAMBIOS[x["cambio"]]) + (" <strong>(el banco cambió)</strong>" if x["banco_cambio"] else ""),
                  " ".join(_estado_html(e) for e in x["resultados_antes"] or []) or "—",
                  " ".join(_estado_html(e) for e in x["resultados_ahora"] or []) or "—"]
                 for x in distintas]
        partes.append("<details><summary>Preguntas que cambiaron "
                      f"({_num(len(distintas))})</summary>"
                      + _tabla(["Pregunta", "Cambio", "Antes", "Ahora"], filas) + "</details>")
    for dim, nombre in DIMENSIONES.items():
        filas = []
        for valor, c in comp["por_filtro"][dim].items():
            a, b = c["antes"], c["ahora"]
            filas.append([_e(_nombre_valor(dim, valor, inf)),
                          f"{_num(a['calificadas_en_todas'])} → {_num(b['calificadas_en_todas'])}",
                          _pct(a["precision"]), _pct(b["precision"]), _puntos(c["diferencia_puntos"]),
                          costo_html(a["tokens"]["total"], precios) if a["tokens"]["total"] is not None else "sin dato",
                          costo_html(b["tokens"]["total"], precios) if b["tokens"]["total"] is not None else "sin dato",
                          diferencia_html(b["tokens"]["total"], a["tokens"]["total"], precios),
                          diferencia_html(b["tokens"]["total"], a["tokens"]["total"], precios, dividir_ahora=na,
                                          dividir_antes=nb) if na and nb else "sin dato"])
        partes.append(f"<details><summary>Por {_e(nombre.lower())}</summary>"
                      + _tabla([_e(nombre), "Calificadas (antes → ahora)", "Precisión antes", "Precisión ahora",
                                "Diferencia", "Costo antes", "Costo ahora", "Diferencia de costo",
                                "Diferencia de costo por repetición"], filas)
                      + "</details>")
    return "".join(partes)


def _nombre_parte(parte: str) -> str:
    return NOMBRE_PARTE.get(parte) or f"Agente {parte.removeprefix(PREFIJO_AGENTE)}"


def _nombre_ruta(ruta: str | None) -> str:
    return "texto fijo" if ruta is None else NOMBRE_RUTA.get(ruta, ruta)


def _primera_vuelta(a: dict[str, Any] | None) -> list[str]:
    """Las herramientas y los bloques del prompt que recibió el agente que respondió."""
    if a is None or a["herramientas_ofrecidas"] is None:
        return ["<span class=suave>sin dato</span>"] * 2
    if not a["herramientas_ofrecidas"]:
        return [f"<span class=suave>{'respondieron varios agentes' if len(a['agentes']) > 1 else 'ninguna'}</span>",
                "<span class=suave>—</span>"]
    return [_e(", ".join(a["herramientas_ofrecidas"])), _e(", ".join(a["bloques_prompt"] or []) or "ninguno")]


def _probabilidades(a: dict[str, Any]) -> str:
    if a["es_del_tema"] is None:
        return "el clasificador no respondió" if a["sin_clasificador"] else "no se clasificó"
    return " · ".join([f"del proyecto {_num(float(a['es_del_tema']))}",
                       *(f"{t} {_num(float(v))}" for t, v in a["probabilidades"].items())])


def _cuantos(c: dict[str, Any] | None, si_falta: str = "sin dato") -> str:
    """«12 de 15 (80,0 %)», o por qué no hay cifra."""
    if c is None:
        return f"<span class=suave>{si_falta}</span>"
    if not c["casos"]:
        return "<span class=suave>sin casos</span>"
    return f"<strong>{_num(c['parte'])}</strong> de {_num(c['casos'])} <span class=suave>({_pct(c['tasa'])})</span>"


def intencion_html(inf: dict[str, Any]) -> str:
    """Si cada pregunta fue a donde debía, y cuánto consumió y tardó cada componente y cada intención."""
    m, comp, por = inf["intencion"], inf["consumo_componentes"], inf["consumo_por_intencion"]
    precios = inf["costo"].get("precios")
    partes = []
    if m["estado"] == "sin_dato":
        partes.append("<p>Sin dato: no se guardó por qué ruta fue cada pregunta (la corrida es anterior a ese registro) "
                      "o el banco no dice la intención.</p>")
    elif m["estado"] == "no_aplica":
        partes.append("<p>No aplica: esta arquitectura no clasifica las preguntas; todas van al mismo agente.</p>")
    else:
        partes.append(f"<p class=suave>Sobre {_plural(m['casos'], 'caso')} (una pregunta en una repetición), según la "
                      "intención que tiene en el banco. Cuentan también las que están en prueba o sin calificar: la "
                      "ruta no depende del juez.</p>")
        if m["temas_eligen_herramientas"]:
            partes.append("<p>Esta arquitectura no reparte la pregunta por temas: responde un solo agente, y los temas "
                          "eligen las herramientas y los bloques del prompt que recibe en la primera vuelta. Solo el "
                          "registro de una medición va a otro agente. Por eso aquí no hay cifras de reparto; lo que "
                          "recibió en cada pregunta está en el detalle por pregunta.</p>")
        fallan = {"exactitud", "mixtas_detectadas", "fuera_detectadas"}
        notas = {"falta_tema": f"Meta: máximo {round(META_FALTA_TEMA * 100)}\u00a0%",
                 "tema_de_mas": "Sin meta: la atiende el agente mixto, que gasta más", "al_general": m["mixtas_al_general"]
                 and f"{_num(m['mixtas_al_general'])} mixtas que debían ir allí"}
        filas = []
        for clave, nombre in CIFRAS_INTENCION.items():
            cifra = m["cifras"][clave]
            if cifra is None:
                continue
            filas.append([_e(nombre), _cuantos(cifra) + (f"<br><span class=suave>{_e(notas[clave])}</span>"
                                                         if notas.get(clave) else ""),
                          (f"<span class=suave>{'Fallaron' if clave in fallan else 'Cuáles'}:</span> "
                           + _lista_preguntas(cifra["ids"])) if cifra["ids"] else "<span class=suave>ninguna</span>"])
        partes.append(_tabla(["Cifra", "Casos", "Preguntas"], filas))
        if m["sin_clasificador"]["parte"]:
            partes.append(f"<div class=aviso>El clasificador no respondió en "
                          f"{_plural(m['sin_clasificador']['parte'], 'caso')} "
                          f"({_lista_preguntas(m['sin_clasificador']['ids'])}): los atendió el agente general y no "
                          "entran en estas cifras, pero sí en la precisión.</div>")
        if m["por_codigo"]["parte"]:
            partes.append(f"<p class=suave>Aparte, {_plural(m['por_codigo']['parte'], 'caso')} que el bot resuelve sin "
                          "clasificar, como los pedidos de Excel: "
                          f"{_lista_preguntas(m['por_codigo']['ids'])}.</p>")
        if m["casos_sin_dato"]:
            partes.append(f"<p class=suave>Sin dato de ruta: {_plural(m['casos_sin_dato'], 'caso')} (no corrieron o se "
                          "cortaron antes).</p>")

    def tokens(c: dict[str, Any]) -> Num:
        return Num(_suma_tokens(c["por_modelo"]))

    def costo(c: dict[str, Any], dividir: int | None = None) -> str:
        return costo_html(c["por_modelo"], precios, dividir=dividir) + (" (incompleto)" if c["incompleto"] else "")

    def espera(c: dict[str, Any]) -> list[str]:
        return [Num(_seg(c["p50_s"])), Num(_seg(c["p95_s"]))]
    partes.append("<h3>Consumo por componente</h3>")
    if comp["componentes"] is None:
        partes.append("<p>Sin dato: la corrida no separa el consumo por componente.</p>")
    else:
        total = comp["total"]
        partes.append("<p class=suave>Solo la pregunta medida, sin turnos anteriores de la conversación ni reintentos "
                      "(el total pagado está en «Costo»). Los tokens van como entrada / salida.</p>")
        partes.append(_tabla(
            ["Componente", "Casos", "Llamadas", "Tokens", "Costo", "Espera p50", "Espera p95"],
            [[_e(_nombre_parte(k)), Num(_num(x["casos"])), Num(_num(x["llamadas"])), tokens(x), costo(x), *espera(x)]
             for k, x in comp["componentes"].items()]
            + [["<strong>Toda la respuesta</strong>", Num(_num(total["casos"])), Num(_num(total["llamadas"])),
                tokens(total), costo(total), *espera(total)]]))
        partes.append("<p class=suave>Las esperas no se suman: en una mixta varios agentes pueden trabajar a la vez, y "
                      "la de toda la respuesta incluye buscar y guardar.</p>")
        if comp["casos_sin_dato"]:
            partes.append(f"<p class=suave>Sin separar: {_plural(comp['casos_sin_dato'], 'caso')}.</p>")
    partes.append("<h3>Consumo por intención</h3>")
    filas = []
    for intencion, x in por.items():
        medidas = x["medidas"]
        exactitud = medidas["cifras"].get("exactitud")
        si_falta = "sin dato" if medidas["estado"] == "sin_dato" and intencion not in ("fija", SIN_VALOR) else "no aplica"
        filas.append([_e(_nombre_valor("intencion", intencion, inf)), Num(_num(x["casos"])),
                      _cuantos(exactitud, si_falta), tokens(x), costo(x), costo(x, x["casos"]), *espera(x)])
    partes.append(_tabla(["Intención", "Casos", "Fue a donde debía", "Tokens", "Costo", "Costo por caso", "Espera p50",
                          "Espera p95"], filas) if filas else "<p>Sin dato.</p>")
    return "".join(partes)


NOMBRE_PUNTO = {"cumple": ("Cumple", "ok"), "no_cumple": ("No cumple", "alerta"),
                "sin_dato": ("No se puede saber todavía", "aviso"), "no_aplica": ("No aplica", "aviso")}
CONCLUSION_REGLA = {"cumple": "Cumple todos los puntos que aplican.", "no_cumple": "No cumple la regla.",
                    "sin_dato": "Todavía no se puede decir si cumple."}


def regla_html(regla: dict[str, Any]) -> str:
    """La regla de decisión, un bloque por punto (se lee igual en una pantalla angosta)."""
    partes = ["<h3 id=regla>Regla de decisión</h3><p class=suave>La acordada el 9 de diciembre de 2026, sobre las "
              f"{_plural(regla['preguntas_en_comun'], 'pregunta')} que se calificaron en los dos informes. Usa los "
              "precios con que se armó el informe, no los que se cambien en esta página.</p>"]
    for x in regla["puntos"]:
        estado, clase = NOMBRE_PUNTO[x["estado"]]
        partes.append(f"<div class={clase}><strong>{_e(x['nombre'])}: {_e(estado.lower())}.</strong> "
                      f"{_e(x['detalle'])}</div>")
    if regla["avisos"]:
        partes.append("<p><strong>Antes de decidir, ten en cuenta:</strong></p><ul>"
                      + "".join(f"<li>{_e(_frase(a))}</li>" for a in regla["avisos"]) + "</ul>")
    partes.append(f"<p><strong>{_e(CONCLUSION_REGLA[regla['resultado']])}</strong> La decisión es de las personas.</p>")
    return "".join(partes)


def _configuracion_breve(inf: dict[str, Any]) -> str:
    """La configuración en una línea, para la cabecera: bot, juez, preguntas y repeticiones."""
    conf, p = inf["configuracion"], inf["principal"]
    partes = []
    for quien, modelo, proveedor in (("Bot", "modelo", "proveedor"), ("juez", "juez_modelo", "juez_proveedor")):
        if conf.get(modelo):
            partes.append(f"{quien} <b>{_e(conf[modelo])}</b>"
                          + (f" ({_e(conf[proveedor])})" if conf.get(proveedor) else ""))
    banco, medidas = p.get("preguntas_banco"), p.get("preguntas_medidas")
    if isinstance(banco, int):
        partes.append(f"{_num(medidas)} de {_plural(banco, 'pregunta')} del banco"
                      if p.get("solo_una_parte") and isinstance(medidas, int) and medidas < banco
                      else f"banco de {_plural(banco, 'pregunta')}")
    partes.append(_plural(len(inf["repeticiones"]), "repetición", "repeticiones"))
    if conf.get("arquitectura"):
        partes.append(f"arquitectura <b>{_e(conf['arquitectura'])}</b>")
    return " · ".join(partes)


def _barra_intervalo(precision: dict[str, Any]) -> str:
    """La precisión y su intervalo de 95 % sobre una escala de 0 a 100 %: una banda (el intervalo) y un
    punto (el valor). Las cifras van también en texto (la tarjeta y su nombre accesible)."""
    valor, ic = precision.get("valor"), precision.get("ic95")
    if valor is None:
        return ""
    a, b = ic if ic else (valor, valor)
    nombre = f"Precisión {_pct(valor)}" + (f"; intervalo de 95 %: {_ic(ic)}" if ic else "")
    return (f"<div class=rango role=img aria-label='{_e(nombre)}' title='{_e(nombre)}'>"
            f"<span class=ic style='left:{a * 100:.2f}%;width:{(b - a) * 100:.2f}%'></span>"
            f"<span class=punto style='left:{valor * 100:.2f}%'></span></div>"
            "<div class=escala aria-hidden=true><span>0 %</span><span>100 %</span></div>")


NOMBRE_CASOS = {CORRECTA: ("correcta", "correctas"), PARCIAL: ("parcial", "parciales"),
                INCORRECTA: ("incorrecta", "incorrectas"), "otro": ("otro", "otros")}


def _cifra_casos(casos: dict[str, int], nrep: int) -> str:
    """Los casos por resultado (cada pregunta en cada repetición): conteos con su icono y palabra, y una
    barra segmentada con la proporción de cada uno (su nombre accesible repite los conteos)."""
    total = sum(casos.values())
    claves = [k for k in (CORRECTA, PARCIAL, INCORRECTA) if k in casos] + (["otro"] if casos.get("otro") else [])
    texto = [f"{_num(casos[k])} {NOMBRE_CASOS[k][0] if casos[k] == 1 else NOMBRE_CASOS[k][1]}" for k in claves]
    conteos = "".join(f"<div><span class=n>{_num(casos[k])}</span><span class='r-{k}'>"
                      f"{NOMBRE_CASOS[k][0] if casos[k] == 1 else NOMBRE_CASOS[k][1]}</span></div>" for k in claves)
    barra = ("<div class=segmentos role=img aria-label='" + _e(", ".join(texto)) + "'>"
             + "".join(f"<span class=s-{k} style='flex:{casos[k]}' title='{_e(t)}'></span>"
                       for k, t in zip(claves, texto) if casos[k]) + "</div>") if total else ""
    return (f"<div class=cifra><div class=que>Casos por resultado</div><div class=conteos>{conteos}</div>{barra}"
            f"<div class=suave>{_plural(total, 'caso')}: cada pregunta en "
            + ("cada repetición" if nrep > 1 else "la repetición") + "</div></div>")


def _cifra_dudosas(m: dict[str, Any], nrep: int) -> str:
    """Las preguntas dudosas (el juez dudó y la duda cambiaría el resultado) y, con varias
    repeticiones, las inestables."""
    extra = (f" · {_plural(m['inestables'], 'inestable')} (cambiaron de resultado entre repeticiones)"
             if nrep > 1 else "")
    return (f"<div class=cifra><div class=que>Dudosas{' / inestables' if nrep > 1 else ''}</div><div class=valor>"
            f"{_num(m['dudosas'])}{' / ' + _num(m['inestables']) if nrep > 1 else ''}</div>"
            "<div class=suave>preguntas en que el juez dudó y la duda cambiaría el resultado; conviene revisarlas"
            f"{extra} · <a href='#detalle-titulo'>ver en el detalle</a></div></div>")


def html_informe(inf: dict[str, Any]) -> str:
    """El informe en HTML autocontenido. Todo texto que viene de las corridas va escapado.

    Parte 1 (métricas generales, hasta «Tiempos de respuesta») en lenguaje del lector, sin comandos,
    códigos HTTP ni causas técnicas; eso va en el anexo («Avisos técnicos» y «Causas técnicas»).
    Parte 2: el detalle por pregunta con sus filtros (``detalle_html``)."""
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

    w(f"<header class=cabecera><div class=marco><h1>{_e(inf['titulo'])}</h1>")
    rango = rango_fechas([r.get("inicio") for r in reps], [r.get("fin") for r in reps])
    cabeza = (f"{_plural(n, 'repetición', 'repeticiones')} de la misma configuración" if n > 1
              else f"Una repetición (la línea base son {MAX_REPETICIONES})")
    if rango:
        cabeza += f", {'corridas' if n > 1 else 'corrida'} {rango}"
    w(f"<p class=suave>{_e(cabeza)} · informe generado el {_e(fecha_legible(inf['generado']))} "
      "(hora de Colombia)</p>")
    w(f"<p class=configuracion>{_configuracion_breve(inf)}</p></div></header>")
    indice = [("resumen", "Resumen"), *([("comparacion", "Comparación")] if inf.get("comparacion") else []),
              ("calificacion", "Calificación"), ("control", "Control del juez"), ("fuera", "Fuera de la precisión"),
              *([("inestables", "Inestables")] if n > 1 else []), ("costo", "Costo"), ("tiempos", "Tiempos"),
              ("intencion", "Intención y agentes"),
              ("detalle-titulo", "Detalle por pregunta"), ("como-leer", "Cómo leer"), ("anexo", "Anexo técnico")]
    w("<nav class=indice aria-label='Secciones del informe'><ul class=marco>"
      + "".join(f"<li><a href='#{a}'>{_e(b)}</a></li>" for a, b in indice) + "</ul></nav>")
    w("<main class=marco>")
    w("<p class=parte>Parte 1 · Métricas generales</p>")

    # Lo que cambia la lectura, arriba (en lenguaje del lector).
    alertas = []
    if not inf["valido"]:
        alertas.append("<div class='alerta grande'><strong>Informe NO válido:</strong> los datos de la API cambiaron "
                       "durante la medición; estas cifras no se deben usar. Hay que tomar una copia nueva de los datos "
                       "y repetir la medición (detalle en el anexo).</div>")
    if inf["incompleto"]:
        alertas.append("<div class='alerta grande'><strong>Informe incompleto.</strong> Algunas corridas o juicios no "
                       "terminaron; las cifras son parciales.</div>")
    if p["provisional"] and inf["valido"]:
        alertas.append("<div class='alerta grande'><strong>Cifras provisionales.</strong> "
                       + " ".join(_e(_frase(m)) for m in p["motivos_provisional"]) + "</div>")
    alertas += [f"<div class='alerta grande'>{_e(a)}</div>" for a in inf["alertas"]]
    if alertas:
        w("<div class=alertas>" + "".join(alertas) + "</div>")

    # Resumen: los indicadores grandes y la frase que los resume
    w("<h2 id=resumen>Resumen: qué tan bien responde el bot hoy y cuánto costó medirlo</h2>")
    w("<div class=resumen>")
    rango_p = _rango(p["precision"]["ic95"])
    w(f"<div class='cifra principal'><div class=que>Precisión: respuestas correctas{_e(marca)}</div><div class=valor>"
      f"{_pct(p['precision']['valor'])}</div>{_barra_intervalo(p['precision'])}"
      f"<div class=suave>{_plural(p['calificadas_en_todas'], 'pregunta')} "
      f"calificada{'s' if p['calificadas_en_todas'] != 1 else ''}{en_todas}"
      + (f" · lo más probable: {_e(rango_p)}" if rango_p else "") + "</div></div>")
    todas = metricas_grupo(inf.get("preguntas") or [], costo.get("precios"))
    w(_cifra_casos(todas["casos"], n))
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
    w(_cifra_dudosas(todas, n))
    w("</div>")
    w(f"<p class=conclusion>{conclusion(inf, html_costo=True)}</p>")
    if inf["inestables"]:
        k = len(inf["inestables"])
        w(f"<p>{_plural(k, 'pregunta cambió', 'preguntas cambiaron')} de resultado entre repeticiones "
          "(ver «Preguntas inestables»).</p>")
    if inf["avisos"]:
        w(f"<p class=suave>{_plural(len(inf['avisos']), 'aviso técnico', 'avisos técnicos')} para quien corre la "
          "medición: ver «Avisos técnicos» en el anexo.</p>")
    w("<p class=suave>Qué quiere decir cada término: <a href='#como-leer'>Cómo leer este informe</a>.</p>")

    # Comparación con el informe anterior (--comparar-con)
    if inf.get("comparacion"):
        w("<h2 id=comparacion>Comparación con el informe anterior</h2>" + comparacion_html(inf))

    # Calificación
    w(f"<h2 id=calificacion>Calificación{_e(marca)}</h2><p class=suave>Sobre las {_plural(p['calificadas_en_todas'], 'pregunta')} "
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

    causas = inf.get("causas_no_correctas") or {}
    if any(causas.values()):
        w("<h3>Por qué no fueron correctas</h3><p class=suave>Las respuestas parciales e incorrectas"
          f"{' (sumando repeticiones)' if n > 1 else ''}, por su causa principal: si hay varias, cuenta la primera "
          "de esta lista. «Solo la herramienta» quiere decir que el contenido estaba bien (no reveló nada ni dio un "
          "dato errado), pero no usó la herramienta esperada. El detalle por pregunta separa lo mismo por filtro.</p>")
        w(_tabla(["Causa", "Casos"], [[_e(CAUSAS[k][:1].upper() + CAUSAS[k][1:]), Num(_num(v))]
                                      for k, v in causas.items() if v]))

    enr = inf["enrutamiento"]
    por_rep_enr = (" <span class=suave>(" + " · ".join(
        f"{nombres[k]}: {_pct(x['precision'])}" for k, x in enumerate(enr["por_repeticion"])) + ")</span>") \
        if n > 1 else ""
    w(f"<h3>Chequeo automático</h3><p>Pasó el {_pct(enr['precision'])} "
      f"<span class=suave>({_num(enr['aciertos'])} de {_plural(enr['con_chequeo'], 'chequeo')})</span>"
      f"{por_rep_enr}. Es una cifra secundaria: revisa solo herramienta, negativa, valores y fuentes.</p>")

    # Control del juez
    w("<h2 id=control>Control del juez</h2>")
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
                     [[f"Rep. {c['repeticion']}", _enlace_pregunta(d["id"]), _e(d["juez"]),
                       _e(d["segunda_opinion"] if isinstance(d["segunda_opinion"], str)
                          else ("aceptable" if d["segunda_opinion"] else "no aceptable")),
                       "sí" if d["dudosa"] else "no"] for c, d in desacuerdos]))

    # Fuera de la precisión
    w("<h2 id=fuera>Fuera de la precisión</h2><p class=suave>Estas preguntas no cuentan como acierto ni como error del "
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
              f"{_lista_preguntas(dudosas[0])}</p>")
        else:
            for k, ids in enumerate(dudosas):
                if ids:
                    w(f"<p><strong>Dudosas{' en ' + nombres[k] if n > 1 else ''}</strong> (el juez dudó; conviene "
                      f"revisarlas): {_lista_preguntas(ids)}</p>")

    # Inestables
    if n > 1:
        w("<h2 id=inestables>Preguntas inestables</h2>")
        if not inf["inestables"]:
            w("<p>Ninguna pregunta cambió de resultado entre repeticiones.</p>")
        else:
            w("<p class=suave>Preguntas calificadas distinto en al menos dos repeticiones.</p>")
            w(_tabla(["Pregunta", "Categoría", *nombres],
                     [[_enlace_pregunta(x["id"]), _cat(x["tipo"]), *[_estado_html(e) for e in x["resultados"]]]
                      for x in inf["inestables"]]))

    # Costo (el detalle va al anexo)
    w("<h2 id=costo>Costo</h2><p class=suave>Lo pagado incluye cada intento (reintentos y llamadas fallidas): son sus "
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
    w("<h2 id=tiempos>Tiempos de respuesta</h2>")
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

    w("<h2 id=intencion>Intención y agentes</h2>" + intencion_html(inf))

    # Parte 2: detalle por pregunta, con filtros
    w("<p class=parte>Parte 2 · Detalle por pregunta</p>")
    w(f"<h2 id=detalle-titulo>Detalle por pregunta</h2>{detalle_html(inf, nombres)}")

    # Cómo leer
    w("<h2 id=como-leer>Cómo leer este informe</h2>" + _glosario(inf))

    # Anexo técnico
    w("<h2 id=anexo>Anexo técnico</h2><p class=suave>Para quien corre la medición: comandos, causas técnicas y "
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
        ["Arquitectura", (f"{_e(conf['arquitectura'])} <span class=suave>(huella "
                          f"<code>{_huella(conf.get('arquitectura_sha256'))}</code>)</span>"
                          if conf.get("arquitectura") else "<span class=suave>no registrada en la corrida</span>")
         + f"<br><span class=suave>{_e(SOLO_CHAT)}</span>"],
        *([["Agentes de chat", "<br>".join(
            f"{_e(n)}: {_e(a.get('modelo'))} <span class=suave>({_e(a.get('proveedor'))}) · prompt "
            f"<code>{_huella(a.get('prompt_sha256'))}</code></span>" for n, a in conf["agentes"].items())]]
          if conf.get("agentes") else []),
        *([["Respaldos del YAML", "ignorados en la evaluación: " + _e("; ".join(
            f"{n}: {', '.join(r)}" for n, r in conf["respaldos_ignorados"].items()))]]
          if conf.get("respaldos_ignorados") else []),
        *([["Clasificador", _e(conf["clasificador"].get("modelo")) + " <span class=suave>("
            + _e(" · ".join(f"{k}: {_num(float(v))}" for k, v in (conf["clasificador"].get("umbrales") or {}).items()))
            + ")</span>"]] if conf.get("clasificador") else []),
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
        ["Copia de la API", f"tomada el {_e(fecha_legible(conf['copia_fecha']))} · servidor (huella) "
                            f"<code>{_huella(conf['copia_servidor'])}</code> · "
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
        servidor = f" · servidor (huella) <code>{_e(v['servidor'])}</code>" if v.get("servidor") else ""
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
    w("</main>")

    return ("<!DOCTYPE html>\n<html lang=es-CO><head><meta charset=utf-8>"
            "<meta name=viewport content='width=device-width, initial-scale=1'>"
            f"<title>{_e(inf['titulo'])}</title><style>{_ESTILO}</style></head><body>"
            + "\n".join(partes) + _script(inf) + "</body></html>\n")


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
    rep.tipos_banco, rep.banco_meta, rep.banco_aviso = metadatos_banco(corrida, Path(banco) if banco else None,
                                                                         juez)
    return rep


def _es_numero(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _tokens_validos(por: Any) -> bool:
    """``{modelo: [entrada, salida]}`` con números desde 0 (o None: sin dato)."""
    return por is None or (isinstance(por, dict) and all(
        isinstance(v, list) and len(v) == 2 and all(_es_numero(x) and x >= 0 for x in v) for v in por.values()))


def problema_informe_anterior(datos: dict[str, Any]) -> str | None:
    """Qué tiene mal formado un informe.json para compararlo (None si se puede usar): lo que leen
    ``comparar_informes`` y el detalle (preguntas con su id, resultados, puntaje si entra en la
    cifra, tokens por modelo; la precisión y el costo total)."""
    def numero_o_nada(x: Any) -> bool:
        return x is None or _es_numero(x)
    for nombre, valor in (("configuracion", datos.get("configuracion")), ("principal", datos.get("principal")),
                          ("costo", datos.get("costo")), ("por_pregunta", datos.get("por_pregunta"))):
        if valor is not None and not isinstance(valor, dict):
            return f"«{nombre}» no es un objeto"
    if datos.get("repeticiones") is not None and not isinstance(datos["repeticiones"], list):
        return "«repeticiones» no es una lista"
    principal = datos.get("principal") or {}
    if principal.get("precision") is not None and not isinstance(principal["precision"], dict):
        return "«principal.precision» no es un objeto"
    if not numero_o_nada((principal.get("precision") or {}).get("valor")):
        return "la precisión («principal.precision.valor») no es un número"
    total = (datos.get("costo") or {}).get("total")
    if total is not None and (not isinstance(total, dict) or not _tokens_validos(total.get("por_modelo"))):
        return "los tokens del costo total («costo.total.por_modelo») no son {modelo: [entrada, salida]}"
    for i, v in (datos.get("por_pregunta") or {}).items():
        if not isinstance(v, dict) or not _es_numero(v.get("puntaje")) or not numero_o_nada(v.get("puntaje_aceptable")):
            return f"«por_pregunta» de {i} no tiene un puntaje numérico"
    vistos: set[str] = set()
    for k, q in enumerate(datos["preguntas"]):
        if not isinstance(q, dict) or not isinstance(q.get("id"), str) or not q["id"]:
            return f"la pregunta n.º {k + 1} no tiene un id de texto"
        i = q["id"]
        if i in vistos:
            return f"la pregunta {i} está repetida"
        vistos.add(i)
        if not isinstance(q.get("resultados", []), list):
            return f"los resultados de {i} no son una lista"
        if not isinstance(q.get("etiquetas") or [], list):
            return f"las etiquetas de {i} no son una lista"
        if q.get("en_cifra") is not None and not isinstance(q["en_cifra"], bool):
            return f"«en_cifra» de {i} no es sí o no"
        if q.get("en_cifra") and (not _es_numero(q.get("puntaje")) or not numero_o_nada(q.get("puntaje_aceptable"))):
            return f"{i} entra en la cifra pero su puntaje no es un número"
        if q.get("causas") is not None and not isinstance(q["causas"], list):
            return f"las causas de {i} no son una lista"
        if q.get("por_repeticion") is not None and (not isinstance(q["por_repeticion"], list) or not all(
                isinstance(x, dict) for x in q["por_repeticion"])):
            return f"«por_repeticion» de {i} no es una lista de objetos"
        consumo = q.get("consumo")
        if consumo is not None:
            if not isinstance(consumo, dict):
                return f"el consumo de {i} no es un objeto"
            for clave in ("bot", "juez"):
                c = consumo.get(clave)
                if c is not None and (not isinstance(c, dict) or not _tokens_validos(c.get("por_modelo"))):
                    return f"los tokens del {clave} de {i} no son {{modelo: [entrada, salida]}}"
    return None


def leer_informe_anterior(ruta: str | Path) -> dict[str, Any]:
    """El informe.json de una línea base anterior (``--comparar-con``): una carpeta (con su
    informe.json) o el archivo. Lanza ``ErrorInforme`` si no se lee, no es un informe o está mal
    formado (``problema_informe_anterior``), para que el CLI termine con código 2 sin traceback."""
    ruta = Path(ruta).expanduser()
    if ruta.is_dir():
        ruta = ruta / ARCHIVO_JSON
    datos = _leer_json(ruta, "el informe anterior")
    if not str(datos.get("esquema") or "").startswith(PREFIJO_ESQUEMA) or not isinstance(datos.get("preguntas"), list):
        raise ErrorInforme(f"{ruta_legible(ruta)} no es un informe.json de evaluacion.informe (esquema "
                           f"{datos.get('esquema') or 'sin esquema'}): --comparar-con va con el informe.json de una "
                           "línea base anterior")
    problema = problema_informe_anterior(datos)
    if problema:
        raise ErrorInforme(f"el informe anterior {ruta_legible(ruta)} está mal formado: {problema}. ¿Se editó a mano "
                           "o quedó cortado? Vuelve a generarlo con evaluacion.informe o usa otro")
    return datos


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
    if a.comparar_con:
        partes += ["--comparar-con", arg_ruta(a.comparar_con)]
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
    parser.add_argument("--comparar-con", type=Path, metavar="INFORME_JSON",
                        help="informe.json de una línea base anterior: muestra arriba y por filtro la diferencia "
                             "(puntos de precisión y costo, con los precios de este informe), qué cambió en cada "
                             "pregunta y la regla de decisión punto por punto, y avisa si los bancos difieren en lo que se mide")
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
        anterior = leer_informe_anterior(a.comparar_con) if a.comparar_con else None
        reps = [cargar_repeticion(r, a.banco) for r in a.corridas]
        informe = construir_informe(reps, titulo=a.titulo, permitir_incompletas=a.permitir_incompletas, meta=a.meta,
                                    comando=_comando(a), precios=a.precios, precios_fecha=a.fecha_precios,
                                    anterior=anterior,
                                    anterior_origen=ruta_legible(a.comparar_con) if a.comparar_con else None)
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
    comp = informe.get("comparacion")
    if comp:
        g = comp["global"]
        print(f"  Frente al informe anterior: precisión {_pct(g['precision_antes'])} → {_pct(g['precision_ahora'])} "
              f"({_puntos(g['diferencia_puntos'])}); costo {texto_diferencia(g['diferencia_costo_usd'])} "
              f"(por repetición {texto_diferencia(g['diferencia_costo_por_repeticion_usd'])}); "
              + ", ".join(f"{v} {CAMBIOS[k]}" for k, v in comp["cambios"].items() if v))
        for aviso in comp["avisos"]:
            print(f"  Aviso de la comparación: {aviso}")
        regla = comp["regla"]
        print(f"  Regla de decisión: {CONCLUSION_REGLA[regla['resultado']]} La decisión es de las personas.")
        for x in regla["puntos"]:
            print(f"    - {x['nombre']}: {NOMBRE_PUNTO[x['estado']][0].lower()}. {x['detalle']}")
        for aviso in regla["avisos"]:
            print(f"    Aviso: {aviso}")
    print(f"  Abre el informe: {ruta_html.resolve()}")
    print(f"  Números en JSON: {ruta_json.resolve()}")
    return 0 if informe["valido"] and not p["repetir_antes_de_publicar"] else 1


if __name__ == "__main__":
    sys.exit(main())
