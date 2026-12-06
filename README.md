# post-meeting — pipeline de actas a partir de grabaciones

Convierte la grabación de una reunión de Jitsi en un paquete archivado y
entregado: transcripción, resumen, borrador de acta, PDFs, subida a Drive y
aviso por correo. Nació para las reuniones de Aquaponics United y se publica
como referencia de diseño; los valores de despliegue (dominio, buzones, IDs de
carpetas de Drive) están fuera del repositorio.

## La cadena

```
grabación Jibri (.mp4)
   │  finalize-recording.py   publica el MP4 y conserva metadata.json
   ▼
orden de la reunión            meeting-order.py / resolve-route.py
   │  ¿quién la pidió y para qué departamento? sin orden no hay ruta
   ▼
transcripción (STT) → resumen → borrador de acta → PDFs
   │
   ▼
archivo (Drive) + entrega (correo) + recibo (schema 2)
   │
   ▼
cotejo.py  ──►  ¿se puede borrar la copia local?  (7 condiciones)
```

## Tres puertas, y por qué están separadas

El diseño gira alrededor de tres decisiones que **no** deben mezclarse:

1. **Orden** — `resolve-route.py` y `meeting-order.py` deciden el destino. No
   hay fallback silencioso a un departamento por defecto: sin orden explícita,
   la grabación queda en HOLD. Dos mapas (`DEPT_MAP`, `DEPT_INBOX_MAP`) y el
   catálogo de rutas deben coincidir; `check-maps.py` lo comprueba antes de
   limpiar y detiene la pasada si divergen.
2. **Recibo** — `cotejo.py` emite un recibo schema 2 con el canal
   (`accepted-by-sendmail` / `accepted-by-gmail-api`), el destinatario y el
   `Message-ID`. El recibo acredita **salida**, no llegada; son cosas distintas
   y el esquema lo dice explícitamente.
3. **Borrado** — la puerta tiene siete condiciones y exige llegada
   **demostrada** en el buzón destino, re-consultada **en el momento de borrar**
   (no una foto guardada semanas antes). Cualquier duda deja HOLD.

Un caso puede cerrarse **por decisión** (`closure` en `meta.json`): entonces se
informa como RETAINED, no como HOLD, y nunca es candidato a borrado. Cerrar no
borra nada.

## Estados

| Estado | Significado |
|---|---|
| `VERIFIED` | paquete completo, copia en el archivo y llegada acreditada |
| `HOLD` | alguna condición no se cumple; `--explain` dice cuál y por qué |
| `RETAINED` | cerrado por decisión con motivo, autor y fecha |
| `ERROR` | fallo técnico (p. ej. la API de Gmail no responde). No es HOLD: no se borra y se avisa |

`cotejo.py --explain` imprime el motivo por grabación. Cada pasada con
`--borrar` deja rastro en `cleanup-runs.jsonl`: hora, origen
(`timer`/`systemd`/`manual`), unidad, uid, qué se borró y por qué no el resto.

## Ficheros

| Fichero | Para qué |
|---|---|
| `post-meeting.sh` | orquestador del post-proceso (lo lanza `post-meeting.timer`) |
| `cotejo.py` | cotejo archivo/entrega/recibo, verificación de llegada y puerta de borrado |
| `check-maps.py` | coherencia de los tres mapas de rutas |
| `resolve-route.py`, `resolve-request-context.py`, `meeting-order.py` | orden y destino de cada grabación |
| `finalize-recording.py` | publica la grabación y conserva su metadata |
| `acta.py`, `acta_a_pdf.py`, `plantillas/AU_ActaReunion.md` | borrador de acta y su PDF |
| `coherencia.py`, `prompt-coherencia.txt` | informe de contraste para Secretaría |
| `fuentes.py`, `fusionar.py` | fuentes de la transcripción y fusión |
| `drive-find.py`, `drive-ls.py`, `diag.py`, `get-dept*.py` | utilidades de diagnóstico y consulta |
| `tests/gate-arrival-test.py` | prueba seca de la puerta de llegada (10 escenarios, sin datos reales) |

## Requisitos

- Python 3 y `postfix` para la entrega por correo.
- Cuenta de servicio de Google con acceso a las carpetas de Drive y lectura del
  buzón destino (scope `gmail.readonly` o superior), por `subject` sobre el
  buzón que recibe el aviso.
- Una clave de API del proveedor de LLM para el resumen y la coherencia.

## Configuración

```sh
cp config.example config && chmod 600 config
cp routing-catalog.example.json routing-catalog.json
```

`config` es un fragmento de shell que `post-meeting.sh` carga con `source`;
`routing-catalog.json` se genera desde los mapas con `build-routing-catalog.py`.
Ninguno de los dos se versiona: llevan IDs de carpetas de Drive y buzones.
`.gitignore` los excluye y `config.example` documenta todas las claves.

Dos variables de entorno permiten mover las rutas: `ROUTING_CATALOG` (por omisión,
`routing-catalog.json` junto al código) y `MEETING_HOST` (dominio de las salas,
por omisión `meet.example.org`).

## Pruebas

```sh
python3 tests/gate-arrival-test.py
```

Prueba seca: construye grabaciones y un recibo sintéticos, sustituye Gmail y
Drive por dobles y pide veredicto en diez escenarios (paquete de cinco adjuntos
intacto, adjunto alterado con el mismo nombre y tamaño, adjunto que falta,
adjunto de más, parte sin identificador descargable, mensaje borrado tras la
observación guardada, observación reciente, Gmail caído, descarga de adjunto
caída, respuesta ambigua —dos mensajes distintos con el mismo
`Message-ID` y sendos id internos—). No borra nada: el plan devuelto no llega nunca a
`remove_verified()`.

La comprobación de llegada se hace en **dos pasos**: primero el conjunto exacto
de adjuntos por nombre y tamaño, después el **md5 de cada adjunto descargado**
contra el que el recibo ya guarda. El coste es el del correo, no el de la
grabación: cinco adjuntos de un paquete real suman ~2,7 MB; el MP4 viaja como
enlace y no se descarga nunca.

La prueba con Gmail simulado no demuestra que el relay conserve los bytes; eso
se comprobó una vez con un envío real (sendmail → smtp-relay → Gmail, cinco
adjuntos, md5 idénticos, mensaje de prueba borrado). Si un MTA reescribiera el
cuerpo, el gate se cerraría en falso: bloquearía la limpieza, no la autorizaría.

Y no confundir las dos pruebas: `--explain` consulta Gmail y Drive reales en
modo lectura; el arnés no sale de su mundo sintético.

## Documentación

| Documento | Para qué |
|---|---|
| [`OPERACION.md`](OPERACION.md) | referencia de operación: estados, veredictos y qué hacer con cada uno |
| [`PARITY.md`](PARITY.md) | contrato de paridad entre este repo y el despliegue |
| [`tools/parity-check.sh`](tools/parity-check.sh) | lo comprueba: `./tools/parity-check.sh` |

## Nota de saneamiento

Este repositorio es una copia saneada del despliegue original: el dominio, los
buzones y los nombres de personas se han sustituido por `example.org` y por
roles. Los IDs de carpetas de Drive, el `config` real y los documentos internos
(estructura de Drive, procedimientos por departamento) **no** están aquí.

## Licencia

Código bajo MIT (ver `LICENSE`). Las imágenes de `au-brand/` son marcas de
Aquaponics United y **no** están cubiertas por esa licencia.
