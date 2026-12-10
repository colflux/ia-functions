"""Reversión del registro de consumo: borra la tabla consumo_llm (con sus índices) y
nada más. No toca conversaciones, mensajes, mediciones ni documentos.

Uso, dentro del contenedor del asistente:

    python -m app.scripts.revertir_consumo_llm             # muestra qué haría
    python -m app.scripts.revertir_consumo_llm --aplicar   # borra la tabla

Ojo: init_schema() la vuelve a crear vacía al arrancar la API. Para retirar el
registro del todo, primero despliega el código sin él (o CONSUMO_REGISTRO=false y
quita la tabla de init_schema) y después corre este script.
"""

import sys

SQL_REVERSION = ("DROP TABLE IF EXISTS consumo_llm",)


def main(argv: list[str] | None = None, conectar=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    aplicar = "--aplicar" in argv
    for sql in SQL_REVERSION:
        print(("Ejecutando: " if aplicar else "Se ejecutaría: ") + sql)
    if not aplicar:
        print("Nada cambió. Agrega --aplicar para borrar la tabla consumo_llm.")
        return 0
    if conectar is None:
        from app.db.session import get_connection as conectar
    with conectar() as conn:
        for sql in SQL_REVERSION:
            conn.execute(sql)
    print("Tabla consumo_llm borrada.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
