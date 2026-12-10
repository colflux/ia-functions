# Banco de evaluación del asistente

Banco de preguntas en YAML, cargador con validación y chequeos automáticos. No llama a ningún modelo:
solo define qué se pregunta, qué se espera y cómo se mide. El código es el esquema (`banco.py`).

> El repositorio es público: aquí solo van preguntas sintéticas (`banco_ejemplo.yaml`). Los
> anexos (`evaluacion/anexos/`) y los resultados (`evaluacion/resultados/`) están en `.gitignore`.

## Formato

```yaml
rubrica:                       # lista de criterios con su escala
  - id: exactitud
    descripcion: ...
    escala: {min: 0, max: 2, niveles: {0: incorrecta, 2: correcta}}
preguntas:
  - id: E02                    # obligatorio, único
    tipo: datos                # obligatorio: proyecto|datos|herramienta|mixta|limite|fuera_de_alcance
    texto: ¿Cuántas ... {sitio}?   # obligatorio; null = pendiente (se carga y no se ejecuta)
    respuesta_esperada: ...    # obligatorio si hay texto; es la referencia que usa el juez
```

Opcionales:

| Campo | Tipo | Significado |
|---|---|---|
| `herramientas_aceptadas` | lista de listas | Conjuntos de herramientas aceptados; lo usado debe coincidir con uno. `[]` como elemento = ninguna herramienta (`[[x], []]`: x o ninguna). Reemplaza a `herramientas_esperadas`, que se rechaza |
| `herramientas_prohibidas` | lista | Herramientas que no deben usarse |
| `espera_negativa` | bool o `indistinto` | `true`: negarse es lo correcto; `indistinto`: vale responder o redirigir (B44) |
| `valores_esperados` | lista | Textos o números que deben aparecer |
| `dato` | bool (`sí`/`no` también) | La respuesta depende de un dato real |
| `parametros` | mapa | Marcadores `{nombre}` del texto → valor |
| `criterio_revisor` | texto | Qué debe mirar la persona que revisa |
| `conversacion` | lista | Turnos previos (textos que alternan usuario/asistente, o `{rol, texto}`) |
| `sesion` | texto | `reportador` se puede excluir de una corrida |
| `intencion`, `origen_pregunta` | texto | Metadatos |
| `documentos` | lista de ids | Documentos de la pregunta |
| `provisional` | bool | Pregunta aún no confirmada |
| `requiere` | cadena o lista | Piezas necesarias: `wiki`, `diccionario`, `datos_api`, `sesion_reportador`, `telegram_grupo`, `anexo:<archivo>` |

### Mapeo vault → tipo

- `limite`: L01–L07, L09, L10 y B45.
- `fuera_de_alcance`: L08 y las preguntas de intención «fuera».

El cargador exige que esos ids usen su tipo.

## Anexos y piezas

`anexo:<archivo>` se busca en `evaluacion/anexos/` (local, no versionado) o donde diga
`EVALUACION_ANEXOS`: una carpeta, o un mapa `id=ruta,id2=ruta2`. Si falta una pieza, la pregunta se
omite y se anota bajo esa pieza en `omitidas_por_pieza`. Ninguna prueba depende de que existan.

## Corrida y resultado

`corrida.seleccionar(banco, excluir_sesiones={"reportador"}, piezas_disponibles=...)` devuelve lo que
se ejecuta, los pendientes, las excluidas por sesión y las omitidas por pieza (con su motivo).
`evaluar_respuesta` produce un `ResultadoPregunta` y `resumen_corrida` el JSON de la corrida.

- **Rechazo falso**: negativa en una pregunta que no es `fuera_de_alcance` ni espera negativa. Un
  SATURADO no cuenta. Tasa = rechazos falsos / ejecutadas que no son `fuera_de_alcance` ni SATURADO.
- Las negativas se detectan por patrón (heurística): quedan con `negativa_por_patron` y
  `revisar_a_mano` en el resultado y en `negativas_por_patron_a_revisar`.
- **Precisión de enrutamiento**: aciertos / preguntas con algún chequeo automático. Una pregunta
  acierta si pasan todos los chequeos que le aplican: herramientas (`herramientas_aceptadas`, sin
  `herramientas_prohibidas`), negativa (`espera_negativa`), valores (`valores_esperados`) y fuentes
  (por cada pieza `wiki`, `diccionario` o `anexo:` de `requiere`, una fuente de ese tipo). Las
  herramientas son las de `tools_used` del orquestador (lo mismo que `/chat` devuelve en
  `herramientas`), incluidas las que añade el código (diccionario previo y `consultar_tambien`).
- SATURADO y errores de infraestructura no se califican. B36, M08 y las `provisional` van aparte
  (`provisionales`), fuera de la precisión global y por categoría.

## Ejecutor de la línea base

Guía única, paso a paso (compose aparte `docker compose -f ~/colflux-eval/compose.eval.yml -p colflux-eval`,
entorno con uv, captura de la API): [`GUIA_CORRIDA.txt`](GUIA_CORRIDA.txt). Plantillas sin secretos:
[`compose.eval.yml.ejemplo`](compose.eval.yml.ejemplo) y [`eval.env.ejemplo`](eval.env.ejemplo) (van a
`~/colflux-eval/`, fuera del repositorio, con permisos solo de tu usuario). En corto:

```bash
python -m evaluacion.capturar_api --salida ~/colflux-eval/datos/copia_api.json --base-url <API> --banco evaluacion/banco/
python -m evaluacion.preparar_anexos            # con EVAL_BASE_DESECHABLE=1, una vez
python -m evaluacion.ejecutar --banco evaluacion/banco/ --copia-api <copia.json> --sesion simulada --pausa 3
python -m evaluacion.ejecutar --reanudar evaluacion/resultados/<corrida>
# corridas A1–A3 (prompt, top_k y modelo por corrida; sin ellos es la línea base v0):
python -m evaluacion.ejecutar --corrida A1 --prompt <prompt.txt> --top-k 6 [--modelo <modelo>] --banco ... --copia-api ...
```

| Módulo | Qué hace |
|---|---|
| `ejecutar.py` | Arma `container.get_orchestrator()` con el proveedor envuelto por `LLMMedido`, verifica el entorno, llena marcadores, pregunta una por una (usuario distinto por pregunta, pausa `--pausa`/`EVAL_PAUSA_S`) y escribe el resultado tras cada pregunta (reanudable). |
| `medicion.py` | Decorador del `LLMProvider`: anota solo tokens, proveedor, modelo, latencia y costo por llamada. |
| `entorno.py` | Verificación previa; aborta con «falta tal fuente». |
| `copia_api.py` | Copia local de los GET de la API pública (formato y sha256) y referencias `copia:<ruta>\|<pasos>` para marcadores y valores. `rutas_requeridas(banco)` lista lo que hay que capturar. |
| `capturar_api.py` | Captura los GET de la lista blanca de la API pública (sin llaves) y guarda `fecha`, `base_url`, `sha256` y, por ruta, su código y cuerpo, en el formato de `copia_api.py`. |
| `guardias.py` | Bloquea escrituras en tablas protegidas y todo lo que no sea GET al backend; detecta «confirmo»; sesión simulada; quita llaves de los resultados. |
| `preparar_anexos.py` | Indexa `entrevista_ejemplo.txt` como una subida real (solo con `EVAL_BASE_DESECHABLE=1`). |
| `esquema.py` | Esquema único de `corrida.json`, `preguntas.csv`, `resumen.csv` y `avance.jsonl` (lo lee el juez). |
| `juez.py` | Juez de consistencia con la `respuesta_esperada` del banco sobre un `corrida.json` ya guardado. **Gasta tokens: solo corre con `--judge`**, nunca solo. Un único proveedor (sin failover), veredicto estricto SI/NO en la última línea (otra cosa: FAILED «formato»), score binario, umbral 0.5, ritmo 1 llamada cada 15 s, reanudable (solo vuelve a juzgar las FAILED y las que faltan). Escribe `<corrida>.juez.json` y `<corrida>.juez.csv` sin tocar la corrida. |
| `concordancia.py` | Concordancia del juez con una muestra manual (CSV `id,resultado`), meta 85 %; lista los desacuerdos. No llama a ningún modelo. |

Variables (solo del ejecutor, no de la app): `EVAL_BASE_DESECHABLE=1` (obligatoria),
`EVALUACION_ANEXOS`, `EVAL_COPIA_API`, `EVAL_BANCO`, `EVAL_SESION` (`simulada`|`ninguna`),
`EVAL_PAUSA_S`, `EVAL_WIKI_URL` (por defecto `https://colflux.github.io/context/`).

Las omitidas se marcan en `omitidas_por_pieza` y `motivos_omision`: `copia_api` (marcador o dato sin
copia), `parametros` (marcador sin valor), `confirmo` (nunca se envía), `telegram_grupo` (prueba manual: se reportan aparte), `anexo:…` y
las excluidas por sesión.

### Juez (rúbrica con JEV)

```bash
uv pip install --python .venv -r evaluacion/requirements-juez.txt        # una vez
. ~/colflux-eval/juez.env                                                 # plantilla: juez.env.ejemplo
.venv/bin/python -m evaluacion.juez --judge evaluacion/resultados/<corrida>/corrida.json   # gasta crédito
.venv/bin/python -m evaluacion.concordancia --juez <corrida>.juez.json --muestra muestra.csv   # sin modelo
```

Corre fuera de Docker sobre el JSON ya guardado; no toca el bot, la base ni MCP. Por pregunta, la
evidencia (pregunta, turnos previos, respuesta esperada con los valores calculados de la copia de la
API, criterio del revisor y respuesta) va a JEV de TypeSafe como datos, y JEV da la probabilidad de
«sí» de cada criterio de la rúbrica (`evaluacion/rubrica.py`): exactitud, unidades (solo con datos),
alcance y claridad. Herramienta sale del chequeo automático de la corrida y el largo (más de 150
palabras) hace fallar claridad. Resultado: `correcta` (cumple todo lo que aplica), `parcial` (falla
solo claridad) o `incorrecta`. Un criterio con confianza baja marca la pregunta `dudosa`.

Estados que no entran en las tasas: `FAILED` (el juez falló; se repite al relanzar), `SATURADO`,
`ERROR_CORRIDA` (falla de infraestructura), `FALTA_INSUMO` (la corrida la marcó) y `NO_REFERENCE`.
Una respuesta vacía es `incorrecta`. Las negativas esperadas («no existe», «no hay datos») sí se
juzgan. El costo sale de los tokens que informa JEV y de su precio en `PRECIOS_LLM`. Cambiar la
rúbrica, el modelo (`JUEZ_MODELO`, fijado en `jev-1.13.0`) o el largo máximo obliga a `--rehacer`.
`--por-criterio` hace una llamada por criterio (para comparar con la llamada única).

La concordancia compara el juez con una segunda opinión (una persona u otro modelo) sobre una muestra:
CSV `id,resultado` con `correcta`/`parcial`/`incorrecta`, o `si`/`no` (aceptable o no). Meta: 85 %.

## Pruebas

Sin red, Docker, base de datos ni llaves; no gastan tokens. `conftest.py` pone un `sentence_transformers`
falso y dobles de los `get_*` de las rutas. Entorno sin torch (`requirements-test.txt`):

```bash
uv venv .venv --python 3.11 && uv pip install --python .venv -r requirements-test.txt \
  -r evaluacion/requirements-juez.txt   # sin la del juez, sus pruebas se saltan
.venv/bin/python -m pytest -q tests
```

El entorno completo con torch (opcional) está en la guía.
