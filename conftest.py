"""Configuración común de pytest: sin red ni base de datos.

- Pone un módulo falso ``sentence_transformers`` para que importar la app no cargue el modelo.
- ``rutas_falsas`` sustituye los ``get_*`` de ``app.api.routes`` y ``app.api.grupos`` por dobles.
- Las pruebas no dependen del ``.env`` real de la raíz: ``EVAL_ARCHIVO_ENV`` vacía hace que el paquete
  ``evaluacion`` no lo cargue (también en los subprocesos, que la heredan), y ``app.config`` se importa
  aquí desde una carpeta vacía, así ``Settings`` (``env_file = ".env"``, relativo a la carpeta de
  trabajo) no encuentra ningún ``.env`` y queda con sus valores por defecto y el entorno.
- No uses ``TestClient`` como gestor de contexto sobre ``app.main:app``: su startup llama a
  ``init_schema`` y se conecta a Postgres. Usa ``TestClient(app)`` sin ``with`` sobre un router.
- Seguro contra gasto: las llaves de los proveedores de modelos y de JEV quedan vacías y toda
  conexión fuera de esta máquina lanza ``ConexionBloqueada`` (ver ``tests/test_sin_gasto.py``).
  Vale para el proceso de pytest; un subproceso hereda las llaves vacías, pero no el bloqueo de red.
- ``--regenerar-dorados`` reescribe ``tests/dorados``; sin esa opción las pruebas solo comparan.
"""

import ipaddress
import os
import socket
import sys
import tempfile
import types
from unittest.mock import MagicMock

import pytest

os.environ["EVAL_ARCHIVO_ENV"] = ""

# Vacías y no borradas: así tampoco las rellena un .env (el entorno manda sobre el archivo).
LLAVES_DE_PAGO = (
    "GROQ_API_KEY", "CEREBRAS_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "OPENAI_API_KEY", "TYPESAFE_API_KEY",
)
for _nombre in [n for n in os.environ if n.upper() in LLAVES_DE_PAGO]:
    del os.environ[_nombre]
os.environ.update(dict.fromkeys(LLAVES_DE_PAGO, ""))

# Con un proxy en la propia máquina, una conexión «local» saldría a internet.
for _nombre in [n for n in os.environ
                if n.lower() in ("http_proxy", "https_proxy", "all_proxy", "ftp_proxy", "grpc_proxy")]:
    del os.environ[_nombre]


class ConexionBloqueada(RuntimeError):
    """Una prueba intentó salir de la máquina. No es un OSError: así ningún cliente la trata como
    un fallo de red que se reintenta o se degrada en silencio."""


def _es_local(host) -> bool:
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if host in ("", "localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host.split("%")[0])
    except ValueError:
        return False
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return ip.is_loopback or ip.is_unspecified


def _exigir_local(host) -> None:
    if not _es_local(host):
        raise ConexionBloqueada(f"Las pruebas no pueden conectarse fuera de esta máquina (destino: {host!r}). "
                                "Usa un doble: nada de modelos ni servicios reales.")


# Las funciones reales, aparte para que la prueba del seguro pueda sustituirlas y ver que no se llaman.
RED_ORIGINAL = {
    "connect": socket.socket.connect,
    "connect_ex": socket.socket.connect_ex,
    "sendto": socket.socket.sendto,
    "getaddrinfo": socket.getaddrinfo,
}


def _exigir_destino(sock, direccion) -> None:
    if sock.family in (socket.AF_INET, socket.AF_INET6):
        _exigir_local(direccion[0])


def _connect(sock, direccion):
    _exigir_destino(sock, direccion)
    return RED_ORIGINAL["connect"](sock, direccion)


def _connect_ex(sock, direccion):
    _exigir_destino(sock, direccion)
    return RED_ORIGINAL["connect_ex"](sock, direccion)


def _sendto(sock, datos, *resto):
    _exigir_destino(sock, resto[-1])
    return RED_ORIGINAL["sendto"](sock, datos, *resto)


def _getaddrinfo(host, *args, **kwargs):
    _exigir_local(host)  # resolver un nombre ya es salir a preguntar al DNS
    return RED_ORIGINAL["getaddrinfo"](host, *args, **kwargs)


socket.socket.connect = _connect
socket.socket.connect_ex = _connect_ex
socket.socket.sendto = _sendto
socket.getaddrinfo = _getaddrinfo


def _bloquear_postgres_remoto() -> None:
    """libpq abre sus conexiones en C, sin pasar por ``socket``."""
    try:
        import psycopg
        from psycopg.conninfo import conninfo_to_dict
    except ImportError:
        return
    real = psycopg.Connection.connect.__func__

    def connect(cls, conninfo="", **kwargs):
        datos = {**conninfo_to_dict(conninfo), **kwargs}
        for clave, variable in (("host", "PGHOST"), ("hostaddr", "PGHOSTADDR")):
            for host in str(datos.get(clave) or os.environ.get(variable) or "").split(","):
                if not host.startswith("/"):  # «/…» es el socket Unix local
                    _exigir_local(host)
        return real(cls, conninfo, **kwargs)

    psycopg.Connection.connect = classmethod(connect)
    psycopg.connect = psycopg.Connection.connect


_bloquear_postgres_remoto()


def pytest_addoption(parser) -> None:
    parser.addoption("--regenerar-dorados", action="store_true", default=False,
                     help="Reescribe los archivos de tests/dorados con el comportamiento del código actual.")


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


@pytest.fixture(autouse=True)
def _vaciar_cache_backend():
    """La memoria de consultas al backend (mcp_server/backend_client.py) es de proceso: si una prueba
    deja una respuesta guardada, la siguiente la lee en vez de su doble. Se vacía antes de cada prueba."""
    try:
        from mcp_server import backend_client
    except ImportError:  # sin httpx no hay memoria que vaciar
        yield
        return
    backend_client.limpiar_cache()
    yield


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
