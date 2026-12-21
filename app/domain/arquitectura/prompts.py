"""Los prompts de una arquitectura: unir sus fragmentos, conocer sus huecos y rellenarlos."""
import re
from string import Formatter

from app.domain.arquitectura.catalogo import FORMAT, USOS

SEPARADOR = "\n\n"  # entre fragmentos: una línea en blanco
_HUECO = re.compile(r"\{([^\W\d]\w*)\}")


def unir(textos: list[str]) -> str:
    return SEPARADOR.join(textos)


def huecos(texto: str, relleno: str) -> set[str]:
    """Los nombres entre llaves de un fragmento. Con FORMAT, ValueError si una llave
    literal quedó sin duplicar o si el hueco trae formato o atributos («{x!r}», «{x.y}»)."""
    if relleno != FORMAT:
        return set(_HUECO.findall(texto))
    nombres = set()
    for _, nombre, formato, conversion in Formatter().parse(texto):
        if nombre is None:
            continue
        if formato or conversion or not nombre.isidentifier():
            raise ValueError("hay llaves «{ }» que no son un hueco; las literales van dobles, «{{ }}»")
        nombres.add(nombre)
    return nombres


def rellenar(uso: str, texto: str, **valores: str) -> str:
    """El prompt listo para el modelo. `uso` es la entrada o la pieza que lo pide (ver
    catalogo.USOS): de ahí salen los huecos y si se rellenan con format o con replace."""
    definido = USOS[uso]
    if set(valores) != set(definido.huecos):
        raise ValueError(f"«{uso}» se rellena con {list(definido.huecos)} y llegó {sorted(valores)}")
    if not definido.huecos:
        return texto
    if definido.relleno == FORMAT:
        return texto.format(**valores)
    for nombre, valor in valores.items():
        texto = texto.replace("{" + nombre + "}", valor)
    return texto
