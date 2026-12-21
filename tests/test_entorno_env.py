"""Al importar el paquete evaluacion (antes de app.config): carga del .env de la raíz. Los precios ya
no se piden ni se validan aquí (van en el informe). Sin red y sin leer nunca el .env real (conftest
deja EVAL_ARCHIVO_ENV vacía)."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import evaluacion
from evaluacion import ARCHIVO_ENV, SOLO_DEL_ENTORNO, VARIABLE_ARCHIVO_ENV, cargar_env, ruta_env

RAIZ = Path(__file__).resolve().parent.parent


def test_el_paquete_ya_no_valida_precios():
    for viejo in ("MENSAJE_PRECIOS", "precios_validos", "validar_precios_del_entorno"):
        assert not hasattr(evaluacion, viejo)


# ------------------------------------------------------------ carga del .env

def test_ruta_del_env_por_defecto_la_raiz_y_vacia_ninguna():
    assert ARCHIVO_ENV == RAIZ / ".env"
    assert ruta_env({}) == RAIZ / ".env"
    assert ruta_env({VARIABLE_ARCHIVO_ENV: ""}) is None
    assert ruta_env({VARIABLE_ARCHIVO_ENV: "/tmp/otro.env"}) == Path("/tmp/otro.env")
    # las pruebas nunca cargan el .env real
    assert os.environ.get(VARIABLE_ARCHIVO_ENV) == "" and ruta_env() is None


def test_cargar_env_agrega_lo_que_falta_y_el_entorno_manda(tmp_path):
    archivo = tmp_path / ".env"
    archivo.write_text("# comentario\nTYPESAFE_API_KEY=llave-del-archivo\nJUEZ_MODELO=jev-1.13.0\n"
                       "PRECIOS_LLM='{\"jev-1.13.0\": [0.04, 0]}'\nVACIA=\nexport CON_EXPORT=si\n"
                       "SOLO_NOMBRE\n", encoding="utf-8")
    entorno = {"TYPESAFE_API_KEY": "llave-del-entorno"}
    cargadas = cargar_env(archivo, entorno)
    assert entorno["TYPESAFE_API_KEY"] == "llave-del-entorno"  # el entorno real tiene prioridad
    assert entorno["JUEZ_MODELO"] == "jev-1.13.0" and entorno["VACIA"] == "" and entorno["CON_EXPORT"] == "si"
    assert entorno["PRECIOS_LLM"] == '{"jev-1.13.0": [0.04, 0]}'  # sin las comillas simples
    assert "SOLO_NOMBRE" not in entorno  # sin valor no se inventa uno
    assert sorted(cargadas) == ["CON_EXPORT", "JUEZ_MODELO", "PRECIOS_LLM", "VACIA"]


def test_las_guardias_nunca_se_toman_del_archivo(tmp_path):
    archivo = tmp_path / ".env"
    archivo.write_text("EVAL_BASE_DESECHABLE=1\nEVAL_ARCHIVO_ENV=/otro/.env\nTYPESAFE_API_KEY=x\n", encoding="utf-8")
    entorno: dict[str, str] = {}
    assert cargar_env(archivo, entorno) == ["TYPESAFE_API_KEY"]
    assert "EVAL_BASE_DESECHABLE" not in entorno and "EVAL_ARCHIVO_ENV" not in entorno
    assert SOLO_DEL_ENTORNO == {"EVAL_BASE_DESECHABLE", "EVAL_ARCHIVO_ENV"}
    # del entorno sí valen (el compose de la evaluación la pone en environment:)
    entorno = {"EVAL_BASE_DESECHABLE": "1"}
    cargar_env(archivo, entorno)
    assert entorno["EVAL_BASE_DESECHABLE"] == "1"


def test_cargar_env_sin_archivo_no_hace_nada(tmp_path):
    entorno = {"A": "1"}
    assert cargar_env(tmp_path / "no-existe.env", entorno) == [] and entorno == {"A": "1"}
    assert cargar_env(None, entorno) == [] and entorno == {"A": "1"}


# ------------------------------------------------------------ al importar (subproceso)

def _importar(cwd: Path, entorno_extra: dict[str, str] | None,
              comando: list[str] | None = None) -> subprocess.CompletedProcess:
    """Corre en ``cwd`` (una carpeta temporal: app.config lee el .env de la carpeta de trabajo y
    nunca debe ser el real), con el repositorio en PYTHONPATH."""
    entorno = {k: v for k, v in os.environ.items() if k not in ("PRECIOS_LLM", "PRECIOS_LLM_FECHA")}
    entorno.update(entorno_extra or {})
    entorno["PYTHONPATH"] = str(RAIZ)
    # Importa el paquete y luego app.config, como lo hacen el ejecutor, el juez y la segunda opinión.
    return subprocess.run([sys.executable, *(comando or ["-c", "import evaluacion.ejecutar; print('importado')"])],
                          cwd=cwd, env=entorno, capture_output=True, text=True, timeout=120)


def test_importa_sin_precios_aunque_el_env_traiga_una_fecha_de_precios_vieja(tmp_path):
    # Sin PRECIOS_LLM_FECHA ni precios del bot o del juez: importa normal (la app no lee esas variables).
    assert _importar(tmp_path, None).returncode == 0
    (tmp_path / ".env").write_text("PRECIOS_LLM_FECHA=COMPLETAR\nTYPESAFE_API_KEY=x\n", encoding="utf-8")
    r = _importar(tmp_path, {VARIABLE_ARCHIVO_ENV: str(tmp_path / ".env")})
    assert r.returncode == 0 and "importado" in r.stdout and r.stderr == ""


# ------------------------------------------------------------ plantillas

def test_env_example_trae_el_bloque_de_evaluacion_sin_duplicar():
    texto = (RAIZ / ".env.example").read_text(encoding="utf-8")
    assert "# ── Evaluación (línea base A0)" in texto
    definidas = [linea.split("=", 1)[0] for linea in texto.splitlines()
                 if linea and not linea.startswith("#") and "=" in linea]
    assert len(definidas) == len(set(definidas)), "variables repetidas en .env.example"
    bloque = texto[texto.index("# ── Evaluación (línea base A0)"):]
    del_bloque = [linea.split("=", 1)[0] for linea in bloque.splitlines()
                  if linea and not linea.startswith("#") and "=" in linea]
    # en el .env solo llaves y la URL de la API pública: ni la configuración A0 (va en el compose)
    # ni precios (van en el informe)
    assert del_bloque == ["EVAL_API_PUBLICA_URL", "TYPESAFE_API_KEY"]
    assert "EVAL_API_PUBLICA_URL=COMPLETAR" in bloque and "TYPESAFE_API_KEY=COMPLETAR" in bloque
    for variable in ("CEREBRAS_API_KEY", "BACKEND_API_BASE_URL"):
        assert variable in definidas and variable not in del_bloque
    assert "CEREBRAS_API_KEY, más arriba" in bloque  # se dice que la de arriba debe estar llena
    assert "si ya tienes un .env, pega este\n# bloque al final" in bloque.lower()
    assert "de las variables de ARRIBA" not in bloque  # la frase mal armada de antes
    assert "# JUEZ_MODELO=jev-1.13.0" in bloque
    assert "PRECIOS_LLM=" not in bloque and "PRECIOS_LLM={}" in texto  # el de la app queda como está
    for fija in ("EVAL_BASE_DESECHABLE", "RETRIEVAL_MIN_SCORE", "EMBEDDING_DIM", "PRECIOS_LLM_FECHA"):
        assert fija not in definidas
    assert "~/" not in texto  # ningún archivo fuera del repositorio


def test_compose_de_la_evaluacion_fija_a0_y_no_tiene_rutas_fuera_del_repositorio():
    assert not list((RAIZ / "evaluacion").glob("*.ejemplo"))  # sin plantillas para copiar fuera del repositorio
    compose = (RAIZ / "evaluacion" / "compose.eval.yml").read_text(encoding="utf-8")
    assert "REEMPLAZAR" not in compose and "~" not in compose
    api = compose[compose.index("  api:"):compose.index("  mcp-backend:")]
    mcp = compose[compose.index("\n  mcp-backend:"):compose.index("\n  db:")]
    assert "env_file:\n      - ../.env" in api
    # mcp-backend, como en producción: sin env_file (ninguna llave), solo el puerto y la URL
    assert "env_file" not in mcp
    entorno_mcp = mcp[mcp.index("    environment:"):mcp.index("    ports:")]
    assert re.findall(r"^      (\w+):", entorno_mcp, re.M) == ["MCP_PORT", "BACKEND_API_BASE_URL"]
    # la URL de la API sale de EVAL_API_PUBLICA_URL, nunca de BACKEND_API_BASE_URL del .env
    for servicio in (api, mcp):
        assert re.search(r"^      BACKEND_API_BASE_URL: \$\{EVAL_API_PUBLICA_URL:\?falta EVAL_API_PUBLICA_URL[^}]*"
                         r"--env-file \.env[^}]*\}$", servicio, re.M)
    assert "precios" not in compose.lower()
    assert "docker compose --env-file .env -f evaluacion/compose.eval.yml" in compose
    for linea in ('EVAL_BASE_DESECHABLE: "1"', "ARQUITECTURA: actual", "LLM_PROVIDER: cerebras", 'LLM_RESPALDO: ""',
                  "CEREBRAS_MODEL: gpt-oss-120b", 'RETRIEVAL_TOP_K: "8"', 'RETRIEVAL_MIN_SCORE: "0.78"',
                  "EMBEDDING_MODEL: intfloat/multilingual-e5-base", 'EMBEDDING_DIM: "768"', 'BUCKET_NAME: ""',
                  "MCP_SERVERS: colflux-backend=http://mcp-backend:8000/mcp",
                  "WIKI_URL: https://colflux.github.io/context/"):
        assert f"      {linea}" in api, linea
    assert re.search(r"^      DATABASE_URL: postgresql://colflux:[^@\s]+@db:5432/colflux_ia$", api, re.M)
    # nunca llaves ni contraseñas en el compose; la única es la de la base desechable en loopback
    secretos = re.findall(r"^\s*(\w*(?:KEY|TOKEN|SECRET|PASSWORD|CLAVE)\w*):\s*(.*?)\s*(?:#.*)?$", compose, re.M)
    assert secretos == [("POSTGRES_PASSWORD", "colflux-eval")]
    assert "colflux-eval@db:5432" in api


def test_datos_resultados_anexos_y_env_ignorados_por_git():
    r = subprocess.run(["git", "check-ignore", "--no-index", ".env", ".env.local", "evaluacion/juez.env",
                        ".env.example", "evaluacion/datos/copia_api.json", "evaluacion/resultados/x",
                        "evaluacion/anexos/x"],
                       cwd=RAIZ, capture_output=True, text=True, timeout=30)
    if r.returncode not in (0, 1):
        pytest.skip("git no disponible")
    # cualquier .env.* (otro archivo para EVAL_ARCHIVO_ENV) también; la plantilla .env.example no
    assert r.stdout.split() == [".env", ".env.local", "evaluacion/juez.env", "evaluacion/datos/copia_api.json",
                                "evaluacion/resultados/x", "evaluacion/anexos/x"]


def test_git_recibe_un_entorno_minimo_sin_llaves():
    from evaluacion.esquema import entorno_git
    entorno = entorno_git({"PATH": "/bin", "HOME": "/h", "LC_TIME": "es_CO", "CEREBRAS_API_KEY": "x",
                           "TYPESAFE_API_KEY": "y", "DATABASE_URL": "postgresql://u:p@h/b"})
    assert entorno == {"PATH": "/bin", "HOME": "/h", "LC_TIME": "es_CO"}
