"""Importar las rutas con dobles no debe cargar el modelo de embeddings ni abrir Postgres."""

import sys


def test_importar_rutas_sin_modelo_ni_bd(rutas_falsas):
    from app.api import grupos, routes

    assert "get_orchestrator" in rutas_falsas and "get_observaciones_grupo" in rutas_falsas
    assert routes.get_orchestrator is rutas_falsas["get_orchestrator"]
    assert grupos.get_almacen is rutas_falsas["get_almacen"]
    assert not hasattr(sys.modules["sentence_transformers"], "__file__")  # el falso de conftest
