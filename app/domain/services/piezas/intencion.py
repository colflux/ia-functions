"""Los pasos que deciden si la pregunta es del tema, qué temas toca y qué agente la atiende.

Todos usan la misma clasificación, que se pide una sola vez por pregunta y vive en su Turno. Antes
de pedirla se miran dos reglas en código que no gastan: el pedido (o la aceptación) del Excel y el
dictado evidente de una medición.

Quien no tiene conversación propia se clasifica solo por su pregunta: el historial no es suyo.

Ante la duda nadie elige ruta y la pregunta sigue por «por_defecto», el agente general: rechazar una
pregunta válida, o dejarla en un agente sin la herramienta correcta, es peor que atenderla como hoy.
"""
import logging

from app.domain.arquitectura.catalogo import RUTA_CARGA, RUTA_FUERA, RUTA_MIXTA, TEMAS
from app.domain.models import Message
from app.domain.ports.clasificador_intencion import Clasificacion, ClasificadorIntencion
from app.domain.services.bienvenida import BIENVENIDA, respuesta_fija
from app.domain.services.piezas.dictado import es_dictado_evidente
from app.domain.services.piezas.oferta_excel import acepta_excel, pide_excel
from app.domain.services.piezas.turno import ElegirRuta, PasoEntrada, Turno

logger = logging.getLogger("uvicorn.error")

REGLA_EXCEL, REGLA_DICTADO = "excel", "dictado"


def conversacion_previa(historial: list[Message], texto_fuera: str | None = None) -> tuple[bool, str | None]:
    """(si ya se venía conversando, la última pregunta que da contexto). Ni un saludo ni una pregunta
    que recibió `texto_fuera` (el de la ruta «fuera») abren conversación o dan contexto; «confirmo» y
    el «sí» al Excel la siguen, pero no dicen de qué se hablaba."""
    sigue, anterior = False, None
    for i, mensaje in enumerate(historial):
        texto = (mensaje.text or "").strip()
        if mensaje.role != "user" or not texto:
            continue
        respuesta = historial[i + 1] if i + 1 < len(historial) else None
        if texto_fuera and respuesta and respuesta.role == "assistant" and respuesta.text == texto_fuera:
            continue
        if texto.lower() == "confirmo" or acepta_excel(texto, historial[:i]):
            sigue = True
        elif respuesta_fija(texto) != BIENVENIDA:
            sigue, anterior = True, texto
    return sigue, anterior


def _previa(turno: Turno) -> tuple[bool, str | None]:
    """La conversación previa de quien pregunta."""
    if turno.sin_conversacion_propia:
        return False, None
    return conversacion_previa(turno.historial, turno.texto_fuera)


def pregunta_anterior(turno: Turno) -> str | None:
    """La que da contexto a un seguimiento, si la hay."""
    return _previa(turno)[1]


def _regla(turno: Turno) -> str | None:
    # El Excel lo atiende el general, que tiene todas las herramientas que exportan: el historial
    # guarda los textos, no qué agente contestó la pregunta anterior.
    if turno.acepta_excel or pide_excel(turno.texto):
        return REGLA_EXCEL
    return REGLA_DICTADO if es_dictado_evidente(turno.texto) else None


class _PasoQueClasifica(PasoEntrada):
    def __init__(self, clasificador: ClasificadorIntencion | None, umbral: float, exige_texto: bool = False) -> None:
        """Con `exige_texto`, un mensaje sin letras ni números («?») queda sin clasificar y no gasta."""
        if clasificador is None:
            raise ValueError("Los pasos «filtro_tema», «clasificar_intencion» y «detectar_temas» necesitan un "
                             "clasificador")
        self._clasificador = clasificador
        self._umbral = umbral
        self._exige_texto = exige_texto

    def _clasificar(self, turno: Turno) -> Clasificacion:
        if self._exige_texto and not any(c.isalnum() for c in turno.texto):
            return Clasificacion(causa="sin letras ni números")
        if turno.clasificacion is None:
            _, anterior = _previa(turno)
            try:
                turno.clasificacion = self._clasificador.clasificar(turno.texto, anterior)
            except Exception as exc:  # el puerto promete no lanzar; el chat no depende de esa promesa
                logger.warning("CLASIFICADOR falló (%s): la pregunta sigue sin clasificar", type(exc).__name__)
                turno.clasificacion = Clasificacion(causa="falla del clasificador")
        return turno.clasificacion

    @staticmethod
    def _desde(clasificacion: Clasificacion, umbral: float) -> tuple[str, ...]:
        """Los temas que llegan a ese umbral."""
        return tuple(t for t in TEMAS if clasificacion.temas.get(t, 0) >= umbral)

    @staticmethod
    def _por_regla(turno: Turno, regla: str) -> ElegirRuta | None:
        """Lo que se decide sin clasificar: el dictado va a «carga»; el Excel sigue al general, sin temas."""
        logger.info("INTENCION por regla: %s", regla)
        if regla != REGLA_DICTADO:
            return None
        turno.temas = (RUTA_CARGA,)
        return ElegirRuta(RUTA_CARGA)


class FiltroTema(_PasoQueClasifica):
    """Lleva a «fuera» lo que casi seguro no es del tema. Lo que sigue una conversación nunca se
    rechaza: «¿y en el 7?», sola, no parece del tema."""

    def decidir(self, turno: Turno) -> ElegirRuta | None:
        if _regla(turno):
            return None
        clasificacion = self._clasificar(turno)
        if not clasificacion.disponible or clasificacion.es_del_tema >= self._umbral:
            return None
        sigue, _ = _previa(turno)
        return None if sigue else ElegirRuta(RUTA_FUERA, final=True)


class ClasificarIntencion(_PasoQueClasifica):
    """Elige la ruta del tema de la pregunta, o la mixta si toca varios. Una mixta con carga va al
    general: registrar una medición no se mezcla con otra cosa."""

    def decidir(self, turno: Turno) -> ElegirRuta | None:
        regla = _regla(turno)
        if regla:
            return self._por_regla(turno, regla)
        clasificacion = self._clasificar(turno)
        if not clasificacion.disponible:
            return None
        turno.temas = self._desde(clasificacion, self._umbral)
        if len(turno.temas) == 1:
            return ElegirRuta(turno.temas[0])
        if turno.temas and RUTA_CARGA not in turno.temas:
            return ElegirRuta(RUTA_MIXTA)
        return None


class DetectarTemas(_PasoQueClasifica):
    """Anota los temas de la pregunta, con los que el agente que responde elige sus herramientas (`por_tema`).
    No reparte entre agentes: solo desvía a «carga» un dictado evidente, o lo que casi seguro es registrar
    una medición y nada más. «¿Cómo reporto información?» también se parece a documentos, y se queda."""

    def __init__(self, clasificador: ClasificadorIntencion | None, umbral: float, umbral_carga: float) -> None:
        super().__init__(clasificador, umbral, exige_texto=True)
        self._umbral_carga = umbral_carga

    def decidir(self, turno: Turno) -> ElegirRuta | None:
        regla = _regla(turno)
        if regla:
            return self._por_regla(turno, regla)
        clasificacion = self._clasificar(turno)
        if not clasificacion.disponible:
            return None
        turno.temas = self._desde(clasificacion, self._umbral)
        claros = self._desde(clasificacion, self._umbral_carga)
        return ElegirRuta(RUTA_CARGA) if claros == (RUTA_CARGA,) else None
