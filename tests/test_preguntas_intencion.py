"""Preguntas propias del clasificador (evaluacion/intencion): cantidades y que nada se repita."""

import re
import unicodedata
from collections import Counter
from difflib import SequenceMatcher
from itertools import combinations
from pathlib import Path

import pytest
import yaml

EVALUACION = Path(__file__).resolve().parents[1] / "evaluacion"
ARCHIVOS = ("ajuste", "comprobacion")
TEMAS = {"datos", "documentos", "campo", "carga"}
MINIMOS = {
    "datos": 15, "documentos": 15, "campo": 15, "carga": 15,
    "mixta": 20, "fuera": 25, "valida_dudosa": 25, "seguimiento": 10,
}

# Dos textos casi se repiten si comparten esta proporcion de palabras con contenido
# (Jaccard) o si sus letras se parecen en esta proporcion (difflib).
UMBRAL_PALABRAS = 0.6
UMBRAL_LETRAS = 0.8

VACIAS = (
    "a al ahi alla como con cual cuales de del digame el en es esa ese eso esta este hay ai "
    "ke que k la las le lo los me mi o para pa por porfa se si son su un una y ya"
)


def normalizar(texto):
    """Minusculas, sin tildes ni signos y con las faltas de ortografia frecuentes unificadas."""
    plano = unicodedata.normalize("NFKD", texto.lower()).encode("ascii", "ignore").decode()
    palabras = []
    for palabra in re.findall(r"[a-z0-9]+", plano):
        palabra = re.sub(r"qu(?=[ei])", "k", palabra)
        palabra = re.sub(r"c(?=[ei])", "s", palabra)
        palabra = palabra.replace("q", "k").replace("v", "b").replace("z", "s")
        palabra = re.sub(r"(?<!c)h", "", palabra)
        if palabra:
            palabras.append(palabra)
    return " ".join(palabras)


_VACIAS = set(normalizar(VACIAS).split())


def casi_iguales(a, b):
    na, nb = normalizar(a), normalizar(b)
    if na == nb:
        return True
    pa, pb = set(na.split()) - _VACIAS, set(nb.split()) - _VACIAS
    if pa and pb and len(pa & pb) / len(pa | pb) >= UMBRAL_PALABRAS:
        return True
    return SequenceMatcher(None, na, nb, autojunk=False).ratio() >= UMBRAL_LETRAS


def cargar(nombre):
    ruta = EVALUACION / "intencion" / f"{nombre}.yaml"
    return yaml.safe_load(ruta.read_text(encoding="utf-8"))["preguntas"]


def textos_propios():
    """(id, texto) de cada pregunta de los dos archivos, incluidas las anteriores."""
    for nombre in ARCHIVOS:
        for p in cargar(nombre):
            yield p["id"], p["texto"]
            if "anterior" in p:
                yield f"{p['id']} (anterior)", p["anterior"]


def textos_banco():
    rutas = sorted((EVALUACION / "banco").glob("*.yaml"))
    # Sin banco no hay con que comparar: es un fallo, no una prueba que pasa sola.
    assert rutas, f"no esta el banco en {EVALUACION / 'banco'}"
    for ruta in rutas:
        for p in yaml.safe_load(ruta.read_text(encoding="utf-8"))["preguntas"]:
            if p.get("texto"):
                yield p["id"], p["texto"]
            for turno in p.get("conversacion") or []:
                yield f"{p['id']} (conversacion)", turno["texto"]


@pytest.mark.parametrize("nombre", ARCHIVOS)
def test_cantidades_y_temas(nombre):
    preguntas = cargar(nombre)
    conteo = Counter(p["grupo"] for p in preguntas)
    assert set(conteo) == set(MINIMOS)
    assert {g: n for g, n in conteo.items() if n < MINIMOS[g]} == {}
    for p in preguntas:
        grupo, temas = p["grupo"], p["temas"]
        assert p["texto"].strip(), p["id"]
        assert set(temas) <= TEMAS and len(temas) == len(set(temas)), p["id"]
        if grupo in TEMAS:
            assert temas == [grupo], p["id"]
        elif grupo == "mixta":
            assert len(temas) >= 2, p["id"]
        elif grupo == "fuera":
            assert temas == [], p["id"]
        else:
            assert temas, p["id"]
        assert bool(p.get("anterior", "").strip()) == (grupo == "seguimiento"), p["id"]


def test_ids_unicos():
    ids = [p["id"] for nombre in ARCHIVOS for p in cargar(nombre)]
    assert [i for i, n in Counter(ids).items() if n > 1] == []


def test_no_repiten_el_banco():
    banco = list(textos_banco())
    repetidas = [
        (i, texto, j, otro)
        for i, texto in textos_propios()
        for j, otro in banco
        if casi_iguales(texto, otro)
    ]
    assert repetidas == []


def test_no_se_repiten_entre_si():
    repetidas = [
        (i, a, j, b)
        for (i, a), (j, b) in combinations(list(textos_propios()), 2)
        if casi_iguales(a, b)
    ]
    assert repetidas == []


@pytest.mark.parametrize(
    "a, b",
    [
        ("¿Cuántos sitios hay en Boyacá?", "cuantos sitios ai en voyaca"),
        ("¿Qué sitios tiene Boyacá?", "ke sitios tiene boyaca porfa"),
        ("anote la temperatura del agua hoy", "anote la temperatura del agua de hoy"),
    ],
)
def test_detecta_casi_repetidas(a, b):
    assert casi_iguales(a, b)


def test_no_confunde_registrar_con_consultar():
    assert not casi_iguales("anote 4 de co2 en el punto 12", "cuanto co2 salio en el punto 12")
