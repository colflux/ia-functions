"""Validación de PRECIOS_LLM al importar el paquete evaluacion (antes de app.config). Sin red."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from evaluacion import (
    MENSAJE_PRECIOS, MENSAJE_PRECIOS_BOT, MENSAJE_PRECIOS_JUEZ, mensaje_precios, modulo_en_ejecucion, precios_validos,
    validar_precios_del_entorno,
)

RAIZ = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("valor", ['{"gpt-oss-120b": [0.35, 0.75]}', "{}", '{"jev-1.13.0": [1, 0]}'])
def test_precios_validos(valor):
    assert precios_validos(valor)


@pytest.mark.parametrize("valor", [
    '{"gpt-oss-120b": [COMPLETAR, COMPLETAR]}', "COMPLETAR", "", '{"a": [1]}', '{"a": [1, 2, 3]}',
    '{"a": ["0.35", 0.75]}', '{"a": [true, 1]}', '{"a": [-1, 1]}', "[0.35, 0.75]", '{"": [1, 2]}',
])
def test_precios_invalidos(valor):
    assert not precios_validos(valor)


def test_sin_la_variable_no_hace_nada():
    assert validar_precios_del_entorno({}) is None
    assert validar_precios_del_entorno({"PRECIOS_LLM": "COMPLETAR"}) == MENSAJE_PRECIOS


def _importar(entorno_extra: dict[str, str] | None, quitar: bool = False,
              comando: list[str] | None = None) -> subprocess.CompletedProcess:
    entorno = {k: v for k, v in os.environ.items() if k != "PRECIOS_LLM"}
    entorno.update(entorno_extra or {})
    # Importa el paquete y luego app.config, como lo hacen el ejecutor, el juez y la segunda opinión.
    return subprocess.run([sys.executable, *(comando or ["-c", "import evaluacion.ejecutar; print('importado')"])],
                          cwd=RAIZ, env=entorno, capture_output=True, text=True, timeout=120)


def test_completar_en_precios_da_mensaje_claro_y_codigo_2_sin_traza():
    r = _importar({"PRECIOS_LLM": '{"gpt-oss-120b": [COMPLETAR, COMPLETAR]}'})
    assert r.returncode == 2 and "importado" not in r.stdout
    # con -c no se sabe quién corre: menciona los dos archivos
    assert r.stderr.strip() == MENSAJE_PRECIOS
    assert "Traceback" not in r.stderr and "pydantic" not in r.stderr
    assert "~/colflux-eval/eval.env" in r.stderr and "~/colflux-eval/juez.env" in r.stderr
    assert "PRECIOS_LLM='{\"gpt-oss-120b\"" in r.stderr and "PRECIOS_LLM='{\"jev-1.13.0\"" in r.stderr


@pytest.mark.parametrize("modulo, esperado", [("evaluacion.juez", MENSAJE_PRECIOS_JUEZ),
                                              ("evaluacion.ejecutar", MENSAJE_PRECIOS_BOT)])
def test_mensaje_segun_el_modulo_que_corre(modulo, esperado):
    # --help no llega a correr nada: el paquete se valida antes de buscar el módulo de -m
    r = _importar({"PRECIOS_LLM": "COMPLETAR"}, comando=["-m", modulo, "--help"])
    assert r.returncode == 2 and r.stdout == "" and r.stderr.strip() == esperado
    assert "Traceback" not in r.stderr


def test_mensajes_del_juez_y_del_bot():
    assert "jev-1.13.0" in MENSAJE_PRECIOS_JUEZ and "juez.env" in MENSAJE_PRECIOS_JUEZ
    assert "gpt-oss-120b" not in MENSAJE_PRECIOS_JUEZ and "eval.env" not in MENSAJE_PRECIOS_JUEZ
    assert "gpt-oss-120b" in MENSAJE_PRECIOS_BOT and "eval.env" in MENSAJE_PRECIOS_BOT
    assert "jev" not in MENSAJE_PRECIOS_BOT and "juez.env" not in MENSAJE_PRECIOS_BOT
    assert mensaje_precios("evaluacion.juez") == MENSAJE_PRECIOS_JUEZ
    for otro in ("evaluacion.ejecutar", "evaluacion.informe", "evaluacion.segunda_opinion", "evaluacion.capturar_api"):
        assert mensaje_precios(otro) == MENSAJE_PRECIOS_BOT
    for desconocido in (None, "pytest", "app.main"):
        assert mensaje_precios(desconocido) == MENSAJE_PRECIOS
    assert validar_precios_del_entorno({"PRECIOS_LLM": "x"}, modulo="evaluacion.juez") == MENSAJE_PRECIOS_JUEZ


@pytest.mark.parametrize("orig, argv, esperado", [
    (["python", "-m", "evaluacion.juez", "--judge", "x"], ["-m"], "evaluacion.juez"),
    (["python", "-W", "ignore", "-X", "utf8", "-m", "evaluacion.juez"], ["-m"], "evaluacion.juez"),
    (["python", "-u", "-mevaluacion.ejecutar"], ["-m"], "evaluacion.ejecutar"),
    ([".venv/bin/python", "evaluacion/juez.py"], ["evaluacion/juez.py"], "evaluacion.juez"),
    (["python", "-c", "import evaluacion"], ["-c"], None),
    (["python", "-m", "pytest", "tests"], ["-m"], "pytest"),
    (["python"], [""], None),
    ([], [], None),
])
def test_modulo_en_ejecucion(orig, argv, esperado):
    assert modulo_en_ejecucion(orig, argv) == esperado


def test_precio_valido_o_sin_variable_importa_normal():
    assert _importar({"PRECIOS_LLM": '{"gpt-oss-120b": [0.35, 0.75]}'}).returncode == 0
    assert _importar(None).returncode == 0


def test_plantilla_eval_env_no_sugiere_cargarla_en_la_terminal():
    plantilla = (RAIZ / "evaluacion" / "eval.env.ejemplo").read_text(encoding="utf-8")
    assert "al cargarlo en una terminal" not in plantilla
    assert "subshell entre paréntesis de la\n# GUIA" in plantilla
    assert "no cargues este archivo en tu terminal" in plantilla
    assert "Vacía o sin completar" in plantilla
