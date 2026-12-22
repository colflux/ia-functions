"""Lista blanca de los endpoints del backend que llama ia-functions (contrato, sin red ni BD).

Inventario real de clientes HTTP hacia el backend (hoy solo GET):

- ``app/adapters/auth/backend_user_directory.py``: GET /api/auth/me/
- ``app/adapters/backend/data_model.py``: GET /api/etl/campos-destino/ y GET /api/geo/sitios/
- ``mcp_server/backend_client.py``: GET /api/geo/sitios/, /api/geo/resumen/, /api/geo/series/,
  /api/proyectos/ y /api/proyectos/<id>/datos/

Exclusiones escritas a propósito (no son olvidos):

- ``app/adapters/llm/ollama.py`` hace ``POST /api/chat``, pero va a **Ollama**, no al backend.
- ``app/adapters/web/descarga_publica.py`` baja URLs prefirmadas públicas del bucket.
- ``telegram_bot/`` llama a la API de ia-functions (/chat, /descargas/excel, /grupos/*) y a Telegram.
- ``/api/ia-carga/*`` EXISTE en el backend, pero ia-functions no lo usa: la subida de documentos
  guarda en su propio bucket y base. Si algún día se usa, esta prueba falla y hay que decidirlo.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from tests.doble_backend import instalar

RAIZ = Path(__file__).resolve().parent.parent

INVENTARIO_BACKEND: dict[str, set[str]] = {
    "app/adapters/auth/backend_user_directory.py": {"/api/auth/me/"},
    "app/adapters/backend/data_model.py": {"/api/etl/campos-destino/", "/api/geo/sitios/"},
    "mcp_server/backend_client.py": {"/api/geo/sitios/", "/api/geo/resumen/", "/api/geo/series/",
                                     "/api/proyectos/", "/api/proyectos/{}/datos/"},
}
LISTA_BLANCA = {
    ("GET", "/api/auth/me/"), ("GET", "/api/etl/campos-destino/"), ("GET", "/api/geo/sitios/"),
    ("GET", "/api/geo/resumen/"), ("GET", "/api/geo/series/"), ("GET", "/api/proyectos/"),
    ("GET", "/api/proyectos/<id>/datos/"),
}
EXCLUIDOS = {
    "app/adapters/llm/ollama.py": "POST /api/chat va a Ollama, no al backend",
    "app/adapters/web/descarga_publica.py": "URLs prefirmadas públicas del bucket, no el backend",
    "app/adapters/llm/openai_compatible.py": "provee el LLM (API OpenAI-compatible del proveedor), no el backend; "
                                             "importa httpx solo para fijar el plazo de conexiones ociosas",
}
MODULOS_HTTP = {"httpx", "requests", "aiohttp", "urllib3"}
SUBMODULOS_HTTP = {"urllib.request", "http.client"}  # urllib.parse no hace peticiones
METODOS_QUE_ESCRIBEN = {"post", "put", "patch", "delete", "request", "send", "stream", "head", "options"}
USO_URL_BASE = {"app/config.py", "app/bootstrap/container.py", "mcp_server/config.py",
                "mcp_server/backend_client.py"}


def _archivos() -> dict[str, str]:
    return {str(p.relative_to(RAIZ)): p.read_text(encoding="utf-8")
            for carpeta in ("app", "mcp_server") for p in sorted((RAIZ / carpeta).rglob("*.py"))}


def analizar(fuente: str) -> dict:
    """Qué módulos HTTP importa, qué rutas /api/ nombra y qué métodos no-GET llama."""
    arbol = ast.parse(fuente)
    modulos, rutas, metodos = set(), set(), set()
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Import):
            modulos |= {a.name for a in nodo.names}
        elif isinstance(nodo, ast.ImportFrom) and nodo.module:
            modulos |= {nodo.module, *(f"{nodo.module}.{a.name}" for a in nodo.names)}
        elif isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute) \
                and nodo.func.attr in METODOS_QUE_ESCRIBEN:
            metodos.add(nodo.func.attr)
        texto = None
        if isinstance(nodo, ast.Constant) and isinstance(nodo.value, str):
            texto = nodo.value
        elif isinstance(nodo, ast.JoinedStr):
            texto = "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in nodo.values)
        if texto:
            rutas |= set(re.findall(r"/api/[A-Za-z0-9_\-/{}]*", texto))
    return {"modulos": {m.split(".")[0] if m.split(".")[0] in MODULOS_HTTP else m
                    for m in modulos if m.split(".")[0] in MODULOS_HTTP or m in SUBMODULOS_HTTP}, "rutas": rutas, "metodos": metodos}


# ── el escáner detecta lo que debe detectar ──────────────────────────────

def test_el_escaner_ve_un_post_y_una_ruta_nueva():
    nuevo = analizar('import httpx\ndef f():\n    return httpx.post(f"{base}/api/ia-carga/lotes/", json={})\n')
    assert nuevo["modulos"] == {"httpx"} and nuevo["metodos"] == {"post"}
    assert "/api/ia-carga/lotes/" in nuevo["rutas"]


# ── la lista blanca se sostiene en el código real ─────────────────────────

def test_solo_los_tres_clientes_conocidos_usan_http_hacia_el_backend():
    con_http = {ruta for ruta, fuente in _archivos().items() if analizar(fuente)["modulos"]}
    assert con_http == set(INVENTARIO_BACKEND) | set(EXCLUIDOS), (
        "hay un cliente HTTP nuevo: inclúyelo en el inventario (o en EXCLUIDOS, diciendo por qué)")


@pytest.mark.parametrize("archivo", sorted(INVENTARIO_BACKEND))
def test_cada_cliente_llama_solo_sus_rutas_y_solo_con_get(archivo):
    datos = analizar(_archivos()[archivo])
    assert datos["rutas"] == INVENTARIO_BACKEND[archivo]
    assert datos["metodos"] == set(), "un cliente del backend usa un método que no es GET"


def test_ninguna_ruta_api_fuera_del_inventario_en_todo_el_codigo():
    permitidas = set().union(*INVENTARIO_BACKEND.values())
    for ruta, fuente in _archivos().items():
        if ruta in EXCLUIDOS or ruta in INVENTARIO_BACKEND:
            continue
        assert not analizar(fuente)["rutas"] - permitidas, ruta


def test_ia_carga_no_se_usa_y_ollama_queda_excluido_por_ir_a_ollama():
    assert not any("ia-carga" in f or "ia_carga" in f for f in _archivos().values())
    ollama = _archivos()["app/adapters/llm/ollama.py"]
    assert "/api/chat" in ollama and "backend" not in ollama.lower()
    assert "Ollama" in EXCLUIDOS["app/adapters/llm/ollama.py"]


def test_la_url_base_del_backend_solo_la_leen_los_clientes_conocidos():
    lectores = {r for r, f in _archivos().items()
                if re.search(r"backend_api_base_url|BACKEND_API_BASE_URL", f, re.IGNORECASE)}
    assert lectores <= USO_URL_BASE


# ── y en ejecución: lo que realmente se pide es la lista blanca ─────────────

def _ejercitar_todos_los_clientes():
    from app.adapters.auth.backend_user_directory import BackendUserDirectory
    from app.adapters.backend.data_model import BackendDataModel
    from mcp_server import backend_client as bc
    from tests.doble_backend import BASE

    BackendUserDirectory(BASE).usuario_por_token("Token abc")
    modelo = BackendDataModel(BASE)
    modelo.campos("Token abc")
    modelo.sitios()
    bc.get_sitios()
    bc.get_resumen("sitio", gas="CH4")
    bc.get_series(gas="CH4", sitio=105)
    bc.get_mediciones(gas="CH4")
    bc.get_proyectos()
    bc.get_datos(3, "cos", limite=1, filtros={"a": "b"})
    bc.sitios_cerca(4.6, -73.5)


def test_en_ejecucion_solo_se_piden_endpoints_de_la_lista_blanca(monkeypatch):
    from mcp_server import backend_client as bc
    monkeypatch.setattr(bc, "BACKEND_API_BASE_URL", __import__("tests.doble_backend", fromlist=["BASE"]).BASE)
    doble = instalar(monkeypatch)
    _ejercitar_todos_los_clientes()
    assert doble.rutas == LISTA_BLANCA
    assert all(m == "GET" for m, _, _ in doble.peticiones)
    assert not any("ia-carga" in r for _, r, _ in doble.peticiones)


def test_una_ruta_fuera_de_la_lista_blanca_haria_fallar_la_comparacion(monkeypatch):
    import httpx
    from tests.doble_backend import BASE
    doble = instalar(monkeypatch)
    httpx.post(f"{BASE}/api/ia-carga/lotes/", json={})
    assert doble.rutas - LISTA_BLANCA == {("POST", "/api/ia-carga/lotes/")}
