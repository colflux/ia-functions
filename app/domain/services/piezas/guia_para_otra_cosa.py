"""Si la persona pide cómo hacer algo, no le entrega al modelo los pasos de una guía que es para otra cosa.

A «¿cómo hago para que el proyecto vaya a mi vereda?» daba los pasos para reportar una observación y prometía una
visita. Decírselo al modelo, en el prompt o junto al resultado, no bastó. Aquí el clasificador revisa cada fragmento
de la wiki. De una página en la que ninguno explica lo que piden solo llegan el título y sus fechas y lugares, que
sirven igual: «¿cómo me inscribo al diplomado?» no tiene pasos, pero sí se sabe que es presencial.

Se revisa por página y no por fragmento: los requisitos de una guía van en uno y los pasos en otro.

No se revisa, y al modelo solo le va el recordatorio, si el clasificador no responde o si la pregunta tiene además
otro tema claro («¿cómo reporto y qué temperatura hay?»), que no se ha medido. Al clasificador solo van páginas
públicas de la wiki: nunca un archivo subido por alguien."""
import logging
import re
from typing import Any

from app.domain.ports.clasificador_intencion import ClasificadorIntencion, RevisionGuias
from app.domain.services.piezas.dictado import plano
from app.domain.services.piezas.intencion import pregunta_anterior
from app.domain.services.piezas.turno import Ajuste, Turno

logger = logging.getLogger("uvicorn.error")

HERRAMIENTA_DOCUMENTOS = "buscar_documentos"
OTROS_TEMAS = ("datos", "campo")
NOTA_PASOS = ("La persona pide cómo hacer algo. Antes de responder, compara lo que pide con el título y el objetivo de cada "
              "guía. Si la guía es para otra cosa, responde solo que no encontraste cómo hacer lo que pide y, en una frase, "
              "para qué es la guía: no escribas sus pasos, porque creería que con ellos lo consigue.")
NOTA_NINGUNA = ("Ya se revisó: ninguna de estas páginas explica cómo hacer lo que pide la persona, y por eso van sin su "
                "contenido. Dile que no encontraste cómo hacerlo y, si puede servirle, nombra en una frase la página más "
                "cercana por su título, con su fecha y lugar si los trae. No des pasos ni canales, ni prometas que alguien "
                "lo hará.")
SIN_CONTENIDO = "(Esta página es para otra cosa: no explica cómo hacer lo que pide la persona.)"
_PIDE_COMO = re.compile(
    r"\bcomo (?:hago|hacer|hacemos|puedo|podemos|podria|consigo|pido|logro|participo|reporto|accedo|se (?:hace|pide|puede)"
    r"|me|les)\b|\bque (?:hago|(?:debo|tengo que|hay que|toca) hacer)\b|\ba quien\b")
# Los datos de cada tarjeta, como los guarda la wiki.
_FECHA_O_LUGAR = re.compile(r"^(?:Fecha|Lugar) de [^:\n]+:.*$", re.MULTILINE)


class GuiaParaOtraCosa(Ajuste):
    def __init__(self, clasificador: ClasificadorIntencion | None, umbral: float, otro_tema: float) -> None:
        """`umbral`: desde esa probabilidad, el fragmento explica lo que piden. `otro_tema`: si «datos» o «campo»
        llega ahí, la pregunta pide algo más y no se revisa."""
        if clasificador is None:
            raise ValueError("La pieza «guia_para_otra_cosa» necesita un clasificador")
        self._clasificador = clasificador
        self._umbral = umbral
        self._otro_tema = otro_tema

    def ajustar_en_turno(self, turno: Turno, herramienta: str, resultado: dict[str, Any],
                         argumentos: dict[str, Any] | None = None) -> dict[str, Any]:
        filas = resultado.get("resultados")
        if herramienta != HERRAMIENTA_DOCUMENTOS or not filas or not _PIDE_COMO.search(plano(turno.texto)):
            return resultado
        de_la_wiki = [f for f in filas if _es_publica(f)]
        revision = self._revisar(turno, de_la_wiki)
        if not revision.disponible:
            return {**resultado, "nota_pasos": NOTA_PASOS}
        sirven = {_pagina(f) for f, p in zip(de_la_wiki, revision.probabilidades) if p >= self._umbral}
        otras = {_pagina(f) for f in de_la_wiki} - sirven
        logger.info("GUIAS sirven: %d, para otra cosa: %d", len(sirven), len(otras))
        if not otras:
            return resultado
        quedan, puestas = [], set()
        for fila in filas:
            pagina = _pagina(fila)
            if pagina not in otras:
                quedan.append(fila)
            elif pagina not in puestas:
                puestas.add(pagina)
                quedan.append(_sin_pasos(fila, [f for f in filas if _pagina(f) == pagina]))
        ajustado = {**resultado, "resultados": quedan}
        return ajustado if sirven else {**ajustado, "nota_pasos": NOTA_NINGUNA}

    def _revisar(self, turno: Turno, filas: list[dict[str, Any]]) -> RevisionGuias:
        temas = turno.clasificacion.temas if turno.clasificacion else {}
        if not filas or any(temas.get(t, 0) >= self._otro_tema for t in OTROS_TEMAS):
            return RevisionGuias(causa="no se revisa")
        try:
            return self._clasificador.revisar_guias(turno.texto, [str(f.get("content") or "") for f in filas],
                                                    pregunta_anterior(turno))
        except Exception as exc:  # el puerto promete no lanzar; el chat no depende de esa promesa
            logger.warning("GUIAS falló (%s): van sin revisar", type(exc).__name__)
            return RevisionGuias(causa="falla del clasificador")


def _pagina(fila: dict[str, Any]) -> str:
    return str(fila.get("source") or "")


def _es_publica(fila: dict[str, Any]) -> bool:
    """La fuente de la wiki es su dirección; la de un archivo subido, su ruta en el almacenamiento."""
    return _pagina(fila).startswith(("https://", "http://"))


def _sin_pasos(fila: dict[str, Any], de_la_pagina: list[dict[str, Any]]) -> dict[str, Any]:
    """La página en una sola fila: su título, sus fechas y lugares, y el aviso."""
    textos = [str(f.get("content") or "") for f in de_la_pagina]
    titulo = textos[0].partition("\n")[0]
    datos = dict.fromkeys(d for t in textos for d in _FECHA_O_LUGAR.findall(t))
    return {**fila, "content": "\n".join([titulo, *datos, SIN_CONTENIDO])}
