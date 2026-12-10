"""Selección de preguntas para una corrida y formato del resultado."""

from __future__ import annotations

import os
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable

from evaluacion.banco import PIEZAS, PREFIJO_ANEXO, Banco, Pregunta
from evaluacion.chequeos import (
    detectar_negativa, es_rechazo_falso, es_saturado, herramientas_correctas, valores_encontrados,
)

VAR_ANEXOS = "EVALUACION_ANEXOS"
ANEXOS_POR_DEFECTO = Path(__file__).parent / "anexos"


def resolver_anexos(valor: str | None = None) -> dict[str, Path] | Path:
    """Interpreta EVALUACION_ANEXOS: carpeta, o mapa ``id=ruta`` separado por comas."""
    valor = os.environ.get(VAR_ANEXOS, "") if valor is None else valor
    valor = valor.strip()
    if not valor:
        return ANEXOS_POR_DEFECTO
    if "=" not in valor:
        return Path(valor)
    mapa: dict[str, Path] = {}
    for par in valor.split(","):
        if "=" in par:
            clave, ruta = par.split("=", 1)
            if clave.strip() and ruta.strip():
                mapa[clave.strip()] = Path(ruta.strip())
    return mapa


def anexo_disponible(archivo: str, anexos: dict[str, Path] | Path | None = None) -> bool:
    anexos = resolver_anexos() if anexos is None else anexos
    if isinstance(anexos, dict):
        ruta = anexos.get(archivo) or anexos.get(Path(archivo).stem)
        return bool(ruta) and Path(ruta).is_file()
    nombre = Path(archivo).name  # nunca sale de la carpeta de anexos
    return nombre == archivo and (anexos / nombre).is_file()


@dataclass
class Seleccion:
    ejecutar: list[Pregunta] = field(default_factory=list)
    pendientes: list[str] = field(default_factory=list)
    excluidas_por_sesion: list[str] = field(default_factory=list)
    omitidas_por_pieza: dict[str, list[str]] = field(default_factory=dict)


def seleccionar(banco: Banco, *, excluir_sesiones: Iterable[str] = (),
                piezas_disponibles: Iterable[str] | None = None,
                anexos: dict[str, Path] | Path | None = None) -> Seleccion:
    """Decide qué preguntas se ejecutan.

    - Las de texto nulo son pendientes y no se ejecutan.
    - ``excluir_sesiones``: p. ej. ``{"reportador"}`` deja fuera esas sesiones.
    - ``piezas_disponibles``: piezas del entorno (wiki, diccionario, ...); ``None`` supone
      que todas lo están. Los anexos se comprueban en disco. Una pregunta con una pieza
      ausente se omite y se anota bajo cada pieza que le falta.
    """
    excluir = set(excluir_sesiones)
    disponibles = set(PIEZAS) if piezas_disponibles is None else set(piezas_disponibles)
    sel = Seleccion()
    omitidas: dict[str, list[str]] = defaultdict(list)
    for p in banco.preguntas:
        if p.pendiente:
            sel.pendientes.append(p.id)
            continue
        if p.sesion is not None and p.sesion in excluir:
            sel.excluidas_por_sesion.append(p.id)
            continue
        faltan = [
            r for r in p.requiere
            if not (anexo_disponible(r[len(PREFIJO_ANEXO):], anexos) if r.startswith(PREFIJO_ANEXO)
                    else r in disponibles)
        ]
        if faltan:
            for r in faltan:
                omitidas[r].append(p.id)
            continue
        sel.ejecutar.append(p)
    sel.omitidas_por_pieza = dict(omitidas)
    return sel


@dataclass
class ResultadoPregunta:
    id: str
    tipo: str
    respuesta: str
    herramientas_usadas: list[str] = field(default_factory=list)
    saturado: bool = False
    negativa_por_patron: bool = False  # heurística: requiere revisión manual
    revisar_a_mano: bool = False
    rechazo_falso: bool = False
    herramientas_ok: bool | None = None
    valores: dict[str, bool] = field(default_factory=dict)


def evaluar_respuesta(pregunta: Pregunta, respuesta: str, herramientas_usadas: list[str] | None = None
                      ) -> ResultadoPregunta:
    usadas = list(herramientas_usadas or [])
    negativa = detectar_negativa(respuesta)
    return ResultadoPregunta(
        id=pregunta.id, tipo=pregunta.tipo, respuesta=respuesta, herramientas_usadas=usadas,
        saturado=es_saturado(respuesta), negativa_por_patron=negativa, revisar_a_mano=negativa,
        rechazo_falso=es_rechazo_falso(pregunta, respuesta),
        herramientas_ok=herramientas_correctas(pregunta, usadas),
        valores=valores_encontrados(pregunta, respuesta),
    )


def resumen_corrida(banco: Banco, seleccion: Seleccion, resultados: list[ResultadoPregunta]) -> dict:
    """Formato del resultado de una corrida (serializable a JSON)."""
    elegibles = [r for r in resultados if r.tipo != "fuera_de_alcance" and not r.saturado]
    falsos = [r.id for r in resultados if r.rechazo_falso]
    return {
        "total_banco": len(banco.preguntas),
        "ejecutadas": len(resultados),
        "pendientes": list(seleccion.pendientes),
        "excluidas_por_sesion": list(seleccion.excluidas_por_sesion),
        "omitidas_por_pieza": {k: list(v) for k, v in seleccion.omitidas_por_pieza.items()},
        "saturados": [r.id for r in resultados if r.saturado],
        "rechazo_falso": {
            "ids": falsos,
            "cuenta": len(falsos),
            "base": len(elegibles),  # ejecutadas que no son fuera_de_alcance ni SATURADO
            "tasa": (len(falsos) / len(elegibles)) if elegibles else None,
        },
        "negativas_por_patron_a_revisar": [r.id for r in resultados if r.revisar_a_mano],
        "resultados": [asdict(r) for r in resultados],
    }
