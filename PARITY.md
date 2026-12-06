# Paridad entre el repo y el despliegue

El código vive en dos sitios y eso es a propósito: `/opt/post-meeting` es el
despliegue que corre cada mañana, y este repositorio es la copia publicada y
saneada. Lo que **no** puede pasar es que se separen sin que nadie lo note.
Este fichero es el contrato; `tools/parity-check.sh` lo comprueba.

## Cómo se comprueba

```sh
./tools/parity-check.sh                 # contra root@<host del despliegue>
./tools/parity-check.sh root@otro-host
LOCAL_TREE=/tmp/copia ./tools/parity-check.sh   # sin red
```

Lee `tools/parity.manifest`, trae el árbol del despliegue a un directorio
temporal (solo lectura) y compara fichero a fichero. Devuelve **0** si todo
cuadra y **1** si algo se apartó de lo declarado, diciendo qué línea.

## Los cuatro estados

| Estado | Qué exige | Cuántos |
|---|---|---|
| `same` | idéntico byte a byte en los dos lados | 16 |
| `sanitized` | mismo código; difiere solo en constantes saneadas | 15 |
| `vps-only` | vive en el despliegue y no se publica | 12 |
| `repo-only` | vive en el repo y no se copia al despliegue | 8 |

Un fichero que aparezca en cualquiera de los dos lados y **no** esté en el
manifiesto es un fallo, no un detalle: es exactamente el caso en que el
despliegue y lo publicado empiezan a contar historias distintas.

## Lo saneado, fichero a fichero

Todas las diferencias son sustituciones de constantes, no cambios de lógica.
Si alguna vez una de estas líneas deja de diferir, el comprobador avisa: el
manifiesto se quedó viejo.

| Fichero | Qué se sustituyó |
|---|---|
| `acta.py` | `subject` del buzón, dominio del lugar, nombre en el docstring |
| `acta_a_pdf.py` | dominio en el pie legal |
| `au-brand/html_to_pdf.js` | dominio en el pie de página |
| `check-maps.py` | el alias real por una descripción genérica en el docstring |
| `cotejo.py` | `SUBJECT` del buzón de lectura (una sola constante) |
| `diag.py` | `subject` e ID de carpeta de Drive |
| `drive-find.py` | `subject` por omisión |
| `drive-ls.py` | `subject` |
| `get-dept2.py` | `subject` e ID de carpeta |
| `get-dept-coord.py` | `subject` e ID de carpeta |
| `plantillas/AU_ActaReunion.md` | dominio en el pie |
| `post-meeting.sh` | dominio, remitentes, `Reply-To`, `Message-ID` |
| `README.md` | el del despliegue es el manual interno de operación |
| `routing_common.py` | `MEETING_HOST`, `subject` y ruta por omisión de la clave |
| `test-routing-phase2.py` | dominio y nombres de personas en los fixtures |

`tests/gate-arrival-test.py` es `same`: el arnés es el mismo en los dos lados,
byte a byte, y es la prueba que se corre allí.

## Fuera del alcance, por diseño

El comprobador **no** transfiere ni compara: `config`,
`routing-catalog.json`, `archive-routing.json`, `backups/`, `releases/`,
`*.bak*`, `drive.md`, `Readme_pipelines.md`, `departamentos/` y `referencia/`.
Llevan buzones, IDs de carpetas de Drive, estructura interna o historia de
parcheo. Viven solo en el despliegue, y su copia de seguridad es el backup del
VPS.

`OPERACION.md` es `same` y su copia canónica es **este repo**: se copia al
despliegue, no al revés.

## Qué hacer si falla

| Línea | Significa | Qué se hace |
|---|---|---|
| `NO-DECLARADO` en el despliegue | hay código nuevo allí que no se publicó | decidir: se publica (saneado) y se declara, o se declara `vps-only` si es resto de parcheo |
| `NO-DECLARADO` en el repo | hay un fichero publicado que no está declarado | declararlo `repo-only`, o copiarlo al despliegue |
| `DIVERGE` en un `same` | alguien editó producción y el repo no lo sabe | recuperar el cambio, sanearlo, commitear; nunca dejar el repo atrás |
| `AVISO` en un `sanitized` | ya no difieren: se sanearon de más o el manifiesto es viejo | corregir el manifiesto |
| `FALTA-VPS` / `FALTA-REPO` | despliegue incompleto o repo incompleto | restaurar del backup o volver a clonar |

## Lo que no demuestra

La paridad es **de texto**: dice que el código es el mismo, no que el
despliegue esté sano. Para eso están `--explain` y el arnés. Y no cubre la
configuración efectiva (`config`), que es donde vive el estado real de las
rutas: para esa, `check-maps.py`.
