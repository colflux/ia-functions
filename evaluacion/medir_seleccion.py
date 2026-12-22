"""Comprueba sin gastar qué herramientas y qué prompt recibe cada pregunta en la primera vuelta.

    python -m evaluacion.medir_seleccion --respuestas <ruta>/respuestas.jsonl
    python -m evaluacion.medir_seleccion --respuestas <ruta> --con-sesion   # como si todos la hubieran iniciado
    python -m evaluacion.medir_seleccion --respuestas <ruta> --banco        # además el banco, solo como informe

``--respuestas`` son las probabilidades de JEV que ya guardó ``medir_intencion``. No llama a nadie: cada
pregunta pasa por el orquestador de /chat con la definición de «un-agente», y solo el modelo, las
herramientas, las conversaciones y JEV son dobles. Así la selección de herramientas, el desvío a «carga» y
el armado del prompt son los del motor, no una copia.

Una pregunta está cubierta si en la primera vuelta recibe todas las herramientas de los paquetes
(``por_tema``) de sus temas. La que no tiene probabilidades guardadas (para este modelo y estos textos del
clasificador) no cuenta como cubierta. Las de fuera de tema no tienen temas y no entran en la cuenta.

Los límites salen de las preguntas propias (``intencion/``). El banco solo se informa: no sirve para
elegirlos.

Da dos cifras. La del motor completo cuenta lo que de verdad recibe cada pregunta: un texto fijo no lleva
herramientas y «carga» solo tiene las suyas. La de «solo los límites» es lo que elegirían los temas si todas
llegaran al agente que elige por tema: es la que dice si un límite o un paquete está bien puesto.

Código de salida: 0 si todas las preguntas que preguntan a JEV tenían probabilidades; 1 si faltó alguna;
2 si no se pudo medir.
"""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.adapters.arquitectura.cargador import cargar_arquitectura
from app.domain.arquitectura.catalogo import HERRAMIENTAS, PASO_TEMAS, RUTA_CARGA, RUTA_FUERA, TEMAS
from app.domain.arquitectura.definicion import Agente, Arquitectura, ErrorArquitectura
from app.domain.models import Message, ModelReply, ToolSpec
from app.domain.ports.clasificador_intencion import Clasificacion, ClasificadorIntencion
from app.domain.ports.conversation_repository import ConversationRepository
from app.domain.ports.llm_provider import LLMProvider
from app.domain.ports.tool_provider import ToolProvider
from app.domain.ports.user_directory import UserDirectory
from app.domain.services.agent_orchestrator import AgentOrchestrator
from app.domain.services.piezas.intencion import DetectarTemas
from app.domain.services.piezas.seleccion_herramientas import SeleccionHerramientas
from app.domain.services.piezas.turno import Rastro, Turno
from app.domain.services.tool_registry import ToolRegistry
from evaluacion.medir_intencion import (
    AJUSTE, COMPROBACION, Caso, ErrorMedicion, _textos_clasificador, casos_banco, casos_propios, clave,
    leer_respuestas,
)

ARQUITECTURA = "un-agente"


@dataclass(frozen=True)
class Resultado:
    caso: Caso
    ruta: str | None              # None: contestó un paso con un texto fijo, sin agente
    ofrecidas: tuple[str, ...]
    bloques: tuple[str, ...]
    prompt: str | None            # el que leyó el modelo en la primera vuelta
    probabilidades: dict[str, float]
    sin_probabilidades: bool      # el motor las pidió y no están guardadas
    por_limites: tuple[str, ...] | None  # ver _por_limites; None: sin probabilidades guardadas


# ── dobles ─────────────────────────────────────────────────────────────────

class _Guardadas(ClasificadorIntencion):
    """Contesta con lo guardado para la pregunta en curso."""

    def __init__(self) -> None:
        self.fila: dict[str, Any] | None = None
        self.falto = False

    def clasificar(self, pregunta: str, anterior: str | None = None) -> Clasificacion:
        if self.fila is None:
            self.falto = True
            return Clasificacion(causa="sin probabilidades guardadas")
        return Clasificacion(self.fila["es_del_tema"], dict(self.fila["temas"]))


class _Modelo(LLMProvider):
    def __init__(self) -> None:
        self.prompt: str | None = None

    def converse(self, messages, tools, system=None, solo_texto=False) -> ModelReply:
        if self.prompt is None:
            self.prompt = system
        return ModelReply(text="ok")


class _Herramientas(ToolProvider):
    """Todas las del catálogo, sin nada detrás."""

    def list_tools(self) -> list[ToolSpec]:
        return [ToolSpec(nombre, nombre, {"type": "object", "properties": {}}) for nombre in HERRAMIENTAS]

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return {}


class _Conversaciones(ConversationRepository):
    def __init__(self) -> None:
        self.historial: list[Message] = []

    def recent_messages(self, external_user_id, limit, minutes) -> list[Message]:
        return self.historial

    def save_turn(self, external_user_id, question, answer, tools_used, pending) -> None:
        pass

    def latest_pending(self, external_user_id):
        return None

    def resolve_pending(self, pending_id) -> None:
        pass


class _Usuarios(UserDirectory):
    def usuario_por_token(self, authorization: str):
        return None


# ── medición ───────────────────────────────────────────────────────────────

def _es_probabilidad(valor: Any) -> bool:
    return isinstance(valor, (int, float)) and not isinstance(valor, bool) and 0 <= valor <= 1


def guardadas(ruta: Path) -> dict[str, dict[str, Any]]:
    """Las respuestas utilizables del archivo, por clave. ErrorMedicion si no hay archivo o ninguna."""
    if not ruta.is_file():
        raise ErrorMedicion(f"no existe el archivo de probabilidades «{ruta}» (es el respuestas.jsonl que "
                            "deja medir_intencion)")
    try:
        filas = leer_respuestas(ruta)
    except (OSError, UnicodeDecodeError):
        raise ErrorMedicion(f"no se puede leer «{ruta}» como texto UTF-8") from None
    utiles = {
        f["clave"]: f for f in filas
        if isinstance(f, dict) and f.get("ok") and isinstance(f.get("clave"), str)
        and _es_probabilidad(f.get("es_del_tema")) and isinstance(f.get("temas"), dict)
        and all(_es_probabilidad(f["temas"].get(t)) for t in TEMAS)}
    if not utiles:
        raise ErrorMedicion(f"«{ruta}» no tiene ninguna respuesta de JEV utilizable")
    return utiles


def _agente_por_tema(definicion: Arquitectura) -> Agente:
    for nombre in definicion.entradas["texto"].agentes:
        agente = definicion.agentes[nombre]
        primera = agente.herramientas.primera_vuelta if agente.herramientas else None
        if primera is not None and primera.por_tema is not None:
            return agente
    raise ErrorMedicion(f"«{definicion.nombre}» no elige herramientas por tema (le falta «por_tema»)")


def _por_limites(definicion: Arquitectura, caso: Caso, fila: dict[str, Any] | None) -> tuple[str, ...] | None:
    """Lo que elegirían los temas de la pregunta, sin las respuestas fijas ni el desvío a «carga»: el
    umbral y la selección son los del motor."""
    if fila is None:
        return None
    paso = next(p for p in definicion.entradas["texto"].pasos if p.nombre == PASO_TEMAS)
    seleccion = SeleccionHerramientas(_agente_por_tema(definicion).herramientas)
    turno = Turno(caso.texto, disponibles=seleccion.disponibles(_Herramientas().list_tools()))
    turno.temas = DetectarTemas._desde(Clasificacion(fila["es_del_tema"], fila["temas"]), paso.parametros["umbral"])
    return tuple(t.name for t in seleccion.primera_vuelta(turno))


def medir(definicion: Arquitectura, casos: list[Caso], hechas: dict[str, dict[str, Any]],
          con_sesion: bool = False) -> list[Resultado]:
    """Pasa cada caso por el orquestador de verdad y anota lo que recibió en la primera vuelta."""
    if definicion.clasificador is None or all(p.nombre != PASO_TEMAS for p in definicion.entradas["texto"].pasos):
        raise ErrorMedicion(f"«{definicion.nombre}» no tiene el paso «{PASO_TEMAS}»: no hay límites que comprobar")
    clasificador, conversaciones = _Guardadas(), _Conversaciones()
    modelo = _Modelo()
    orquestador = AgentOrchestrator(
        modelo, ToolRegistry([_Herramientas()]), conversaciones, definicion=definicion,
        clasificador=clasificador, usuarios=_Usuarios())
    textos = _textos_clasificador()
    resultados = []
    registro = logging.getLogger("uvicorn.error")
    nivel = registro.level
    registro.setLevel(logging.ERROR)  # el motor cuenta cada pregunta: aquí solo estorba
    try:
        for caso in casos:
            clasificador.fila = hechas.get(clave(caso, definicion.clasificador.modelo, textos))
            clasificador.falto, modelo.prompt = False, None
            conversaciones.historial = [] if caso.anterior is None else [
                Message(role="user", text=caso.anterior), Message(role="assistant", text="ok")]
            rastro = Rastro()
            orquestador.respond(caso.texto, "medicion", "Bearer medicion" if con_sesion else None, rastro)
            resultados.append(Resultado(
                caso, rastro.ruta, rastro.ofrecidas, rastro.bloques, modelo.prompt,
                dict(rastro.probabilidades), clasificador.falto,
                _por_limites(definicion, caso, clasificador.fila)))
    finally:
        registro.setLevel(nivel)
    return resultados


# ── informe ────────────────────────────────────────────────────────────────

def _decimal(valor: float) -> str:
    return f"{valor:.1f}".replace(".", ",")


def informe(nombre: str, definicion: Arquitectura, resultados: list[Resultado]) -> list[str]:
    agente = _agente_por_tema(definicion)
    paquetes = agente.herramientas.primera_vuelta.por_tema
    del_tema = [r for r in resultados if r.caso.temas]  # las de fuera y las mixtas sin lista no entran
    sin_lista = sum(r.caso.temas is None for r in resultados)
    faltan = [r for r in resultados if r.sin_probabilidades]

    def faltantes(r: Resultado, ofrecidas: tuple[str, ...] | None = None) -> list[str]:
        pedidas = {h for t in r.caso.temas for h in paquetes.get(t, ())}
        return sorted(pedidas - set(r.ofrecidas if ofrecidas is None else ofrecidas))

    no_cubiertas = [r for r in del_tema if not r.sin_probabilidades and faltantes(r)]
    sin_medir = sum(r.sin_probabilidades for r in del_tema)
    lineas = ["", f"== {nombre} ==", f"Preguntas: {len(resultados)}; con temas: {len(del_tema)}"
              + (f"; mixtas sin lista de temas, que no se pueden comprobar: {sin_lista}" if sin_lista else "")]
    cubiertas = len(del_tema) - len(no_cubiertas) - sin_medir
    lineas.append(f"Reciben en la primera vuelta todas las herramientas de sus temas: {cubiertas} de "
                  f"{len(del_tema)}")
    if faltan:
        lineas.append(f"SIN PROBABILIDADES guardadas: {len(faltan)} (no cuentan como cubiertas): "
                      + ", ".join(r.caso.id for r in faltan))

    atendidas = [r for r in del_tema if not r.sin_probabilidades and r.prompt is not None]
    if atendidas:
        promedio = sum(len(r.ofrecidas) for r in atendidas) / len(atendidas)
        lineas.append(f"Herramientas en la primera vuelta: {_decimal(promedio)} en promedio, de "
                      f"{len(HERRAMIENTAS)} ({len(atendidas)} preguntas con temas que llegaron a un agente)")

    con_limites = [r for r in del_tema if r.por_limites is not None]
    if con_limites:
        fuera = [r.caso.id for r in con_limites if faltantes(r, r.por_limites)]
        promedio = sum(len(r.por_limites) for r in con_limites) / len(con_limites)
        lineas.append(f"Solo por los límites: {len(con_limites) - len(fuera)} de {len(del_tema)}, con "
                      f"{_decimal(promedio)} herramientas en promedio"
                      + (f"; faltan {', '.join(fuera)}" if fuera else ""))

    if no_cubiertas:
        lineas.append(f"No las reciben todas ({len(no_cubiertas)}):")
        for r in no_cubiertas:
            motivo = ("contestada con un texto fijo, sin herramientas" if r.prompt is None else
                      f"ruta {r.ruta}" if r.ruta == RUTA_FUERA else "faltan " + ", ".join(faltantes(r)))
            probs = " ".join(f"{t}={p:.2f}" for t, p in r.probabilidades.items())
            lineas.append(f"  {r.caso.id} «{r.caso.texto}» ({'+'.join(sorted(r.caso.temas))}): {motivo}"
                          + (f" [{probs}]" if probs else ""))

    # El prompt por partes es del agente que elige por tema; «carga» tiene el suyo, entero.
    suyas = [r for r in atendidas if r.ruta != RUTA_CARGA]
    opcion = agente.prompt_por_pregunta
    if opcion is None or not suyas:
        return lineas
    lineas.append(f"Prompt del agente «{agente.nombre}» ({len(suyas)} preguntas con temas; las demás fueron a "
                  "otro agente o no llegaron a uno)")
    if not opcion.activo:
        lineas.append("  «prompt_por_pregunta» está apagado: va completo")
    for bloque in opcion.bloques:
        lineas.append(f"  con el bloque «{bloque.nombre}»: {sum(bloque.nombre in r.bloques for r in suyas)}")
    completo = len(agente.prompt)
    media = sum(len(r.prompt) for r in suyas) / len(suyas)
    lineas.append(f"  texto: {media:.0f} caracteres en promedio, de {completo} del prompt completo; se ahorran "
                  f"{completo - media:.0f} ({_decimal(100 * (completo - media) / completo)} %) en la primera vuelta")
    return lineas


# ── comando ────────────────────────────────────────────────────────────────

def _argumentos(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m evaluacion.medir_seleccion", description=__doc__.split("\n")[0])
    p.add_argument("--respuestas", type=Path, required=True,
                   help="respuestas.jsonl que dejó medir_intencion (solo se lee)")
    p.add_argument("--arquitectura", default=ARQUITECTURA, help=f"definición a comprobar ({ARQUITECTURA})")
    p.add_argument("--con-sesion", action="store_true", help="mide como si la persona hubiera iniciado sesión")
    p.add_argument("--banco", action="store_true", help="informa además el banco (no sirve para elegir límites)")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    a = _argumentos(argv)
    try:
        definicion = cargar_arquitectura(a.arquitectura)
        _agente_por_tema(definicion)
        hechas = guardadas(a.respuestas)
        propias = [*casos_propios(AJUSTE), *casos_propios(COMPROBACION)]
        conjuntos = [("preguntas propias", propias, [])]
        if a.banco:
            conjuntos.append(("banco", casos_banco(), ["Solo informe: el banco no sirve para elegir límites."]))
        print(f"Arquitectura {definicion.nombre}, {'con' if a.con_sesion else 'sin'} sesión. No se llama a nadie.")
        incompleto = False
        for nombre, casos, notas in conjuntos:
            resultados = medir(definicion, casos, hechas, a.con_sesion)
            incompleto |= any(r.sin_probabilidades for r in resultados)
            lineas = informe(nombre, definicion, resultados)
            print("\n".join(lineas[:2] + notas + lineas[2:]))
        return 1 if incompleto else 0
    except (ErrorMedicion, ErrorArquitectura) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
