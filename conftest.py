"""Configuración común de pytest: sin red ni base de datos.

- Pone un módulo falso ``sentence_transformers`` para que importar la app no cargue el modelo.
- ``rutas_falsas`` sustituye los ``get_*`` de ``app.api.routes`` y ``app.api.grupos`` por dobles.
- Las pruebas no dependen del ``.env`` real de la raíz: ``EVAL_ARCHIVO_ENV`` vacía hace que el paquete
  ``evaluacion`` no lo cargue (también en los subprocesos, que la heredan), y ``app.config`` se importa
  aquí desde una carpeta vacía, así ``Settings`` (``env_file = ".env"``, relativo a la carpeta de
  trabajo) no encuentra ningún ``.env`` y queda con sus valores por defecto y el entorno.
- No uses ``TestClient`` como gestor de contexto sobre ``app.main:app``: su startup llama a
  ``init_schema`` y se conecta a Postgres. Usa ``TestClient(app)`` sin ``with`` sobre un router.
"""

import os
import sys
import tempfile
import types
from unittest.mock import MagicMock

import pytest

os.environ["EVAL_ARCHIVO_ENV"] = ""


def _importar_config_sin_env() -> None:
    """Crea ``app.config.settings`` (se arma al importar) con la carpeta de trabajo en una carpeta
    vacía, para que no lea el ``.env`` de la raíz. Sin pydantic-settings no hace nada."""
    if "app.config" in sys.modules:
        return
    anterior = os.getcwd()
    with tempfile.TemporaryDirectory() as vacia:
        os.chdir(vacia)
        try:
            import app.config  # noqa: F401
        except ImportError:
            pass
        finally:
            os.chdir(anterior)


_importar_config_sin_env()

if "sentence_transformers" not in sys.modules:
    _falso = types.ModuleType("sentence_transformers")
    _falso.SentenceTransformer = MagicMock(name="SentenceTransformer")
    sys.modules["sentence_transformers"] = _falso


@pytest.fixture
def rutas_falsas(monkeypatch):
    """Importa las rutas (necesita las dependencias de requirements.txt) con dobles del container."""
    pytest.importorskip("fastapi")
    pytest.importorskip("psycopg")
    from app.api import grupos, routes

    dobles = {}
    for modulo in (routes, grupos):
        for nombre in [n for n in dir(modulo)
                       if n.startswith("get_") and getattr(getattr(modulo, n), "__module__", "")
                       == "app.bootstrap.container"]:
            doble = dobles.setdefault(nombre, MagicMock(name=nombre))
            monkeypatch.setattr(modulo, nombre, doble)
    return dobles
