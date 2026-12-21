"""El seguro contra gasto de ``conftest.py``: llaves vacías y nada fuera de la propia máquina.

Ninguna prueba de aquí intenta una conexión real: las funciones de red originales se sustituyen por
un doble que solo anota, así que aun con el seguro roto no saldría nada.
"""

from __future__ import annotations

import os
import socket

import pytest

import conftest

FUERA = "203.0.113.1"  # TEST-NET-3: reservada para documentación


@pytest.fixture
def red_de_mentira(monkeypatch):
    llamadas = []
    for nombre in conftest.RED_ORIGINAL:
        monkeypatch.setitem(conftest.RED_ORIGINAL, nombre, lambda *a, _n=nombre, **k: llamadas.append(_n))
    return llamadas


def _seguro_puesto() -> bool:
    return (socket.socket.connect, socket.socket.connect_ex, socket.socket.sendto, socket.getaddrinfo) == (
        conftest._connect, conftest._connect_ex, conftest._sendto, conftest._getaddrinfo)


def test_las_llaves_de_proveedores_y_jev_quedan_vacias():
    from app.config import settings
    assert {os.environ[n] for n in conftest.LLAVES_DE_PAGO} == {""}
    assert {"GROQ_API_KEY", "CEREBRAS_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY",
            "TYPESAFE_API_KEY"} <= set(conftest.LLAVES_DE_PAGO)
    assert (settings.groq_api_key, settings.cerebras_api_key, settings.gemini_api_key,
            settings.anthropic_api_key) == ("", "", "", "")


def test_no_hay_proxy_que_saque_una_conexion_local():
    assert not [n for n in os.environ if n.lower() in ("http_proxy", "https_proxy", "all_proxy")]


@pytest.mark.parametrize("intento", [
    lambda s: s.connect((FUERA, 443)),
    lambda s: s.connect_ex((FUERA, 443)),
    lambda s: s.sendto(b"x", (FUERA, 53)),
    lambda s: socket.getaddrinfo("api.ejemplo.invalid", 443),
    lambda s: socket.create_connection(("api.ejemplo.invalid", 443)),
], ids=["connect", "connect_ex", "sendto", "getaddrinfo", "create_connection"])
def test_salir_de_la_maquina_falla_con_un_mensaje_claro(red_de_mentira, intento):
    assert _seguro_puesto()
    with socket.socket() as s, pytest.raises(conftest.ConexionBloqueada, match="fuera de esta máquina"):
        intento(s)
    assert red_de_mentira == []


@pytest.mark.parametrize("host", ["127.0.0.1", "127.5.0.1", "::1", "::ffff:127.0.0.1", "localhost"])
def test_la_propia_maquina_si_se_permite(red_de_mentira, host):
    with socket.socket() as s:
        s.connect((host, 1))
    socket.getaddrinfo(host, 1)
    assert red_de_mentira == ["connect", "getaddrinfo"]


@pytest.mark.parametrize("conninfo", [
    "postgresql://u:c@db.ejemplo.invalid:5432/x",
    f"host=localhost hostaddr={FUERA} dbname=x",
])
def test_postgres_remoto_tambien_se_bloquea(conninfo):
    psycopg = pytest.importorskip("psycopg")
    assert psycopg.connect.__func__.__module__ == "conftest"  # sin el seguro no se intenta nada
    with pytest.raises(conftest.ConexionBloqueada):
        psycopg.connect(conninfo)
