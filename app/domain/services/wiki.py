"""La wiki del proyecto (https://colflux.github.io/context/) como fuente del asistente.

La wiki es un sitio MkDocs Material, que publica todo su texto en
search/search_index.json. De ahí se arma el texto de cada página. Ese índice no
trae los enlaces, así que los PDF se buscan en el HTML de cada página y se
descargan y leen aparte. Cada página y cada PDF queda
en el índice con su URL como fuente, en la colección de documentos, así que
buscar_documentos los encuentra junto a los archivos subidos.

Solo se indexan las secciones de la lista permitida; la wiki también publica
documentación interna. "/" es la portada (solo esa página) y "faq/" es todo lo
que hay bajo faq/. Un PDF entra únicamente si lo enlaza una página permitida,
esté donde esté.

El índice trae cada página por apartados, con su ancla: cada fragmento junta
apartados vecinos completos (uno largo se parte) y lleva el título de su página.
Los de requisitos/ y roadmap/ llevan además la marca de planeado, para que no se
presenten como funciones que ya existen.

Una página de tarjetas (cursos, encuentros, territorios) llega en el índice con todas
pegadas: «📍Presencial Curso de Alto Nivel». Con el HTML se separan, cada una como un
apartado con su título, y su fecha y su lugar dicen de qué son: aun separadas, el modelo
daba la fecha de un curso como la de otro.

Se sincroniza como mucho una vez cada `intervalo` segundos, en segundo plano:
solo se recalculan las páginas cuyo texto cambió, y las que desaparecieron de
la wiki o dejaron de estar permitidas se retiran del índice. Si la wiki no
responde, o la lista no coincide con ninguna página, no se borra nada.
"""
import json
import logging
import re
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

from app.domain.ports.vector_store import VectorStore
from app.domain.services.chunking import Apartado
from app.domain.services.extraccion_texto import FormatoNoSoportado, extraer_texto
from app.domain.services.rag_service import RagService

logger = logging.getLogger("uvicorn.error")

INDICE = "search/search_index.json"
INTERVALO = 24 * 3600
SECCIONES_PLANEADAS = ("requisitos/", "roadmap/")
MARCA_PLANEADO = ("PLANEADO (requisitos o roadmap): es lo que se quiere construir; "
                  "no des por hecho que ya existe en la plataforma.")
PORTADA = "/"  # su ruta es vacía: como prefijo permitiría toda la wiki
# Los iconos con los que la wiki marca los datos de una tarjeta.
ICONOS = {"📅": "Fecha", "📍": "Lugar"}
_DATO = re.compile(rf"({'|'.join(ICONOS)})\ufe0f?\s*")
INICIO_PDF = "Wiki de COLFLUX — PDF enlazado desde «"
TITULOS = {"h1", "h2", "h3", "h4", "h5", "h6"}
BLOQUES = {"p", "li", "tr", "br", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "blockquote", "div"}


@dataclass
class Documento:
    encabezado: str  # va al comienzo de cada fragmento
    apartados: list[Apartado]  # un PDF es uno solo, sin título


@dataclass
class Resumen:
    paginas: int = 0
    pdfs: int = 0
    actualizadas: list[str] = field(default_factory=list)
    retiradas: list[str] = field(default_factory=list)
    errores: list[str] = field(default_factory=list)


class _TextoPlano(HTMLParser):
    """HTML → texto, con saltos de línea entre bloques y los enlaces a PDF
    anotados aparte."""

    def __init__(self) -> None:
        super().__init__()
        self.partes: list[str] = []
        self.pdfs: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in BLOQUES:
            self.partes.append("\n")
        if tag == "li":
            self.partes.append("- ")
        if tag in ("td", "th"):
            self.partes.append(" | ")
        href = dict(attrs).get("href") or ""
        if tag == "a" and urlparse(href).path.lower().endswith(".pdf"):
            self.pdfs.append(href)

    def handle_endtag(self, tag):
        if tag in BLOQUES:
            self.partes.append("\n")

    def handle_data(self, data):
        self.partes.append(data)

    def texto(self) -> str:
        lineas = (" ".join(l.split()) for l in "".join(self.partes).splitlines())
        return "\n".join(l for l in lineas if l)


def _plano(html: str) -> tuple[str, list[str]]:
    lector = _TextoPlano()
    lector.feed(html or "")
    return lector.texto(), lector.pdfs


class _Tarjeta(_TextoPlano):
    """El texto de una tarjeta y su título, que es su primer encabezado."""

    def __init__(self) -> None:
        super().__init__()
        self.titulo = ""
        self._en_titulo = False

    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        self._en_titulo = tag in TITULOS and not self.titulo

    def handle_endtag(self, tag):
        super().handle_endtag(tag)
        if tag in TITULOS:
            self._en_titulo = False

    def handle_data(self, data):
        super().handle_data(data)
        if self._en_titulo:
            self.titulo = " ".join(f"{self.titulo} {data}".split())


class _LectorTarjetas(HTMLParser):
    """Los <article> que van dentro del <article> de la página."""

    def __init__(self) -> None:
        super().__init__()
        self.tarjetas: list[_Tarjeta] = []
        self._dentro = 0

    def handle_starttag(self, tag, attrs):
        if tag == "article":
            self._dentro += 1
            if self._dentro == 2:
                self.tarjetas.append(_Tarjeta())
        elif self._dentro > 1:
            self.tarjetas[-1].handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag == "article":
            self._dentro = max(self._dentro - 1, 0)
        elif self._dentro > 1:
            self.tarjetas[-1].handle_endtag(tag)

    def handle_data(self, data):
        if self._dentro > 1:
            self.tarjetas[-1].handle_data(data)


def _separar_tarjetas(apartados: list[Apartado], html: str) -> list[Apartado]:
    """Los apartados con cada tarjeta aparte. Una que no aparezca tal cual en el texto del índice se deja como está:
    no se pierde ni se repite nada."""
    lector = _LectorTarjetas()
    lector.feed(html)
    separados = list(apartados)
    for tarjeta in lector.tarjetas:
        texto = tarjeta.texto()
        if not tarjeta.titulo or not texto:
            continue
        # Sin contar los espacios, que el índice no conserva igual.
        tal_cual = re.compile(r"\s*".join(map(re.escape, "".join(texto.split()))))
        for n, apartado in enumerate(separados):
            hallada = tal_cual.search(apartado.texto)
            if hallada:
                antes, despues = apartado.texto[:hallada.start()].strip(), apartado.texto[hallada.end():].strip()
                separados[n:n + 1] = [
                    *([replace(apartado, texto=antes)] if antes else []),
                    Apartado(tarjeta.titulo, _texto_de_tarjeta(texto, tarjeta.titulo)),
                    *([replace(apartado, texto=despues)] if despues else [])]
                break
    return separados


def _texto_de_tarjeta(texto: str, titulo: str) -> str:
    """Sin el título, que ya lo lleva el apartado, y con «📍Leticia» como «Lugar de Dinámicas del carbono: Leticia»."""
    nombrado = _DATO.sub(lambda m: f"\n{ICONOS[m[1]]} de {titulo}: ", texto)
    lineas = [linea.strip() for linea in nombrado.splitlines() if linea.strip()]
    if titulo in lineas:
        lineas.remove(titulo)
    return "\n".join(lineas)


def _es_planeada(url: str, url_base: str) -> bool:
    return url.startswith(tuple(url_base + s for s in SECCIONES_PLANEADAS))


def _normalizar_seccion(seccion: str) -> str:
    """«faq», «/faq/» y «faq/» son «faq/»; «/» es la portada; vacío, nada."""
    seccion = seccion.strip()
    if not seccion:
        return ""
    ruta = seccion.strip("/")
    return ruta + "/" if ruta else PORTADA


def _en_seccion(ruta: str, seccion: str) -> bool:
    return ruta == "" if seccion == PORTADA else ruta.startswith(seccion)


def _encabezado(titulo: str, url: str, planeado: bool, inicio: str = "Wiki de COLFLUX — ") -> str:
    lineas = [inicio + titulo, url]
    if planeado:
        lineas.append(MARCA_PLANEADO)
    return "\n".join(lineas)


def paginas_del_indice(indice: dict, url_base: str) -> tuple[dict[str, str], dict[str, Documento]]:
    """Título y documento de cada página: ({url: título}, {url: documento})."""
    titulos: dict[str, str] = {}
    secciones: dict[str, list[Apartado]] = {}
    for doc in indice.get("docs", []):
        ruta, _, ancla = (doc.get("location") or "").partition("#")
        url = urljoin(url_base, ruta)
        texto, _ = _plano(doc.get("text", ""))
        titulo = " ".join(_plano(doc.get("title", ""))[0].split())  # puede traer <code>
        if not ancla:
            titulos[url] = titulo
            if texto:  # lo que va antes del primer apartado se llama como la página, y eso ya va en el encabezado
                secciones.setdefault(url, []).insert(0, Apartado(titulo or url, texto, titulo_en_texto=False))
        elif titulo or texto:
            secciones.setdefault(url, []).append(Apartado(titulo, texto))
    paginas = {}
    for url, apartados in secciones.items():
        titulos[url] = titulos.get(url) or url
        paginas[url] = Documento(_encabezado(titulos[url], url, _es_planeada(url, url_base)), apartados)
    return titulos, paginas


class SincronizadorWiki:
    def __init__(self, rag: RagService, store: VectorStore, url_base: str,
                 descargar: Callable[[str], bytes], secciones: Iterable[str],
                 intervalo: int = INTERVALO) -> None:
        self._rag = rag
        self._store = store
        self._url_base = url_base.rstrip("/") + "/"
        self._descargar = descargar
        self._secciones = [s for s in map(_normalizar_seccion, secciones) if s]
        self._intervalo = intervalo
        self._proxima = 0.0
        self._candado = threading.Lock()

    def sincronizar_si_toca(self) -> None:
        """No bloquea: si ya toca, sincroniza en un hilo aparte."""
        with self._candado:
            if time.monotonic() < self._proxima:
                return
            self._proxima = time.monotonic() + self._intervalo
        threading.Thread(target=self._en_segundo_plano, daemon=True).start()

    def _en_segundo_plano(self) -> None:
        try:
            self.sincronizar()
        except Exception:
            logger.exception("WIKI no se pudo sincronizar")

    def _permitidas(self, paginas: dict[str, Documento], resumen: Resumen) -> dict[str, Documento]:
        """Las páginas de la lista. Si no queda ninguna, la lista está mal y se
        falla antes de tocar el índice."""
        rutas = {url: url.removeprefix(self._url_base) for url in paginas}
        permitidas = {url: doc for url, doc in paginas.items()
                      if any(_en_seccion(rutas[url], s) for s in self._secciones)}
        if not permitidas:
            raise ValueError(
                f"WIKI_SECCIONES no coincide con ninguna página de la wiki ({self._secciones or 'lista vacía'}): "
                f"no se cambió el índice. Separa las secciones con comas; «{PORTADA}» es la portada.")
        for seccion in self._secciones:
            if not any(_en_seccion(r, seccion) for r in rutas.values()):
                aviso = f"WIKI_SECCIONES: «{seccion}» no coincide con ninguna página"
                logger.warning("WIKI %s", aviso)
                resumen.errores.append(aviso)
        return permitidas

    def _cargadas(self) -> list[str]:
        """Las fuentes que puso la wiki: sus direcciones y los PDF de otros
        sitios que enlazaban sus páginas, reconocidos por el encabezado."""
        propias = self._store.fuentes(self._url_base)
        ajenas = [f for f in self._store.fuentes("http")
                  if not f.startswith(self._url_base) and self._es_pdf_de_la_wiki(f)]
        return propias + ajenas

    def _es_pdf_de_la_wiki(self, fuente: str) -> bool:
        if not urlparse(fuente).path.lower().endswith(".pdf"):
            return False
        fragmentos = self._store.fragmentos(fuente)
        if not fragmentos:
            return False
        linea = fragmentos[0].split("\n", 1)[0]
        return linea.startswith(INICIO_PDF) and f"({self._url_base}" in linea

    def sincronizar(self) -> Resumen:
        resumen = Resumen()
        indice = json.loads(self._descargar(self._url_base + INDICE))
        titulos, paginas = paginas_del_indice(indice, self._url_base)
        if not paginas:
            raise ValueError("el índice de la wiki no trae páginas")
        paginas = self._permitidas(paginas, resumen)
        documentos = dict(paginas)
        pdfs: dict[str, list[str]] = {}  # url del PDF → páginas que lo enlazan
        sin_leer: set[str] = set()
        for url in paginas:
            try:
                html = self._descargar(url).decode("utf-8", "replace")
            except OSError as exc:
                resumen.errores.append(f"{url}: {exc}")
                sin_leer.add(url)
                continue
            _, enlaces = _plano(html)
            documentos[url] = replace(paginas[url], apartados=_separar_tarjetas(paginas[url].apartados, html))
            for enlace in enlaces:
                pdfs.setdefault(urljoin(url, enlace), []).append(url)
        for url_pdf, enlazan in pdfs.items():
            try:
                texto = extraer_texto(url_pdf.rsplit("/", 1)[-1], self._descargar(url_pdf)).strip()
            except (FormatoNoSoportado, OSError, ValueError) as exc:
                resumen.errores.append(f"{url_pdf}: {exc}")
                continue
            if texto:
                # Si también lo enlaza una página que no es de planes, no se marca.
                planeado = _es_planeada(url_pdf, self._url_base) or all(
                    _es_planeada(p, self._url_base) for p in enlazan)
                titulo = f"{titulos[enlazan[0]]}» ({enlazan[0]})"
                documentos[url_pdf] = Documento(
                    _encabezado(titulo, url_pdf, planeado, inicio=INICIO_PDF), [Apartado("", texto)])
                resumen.pdfs += 1
        resumen.paginas = len(paginas)

        for url, doc in documentos.items():
            if url in sin_leer and self._store.fragmentos(url):
                continue  # sin su HTML volvería con las tarjetas pegadas: queda lo que había hasta la próxima
            if self._rag.actualizar_fuente(url, doc.apartados, encabezado=doc.encabezado) is not None:
                resumen.actualizadas.append(url)
        # Un fallo de descarga no debe borrar lo que ya estaba indexado: un PDF
        # que no se pudo leer sigue vigente mientras esté enlazado, y si alguna
        # página no se pudo leer no se sabe qué PDF enlaza, así que no se
        # retira ninguno.
        vigentes = set(documentos) | set(pdfs)
        for fuente in self._cargadas():
            es_pdf = urlparse(fuente).path.lower().endswith(".pdf")
            if fuente not in vigentes and (not sin_leer or not es_pdf):
                self._store.borrar_fuente(fuente)
                resumen.retiradas.append(fuente)
        logger.info("WIKI %d páginas, %d PDF; actualizadas %d, retiradas %d, errores %d",
                    resumen.paginas, resumen.pdfs, len(resumen.actualizadas),
                    len(resumen.retiradas), len(resumen.errores))
        return resumen
