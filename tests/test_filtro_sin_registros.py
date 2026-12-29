"""Un filtro que no trae nada no quiere decir que el dato no exista (M08): la herramienta dice cuántos hay sin él."""
import pytest

from mcp_server.tools import datos, mediciones_gei


@pytest.mark.parametrize("en_total,fecha,avisa", [(4959, "2026", True), (0, "2026", False), (4959, "", False)])
def test_dice_que_sin_el_filtro_si_hay(monkeypatch, en_total, fecha, avisa):
    def get_datos(proyecto, vista, limite=5, sitio=None, filtros=None):
        return {"total": 0 if filtros else en_total, "filas": [], "columnas": [{"campo": "fecha", "clave": "M.fecha"}]}
    monkeypatch.setattr(datos.backend_client, "get_datos", get_datos)
    monkeypatch.setattr(datos.backend_client, "resolve_proyecto", lambda nombre: ({"id": 3, "nombre": "SWAMP"}, None))
    monkeypatch.setattr(datos.backend_client, "get_proyectos", lambda: [{"id": 3, "nombre": "SWAMP"}])
    nota = datos.consultar_datos_campo("clima", proyecto="SWAMP", fecha=fecha)["nota"]
    assert ("el proyecto tiene 4959" in nota) == avisa


def test_un_gas_que_no_se_mide_dice_cuales_si():
    nota = mediciones_gei.consultar_mediciones(gas="O3", municipio="Guatavita")["nota"]
    assert "CH4, CO2, N2O" in nota
