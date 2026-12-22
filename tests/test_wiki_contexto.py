"""Los fragmentos de la wiki llevan el título de su página y marcan lo planeado.

Con un índice de ejemplo: no se descarga la wiki real ni se carga el modelo."""
import json

import pytest

from app.domain.services import wiki
from app.domain.services.chunking import chunk_text
from app.domain.services.rag_service import RagService

BASE = "https://wiki.ejemplo/context/"
PDF = BASE + "docs/plan.pdf"
LARGO = "".join(f"<p>Párrafo {i}: {'el páramo guarda carbono en su suelo. ' * 8}</p>" for i in range(12))


class Embeddings:
    def __init__(self):
        self.textos = []

    def embed(self, textos, kind="passage"):
        self.textos.extend(textos)
        return [[0.0] for _ in textos]


class Almacen:
    def __init__(self):
        self.datos = {}
        self.reemplazadas = []

    def upsert(self, fuente, chunks, embeddings, collection):
        self.datos[fuente] = list(chunks)
        return len(chunks)

    def reemplazar(self, fuente, chunks, embeddings, collection):
        self.reemplazadas.append(fuente)
        return self.upsert(fuente, chunks, embeddings, collection)

    def fragmentos(self, fuente):
        return self.datos.get(fuente, [])

    def fuentes(self, prefijo):
        return [f for f in self.datos if f.startswith(prefijo)]

    def borrar_fuente(self, fuente):
        del self.datos[fuente]


class Sitio:
    """La wiki de ejemplo: índice, HTML de cada página y sus PDF."""

    def __init__(self):
        self.paginas = {
            "conocimiento/carbono/": ("Cómo se mide el carbono", LARGO),
            "requisitos/f01/": ("F01 Alertas", LARGO),
            "roadmap/": ("Roadmap", "<p>Alertas.</p>"),
            "faq/roadmap/": ("Preguntas sobre el roadmap", "<p>Qué es un roadmap y para qué sirve.</p>"),
        }
        self.enlaces = {}  # ruta de la página → HTML con sus enlaces
        self.caidas = set()

    def descargar(self, url):
        if url in self.caidas:
            raise OSError("sin respuesta")
        if url == BASE + wiki.INDICE:
            docs = []
            for ruta, (titulo, html) in self.paginas.items():
                docs.append({"location": ruta, "title": titulo, "text": html})
                docs.append({"location": ruta + "#detalle", "title": "Detalle", "text": "<p>Más datos.</p>"})
            return json.dumps({"docs": docs}).encode()
        if url.endswith(".pdf"):
            return b"pdf"
        return self.enlaces.get(url.removeprefix(BASE), "").encode()


@pytest.fixture
def entorno(monkeypatch):
    texto_pdf = LARGO.replace("<p>", "").replace("</p>", "\n\n")
    monkeypatch.setattr(wiki, "extraer_texto", lambda nombre, datos: texto_pdf)
    sitio, almacen, embeddings = Sitio(), Almacen(), Embeddings()
    sincronizador = wiki.SincronizadorWiki(RagService(embeddings, almacen), almacen, BASE, sitio.descargar)
    return sitio, almacen, embeddings, sincronizador


def test_todos_los_fragmentos_traen_el_titulo(entorno):
    _, almacen, embeddings, sincronizador = entorno
    sincronizador.sincronizar()
    fragmentos = almacen.datos[BASE + "conocimiento/carbono/"]
    assert len(fragmentos) > 3
    encabezado = f"Wiki de COLFLUX — Cómo se mide el carbono\n{BASE}conocimiento/carbono/\n\n"
    assert all(f.startswith(encabezado) for f in fragmentos)
    assert all(f in embeddings.textos for f in fragmentos)  # el título entra en el vector


def test_solo_requisitos_y_roadmap_van_marcados(entorno):
    _, almacen, _, sincronizador = entorno
    sincronizador.sincronizar()
    for ruta, planeada in [("requisitos/f01/", True), ("roadmap/", True),
                           ("conocimiento/carbono/", False), ("faq/roadmap/", False)]:
        fragmentos = almacen.datos[BASE + ruta]
        assert fragmentos and all((wiki.MARCA_PLANEADO in f) is planeada for f in fragmentos), ruta


@pytest.mark.parametrize("paginas, planeado", [
    (["requisitos/f01/"], True),
    (["requisitos/f01/", "conocimiento/carbono/"], False),
])
def test_pdf(entorno, paginas, planeado):
    sitio, almacen, _, sincronizador = entorno
    sitio.enlaces = {p: f'<a href="{PDF}">plan</a>' for p in paginas}
    sincronizador.sincronizar()
    fragmentos = almacen.datos[PDF]
    assert len(fragmentos) > 3
    assert all(f.startswith("Wiki de COLFLUX — PDF enlazado desde «") for f in fragmentos)
    assert all((wiki.MARCA_PLANEADO in f) is planeado for f in fragmentos)


def test_sin_cambios_no_recalcula_y_un_cambio_solo_esa_pagina(entorno):
    sitio, almacen, embeddings, sincronizador = entorno
    sitio.enlaces = {"roadmap/": f'<a href="{PDF}">plan</a>'}
    assert len(sincronizador.sincronizar().actualizadas) == 5
    embeddings.textos.clear()
    almacen.reemplazadas.clear()
    assert sincronizador.sincronizar().actualizadas == []
    assert embeddings.textos == [] and almacen.reemplazadas == []

    sitio.paginas["faq/roadmap/"] = ("Preguntas sobre el roadmap", "<p>Otra respuesta.</p>")
    assert sincronizador.sincronizar().actualizadas == [BASE + "faq/roadmap/"]
    assert almacen.reemplazadas == [BASE + "faq/roadmap/"]


@pytest.mark.parametrize("caida", [
    wiki.INDICE,
    "requisitos/f01/",  # la página que enlaza el PDF
    "docs/plan.pdf",
])
def test_si_la_wiki_falla_no_se_borra_nada(entorno, caida):
    sitio, almacen, _, sincronizador = entorno
    sitio.enlaces = {"requisitos/f01/": f'<a href="{PDF}">plan</a>'}
    sincronizador.sincronizar()
    antes = dict(almacen.datos)
    sitio.caidas = {BASE + caida}
    if caida == wiki.INDICE:
        with pytest.raises(OSError):
            sincronizador.sincronizar()
    else:
        assert sincronizador.sincronizar().retiradas == []
    assert almacen.datos == antes


def test_indice_vacio_no_borra(entorno):
    sitio, almacen, _, sincronizador = entorno
    sincronizador.sincronizar()
    antes = dict(almacen.datos)
    sitio.paginas = {}
    with pytest.raises(ValueError):
        sincronizador.sincronizar()
    assert almacen.datos == antes


def test_archivos_subidos_se_fragmentan_igual():
    almacen = Almacen()
    parrafos = [c * 500 for c in "abc"]
    RagService(Embeddings(), almacen).ingest_document("documentos/nota.txt", "\n\n".join(parrafos + ["fin"]))
    assert almacen.datos["documentos/nota.txt"] == [
        parrafos[0],
        f"{'a' * 150}\n\n{parrafos[1]}",
        f"{'b' * 150}\n\n{parrafos[2]}\n\nfin",
    ]
    assert chunk_text("corto") == []
