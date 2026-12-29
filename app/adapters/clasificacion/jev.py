"""Clasificador de tema e intención con JEV, de TypeSafe.

Una sola llamada por pregunta con cinco preguntas de sí o no: si es del tema y una por cada tema.
JEV devuelve la probabilidad de «sí» de cada una. Lo que escribe la persona va en el estado (datos),
nunca en las instrucciones, que salen de app/arquitecturas/prompts/clasificador/.

Quien espera es una persona en el chat: plazo corto, sin reintentos, y tras varias fallas seguidas
se deja de llamar por un rato. Cualquier falla es «no disponible», nunca una excepción.

También revisa si los textos de unas guías explican lo que pide la persona, con una llamada por texto,
todas a la vez y con un plazo más corto.

A JEV solo le llegan la pregunta, la anterior y, en la revisión, esos textos. En el registro quedan las probabilidades y la causa
de la falla.
"""
import json
import logging
import queue
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from importlib.resources import files
from types import MappingProxyType
from typing import Any

import httpx2
from typesafe_sdk import (
    Noul, RetryPolicy, SystemOneResponse, TypeSafeAPIConnectionError, TypeSafeAPIError,
    TypeSafeAPIResponseValidationError, TypeSafeClient,
)

from app.adapters.llm.consumo import construir_consumo
from app.adapters.llm.errores import causa
from app.domain.models import Consumo
from app.domain.ports.clasificador_intencion import (
    TEMAS, Clasificacion, ClasificadorIntencion, RevisionGuias,
)

PROVEEDOR = "typesafe"
ES_DEL_TEMA = "es_del_tema"
PREGUNTAS = (ES_DEL_TEMA, *TEMAS)
EXPLICA = "explica"
CARPETA_TEMAS, CARPETA_GUIAS = "clasificador", "revision_guias"

PLAZO_S = 3.0           # espera total de una pregunta, con conexión incluida
# La librería cierra una conexión ociosa a los 5 s (valor de httpx2). Con 30 s, dos preguntas
# separadas por unos segundos reusan la conexión y se ahorra el apretón TLS. Una conexión que el
# servidor cierra antes la detecta httpcore2 al reusarla y abre otra: no hace falta reintentar.
CONEXION_OCIOSA_S = 30.0
FALLAS_SEGUIDAS = 3     # tras estas se deja de llamar
PAUSA_S = 60.0          # y este rato después se prueba con una sola pregunta
MAX_PREGUNTA = 2000     # caracteres que se mandan; un mensaje más largo se clasifica por su comienzo
MAX_ANTERIOR = 500
PLAZO_GUIAS_S = 1.0     # las guías se revisan con la persona ya esperando: si no alcanza, van sin revisar
MAX_TEXTO = 4000        # de cada guía; los fragmentos de la wiki no llegan a 2.000

_VERSION_FIJADA = re.compile(r"jev-\d+\.\d+\.\d+")
_PLANTILLA = re.compile(r"COMPLETAR|CHANGE[_ -]?ME|^<.*>$|^x{3,}$", re.IGNORECASE)

logger = logging.getLogger("uvicorn.error")


def _sin_respuestas_ajenas(registro: logging.LogRecord) -> bool:
    """El único aviso de la librería en WARNING copia nombres que vienen en la respuesta."""
    return not str(registro.msg).startswith("Ignoring answer")


# En DEBUG estas librerías escriben el cuerpo de la petición y las cabeceras de la respuesta.
for _nombre in ("typesafe_sdk", "httpx2", "httpcore2"):
    logging.getLogger(_nombre).setLevel(logging.WARNING)
logging.getLogger("typesafe_sdk").addFilter(_sin_respuestas_ajenas)


def falta_llave(llave: str | None) -> bool:
    """Vacía o con el valor de plantilla de .env.example: llamar con ella solo daría 401."""
    llave = (llave or "").strip()
    return not llave or bool(_PLANTILLA.search(llave))


def _texto(carpeta: str, nombre: str) -> str:
    ruta = files("app.arquitecturas").joinpath("prompts", carpeta, f"{nombre}.txt")
    return ruta.read_text(encoding="utf-8").strip()


def _cargar_pregunta(carpeta: str, nombre: str) -> Noul:
    """Cada archivo trae tres párrafos: «Pregunta:», «Sí:» y «No:»."""
    partes = _texto(carpeta, nombre).split("\n\n")
    if [p.split(":")[0] for p in partes] != ["Pregunta", "Sí", "No"]:
        raise ValueError(f"prompts/{carpeta}/{nombre}.txt debe traer los párrafos «Pregunta:», «Sí:» y «No:»")
    pregunta, si, no = partes
    return Noul(instructions=f"{_texto(carpeta, 'instrucciones')}\n\n{pregunta}",
                criteria={"true": si.removeprefix("Sí:").strip(), "false": no.removeprefix("No:").strip()})


class _Pausa:
    """Deja de llamar tras varias fallas seguidas. Al terminar la pausa pasa una sola pregunta: si
    sale bien vuelve todo; si falla, otra pausa. Las demás no esperan a esa prueba."""

    def __init__(self, fallas: int, segundos: float, reloj: Callable[[], float]) -> None:
        self._limite, self._segundos, self._reloj = fallas, segundos, reloj
        self._fallas = 0
        self._hasta = 0.0
        self._candado = threading.Lock()

    def permite(self) -> bool:
        with self._candado:
            if self._fallas < self._limite:
                return True
            ahora = self._reloj()
            if ahora < self._hasta:
                return False
            self._hasta = ahora + self._segundos
            return True

    def exito(self) -> None:
        with self._candado:
            self._fallas = 0

    def falla(self) -> bool:
        """True si con esta falla se deja de llamar."""
        with self._candado:
            self._fallas += 1
            if self._fallas < self._limite:
                return False
            self._hasta = self._reloj() + self._segundos
            return True


class ClasificadorJev(ClasificadorIntencion):
    def __init__(self, api_key: str, modelo: str, *, plazo_s: float = PLAZO_S,
                 fallas_seguidas: int = FALLAS_SEGUIDAS, pausa_s: float = PAUSA_S,
                 reloj: Callable[[], float] = time.monotonic) -> None:
        """`modelo` es una versión fijada («jev-1.13.0»): con un alias, los umbrales medidos
        dejarían de valer sin aviso."""
        if not _VERSION_FIJADA.fullmatch(modelo):
            raise ValueError("El modelo del clasificador debe ser una versión fijada de JEV, como «jev-1.13.0»")
        self._modelo = modelo
        self._plazo_s = plazo_s
        self._pausa_s = pausa_s
        self._plazo_guias_s = min(plazo_s, PLAZO_GUIAS_S)
        self._pausa = _Pausa(fallas_seguidas, pausa_s, reloj)
        # Aparte: con su plazo más corto falla antes, y no debe dejar sin clasificar las preguntas.
        self._pausa_guias = _Pausa(fallas_seguidas, pausa_s, reloj)
        self._preguntas = {nombre: _cargar_pregunta(CARPETA_TEMAS, nombre) for nombre in PREGUNTAS}
        self._pregunta_guias = {EXPLICA: _cargar_pregunta(CARPETA_GUIAS, EXPLICA)}
        self._cliente = None if falta_llave(api_key) else self._crear_cliente(api_key)

    def _crear_cliente(self, api_key: str) -> TypeSafeClient | None:
        try:
            http = httpx2.Client(timeout=self._plazo_s, limits=httpx2.Limits(
                max_connections=100, max_keepalive_connections=20, keepalive_expiry=CONEXION_OCIOSA_S))
            return TypeSafeClient(api_key=api_key, model=self._modelo, timeout=self._plazo_s,
                                  retry=RetryPolicy(max_retries=0), http_client=http)
        except Exception as exc:  # p. ej. una llave con espacios o caracteres raros
            logger.warning("CLASIFICADOR no se pudo preparar: %s", causa(exc))
            return None

    def clasificar(self, pregunta: str, anterior: str | None = None) -> Clasificacion:
        if self._cliente is None:
            logger.warning("CLASIFICADOR no disponible: sin llave válida")
            return Clasificacion(causa="sin llave válida")
        if not self._pausa.permite():
            logger.info("CLASIFICADOR no disponible: en pausa por fallas seguidas")
            return Clasificacion(causa="en pausa por fallas seguidas")

        estado: dict[str, Any] = {"pregunta": pregunta[:MAX_PREGUNTA]}
        if anterior:
            estado["contexto"] = {"pregunta_anterior": anterior[:MAX_ANTERIOR]}
        inicio = time.monotonic()
        try:
            respuesta = _recoger(self._lanzar(estado, self._preguntas), inicio + self._plazo_s)
        except Exception as exc:
            return self._fallida(_causa(exc), self._consumo_de_falla(exc, estado, inicio, self._preguntas))

        uso = respuesta.usage
        consumo = self._consumo(estado, inicio, uso.input_tokens, uso.output_tokens, self._preguntas)
        probabilidades = _probabilidades(respuesta)
        if probabilidades is None:
            return self._fallida("respuesta ilegible", consumo)
        self._pausa.exito()
        logger.info("CLASIFICADOR %s", " ".join(f"{n}={p:.2f}" for n, p in probabilidades.items()))
        return Clasificacion(es_del_tema=probabilidades[ES_DEL_TEMA],
                             temas=MappingProxyType({t: probabilidades[t] for t in TEMAS}), consumo=consumo)

    def revisar_guias(self, pregunta: str, textos: Sequence[str], anterior: str | None = None) -> RevisionGuias:
        if self._cliente is None or not textos:
            return RevisionGuias(causa="sin llave válida" if textos else "sin textos")
        if not self._pausa_guias.permite():
            return RevisionGuias(causa="en pausa por fallas seguidas")

        contexto = {"contexto": {"pregunta_anterior": anterior[:MAX_ANTERIOR]}} if anterior else {}
        estados = [{"pregunta": pregunta[:MAX_PREGUNTA], "texto": t[:MAX_TEXTO], **contexto} for t in textos]
        inicio = time.monotonic()
        buzones = [self._lanzar(estado, self._pregunta_guias) for estado in estados]
        probabilidades, consumos, falla = [], [], ""
        for estado, buzon in zip(estados, buzones):
            try:
                respuesta = _recoger(buzon, inicio + self._plazo_guias_s)
            except Exception as exc:
                falla = _causa(exc)
                consumos.append(self._consumo_de_falla(exc, estado, inicio, self._pregunta_guias))
                continue
            uso, noul = respuesta.usage, respuesta.nouls.get(EXPLICA)
            consumos.append(self._consumo(estado, inicio, uso.input_tokens, uso.output_tokens, self._pregunta_guias))
            if noul is None or not 0 <= noul.noul <= 1:
                falla = "respuesta ilegible"
            else:
                probabilidades.append(float(noul.noul))
        consumo = _sumar(consumos)
        if falla:
            self._pausa_guias.falla()
            logger.warning("GUIAS no disponible: %s", falla)
            return RevisionGuias(causa=falla, consumo=consumo)
        self._pausa_guias.exito()
        logger.info("GUIAS %s", " ".join(f"{p:.2f}" for p in probabilidades))
        return RevisionGuias(tuple(probabilidades), consumo=consumo)

    def _lanzar(self, estado: Mapping[str, Any], preguntas: Mapping[str, Noul]) -> queue.SimpleQueue:
        """La llamada en un hilo daemon: si queda colgado, no demora el cierre."""
        buzon: queue.SimpleQueue = queue.SimpleQueue()

        def correr() -> None:
            try:
                buzon.put((self._cliente.system_one(estado, preguntas, model=self._modelo), None))
            except Exception as exc:
                buzon.put((None, exc))

        threading.Thread(target=correr, name="clasificador-jev", daemon=True).start()
        return buzon

    def _fallida(self, motivo: str, consumo: Consumo) -> Clasificacion:
        en_pausa = self._pausa.falla()
        logger.warning("CLASIFICADOR no disponible: %s%s", motivo,
                       f"; no se vuelve a llamar en {self._pausa_s:.0f} s" if en_pausa else "")
        return Clasificacion(causa=motivo, consumo=consumo)

    def _consumo(self, estado: Mapping[str, Any], inicio: float, entrada: int | None,
                 salida: int | None, preguntas: Mapping[str, Noul]) -> Consumo:
        largo = sum(len(p.model_dump_json()) for p in preguntas.values()) + len(json.dumps(estado, ensure_ascii=False))
        return construir_consumo(PROVEEDOR, self._modelo, inicio, entrada, salida, largo)

    def _consumo_de_falla(self, exc: Exception, estado: Mapping[str, Any], inicio: float,
                          preguntas: Mapping[str, Noul]) -> Consumo:
        """Una petición rechazada o que no llegó no se cobra. Las demás pudieron cobrarse sin que
        se sepa cuánto: se anota la estimación, para que la alerta diaria no las pierda."""
        if _pudo_cobrarse(exc):
            return self._consumo(estado, inicio, None, None, preguntas)
        return Consumo(proveedor=PROVEEDOR, modelo=self._modelo, latencia_s=round(time.monotonic() - inicio, 3),
                       costo_usd=0.0)


def _recoger(buzon: queue.SimpleQueue, hasta: float) -> SystemOneResponse:
    """Lo que respondió la llamada, sin pasar de `hasta`. El plazo de la librería es por operación de red
    y no cubre el DNS ni una respuesta que llega a goteo; este es el total."""
    try:
        respuesta, error = buzon.get(timeout=max(hasta - time.monotonic(), 0.001))
    except queue.Empty:
        raise TimeoutError from None
    if error is not None:
        raise error
    return respuesta


def _sumar(consumos: list[Consumo]) -> Consumo:
    """Las llamadas de una revisión como una sola. Van a la vez: la espera es la de la más lenta."""
    costos = [c.costo_usd for c in consumos]
    return Consumo(consumos[0].proveedor, consumos[0].modelo, sum(c.tokens_entrada for c in consumos),
                   sum(c.tokens_salida for c in consumos), max(c.latencia_s for c in consumos),
                   None if None in costos else sum(costos), any(c.estimado for c in consumos))


def _pudo_cobrarse(exc: Exception) -> bool:
    if isinstance(exc, TimeoutError):  # incluye el de la librería
        return True
    if isinstance(exc, TypeSafeAPIConnectionError):
        return False
    return not (isinstance(exc, TypeSafeAPIError) and 400 <= exc.status < 500)


def _causa(exc: Exception) -> str:
    if isinstance(exc, TimeoutError):
        return "tiempo agotado"
    if isinstance(exc, TypeSafeAPIResponseValidationError):
        return "respuesta ilegible"
    if isinstance(exc, TypeSafeAPIError):
        exc.status_code = exc.status  # el nombre con el que `causa` busca el código HTTP
    return causa(exc)


def _probabilidades(respuesta: SystemOneResponse) -> dict[str, float] | None:
    """Las cinco, o None si falta alguna o no es una probabilidad (NaN tampoco pasa)."""
    nouls = respuesta.nouls
    if not all(n in nouls and 0 <= nouls[n].noul <= 1 for n in PREGUNTAS):
        return None
    return {n: float(nouls[n].noul) for n in PREGUNTAS}
