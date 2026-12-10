"""Juez con JEV de TypeSafe: una pregunta de sí o no (Noul) por criterio sobre la evidencia.

JEV no escribe un veredicto: devuelve la probabilidad de «sí» de cada pregunta. La evidencia va
como estado (datos) y las instrucciones son solo las preguntas fijas de ``evaluacion.rubrica``.

Configuración (entorno del ejecutor, nunca en el código):

- ``TYPESAFE_API_KEY``: la llave (obligatoria).
- ``JUEZ_MODELO``: versión fijada de JEV (por defecto ``jev-1.13.0``), para que dos juicios
  sean comparables.
- ``TYPESAFE_BASE_URL``: opcional; por defecto el de la librería.

La librería registra cuerpos de petición y respuesta si ``TYPESAFE_LOG_LEVEL`` es DEBUG: su
logger se fija en WARNING al importarla, así nunca quedan textos en el log.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any

from typesafe_sdk import Noul, RetryPolicy, TypeSafeClient, TypeSafeError

from evaluacion.rubrica import PREGUNTAS_JUEZ

logging.getLogger("typesafe_sdk").setLevel(logging.WARNING)

PROVEEDOR = "typesafe"
MODELO_POR_DEFECTO = "jev-1.13.0"
TIMEOUT_S = 30.0
REINTENTOS = 2
PRESUPUESTO_REINTENTOS_S = 60.0


class ErrorEvaluador(Exception):
    """El juez no pudo responder (la pregunta queda FAILED). El mensaje nunca lleva la llave."""


@dataclass
class RespuestaEvaluador:
    probabilidades: dict[str, float]
    modelo: str
    tokens_entrada: int = 0
    tokens_salida: int = 0
    llamadas: int = 1


def modelo_configurado() -> str:
    return (os.environ.get("JUEZ_MODELO") or "").strip() or MODELO_POR_DEFECTO


def _entero(valor: Any) -> int:
    return valor if isinstance(valor, int) and not isinstance(valor, bool) and valor >= 0 else 0


class EvaluadorJev:
    """Pregunta a JEV los criterios que aplican, en una sola llamada o uno por llamada."""

    def __init__(self, modelo: str | None = None, cliente: Any = None, por_criterio: bool = False) -> None:
        self.modelo = modelo or modelo_configurado()
        self.por_criterio = por_criterio
        self._cliente = cliente

    def _cliente_real(self) -> Any:
        if self._cliente is None:
            llave = (os.environ.get("TYPESAFE_API_KEY") or "").strip()
            if not llave:
                raise ErrorEvaluador("falta TYPESAFE_API_KEY en el entorno del juez")
            base = (os.environ.get("TYPESAFE_BASE_URL") or "").strip() or None
            self._cliente = TypeSafeClient(
                api_key=llave, model=self.modelo, base_url=base, timeout=TIMEOUT_S,
                retry=RetryPolicy(max_retries=REINTENTOS, timeout=PRESUPUESTO_REINTENTOS_S))
        return self._cliente

    def evaluar(self, estado: dict[str, Any], criterios: list[str]) -> RespuestaEvaluador:
        """Probabilidad de «sí» de cada criterio. Lanza ``ErrorEvaluador`` si JEV falla o
        responde algo que no es una probabilidad."""
        grupos = [[c] for c in criterios] if self.por_criterio else [list(criterios)]
        total = RespuestaEvaluador(probabilidades={}, modelo=self.modelo, llamadas=0)
        for grupo in grupos:
            preguntas = {c: Noul(instructions=PREGUNTAS_JUEZ[c].instrucciones,
                                 criteria={"true": PREGUNTAS_JUEZ[c].si, "false": PREGUNTAS_JUEZ[c].no})
                         for c in grupo}
            try:
                respuesta = self._cliente_real().system_one(estado, preguntas, model=self.modelo)
            except TypeSafeError as exc:
                # Solo la clase y el código: el cuerpo del error puede traer el texto enviado.
                estado_http = getattr(exc, "status", None)
                raise ErrorEvaluador(f"{type(exc).__name__}"
                                     f"{f' (HTTP {estado_http})' if estado_http else ''}") from None
            for c in grupo:
                noul = respuesta.nouls.get(c)
                p = getattr(noul, "noul", None)
                if not isinstance(p, (int, float)) or isinstance(p, bool) or not 0 <= p <= 1:
                    raise ErrorEvaluador(f"respuesta sin probabilidad válida para «{c}»")
                total.probabilidades[c] = float(p)
            uso = getattr(respuesta, "usage", None)
            total.tokens_entrada += _entero(getattr(uso, "input_tokens", None))
            total.tokens_salida += _entero(getattr(uso, "output_tokens", None))
            total.modelo = getattr(respuesta, "model", None) or total.modelo
            total.llamadas += 1
        return total
