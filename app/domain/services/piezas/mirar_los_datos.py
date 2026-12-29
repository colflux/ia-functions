"""Si la pregunta toca datos y el modelo iba a decir que no hay, o a ofrecer buscarlos, sin haberlos consultado, se le
pide una sola vez que los consulte.

A «flujos de CO2 en Palacios» contestaba «voy a consultar las mediciones del sitio» y ahí terminaba; en una pregunta
doble respondía lo de los documentos y decía que «no encontró» datos que nunca buscó.

Solo si es claro que se piden datos (`umbral`): a «¿las quemas sueltan carbono?», que se explica, la mandaba a mirar
mediciones y dejaba de explicarlo.

Lo mismo, sea cual sea el tema, si termina en «voy a buscar…» o si dice que no encontró y ofrece mirar la wiki sin haberla
consultado: después de la respuesta ya no busca nada.

Y si no consultó nada en absoluto: a «¿por qué los páramos son importantes para el agua?» respondía de memoria. Una
respuesta corta, o la que dice que eso no es del proyecto, no se toca."""
import re

from app.domain.services.piezas.dictado import plano
from app.domain.services.piezas.turno import PasoSalida, Turno

TEMA_DATOS = "datos"
HERRAMIENTAS_DE_DATOS = frozenset({
    "listar_sitios", "consultar_mediciones", "consultar_ultima_medicion", "consultar_promedio", "consultar_datos_campo",
    "consultar_mediciones_chat"})
_DE_MEDIR = HERRAMIENTAS_DE_DATOS - {"listar_sitios"}
_DATOS = r"(?:medicion(?:es)?|datos|registros|valores|cifras)"
_NIEGA = re.compile(rf"\bno (?:se )?(?:encontr\w+|hay|tengo|trae\w*|aparec\w+|hall\w+)\b[^.\n]{{0,60}}\b{_DATOS}\b"
                    rf"|\bni (?:los |las |hay )?{_DATOS}\b"  # «no encontré nada sobre eso, ni datos de humedad»
                    rf"|\b{_DATOS}\b[^.\n]{{0,60}}\bno (?:respondi\w+|trae\w*|aparec\w+)\b")
_NO_TIENE = re.compile(rf"\bno (?:tiene\w*|cuenta\w* con|registra\w*)\b[^.\n]{{0,30}}\b{_DATOS}\b")
_UN_SITIO = re.compile(r"\bsitio (?:numero )?\d+")
_ADMITE = re.compile(r"\b(?:no|sin)\b[^.\n]{0,20}\b(?:he|hemos|haber)\b[^.\n]{0,20}\b(?:consultad|revisad|buscad|mirad)[oa]s?\b")
_PROMETE = re.compile(r"\b(?:voy a|vamos a|habria que|haria falta|hace falta|puedo|podria|necesito)\b[^.\n]{0,40}"
                      rf"\b(?:consultar|buscar|revisar|mirar)\b[^.\n]{{0,60}}\b(?:{_DATOS}|sitios?|clima)\b")
_ANUNCIA = re.compile(r"(?<!no )(?<!no lo )(?<!no la )\bvoy a (?:consultar|buscar|revisar|mirar|verificar)\b")
_NO_ENCONTRO = re.compile(r"\bno (?:encontr\w+|aparec\w+|tengo|trae\w*|hay)\b")
_OFRECE_DOCUMENTOS = re.compile(r"\bpuedo (?:buscar|revisar|consultar|mirar)\w*\b[^.\n]{0,50}\b(?:wiki|documentos|entrevistas)\b")
HERRAMIENTA_DOCUMENTOS = "buscar_documentos"
INDICACION_HAZLO = """\
(Nota del chat, no de la persona: esa respuesta anuncia u ofrece una búsqueda que no has hecho, y después de responder ya no puedes \
buscar. Hazla ahora con la herramienta que corresponda y responde con lo que traiga, sin anunciar otras búsquedas y sin \
mencionar esta nota.)"""
INDICACION_FUENTES = """\
(Nota del chat, no de la persona: ibas a responder de memoria, sin consultar nada. Llama ahora a la herramienta que corresponda \
(los documentos, el diccionario o los datos) y responde solo con lo que traiga. Si no trae la respuesta, di que no la encontraste en \
las fuentes de COLFLUX, sin explicarla por tu cuenta y sin mencionar esta nota.)"""
_NO_ES_DEL_PROYECTO = re.compile(r"\bno (?:(?:te )?puedo ayudar\w*|es (?:un )?tema|tiene (?:nada )?que ver|hace parte|respondo)\b|\bsolo respondo\b")
_CORTA = 20  # palabras: «escribe tu medición y te ayudo»
INDICACION = """\
(Nota del chat, no de la persona: ibas a decir que no hay datos, o a ofrecer buscarlos, sin haber consultado las mediciones. Lo que sigue no es la \
respuesta: llama ahora a la herramienta de datos que corresponda, con el lugar o el gas que dijo la persona, y responde con lo que traiga; si ya la consultaste, \
no la repitas. Si preguntan si hay sitios o mediciones en un lugar, también se consulta. Responde también el resto de la pregunta. Si no se contesta con mediciones, respóndela sin ofrecer \
consultas y sin mencionar esta nota.)"""


class MirarLosDatos(PasoSalida):
    pide_consultar = True

    def __init__(self, umbral: float) -> None:
        self._umbral = umbral

    def pedir_de_nuevo(self, turno: Turno, respuesta: str) -> str | None:
        llana = plano(respuesta)
        if _ANUNCIA.search(llana) or (_NO_ENCONTRO.search(llana) and _OFRECE_DOCUMENTOS.search(llana)
                                      and HERRAMIENTA_DOCUMENTOS in {t.name for t in turno.disponibles}
                                      and HERRAMIENTA_DOCUMENTOS not in turno.herramientas_usadas):
            return INDICACION_HAZLO
        de_memoria = INDICACION_FUENTES if self._de_memoria(turno, respuesta, llana) else None
        piden_datos = turno.clasificacion is not None and turno.clasificacion.temas.get(TEMA_DATOS, 0) >= self._umbral
        # «El sitio 105 no tiene mediciones de metano», después de ver solo la lista de sitios o el diccionario.
        # De todo un municipio no hace falta: esa lista ya dice cuántos de sus sitios tienen mediciones.
        niega_de_un_lugar = (_NIEGA.search(llana) and "listar_sitios" in turno.herramientas_usadas) or (
            _NO_TIENE.search(llana) and _UN_SITIO.search(llana))
        if niega_de_un_lugar and not _DE_MEDIR & set(turno.herramientas_usadas) \
                and _DE_MEDIR & {t.name for t in turno.disponibles}:
            return INDICACION
        if not piden_datos or HERRAMIENTAS_DE_DATOS & set(turno.herramientas_usadas) \
                or not HERRAMIENTAS_DE_DATOS & {t.name for t in turno.disponibles}:
            return de_memoria
        return INDICACION if any(p.search(llana) for p in (_NIEGA, _PROMETE, _ADMITE)) else de_memoria

    @staticmethod
    def _de_memoria(turno: Turno, respuesta: str, llana: str) -> bool:
        return (bool({TEMA_DATOS, "documentos", "campo"} & set(turno.temas)) and bool(turno.disponibles) and "carga" not in turno.temas
                and not turno.herramientas_usadas and not any(m.role == "tool" for m in turno.mensajes)
                and len(turno.texto.split()) > 2 and len(respuesta.split()) >= _CORTA and not _NO_ES_DEL_PROYECTO.search(llana))

    def aplicar(self, turno: Turno, respuesta: str) -> str:
        return respuesta
