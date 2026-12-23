"""La prueba de búsqueda (evaluacion/medir_busqueda.py) con una wiki inventada y vectores simulados: no
descarga la wiki ni el modelo."""

from __future__ import annotations

import json
import re
import types
import zlib

import pytest
import yaml

pytest.importorskip("httpx")

from app.adapters.embeddings import sentence_transformers_provider
from app.domain.ports.embedding_provider import EmbeddingProvider
from evaluacion import medir_busqueda as m

URL = "https://wiki.invalid/context/"
LARGO = " Este apartado sigue con más detalle para no juntarse con los demás." * 11
PAGINAS = {
    "faq/": [("Páramo", "El frailejón crece en el páramo." + LARGO),
             ("Sabana", "La sabana se inunda cada invierno." + LARGO)],
    "roles/": [("Niveles", "El nivel Ciudadano consulta mapas y datos." + LARGO)],
}


class Palabras(EmbeddingProvider):
    """Una dimensión por palabra: dos textos se parecen en la medida en que las comparten."""

    def __init__(self, *_args) -> None:
        self.calculados: list[str] = []

    def embed(self, texts, kind="passage"):
        self.calculados += texts
        vectores = []
        for texto in texts:
            vector = [0.0] * 256
            for palabra in re.findall(r"\w+", texto.lower()):
                vector[zlib.crc32(palabra.encode()) % 256] += 1.0
            norma = sum(v * v for v in vector) ** 0.5 or 1.0
            vectores.append([v / norma for v in vector])
        return vectores


def bajar(url: str) -> bytes:
    if url == URL + "search/search_index.json":
        docs = [{"location": pagina, "title": pagina, "text": ""} for pagina in PAGINAS]
        docs += [{"location": f"{pagina}#{n}", "title": titulo, "text": f"<p>{texto}</p>"}
                 for pagina, apartados in PAGINAS.items() for n, (titulo, texto) in enumerate(apartados)]
        return json.dumps({"docs": docs}).encode()
    return b"<html></html>"


def indice(embeddings=None):
    return m.indexar(embeddings or Palabras(), "simulado", bajar, URL, ["faq/", "roles/"])


PREGUNTA = {"id": "a", "pregunta": "¿Dónde crece el frailejón?", "pagina": "faq/", "frase": "frailejón  crece"}


def test_parte_con_la_sincronizacion_y_encuentra_el_fragmento():
    uno, entregado, errores = indice()
    assert not errores and set(entregado) == {URL + "faq/", URL + "roles/"}
    assert uno.store.total() == 3
    assert all(t.startswith("Wiki de COLFLUX — ") for t in uno.store.fragmentos(URL + "faq/"))
    fila = m.buscar(uno, PREGUNTA, URL)
    assert fila["puesto"] == 1 and fila["parecido_correcto"] == fila["mejor"]


def test_la_frase_en_otra_pagina_no_cuenta_salvo_que_este_en_tambien():
    contenido = "El frailejón crece en el páramo."
    assert not m.es_correcto(URL + "roles/", contenido, PREGUNTA, URL)
    otra = {**PREGUNTA, "tambien": [{"pagina": "roles/", "frase": "FRAILEJÓN crece"}]}
    assert m.es_correcto(URL + "roles/", contenido, otra, URL)


def test_avisa_de_la_frase_que_ya_no_esta():
    uno, _, _ = indice()
    perdida = {"id": "b", "pregunta": "¿?", "pagina": "faq/", "frase": "el oso de anteojos"}
    assert m.frases_perdidas([PREGUNTA, perdida], uno.textos, URL) == {"b": ["faq/"]}


def test_los_aciertos_por_puesto():
    filas = [{"puesto": p} for p in (1, 2, 4, 8, None)]
    assert m.aciertos(filas) == {1: 1, 2: 2, 4: 3, 8: 4}


def test_la_busqueda_previa_es_la_pieza_y_su_tope_se_mide():
    uno, _, _ = indice()
    previa = m.Previa.de("un-agente")
    previa.previos["parecido_minimo"] = 0.0
    previa.relevantes["margen"] = 2.0
    claro, sin_tema = m.ESCENARIOS.values()
    assert len(previa.entregar(uno, PREGUNTA["pregunta"], claro, 8, 0.0)["resultados"]) == 3
    assert len(previa.entregar(uno, PREGUNTA["pregunta"], sin_tema, 8, 0.0)["resultados"]) == 2
    # Con un tope en el que solo cabe el primero, el correcto que va de segundo queda fuera.
    segundo = {"id": "c", "pregunta": PREGUNTA["pregunta"], "pagina": "faq/", "frase": "se inunda"}
    previa.previos["max_caracteres"] = 1500
    fila, = m.medir_previa(previa, uno, [segundo], URL, claro, 8, 0.0)
    assert fila["fuera_por_tope"] and not fila["correcto"] and 0 < fila["caracteres"] <= 1500


def test_la_segunda_vez_no_descarga_ni_calcula(tmp_path):
    bajadas = []
    guardada = m.descarga_guardada(tmp_path / "wiki", lambda url: bajadas.append(url) or b"x")
    assert guardada(URL) == guardada(URL) == b"x" and len(bajadas) == 1
    archivo = tmp_path / "vectores.json"
    primero = m.EmbeddingsGuardados(Palabras, archivo).embed(["hola"])
    segundo = m.EmbeddingsGuardados(lambda: pytest.fail("no debía cargar el modelo"), archivo)
    assert segundo.embed(["hola"]) == primero
    with pytest.raises(pytest.fail.Exception):
        segundo.embed(["hola"], kind="query")  # con otro prefijo es otro vector


def test_el_comando_entero_compara_con_otro_partido(tmp_path, monkeypatch, capsys):
    preguntas = tmp_path / "preguntas.yaml"
    preguntas.write_text(yaml.safe_dump({
        "con_respuesta": [PREGUNTA, {**PREGUNTA, "id": "z", "frase": "ya no existe"}],
        "sin_respuesta": [{"id": "n", "pregunta": "¿Cuánto cuesta?"}]}), encoding="utf-8")
    monkeypatch.setattr(m, "descargar", bajar)
    monkeypatch.setattr(sentence_transformers_provider, "SentenceTransformersProvider", Palabras)
    monkeypatch.setattr(m.settings, "wiki_secciones", "faq/,roles/")

    def modulo_de_antes(commit, ruta):
        if ruta.endswith("chunking.py"):
            return types.SimpleNamespace(chunk_text=lambda cuerpo, encabezado: [f"{encabezado}\n\n{cuerpo}"])

        def paginas(_indice, base):
            doc = types.SimpleNamespace(cuerpo=PAGINAS["faq/"][0][1], encabezado="Wiki de COLFLUX — faq")
            return {}, {base + "faq/": doc, base + "roles/": doc}
        return types.SimpleNamespace(paginas_del_indice=paginas)

    monkeypatch.setattr(m, "_modulo_de", modulo_de_antes)
    assert m.main(["--preguntas", str(preguntas), "--cache", str(tmp_path / "cache"), "--wiki", URL,
                   "--comparar-con", "abc123"]) == 0
    salida = capsys.readouterr().out
    assert "AVISO z: la frase esperada ya no está en faq/" in salida
    assert "Partido actual: 3 fragmentos" in salida and "Partido de abc123: 2 fragmentos" in salida
    for dato in ("entre los 8: 1 de 1", "sin respuesta: mín", "el tope lo deja fuera", "caracteres por pregunta",
                 "Actual menos abc123"):
        assert dato in salida


def test_las_preguntas_del_repositorio():
    con, sin = m.cargar_preguntas(m.CARPETA / "preguntas.yaml")
    control, _ = m.cargar_preguntas(m.CARPETA / "control.yaml")
    assert len(con) >= 40 and len(sin) >= 15 and len(control) >= 20
    assert all(p["pregunta"] and p["frase"] and "pagina" in p and p["tipo"] for p in (*con, *control))
    assert not {p["pregunta"] for p in con} & {p["pregunta"] for p in control}
