"""Los fragmentos de la wiki llevan el título de su página y marcan lo planeado.

Con un índice de ejemplo: no se descarga la wiki real ni se carga el modelo."""
import json

import pytest

from app.config import Settings
from app.domain.services import wiki
from app.domain.services.rag_service import RagService

BASE = "https://wiki.ejemplo/context/"
# Para las pruebas que no son del filtro: todo el sitio de ejemplo está permitido.
TODAS = ["conocimiento/", "requisitos/", "roadmap/", "faq/"]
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
        self.apartados = {}
        self.reemplazadas = []

    def upsert(self, fuente, chunks, embeddings, collection, apartados=None, modelo=None):
        self.datos[fuente] = list(chunks)
        self.apartados[fuente] = apartados
        return len(chunks)

    def reemplazar(self, fuente, chunks, embeddings, collection, apartados=None, modelo=None):
        self.reemplazadas.append(fuente)
        return self.upsert(fuente, chunks, embeddings, collection, apartados, modelo)

    def fragmentos(self, fuente, coleccion=None):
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
    sincronizador = wiki.SincronizadorWiki(RagService(embeddings, almacen, "modelo"), almacen, BASE, sitio.descargar, TODAS)
    return sitio, almacen, embeddings, sincronizador


def test_todos_los_fragmentos_traen_el_titulo(entorno):
    _, almacen, embeddings, sincronizador = entorno
    sincronizador.sincronizar()
    fragmentos = almacen.datos[BASE + "conocimiento/carbono/"]
    assert len(fragmentos) > 2
    encabezado = f"Wiki de COLFLUX — Cómo se mide el carbono\n{BASE}conocimiento/carbono/\n"
    assert all(f.startswith(encabezado) for f in fragmentos)
    assert all(f in embeddings.textos for f in fragmentos)  # el título entra en el vector


def test_cada_fragmento_guarda_sus_apartados_y_no_repite_el_titulo_de_la_pagina(entorno):
    _, almacen, _, sincronizador = entorno
    sincronizador.sincronizar()
    pagina = BASE + "conocimiento/carbono/"
    cuerpos = [f.split("\n", 2)[2] for f in almacen.datos[pagina]]
    assert all(c.startswith("Párrafo ") for c in cuerpos)
    # «Detalle» es una línea suelta: va con el último, no en un fragmento de dos palabras.
    assert cuerpos[-1].endswith("\n\nDetalle\nMás datos.")
    *primeros, ultimo = almacen.apartados[pagina]
    assert set(primeros) == {"Cómo se mide el carbono"} and ultimo == "Cómo se mide el carbono · Detalle"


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


def test_la_siguiente_sincronizacion_rehace_las_paginas_ya_guardadas(entorno):
    """Los partidos anteriores dejaban dos saltos tras el encabezado. Aunque el contenido y el corte sean los
    mismos, como en una página corta, hay que guardarla de nuevo: no tenía su apartado."""
    _, almacen, embeddings, sincronizador = entorno
    sincronizador.sincronizar()
    esperado, apartados = dict(almacen.datos), dict(almacen.apartados)
    assert any(len(fragmentos) == 1 for fragmentos in esperado.values())
    for url, fragmentos in esperado.items():
        almacen.datos[url] = [f.replace(f"{url}\n", f"{url}\n\n", 1) for f in fragmentos]
        almacen.apartados[url] = [None] * len(fragmentos)
    embeddings.textos.clear()

    assert set(sincronizador.sincronizar().actualizadas) == set(esperado)
    assert almacen.datos == esperado and almacen.apartados == apartados
    assert set(embeddings.textos) == {f for fragmentos in esperado.values() for f in fragmentos}
    assert sincronizador.sincronizar().actualizadas == []  # y solo una vez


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


def test_archivos_subidos_se_fragmentan_por_parrafos_con_la_cola_del_anterior():
    almacen = Almacen()
    parrafos = [" ".join(c * 9 for _ in range(50)) for c in "abc"]
    RagService(Embeddings(), almacen, "modelo").ingest_document("documentos/nota.txt", "\n\n".join(parrafos + ["fin"]))
    cola = [" ".join([c * 9] * 15) for c in "ab"]  # 149 caracteres: palabras completas
    assert almacen.datos["documentos/nota.txt"] == [
        parrafos[0],
        f"{cola[0]}\n\n{parrafos[1]}",
        f"{cola[1]}\n\n{parrafos[2]}\n\nfin",
    ]


PERMITIDAS = ["", "conocimiento/carbono/", "social/a/", "faq/roadmap/", "guias/a/", "institucional/a/",
              "roles/a/"]
INTERNAS = ["requisitos/f01/", "arquitectura/a/", "conceptos/a/", "roadmap/", "marca/a/", "personal/a/",
            "gestion/", "faq-interno/a/"]


def sincronizador_de(sitio, almacen, secciones):
    return wiki.SincronizadorWiki(RagService(Embeddings(), almacen, "modelo"), almacen, BASE, sitio.descargar, secciones)


def por_defecto():
    return Settings.model_fields["wiki_secciones"].default.split(",")


@pytest.fixture
def completo(entorno):
    """El sitio con páginas permitidas e internas."""
    sitio, almacen, _, _ = entorno
    sitio.paginas = {ruta: (ruta or "Portada", f"<p>Texto de {ruta}.</p>") for ruta in PERMITIDAS + INTERNAS}
    return sitio, almacen


def test_por_defecto_solo_la_portada_y_las_seis_secciones(completo):
    sitio, almacen = completo
    sincronizador_de(sitio, almacen, por_defecto()).sincronizar()
    assert set(almacen.datos) == {BASE + r for r in PERMITIDAS}


def test_la_portada_no_deja_entrar_otras_paginas(completo):
    sitio, almacen = completo
    sincronizador_de(sitio, almacen, ["/"]).sincronizar()
    assert list(almacen.datos) == [BASE]


@pytest.mark.parametrize("escrita", ["faq", "/faq/", " faq/ "])
def test_formas_de_escribir_una_seccion(completo, escrita):
    sitio, almacen = completo
    sincronizador_de(sitio, almacen, [escrita, ""]).sincronizar()
    assert list(almacen.datos) == [BASE + "faq/roadmap/"]


def test_pdf_solo_si_lo_enlaza_una_pagina_permitida(completo):
    sitio, almacen = completo
    portada, interno, comun = (BASE + f"assets/pdf/{n}.pdf" for n in ("portada", "interno", "comun"))
    sitio.enlaces = {
        "": '<a href="assets/pdf/portada.pdf">p</a>',
        "requisitos/f01/": f'<a href="{interno}">i</a><a href="{comun}">c</a>',
        "faq/roadmap/": f'<a href="{comun}">c</a>',
    }
    sincronizador_de(sitio, almacen, por_defecto()).sincronizar()
    assert portada in almacen.datos and comun in almacen.datos
    assert interno not in almacen.datos
    assert all(wiki.MARCA_PLANEADO not in f for f in almacen.datos[comun])


def test_retira_lo_que_no_esta_permitido(completo):
    sitio, almacen = completo
    propio, ajeno = BASE + "assets/interno.pdf", "https://otro.ejemplo/interno.pdf"
    compartido = "https://otro.ejemplo/publico.pdf"
    sitio.enlaces = {
        "arquitectura/a/": f'<a href="{propio}">a</a><a href="{ajeno}">b</a>',
        "faq/roadmap/": f'<a href="{compartido}">c</a>',
    }
    sincronizador_de(sitio, almacen, PERMITIDAS + INTERNAS).sincronizar()
    otros = {"documentos/nota.pdf": ["Una nota."], "https://otro.ejemplo/subido.pdf": ["No es de la wiki."]}
    almacen.datos.update(otros)
    assert {propio, ajeno, compartido} <= set(almacen.datos)

    r = sincronizador_de(sitio, almacen, por_defecto()).sincronizar()

    assert set(almacen.datos) == {BASE + p for p in PERMITIDAS} | {compartido} | set(otros)
    assert set(r.retiradas) == {BASE + p for p in INTERNAS} | {propio, ajeno}


@pytest.mark.parametrize("secciones", [[], [""], ["no-existe/"], [BASE + "faq/"], ["conocimiento faq"]])
def test_lista_vacia_o_mal_escrita_no_borra(completo, secciones):
    sitio, almacen = completo
    sincronizador_de(sitio, almacen, por_defecto()).sincronizar()
    antes = dict(almacen.datos)
    with pytest.raises(ValueError, match="WIKI_SECCIONES"):
        sincronizador_de(sitio, almacen, secciones).sincronizar()
    assert almacen.datos == antes


def test_avisa_de_la_entrada_que_no_coincide(completo):
    sitio, almacen = completo
    r = sincronizador_de(sitio, almacen, ["faq/", "gias/"]).sincronizar()
    assert r.errores == ["WIKI_SECCIONES: «gias/» no coincide con ninguna página"]


# ── páginas de tarjetas ────────────────────────────────────────────────────

def _tarjeta(tipo, titulo, texto, fecha, lugar):
    return (f"<article class='card'><div><span>{tipo}</span> <h3>{titulo}</h3> <p>{texto}</p> <div><span><span>📅</span>"
            f"{fecha}</span> <span><span>📍</span>{lugar}</span></div></div></article>")


@pytest.fixture
def tarjetas(entorno):
    """Como las publica MkDocs: el índice pierde los <article> y todas quedan pegadas."""
    sitio, almacen, _, sincronizador = entorno
    sitio.paginas = {"conocimiento/cursos/": ("Cursos", (
        "Lo que viene. Diplomado Diplomado 100 horas <p>Para comunidades.</p> 📅Próximamente 📍Presencial Curso Dinámicas "
        "del carbono <p>Para profesionales &amp; docentes.</p> 📅Septiembre 2026 📍Leticia Fin."))}
    sitio.enlaces["conocimiento/cursos/"] = "<article><h1>Cursos</h1>" + _tarjeta(
        "Diplomado", "Diplomado 100 horas", "Para comunidades.", "Próximamente", "Presencial") + _tarjeta(
        "Curso", "Dinámicas del carbono", "Para profesionales &amp; docentes.", "Septiembre 2026", "Leticia") + "</article>"
    return sitio, almacen, sincronizador


def test_cada_tarjeta_queda_aparte_y_no_se_pierde_nada(tarjetas):
    _, almacen, sincronizador = tarjetas
    sincronizador.sincronizar()
    texto = "\n".join(almacen.datos[BASE + "conocimiento/cursos/"])
    assert ("Lo que viene.\n\nDiplomado 100 horas\nDiplomado\nPara comunidades.\n"
            "Fecha de Diplomado 100 horas: Próximamente\nLugar de Diplomado 100 horas: Presencial\n\n") in texto
    assert ("\n\nDinámicas del carbono\nCurso\nPara profesionales & docentes.\n"
            "Fecha de Dinámicas del carbono: Septiembre 2026\nLugar de Dinámicas del carbono: Leticia\n\nFin.") in texto


def test_una_tarjeta_que_no_esta_en_el_indice_no_cambia_la_pagina(tarjetas):
    sitio, almacen, sincronizador = tarjetas
    sitio.enlaces["conocimiento/cursos/"] = "<article>" + _tarjeta("Otro", "Otro", "No está.", "x", "y") + "</article>"
    sincronizador.sincronizar()
    assert "📍Presencial Curso Dinámicas" in almacen.datos[BASE + "conocimiento/cursos/"][0]


def test_si_no_se_puede_leer_la_pagina_queda_lo_que_habia(tarjetas):
    sitio, almacen, sincronizador = tarjetas
    sincronizador.sincronizar()
    antes = almacen.datos[BASE + "conocimiento/cursos/"]
    sitio.caidas.add(BASE + "conocimiento/cursos/")
    assert sincronizador.sincronizar().actualizadas == []
    assert almacen.datos[BASE + "conocimiento/cursos/"] == antes
