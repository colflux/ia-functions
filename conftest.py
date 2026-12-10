"""Configuración común de pytest: sin red ni base de datos.

- Pone un módulo falso ``sentence_transformers`` para que importar la app no cargue el modelo.
- ``rutas_falsas`` sustituye los ``get_*`` de ``app.api.routes`` y ``app.api.grupos`` por dobles.
- No uses ``TestClient`` como gestor de contexto sobre ``app.main:app``: su startup llama a
  ``init_schema`` y se conecta a Postgres. Usa ``TestClient(app)`` sin ``with`` sobre un router.
"""

import sys
import types
from unittest.mock import MagicMock

import pytest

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
