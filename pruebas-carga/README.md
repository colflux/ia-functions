# Pruebas de carga del asistente

Mide cuántas personas a la vez aguanta el asistente antes de ponerse lento o fallar, cuánto cuesta y si se mezclan las conversaciones. No toca `colflux.com` ni el bot publicado: corre contra una instancia de prueba aparte.

## Qué es k6

[k6](https://k6.io) es una herramienta que simula muchos usuarios enviando peticiones a la vez. `carga.js` es el guion que corre dentro de k6: cada usuario simulado manda preguntas de consulta a `/chat`, con un nombre propio (`carga-<corrida>-<nivel>-<usuario>`) y una espera de 3 a 8 s entre preguntas, como una persona. Marca si la respuesta llegó saturada, vacía o con error, y revisa que una conversación no reciba el municipio de otra (cruce de memoria).

## Piezas

| Archivo | Para qué |
|---|---|
| `carga.js` | Guion de k6: las preguntas, la espera y las comprobaciones. |
| `correr.mjs` | Sube la carga nivel por nivel, vigila el servidor, y escribe `resultados/<corrida>/`. Se detiene si el bot falla o si el servidor compartido empieza a sufrir. |
| `actualizar.mjs` | Pone en la instancia de prueba una versión nueva del motor desde la rama, para volver a medir. |
| `informe.mjs` | Arma `informe.html` con todas las corridas y sus hallazgos. |
| `servidor/compose.yml` | La instancia de prueba: API del motor, MCP, base y un servidor de datos sintéticos. |
| `servidor/datos.py` | Responde las consultas del motor con una copia de los datos, sin tocar la plataforma real. |

`resultados/` e `informe.html` no se versionan (ver `.gitignore`): son datos de cada corrida.

## Montaje (una vez)

1. Un alias SSH `colflux` que entre al servidor donde corre la instancia (k6 corre ahí, no en tu máquina).
2. En el servidor, `~/colflux-carga/` con `compose.yml` y `datos.py`, y una copia de los datos en `copia_api.json` (sale de `evaluacion/datos/` del motor).
3. El `.env` del motor, montado como indica `compose.yml`.

La instancia solo se enciende durante la prueba; `correr.mjs` la levanta y la apaga.

## Correr

```
node pruebas-carga/actualizar.mjs --ver        # ¿hay cambios sin probar en la rama?
node pruebas-carga/actualizar.mjs un-agente    # deja lista la última versión
node pruebas-carga/correr.mjs --niveles 1,10,20,40 --tope 600
```

Opciones de `correr.mjs`: `--niveles` (personas a la vez por tanda), `--tope` (máximo de preguntas, para acotar el costo), `--duracion` (segundos por tanda), `--freno` (carga del servidor a la que se detiene para cuidar los otros servicios), `--probar` (comprueba las reglas de parada sin red).

El costo se calcula con los precios por token de la línea base, que están en `correr.mjs` y faltan por confirmar.
