# Operación y diagnóstico — post-meeting

Referencia para cuando algo falla: qué significa cada estado, qué hacer con
cada veredicto y qué no se toca nunca. Está saneada (sin dominio real, sin
buzones, sin IDs de Drive) para que pueda vivir en el repo y a la vez copiada
en el despliegue.

## 1. Dónde vive cada cosa

| Ruta (despliegue) | Qué es |
|---|---|
| `/opt/post-meeting/` | código; `/opt/whisper-transcribe/` y `/opt/diarize/` son el STT |
| `/opt/post-meeting/config` | configuración real (0600): mapas de departamentos y bandejas |
| `/opt/post-meeting/routing-catalog.json` | catálogo de rutas, generado desde los mapas |
| `/var/recordings/` | grabaciones `.mp4` y sus sidecars (`.dept`, `.jibri.json`, `.meta.json`) |
| `/var/recordings/entregas/<fecha>_<sala>/` | paquete entregado + `meta.json` con recibo y llegada |
| `/var/lib/post-meeting/archive-work/<sala>/` | copia de trabajo de lo archivado |
| `/var/recordings/cleanup-runs.jsonl` | resumen de cada pasada de borrado |
| `/var/recordings/cleanup-events.jsonl` | intención persistida antes del borrado y confirmación de la eliminación |
| `post-meeting.timer` | lanza el post-proceso de lunes a viernes, cada hora de 09:00 a 19:00 inclusive (`Europe/Madrid`, 11 disparos programados al día). Tiene `Persistent=true`. |

## 2. La cadena

```
post-meeting.timer
  └─ post-meeting.sh            por cada .mp4 estable
       ├─ resolve-route.py      ¿de qué departamento es? sin orden → HOLD
       ├─ STT + resumen + acta + PDFs
       ├─ subida a la bandeja/carpeta del departamento (Drive)
       ├─ cotejo.py --prepare-delivery / --send-delivery   → recibo schema 2
       ├─ cotejo.py --verify-arrival                       → bloque arrival
       └─ cotejo.py [--borrar]                             → puerta de borrado
```

El recibo acredita **salida** del host (canal, destinatario, `Message-ID`).
La llegada es otra cosa: se **observa** en el buzón destino, descargando cada
adjunto y comparando su `md5` con el que el recibo ya guarda.

## 3. Estados

| Estado | Significado | Qué se hace |
|---|---|---|
| `VERIFIED` | paquete completo, copia en el archivo y llegada acreditada | nada; es candidato a borrado |
| `HOLD` | falta una condición; `--explain` dice cuál | resolver la causa; no forzar |
| `RETAINED` | cerrado **por decisión** (motivo, autor, fecha en `meta.json`) | nada; nunca es candidato a borrado |
| `ERROR` | fallo técnico (Gmail no responde, descarga rota) | reintentar; no se borra nada |

`RETAINED` no es un `HOLD` más limpio: es una decisión de custodia. Sigue
pasando los controles de integridad, así que si un objeto desaparece de Drive
un caso cerrado sigue avisando.

## 4. Veredictos y qué hacer

| Veredicto | Causa | Acción |
|---|---|---|
| `delivery-missing-or-ambiguous` | falta la carpeta `<fecha>_<sala>` o hay varias sin una selección aplicable | revisar `entregas/` y la decisión de custodia |
| `invalid-delivery-decision` | la decisión aprobada es ilegible, incompatible con las dos carpetas o está duplicada | revisar el registro de custodia y conservar ambos paquetes |
| `delivery-selection-changed` | cambió la carpeta seleccionada al verificar la llegada | revisar la selección y repetir el diagnóstico |
| `cleanup-config-unreadable` | `--explain` no pudo cargar la configuración Bash | comprobar la ruta y ejecutar con una cuenta autorizada a leer el archivo |
| `explicit-final-archive-required` | falta el mapa `CLEANUP_ARCHIVE_MAP` o la carpeta final del departamento | revisar el mapa y regenerar el catálogo si se añade una ruta |
| `delivery-not-confirmed` | el recibo no es schema 2, o no tiene canal, o no tiene huella | regenerar **solo** si hay evidencia original; si no, se archiva con custodia |
| `receipt-without-message-id` | recibo sin `Message-ID` válido | igual que arriba |
| `delivery-content-changed` | los artefactos locales ya no coinciden con `files[]` | alguien tocó el paquete después de emitir el recibo: investigar |
| `delivery-copy-mismatch` | la copia de `entregas/` difiere del original | investigar antes de nada |
| `artifact-not-in-final-archive` | falta en Drive un objeto con ese tamaño y `md5` | resubir; comprobar que se subió a la carpeta final |
| `conflicting-archive-object` | dos objetos de Drive con la misma identidad y tamaño distinto | revisar el Drive antes de continuar |
| `arrival-not-verified` | no hay observación válida de llegada | `--verify-arrival` sobre la entrega |
| `arrival-search-failed` | Gmail no respondió | reintentar; es `ERROR`, no un fallo del paquete |
| `arrival-not-found` | el mensaje no está en el buzón destino | comprobar el buzón; puede haberse movido o borrado |
| `arrival-ambiguous` | dos mensajes con el mismo `Message-ID` | determinar cuál es; no borrar |
| `arrival-in-trash` | el mensaje está en la papelera | sacarlo o asumir que no llegó |
| `arrival-message-id-mismatch` | la observación no es de este mensaje | regenerar la observación |
| `arrival-attachment-mismatch` | el conjunto de adjuntos no coincide (nombre/tamaño) | investigar el mensaje |
| `arrival-attachment-content-mismatch` | los bytes descargados no dan el `md5` del recibo | **el mensaje fue alterado**: no borrar, avisar |
| `arrival-attachment-unreadable` / `-unverifiable` / `-unmeasurable` | el adjunto no se pudo descargar o medir | `ERROR`: reintentar |
| `delivery-changed-before-arrival` | el recibo cambió mientras se verificaba | concurrencia: repetir la pasada |
| `shared-local-derivatives` | dos `.mp4` de la misma sala | no se puede atribuir: separar antes |
| `error:<Clase>` | fallo no clasificado | mirar el journal; nunca expone cuerpo de respuesta |

## 5. Comandos

Cuando hay dos paquetes para la misma grabación, una decisión aprobada en
`/var/lib/post-meeting/decisions/` puede identificar la carpeta canónica. El
registro debe identificar la grabación y los dos directorios exactos. Ambas
carpetas se conservan. Se comprueban el recibo y la integridad del paquete
seleccionado antes de autorizar una limpieza.

```sh
# Ejecutar con una cuenta autorizada a leer la configuración y las credenciales
# de lectura del VPS (normalmente root). Consulta Gmail y Drive en modo lectura.
/opt/whisper-transcribe/venv/bin/python /opt/post-meeting/cotejo.py --explain

# Pasada real de borrado: re-consulta el buzón en ese instante, grabación a
# grabación, y reescribe el bloque arrival. Solo retira lo VERIFIED.
/opt/whisper-transcribe/venv/bin/python /opt/post-meeting/cotejo.py --borrar

# Observar la llegada de una entrega concreta (escribe el bloque arrival).
/opt/whisper-transcribe/venv/bin/python /opt/post-meeting/cotejo.py \
  --verify-arrival '/var/recordings/entregas/<fecha>_<sala>/meta.json'

# Coherencia de los tres mapas (no limpia si divergen).
/opt/whisper-transcribe/venv/bin/python /opt/post-meeting/check-maps.py

# Prueba seca de la puerta de llegada (dobles de Gmail y Drive, no toca datos).
/opt/whisper-transcribe/venv/bin/python /opt/post-meeting/tests/gate-arrival-test.py
```

Para el diagnóstico de solo lectura, usa `--explain` solo. Si
`CLEANUP_ARCHIVE_MAP` no está en el entorno, el diagnóstico carga el archivo
Bash de confianza `/opt/post-meeting/config`. Para indicar otro archivo de
confianza, usa `POST_MEETING_CONFIG`. Si la carga falla, el diagnóstico
devuelve código 2 y muestra `cleanup-config-unreadable`.

Cada pasada con `--borrar` deja un resumen en `/var/recordings/cleanup-runs.jsonl`
con origen (`timer`/`systemd`/`manual`), unidad, UID y reparto de veredictos.

## 6. Reglas que no se rompen

1. **No se reenvía un paquete** para «arreglar» un recibo. Duplicar evidencia es
   peor que no tenerla.
2. **No se emite un recibo nuevo** si no existe la huella original. Sin huella,
   se archiva con evidencia de custodia y el recibo legacy se queda como está.
3. **No se borra a mano.** Si la puerta no lo autoriza, no está autorizado.
4. **Un caso cerrado por decisión no se borra nunca**, aunque la llegada falte.
5. **La llegada no caduca en silencio**: al borrar se vuelve a preguntar. Una
   observación de más de 24 h se marca `arrival-stale` en `--explain`.

## 7. ¿Está el despliegue en sincronía con el repo?

```sh
git clone https://github.com/salvaalba-dev/post-meeting.git
cd post-meeting && ./tools/parity-check.sh
```

Compara cada fichero con `/opt/post-meeting` y falla si algo se apartó de
`tools/parity.manifest`: idéntico, saneado, solo-despliegue o solo-repo. Un
fichero nuevo sin declarar también es un fallo — así no se cuela código que
nunca llegó al otro lado. Sale 1 y dice qué línea.

## 8. Volver atrás

- **Cambio de código**: los `.bak-maki-<motivo>-<timestamp>` junto al fichero
  son la historia. Restaurar es copiar encima y volver a pasar el arnés.
- **Restauración completa**: el backup del VPS devuelve `/opt` y `/var/lib`.
  Después de restaurar: `parity-check.sh` y el arnés. Si el backup es anterior
  a un parche, la paridad lo va a decir.
- **Nunca** restaurar ni borrar grabaciones para «desatascar» una pasada.

## 9. Orden de diagnosis

1. `--explain` → qué veredicto y en qué condición.
2. `check-maps.py` → si el veredicto apunta a rutas.
3. Consultar `journalctl -u post-meeting`, `/var/recordings/cleanup-runs.jsonl`
   y, si hubo un borrado, `/var/recordings/cleanup-events.jsonl`.
4. Buzón destino → ¿el mensaje está, tiene los adjuntos, con qué bytes?
5. Solo entonces, tocar configuración o volver a emitir evidencia.
