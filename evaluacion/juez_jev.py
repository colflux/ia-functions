"""Juez con JEV de TypeSafe: una pregunta de sí o no (Noul) por criterio sobre la evidencia.

JEV no escribe un veredicto: devuelve la probabilidad de «sí» de cada pregunta. La evidencia va
como estado (datos) y las instrucciones son solo las preguntas fijas de ``evaluacion.rubrica``.

Configuración (entorno del ejecutor, nunca en el código):

- ``TYPESAFE_API_KEY``: la llave (obligatoria).
- ``JUEZ_MODELO``: versión fijada de JEV (por defecto ``jev-1.13.0``), para que dos juicios
  sean comparables.
- ``TYPESAFE_BASE_URL``: opcional; por defecto el de la librería.

Consumo: cada llamada que JEV contesta (con ``usage``) queda en ``usos``, también si su
respuesta no sirve o si en ``por_criterio`` falla una llamada posterior; así el juez puede anotar
en su libro de consumo todo lo facturado, no solo lo de las preguntas que terminan bien. Un error
HTTP no trae ``usage``. Si la llamada pudo cobrarse sin que se conozca su consumo (sin respuesta
a tiempo, HTTP 5xx, una respuesta 2xx que no se pudo leer, una excepción que no es de la
librería, o Ctrl+C a mitad de la llamada), el error lleva ``consumo_perdido`` y el juez anota la
llamada con costo desconocido. Un 4xx (p. ej. 429) no se cobra y no se anota; un error de
conexión sin respuesta HTTP tampoco (la petición no llegó).

Acceso: 401 (llave inválida), 402 (sin crédito) y 403 (sin permiso) lanzan ``ErrorAccesoJev``:
repetir no lo arregla y cada pregunta seguiría fallando, así que el juez se detiene. Una llave
vacía o de plantilla (``llave_de_plantilla``, p. ej. «COMPLETAR») ni siquiera arma el cliente.

Sin reintentos internos (``REINTENTOS = 0``): un reintento dentro de la librería es una llamada
que puede facturarse sin que el juez la vea, y no quedaría en ``consumo_juez.jsonl``. Así cada
llamada facturable pasa por aquí y queda anotada; si JEV falla, la pregunta queda FAILED y el
reintento es volver a correr el mismo comando del juez, que solo vuelve a juzgar las FAILED.
Si cambias cómo se arman las preguntas (``Noul``) o lo que se manda, sube
``evaluacion.rubrica.VERSION_EVIDENCIA``.

La librería registra cuerpos de petición y respuesta si ``TYPESAFE_LOG_LEVEL`` es DEBUG: su
logger se fija en WARNING al importarla, así nunca quedan textos en el log.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any

from typesafe_sdk import (
    Noul, RetryPolicy, TypeSafeAPIConnectionError, TypeSafeAPITimeoutError, TypeSafeClient, TypeSafeError,
)

from evaluacion.rubrica import PREGUNTAS_JUEZ

logging.getLogger("typesafe_sdk").setLevel(logging.WARNING)

PROVEEDOR = "typesafe"
MODELO_POR_DEFECTO = "jev-1.13.0"
TIMEOUT_S = 30.0
REINTENTOS = 0  # ver el docstring: cada llamada facturable debe quedar en el libro
PRESUPUESTO_REINTENTOS_S = 60.0

# Códigos que no se arreglan repitiendo (el juez se detiene ante el primero) y su causa legible.
HTTP_ACCESO = {401: "llave inválida", 402: "sin crédito", 403: "sin permiso"}
CAUSA_INTERRUMPIDA = "interrumpida (Ctrl+C)"

# Valores de plantilla evidentes: la llave nunca se llegó a poner.
_PLANTILLA = re.compile(
    r"COMPLETAR|CHANGE[_ -]?ME|PLACEHOLDER|REEMPLAZ|^(?:x{3,}|\.{3}|…|<.*>|\$\{?\w+\}?|"
    r"(?:tu|su|mi|your)[_ -]?(?:api[_ -]?)?(?:llave|key|clave).*)$", re.IGNORECASE)


def llave_de_plantilla(valor: str | None) -> bool:
    """La llave está vacía o es un valor de plantilla evidente («COMPLETAR», «<llave>», «xxx»,
    «tu_llave»...): llamar con ella solo daría 401."""
    texto = (valor or "").strip().strip("'\"").strip()
    return not texto or bool(_PLANTILLA.search(texto))


@dataclass
class UsoLlamada:
    """Una llamada contestada por JEV. ``modelo_devuelto`` es el nombre que trae la respuesta
    (puede diferir del pedido); ``ok`` es falso si la respuesta no traía probabilidades válidas."""
    modelo_devuelto: str
    tokens_entrada: int = 0
    tokens_salida: int = 0
    ok: bool = True


class ErrorEvaluador(Exception):
    """El juez no pudo responder (la pregunta queda FAILED). El mensaje nunca lleva la llave ni
    texto de la respuesta: solo la clase del error y el código HTTP. ``usos``: las llamadas ya
    contestadas (y facturadas) antes de fallar. ``consumo_perdido``: la última llamada pudo
    cobrarse sin que se conozca su consumo. ``estado_http``: el código, si lo hubo."""

    def __init__(self, mensaje: str, usos: list[UsoLlamada] | None = None, *,
                 consumo_perdido: bool = False, estado_http: int | None = None) -> None:
        super().__init__(mensaje)
        self.usos = list(usos or [])
        self.consumo_perdido = consumo_perdido
        self.estado_http = estado_http


class ErrorAccesoJev(ErrorEvaluador):
    """TypeSafe rechazó la llave (401), no hay crédito (402) o no hay permiso (403), o la llave
    está vacía o es de plantilla (``estado_http`` None): el juez se detiene, no marca FAILED."""

    @property
    def causa(self) -> str:
        return HTTP_ACCESO.get(self.estado_http or 0, "llave vacía o de plantilla")


class ErrorPreparacionJev(Exception):
    """El cliente de TypeSafe no se pudo armar (configuración inválida, p. ej. ``TYPESAFE_BASE_URL``).
    No hubo ninguna petición: nada pudo cobrarse. El mensaje es solo la clase del error."""


class InterrumpidoJev(KeyboardInterrupt):
    """Ctrl+C a mitad de una llamada a JEV. ``usos``: las ya contestadas antes de cortar; la
    llamada en curso pudo cobrarse (consumo desconocido)."""

    def __init__(self, usos: list[UsoLlamada] | None = None) -> None:
        super().__init__(CAUSA_INTERRUMPIDA)
        self.usos = list(usos or [])


def _pudo_cobrarse(exc: TypeSafeError, estado_http: int | None) -> bool:
    """La llamada pudo llegar a JEV y cobrarse sin que se vea su consumo."""
    if isinstance(exc, TypeSafeAPITimeoutError):
        return True
    if isinstance(exc, TypeSafeAPIConnectionError):
        return False  # sin respuesta HTTP: la petición no llegó
    if estado_http is None:
        return True  # error de la librería sin código: no se sabe si llegó
    return estado_http >= 500 or 200 <= estado_http < 300


@dataclass
class RespuestaEvaluador:
    probabilidades: dict[str, float]
    modelo: str  # el devuelto por JEV en la última llamada (o el pedido si no vino)
    tokens_entrada: int = 0
    tokens_salida: int = 0
    llamadas: int = 1
    usos: list[UsoLlamada] = field(default_factory=list)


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
            if llave_de_plantilla(llave):
                raise ErrorAccesoJev("TYPESAFE_API_KEY vacía o de plantilla en el entorno del juez")
            base = (os.environ.get("TYPESAFE_BASE_URL") or "").strip() or None
            self._cliente = TypeSafeClient(
                api_key=llave, model=self.modelo, base_url=base, timeout=TIMEOUT_S,
                retry=RetryPolicy(max_retries=REINTENTOS, timeout=PRESUPUESTO_REINTENTOS_S))
        return self._cliente

    def preparar(self) -> None:
        """Arma el cliente de TypeSafe antes de la primera pregunta (no hace ninguna petición).
        Lanza ``ErrorAccesoJev`` si la llave es de plantilla y ``ErrorPreparacionJev`` si el SDK
        no acepta la configuración (p. ej. ``TYPESAFE_BASE_URL`` inválida)."""
        try:
            self._cliente_real()
        except ErrorAccesoJev:
            raise
        except Exception as exc:  # noqa: BLE001  el mensaje del SDK podría traer la llave: solo la clase
            raise ErrorPreparacionJev(type(exc).__name__) from None

    def evaluar(self, estado: dict[str, Any], criterios: list[str]) -> RespuestaEvaluador:
        """Probabilidad de «sí» de cada criterio. Lanza ``ErrorEvaluador`` si JEV falla o
        responde algo que no es una probabilidad, ``ErrorAccesoJev`` ante 401/402/403 e
        ``InterrumpidoJev`` con Ctrl+C a mitad de una llamada."""
        cliente = self._cliente_real()
        grupos = [[c] for c in criterios] if self.por_criterio else [list(criterios)]
        total = RespuestaEvaluador(probabilidades={}, modelo=self.modelo, llamadas=0)
        usos: list[UsoLlamada] = []
        for grupo in grupos:
            preguntas = {c: Noul(instructions=PREGUNTAS_JUEZ[c].instrucciones,
                                 criteria={"true": PREGUNTAS_JUEZ[c].si, "false": PREGUNTAS_JUEZ[c].no})
                         for c in grupo}
            try:
                respuesta = cliente.system_one(estado, preguntas, model=self.modelo)
            except TypeSafeError as exc:
                # Solo la clase y el código: el cuerpo del error puede traer el texto enviado.
                estado_http = getattr(exc, "status", None)
                estado_http = estado_http if isinstance(estado_http, int) else None
                texto = f"{type(exc).__name__}{f' (HTTP {estado_http})' if estado_http else ''}"
                if estado_http in HTTP_ACCESO:
                    raise ErrorAccesoJev(texto, usos, estado_http=estado_http) from None
                raise ErrorEvaluador(texto, usos, estado_http=estado_http,
                                     consumo_perdido=_pudo_cobrarse(exc, estado_http)) from None
            except KeyboardInterrupt:
                raise InterrumpidoJev(usos) from None
            except Exception as exc:  # no es de la librería: pudo cobrarse; sin el mensaje (puede traer texto)
                raise ErrorEvaluador(f"error {type(exc).__name__}", usos, consumo_perdido=True) from None
            uso = getattr(respuesta, "usage", None)
            devuelto = getattr(respuesta, "model", None)
            llamada = UsoLlamada(modelo_devuelto=devuelto if isinstance(devuelto, str) and devuelto else self.modelo,
                                 tokens_entrada=_entero(getattr(uso, "input_tokens", None)),
                                 tokens_salida=_entero(getattr(uso, "output_tokens", None)))
            usos.append(llamada)
            nouls = getattr(respuesta, "nouls", None) or {}
            for c in grupo:
                p = getattr(nouls.get(c), "noul", None)
                if not isinstance(p, (int, float)) or isinstance(p, bool) or not 0 <= p <= 1:
                    llamada.ok = False
                    raise ErrorEvaluador(f"respuesta sin probabilidad válida para «{c}»", usos)
                total.probabilidades[c] = float(p)
            total.tokens_entrada += llamada.tokens_entrada
            total.tokens_salida += llamada.tokens_salida
            total.modelo = llamada.modelo_devuelto
            total.llamadas += 1
        total.usos = usos
        return total
