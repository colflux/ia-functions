"""Verificación de la copia de la API pública después de la corrida.

Vuelve a pedir a la API pública las MISMAS rutas que tiene la copia (solo GET, sin llaves, por
la lista blanca y con la misma pausa y normalización de ``evaluacion/capturar_api.py``), calcula
la huella con ``sha256_respuestas`` de ``evaluacion/copia_api.py`` y la compara con la de la copia.
Así se sabe si los datos reales cambiaron mientras se corría (y si los valores esperados que
salieron de la copia siguen valiendo).

    .venv/bin/python -m evaluacion.verificar_copia --copia evaluacion/datos/copia_api.json \\
        --corrida evaluacion/resultados/<corrida> [--pausa 1]

Antes de pedir nada exige que la copia sea la que usó la corrida: misma huella de las respuestas
y mismo servidor (``base_url``), y muestra a qué servidor va a pedir.

Guarda en la carpeta de la corrida (no toca ``corrida.json``):

- ``verificaciones_copia.jsonl``: historial SOLO-AGREGAR, una línea por cada verificación (también
  las que no se pudieron completar por un error de red).
- ``verificacion_copia.json``: la última verificación CONCLUYENTE (todas las rutas respondieron),
  la que lee el informe. Una verificación con rutas sin respuesta no pisa una concluyente anterior
  (solo va al historial); si no había ninguna, se guarda para que el informe vea que está pendiente.

Formato de cada verificación::

    {"fecha": "<ahora, UTC>", "base_url": "https://…", "fecha_copia": "<fecha de la copia>",
     "rutas_verificadas": <n>, "sha256_copia": "…", "sha256_ahora": "…", "sin_cambios": true|false,
     "rutas_cambiadas": ["/api/…", …], "rutas_con_error": ["/api/…", …]}

``rutas_con_error``: la petición no llegó (error de red); esas rutas no se pudieron comparar y no
van en ``rutas_cambiadas``. Código de salida: 0 sin cambios, 1 con cambios, 2 error (copia o
corrida ilegibles, copia o servidor distintos de los que usó la corrida, o alguna ruta con error
de red).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import httpx

from evaluacion.capturar_api import ErrorCaptura, capturar, describir_peticion
from evaluacion.copia_api import CopiaApi, ErrorCopia, cargar_copia, sha256_respuestas
from evaluacion.esquema import ARCHIVO_CORRIDA, escribir_atomico, leer_corrida, mensaje_error_so

ARCHIVO_VERIFICACION = "verificacion_copia.json"
ARCHIVO_HISTORIAL = "verificaciones_copia.jsonl"

AYUDA = """Comprueba que los datos de la API pública no cambiaron durante la corrida.

Vuelve a pedir (solo GET, sin llaves) las mismas rutas que tiene la copia y compara su huella con
la de la copia. Hazlo una vez, después de la última repetición:
    .venv/bin/python -m evaluacion.verificar_copia --copia evaluacion/datos/copia_api.json \\
        --corrida evaluacion/resultados/<corrida>

Antes de pedir nada exige que la copia y el servidor sean los que usó la corrida.
Deja verificacion_copia.json (la que lee el informe) y el historial verificaciones_copia.jsonl
en la carpeta de la corrida.
Código de salida: 0 los datos no cambiaron; 1 cambiaron (las repeticiones hechas con esta copia
no sirven); 2 error (copia o corrida que no existen, copia o servidor distintos, o una ruta sin
respuesta por la red: repítelo más tarde).
"""

# Colombia no cambia de hora en el año: UTC-5 fijo (no depende de la base de zonas horarias).
HORA_COLOMBIA = timezone(timedelta(hours=-5))
_MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
          "noviembre", "diciembre")


def fecha_legible(iso: str | None) -> str:
    """«2026-12-10T12:00:00Z» → «10 de diciembre de 2026, 7:00 a. m. (hora de Colombia)», con la hora
    en el mismo formato que el informe. Si no se entiende la fecha, la devuelve tal cual."""
    if not iso:
        return "fecha desconocida"
    try:
        fecha = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return str(iso)
    if fecha.tzinfo is None:
        fecha = fecha.replace(tzinfo=timezone.utc)
    f = fecha.astimezone(HORA_COLOMBIA)
    hora = f.hour % 12 or 12
    return (f"{f.day} de {_MESES[f.month - 1]} de {f.year}, {hora}:{f.minute:02d} "
            f"{'a. m.' if f.hour < 12 else 'p. m.'} (hora de Colombia)")


def frase(texto: str) -> str:
    """El texto con punto final (si no termina ya en «.», «?», «!» o «…»)."""
    texto = texto.rstrip()
    return texto if texto.endswith((".", "?", "!", "…")) else texto + "."


def verificar(copia: CopiaApi, *, pausa_s: float = 1.0, transporte: httpx.BaseTransport | None = None,
              dormir: Callable[[float], None] | None = None, ahora: Callable[[], datetime] | None = None,
              al_pedir: Callable[[str, dict[str, Any]], None] | None = None) -> dict[str, Any]:
    """Pide de nuevo las rutas de la copia y devuelve el documento de ``verificacion_copia.json``."""
    rutas = list(copia.respuestas)
    if not rutas:
        raise ErrorCopia(f"{copia.ruta}: la copia no tiene rutas que verificar")
    ahora = ahora or (lambda: datetime.now(timezone.utc))
    nueva = capturar(copia.base_url, rutas, datos=False, pausa_s=pausa_s, transporte=transporte,
                     dormir=dormir or time.sleep, ahora=ahora, al_pedir=al_pedir)
    respuestas = nueva["respuestas"]
    con_error = [r for r in rutas if respuestas[r].get("estado") is None and respuestas[r].get("error")]
    cambiadas = [r for r in rutas if r not in con_error and respuestas[r] != copia.respuestas[r]]
    sha_ahora = sha256_respuestas(respuestas)
    return {
        "fecha": nueva["fecha"],
        "base_url": nueva["base_url"],
        "fecha_copia": copia.fecha,
        "rutas_verificadas": len(rutas),
        "sha256_copia": copia.sha256,
        "sha256_ahora": sha_ahora,
        "sin_cambios": sha_ahora == copia.sha256,
        "rutas_cambiadas": cambiadas,
        "rutas_con_error": con_error,
    }


def carpeta_corrida(ruta: str | Path) -> tuple[Path, dict[str, Any]]:
    """Carpeta de la corrida y su ``corrida.json`` (acepta la carpeta o el archivo corrida.json)."""
    ruta = Path(ruta).expanduser()
    if not ruta.exists():
        raise ErrorCopia(f"la corrida {ruta} no existe. Pasa la carpeta de la corrida "
                         "(evaluacion/resultados/<corrida>)")
    if ruta.is_file() and ruta.name != ARCHIVO_CORRIDA:
        raise ErrorCopia(f"{ruta} no es un {ARCHIVO_CORRIDA}. Pasa la carpeta de la corrida "
                         "(evaluacion/resultados/<corrida>)")
    carpeta = ruta if ruta.is_dir() else ruta.parent
    if not (carpeta / ARCHIVO_CORRIDA).is_file():
        raise ErrorCopia(f"{ruta} no tiene {ARCHIVO_CORRIDA}: no es la carpeta de una corrida. Pasa "
                         "evaluacion/resultados/<corrida>")
    return carpeta, leer_corrida(carpeta)


def comprobar_misma_copia(corrida: dict[str, Any], copia: CopiaApi) -> None:
    """La copia debe ser la que usó la corrida: misma huella de las respuestas y mismo servidor."""
    registro = corrida.get("copia_api") or {}
    usada = registro.get("sha256")
    if not usada:
        raise ErrorCopia("la corrida no usó copia de la API (--copia-api): no hay nada que verificar")
    if usada != copia.sha256:
        raise ErrorCopia(f"la copia {copia.ruta} no es la que usó la corrida (sha256 {copia.sha256[:12]}… "
                         f"en vez de {usada[:12]}…). Pasa con --copia el archivo que indica la corrida: "
                         f"{registro.get('ruta') or 'copia_api.ruta en corrida.json'}")
    if (registro.get("base_url") or "") != copia.base_url:
        raise ErrorCopia(f"la copia apunta al servidor {copia.base_url or '(vacío)'} y la corrida usó "
                         f"{registro.get('base_url') or '(vacío)'}: no se verifica contra otro servidor")


def guardar(carpeta: Path, doc: dict[str, Any]) -> tuple[Path, dict[str, Any] | None]:
    """Agrega la verificación al historial y, si es concluyente (o no hay ninguna anterior), la deja
    en ``verificacion_copia.json``. Devuelve (archivo vigente, verificación anterior conservada)."""
    with (carpeta / ARCHIVO_HISTORIAL).open("a", encoding="utf-8") as f:
        f.write(json.dumps(doc, ensure_ascii=False) + "\n")
    destino = carpeta / ARCHIVO_VERIFICACION
    anterior = None
    if destino.is_file():
        try:
            anterior = json.loads(destino.read_text(encoding="utf-8"))
        except ValueError:
            anterior = None
    concluyente = not doc["rutas_con_error"]
    anterior_concluyente = isinstance(anterior, dict) and not anterior.get("rutas_con_error")
    if concluyente or not anterior_concluyente:
        escribir_atomico(destino, json.dumps(doc, ensure_ascii=False, indent=2))
        return destino, None
    return destino, anterior


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluacion.verificar_copia", description=AYUDA,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--copia", type=Path, required=True, help="la copia de la API que usó la corrida")
    parser.add_argument("--corrida", type=Path, required=True, help="carpeta de la corrida o su corrida.json")
    parser.add_argument("--pausa", type=float, default=1.0, help="segundos entre peticiones (por defecto 1)")
    a = parser.parse_args(argv)
    try:
        copia = cargar_copia(a.copia.expanduser())
        carpeta, corrida = carpeta_corrida(a.corrida)
        comprobar_misma_copia(corrida, copia)
        print(f"Se piden de nuevo {len(copia.respuestas)} rutas (solo GET, sin llaves) al servidor {copia.base_url}.",
              file=sys.stderr)
        doc = verificar(copia, pausa_s=a.pausa,
                        al_pedir=lambda r, x: print(f"  {describir_peticion(r, x)}", file=sys.stderr))
        destino, conservada = guardar(carpeta, doc)
    except (ErrorCopia, ErrorCaptura, ValueError) as exc:
        print(frase(f"No se pudo verificar la copia: {exc}"), file=sys.stderr)
        return 2
    except OSError as exc:
        print(mensaje_error_so(exc, "Revisa las rutas de --copia y --corrida y que tu usuario pueda escribir en la "
                                    "carpeta de la corrida."), file=sys.stderr)
        return 2
    n_err, n_cambio = len(doc["rutas_con_error"]), len(doc["rutas_cambiadas"])
    print(f"Verificación de la copia de la API (servidor {doc['base_url']}), guardada en {destino}.")
    n_rutas = doc["rutas_verificadas"]
    print(f"  Copia del {fecha_legible(doc['fecha_copia'])} · verificada el {fecha_legible(doc['fecha'])} · "
          f"{n_rutas} {'ruta' if n_rutas == 1 else 'rutas'}.")
    if n_err:
        verbo = "No se pudo pedir 1 ruta" if n_err == 1 else f"No se pudieron pedir {n_err} rutas"
        print(f"  {verbo} (error de red): {', '.join(doc['rutas_con_error'])}. Vuelve a correr este mismo "
              "comando más tarde.")
        if conservada:
            print(f"  Se conserva la verificación anterior, del {fecha_legible(conservada.get('fecha'))}, en "
                  f"{destino}; esta quedó solo en el historial ({ARCHIVO_HISTORIAL}).")
    if n_cambio:
        print(f"  Los datos CAMBIARON en {n_cambio} {'ruta' if n_cambio == 1 else 'rutas'}: "
              f"{', '.join(doc['rutas_cambiadas'])}.")
        print("  Qué hacer: los valores esperados que salieron de la copia pueden no coincidir con lo que el bot "
              "consultó, así que las repeticiones hechas con esta copia no sirven (el informe saldrá NO "
              "VÁLIDO): captura una copia nueva con .venv/bin/python -m evaluacion.capturar_api y repite las "
              "corridas con ella, en un horario de poco uso.")
    elif doc["sin_cambios"]:
        print("  Los datos no cambiaron desde la copia: los valores esperados de la corrida siguen valiendo.")
    if n_err:
        return 2
    return 0 if doc["sin_cambios"] else 1


if __name__ == "__main__":
    sys.exit(main())
