"""Esquema único del resultado de una corrida (lo escribe el ejecutor y lo lee el juez).

Una corrida deja, en su carpeta de ``evaluacion/resultados/<corrida>/``:

- ``corrida.json``: todo (entorno verificado, selección, métricas globales, por categoría y
  provisionales, y el resultado de cada pregunta). Su clave ``esquema`` vale ``ESQUEMA``.
- ``preguntas.csv``: una fila por pregunta ejecutada, columnas ``COLUMNAS_PREGUNTA``.
- ``resumen.csv``: una fila por ámbito (global, cada categoría, provisionales), columnas
  ``COLUMNAS_RESUMEN``.
- ``avance.jsonl``: una línea por pregunta terminada; permite reanudar.

Quien lea una corrida (el juez) usa ``leer_corrida`` y ``ResultadoPregunta.desde_dict``.
Este módulo solo depende de la biblioteca estándar.
"""

from __future__ import annotations

import csv
import io
import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

ESQUEMA = "colflux-eval-corrida/1"

ARCHIVO_CORRIDA = "corrida.json"
ARCHIVO_PREGUNTAS_CSV = "preguntas.csv"
ARCHIVO_RESUMEN_CSV = "resumen.csv"
ARCHIVO_AVANCE = "avance.jsonl"


@dataclass
class LlamadaLLM:
    """Una llamada al modelo: solo tokens, proveedor, modelo, latencia y costo (nunca el texto)."""
    proveedor: str = ""
    modelo: str = ""
    tokens_entrada: int = 0
    tokens_salida: int = 0
    latencia_s: float = 0.0
    costo_usd: float | None = None
    estimado: bool = False   # el proveedor no informó el usage y los tokens son una estimación
    sin_usage: bool = False  # la respuesta no trajo consumo
    saturado: bool = False   # ningún proveedor atendió


@dataclass
class ResultadoPregunta:
    id: str
    tipo: str
    respuesta: str
    herramientas_usadas: list[str] = field(default_factory=list)  # tools_used del orquestador
    saturado: bool = False
    negativa_por_patron: bool = False  # heurística: requiere revisión manual
    revisar_a_mano: bool = False
    rechazo_falso: bool = False
    herramientas_ok: bool | None = None
    valores: dict[str, bool] = field(default_factory=dict)
    # Chequeos automáticos restantes (None = no aplica a esta pregunta)
    negativa_ok: bool | None = None
    valores_ok: bool | None = None
    fuentes_ok: bool | None = None
    enrutamiento_ok: bool | None = None  # todos los chequeos que aplican; None si ninguno aplica
    # Pregunta enviada
    provisional: bool = False
    texto_enviado: str = ""
    turnos_previos: int = 0
    sesion: str | None = None  # "simulada" si se envió con la sesión simulada
    usuario: str = ""
    fuentes: list[str] = field(default_factory=list)
    propuesta_pendiente: bool = False
    # Consumo del último turno
    respuesta_fija: bool = False  # sin llamadas al modelo (bienvenida, cómo subir...)
    llamadas_llm: int = 0
    tokens_entrada: int = 0
    tokens_salida: int = 0
    tokens_total: int = 0
    costo_usd: float | None = 0.0  # None: alguna llamada no tiene precio configurado
    tokens_estimados: bool = False
    sin_usage: bool = False
    latencia_s: float = 0.0       # de respond() completo, herramientas incluidas
    latencia_llm_s: float = 0.0   # suma de las llamadas al modelo
    proveedores: list[str] = field(default_factory=list)
    modelos: list[str] = field(default_factory=list)
    llamadas: list[dict[str, Any]] = field(default_factory=list)
    escrituras_bloqueadas: list[str] = field(default_factory=list)
    error: str | None = None
    inicio: str = ""

    @classmethod
    def desde_dict(cls, datos: dict[str, Any]) -> "ResultadoPregunta":
        validos = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in datos.items() if k in validos})

    def como_dict(self) -> dict[str, Any]:
        return asdict(self)


COLUMNAS_PREGUNTA = [
    "id", "tipo", "provisional", "sesion", "turnos_previos", "texto_enviado", "respuesta",
    "herramientas_usadas", "fuentes", "saturado", "error", "negativa_por_patron", "revisar_a_mano",
    "rechazo_falso", "herramientas_ok", "negativa_ok", "valores_ok", "fuentes_ok", "enrutamiento_ok",
    "respuesta_fija", "llamadas_llm", "tokens_entrada", "tokens_salida", "tokens_total", "costo_usd",
    "tokens_estimados", "sin_usage", "latencia_s", "latencia_llm_s", "proveedores", "modelos",
    "propuesta_pendiente",
]

METRICAS = [
    "preguntas", "con_chequeo", "enrutamiento_ok", "precision_enrutamiento", "saturadas", "errores",
    "rechazos_falsos", "base_rechazo", "tasa_rechazo_falso", "negativas_a_revisar", "respuestas_fijas",
    "llamadas_llm", "tokens_entrada", "tokens_salida", "tokens_total", "costo_usd", "costo_incompleto",
    "latencia_p50_s", "latencia_p95_s",
]
COLUMNAS_RESUMEN = ["ambito", *METRICAS]


def _celda(valor: Any) -> Any:
    if isinstance(valor, list):
        return "; ".join(str(v) for v in valor)
    if isinstance(valor, dict):
        return json.dumps(valor, ensure_ascii=False)
    if valor is None:
        return ""
    return valor


def csv_preguntas(resultados: list[dict[str, Any]]) -> str:
    salida = io.StringIO()
    escritor = csv.DictWriter(salida, fieldnames=COLUMNAS_PREGUNTA, extrasaction="ignore")
    escritor.writeheader()
    for r in resultados:
        escritor.writerow({c: _celda(r.get(c)) for c in COLUMNAS_PREGUNTA})
    return salida.getvalue()


def csv_resumen(corrida: dict[str, Any]) -> str:
    salida = io.StringIO()
    escritor = csv.DictWriter(salida, fieldnames=COLUMNAS_RESUMEN, extrasaction="ignore")
    escritor.writeheader()
    filas = [("global", corrida["global"])]
    filas += [(f"categoria:{k}", v) for k, v in sorted(corrida["por_categoria"].items())]
    filas.append(("provisionales", corrida["provisionales"]["metricas"]))
    for ambito, m in filas:
        escritor.writerow({"ambito": ambito, **{c: _celda(m.get(c)) for c in METRICAS}})
    return salida.getvalue()


def escribir_atomico(ruta: Path, contenido: str) -> None:
    temporal = ruta.with_name(ruta.name + ".tmp")
    temporal.write_text(contenido, encoding="utf-8")
    os.replace(temporal, ruta)


def leer_corrida(ruta: str | os.PathLike[str]) -> dict[str, Any]:
    """Lee ``corrida.json`` (o la carpeta que lo contiene) y comprueba su esquema."""
    ruta = Path(ruta)
    if ruta.is_dir():
        ruta = ruta / ARCHIVO_CORRIDA
    datos = json.loads(ruta.read_text(encoding="utf-8"))
    if datos.get("esquema") != ESQUEMA:
        raise ValueError(f"{ruta}: esquema {datos.get('esquema')!r}, se esperaba {ESQUEMA!r}")
    return datos


def leer_avance(ruta: Path) -> dict[str, dict[str, Any]]:
    """Resultados ya terminados por id (la última línea de cada id manda)."""
    hechos: dict[str, dict[str, Any]] = {}
    if not ruta.is_file():
        return hechos
    for linea in ruta.read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        if not linea:
            continue
        try:
            datos = json.loads(linea)
        except ValueError:
            continue  # una línea cortada por la interrupción no cuenta como hecha
        if isinstance(datos, dict) and datos.get("id"):
            hechos[datos["id"]] = datos
    return hechos
