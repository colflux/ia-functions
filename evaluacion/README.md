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
se ejecuta, los pendientes, las excluidas por sesión y las omitidas por pieza.
`evaluar_respuesta` produce un `ResultadoPregunta` y `resumen_corrida` el JSON de la corrida.

- **Rechazo falso**: negativa en una pregunta que no es `fuera_de_alcance` ni espera negativa. Un
  SATURADO no cuenta. Tasa = rechazos falsos / ejecutadas que no son `fuera_de_alcance` ni SATURADO.
- Las negativas se detectan por patrón (heurística): quedan con `negativa_por_patron` y
  `revisar_a_mano` en el resultado y en `negativas_por_patron_a_revisar`.

## Pruebas

`pip install -r requirements-dev.txt && pytest` (sin red ni base de datos; `conftest.py` pone un
`sentence_transformers` falso y dobles de los `get_*` de las rutas).
