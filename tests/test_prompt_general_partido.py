"""El prompt general partido en base y bloques debe tener exactamente las
frases de general.txt: ninguna falta, sobra, se repite ni cambia una letra.

Mientras «actual» y las demás usen general.txt, este test impide que las
dos versiones se separen con el tiempo: si editas general.txt, edita también
los bloques (o este test te lo recordará).
"""

import re
from pathlib import Path

import pytest

PROMPTS = Path(__file__).resolve().parents[1] / "app" / "arquitecturas" / "prompts"
GENERAL = PROMPTS / "general.txt"
BLOQUES = [
    "general_base.txt",
    "general_archivos_y_grupos.txt",
    "general_registro.txt",
    "general_excel.txt",
]
TOTAL_FRASES = 31

# Herramientas que no deben nombrarse en la base fija.
HERRAMIENTAS_DE_BLOQUE = [
    "consultar_archivos_subidos",
    "consultar_observaciones_grupo",
    "registrar_medicion",
    "consultar_mediciones_chat",
]


def frases(texto: str) -> list[str]:
    """Parte un texto en frases de la misma forma en todos los archivos."""
    return re.split(r"(?<=[.])\s+(?=[A-ZÁÉÍÓÚÑ¿«(])", texto.strip())


@pytest.fixture(scope="module")
def frases_general() -> list[str]:
    return frases(GENERAL.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def frases_por_bloque() -> dict[str, list[str]]:
    return {
        nombre: frases((PROMPTS / nombre).read_text(encoding="utf-8"))
        for nombre in BLOQUES
    }


def test_general_tiene_31_frases(frases_general):
    assert len(frases_general) == TOTAL_FRASES


def test_bloques_juntos_son_exactamente_las_frases_de_general(
    frases_general, frases_por_bloque
):
    juntas = [f for nombre in BLOQUES for f in frases_por_bloque[nombre]]
    assert len(juntas) == len(frases_general), "sobran o faltan frases"
    assert len(set(juntas)) == len(juntas), "hay frases repetidas"
    assert sorted(juntas) == sorted(frases_general), "una frase cambió de letra"


def test_cada_bloque_conserva_el_orden_de_general(frases_general, frases_por_bloque):
    for nombre in BLOQUES:
        indices = [frases_general.index(f) for f in frases_por_bloque[nombre]]
        assert indices == sorted(indices), f"{nombre} cambió el orden de sus frases"


def test_la_base_no_nombra_las_herramientas_de_los_bloques(frases_por_bloque):
    base = " ".join(frases_por_bloque["general_base.txt"])
    for herramienta in HERRAMIENTAS_DE_BLOQUE:
        assert herramienta not in base, f"la base nombra {herramienta}"
