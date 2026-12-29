"""requirements-test.txt = requirements.txt (mismas versiones) sin lo que trae torch, más pytest."""

from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
CON_TORCH = ("sentence-transformers", "faster-whisper")


def _lineas(nombre: str) -> list[str]:
    return [l.strip() for l in (RAIZ / nombre).read_text(encoding="utf-8").splitlines()
            if l.strip() and not l.lstrip().startswith("#")]


def test_requirements_test_es_requirements_sin_torch_mas_pytest():
    completo = _lineas("requirements.txt")
    esperado = [l for l in completo if not l.startswith(CON_TORCH)]
    pytest_fijado = [l for l in _lineas("requirements-dev.txt") if l.startswith("pytest==")]
    assert len(pytest_fijado) == 1
    assert _lineas("requirements-test.txt") == [*esperado, *pytest_fijado]
    assert any(l.startswith("PyYAML==") for l in _lineas("requirements-test.txt"))
    assert not any(l.startswith(CON_TORCH) or l.lower().startswith("torch") for l in _lineas("requirements-test.txt"))
