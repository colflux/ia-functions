"""La entrada de texto tal como es hoy, para quien arma el orquestador sin una definición.

Trae los mismos valores que app/arquitecturas/actual.yaml (una prueba los compara). La única
diferencia es `mas_parecidas`: aquí queda en None porque sin definición la cantidad de
herramientas la decide el enrutador que recibe el orquestador, como siempre.
"""
from types import MappingProxyType

from app.domain.arquitectura.catalogo import ENV_TEXTO, HERRAMIENTAS_EXPORTABLES
from app.domain.arquitectura.definicion import Agente, Arquitectura, Entrada, Herramientas, Pieza, PrimeraVuelta


def arquitectura_por_defecto(prompt: str) -> Arquitectura:
    general = Agente(
        nombre="general", modelo=ENV_TEXTO, fragmentos=("general",), prompt=prompt, max_vueltas=7,
        herramientas=Herramientas(disponibles=None, primera_vuelta=PrimeraVuelta(
            mas_parecidas=None,
            siempre=("listar_sitios",),
            con_sesion=("consultar_observaciones_grupo",),
            si_pide_excel=HERRAMIENTAS_EXPORTABLES)),
        antes=(Pieza("diccionario_previo", MappingProxyType({"parecido_minimo": 0.86, "max_terminos": 2})),))
    texto = Entrada(
        nombre="texto", agente="general", pasos=(Pieza("respuestas_fijas"),),
        salida=(Pieza("texto_plano"), Pieza("sin_tablas_ni_citas"), Pieza("frase_diccionario"),
                Pieza("oferta_excel")))
    return Arquitectura("actual", "La entrada de texto de hoy", MappingProxyType({"texto": texto}),
                        MappingProxyType({"general": general}))
