#!/usr/bin/env bash
# Post-proceso automático de grabaciones de reuniones (Aquaponics United).
# Detecta un MP4 nuevo y estable en /var/recordings y ejecuta:
#   verificación de audio -> transcripción (Whisper local) -> resumen (DeepSeek)
#   -> subida de los 3 documentos a la BANDEJA UNICA del departamento (Drive)
#   -> aviso por correo -> registro. Idempotente; nunca borra antes de entregar.
# Politica (decision 24/08/2026, Direccion): bandeja unica -> PhantomDocs (integridad
# + sensibilidad) -> destino segun la regla 09/10/2026 (reunion del GO -> 01_REUNIONES_GO;
# Final archival is a separate deployment-owned step; reference ingestion does not move files.
set -uo pipefail
CONF=${CONF:-/opt/post-meeting/config}
# shellcheck disable=SC1090
[ -r "$CONF" ] && . "$CONF"

REC_DIR=${REC_DIR:-/var/recordings}
ENT_DIR=${ENT_DIR:-/var/recordings/entregas}
STATE_DIR=${STATE_DIR:-/var/lib/post-meeting}
LOG_FILE=${LOG_FILE:-/var/log/post-meeting/post-meeting.log}
WORK_PY=${WORK_PY:-/opt/whisper-transcribe/venv/bin/python}
PROC=${PROC:-/opt/whisper-transcribe/process_recording.py}
MINT=${MINT:-/opt/recordings-serve/mint-url.py}
LOCK=${LOCK:-/run/post-meeting.lock}
ROUTE=${ROUTE:-/opt/post-meeting/resolve-route.py}
COTEJO=${COTEJO:-/opt/post-meeting/cotejo.py}
MAPCHECK=${MAPCHECK:-/opt/post-meeting/check-maps.py}
LOOKUP=${LOOKUP:-/opt/post-meeting/get-dept.py}
ARCHIVE_POLICY=${ARCHIVE_POLICY:-/opt/post-meeting/archive-routing.json}
SENDMAIL=${SENDMAIL:-/usr/sbin/sendmail}

log(){ printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >>"$LOG_FILE"; }

[ "${ENABLED:-0}" = "1" ] || { log "deshabilitado (ENABLED != 1)"; exit 0; }

mkdir -p "$ENT_DIR" "$STATE_DIR" "$(dirname "$LOG_FILE")"
exec 9>"$LOCK" || exit 1
flock -n 9 || { log "otra ejecución en curso; salgo"; exit 0; }

dept_email(){ # $1 = clave de departamento o dirección completa
  local d="$1" e
  case "$d" in *@*) printf '%s' "$d"; return 0;; esac
  e=$(printf '%s\n' "${DEPT_MAP:-}" | awk -F: -v k="$d" 'tolower($1)==tolower(k){print $2}' | head -1)
  [ -n "$e" ] && { printf '%s' "$e"; return 0; }
  return 1 # Missing destinations must not fall back to another department.
}

dept_inbox(){ # $1 = clave de departamento -> "id_carpeta|nombre" de la bandeja en Drive
  local d="$1" e
  e=$(printf '%s\n' "${DEPT_INBOX_MAP:-}" | awk -F: -v k="$d" 'tolower($1)==tolower(k){print $2; exit}')
  [ -n "$e" ] && { printf '%s' "$e"; return 0; }
  return 1 # The selected department must have its own declared inbox.
}

audio_report(){ # $1 = fichero ; imprime el informe de audio
  local f="$1" a dur vol
  a=$(ffprobe -v error -select_streams a:0 -show_entries stream=codec_name,channels,sample_rate -of default=nw=1 "$f" 2>/dev/null | tr '\n' ' ')
  dur=$(ffprobe -v error -show_entries format=duration -of default=nw=1:nk=1 "$f" 2>/dev/null)
  if [ -z "$a" ]; then
    printf 'AUDIO: SIN PISTA DE AUDIO (no se podrá transcribir nada)'; return 1
  fi
  vol=$(ffmpeg -v error -t 60 -i "$f" -af volumedetect -f null - 2>&1 | grep -oE 'mean_volume: [-0-9.]+ dB' | head -1)
  printf 'AUDIO: pista OK [%s] duración=%ss %s' "$a" "${dur%%.*}" "$vol"
  return 0
}

shopt -s nullglob
for f in "$REC_DIR"/*.mp4; do
  base=$(basename "$f"); stem="${base%.mp4}"
    [ -n "${POST_MEETING_ONLY:-}" ] && [ "$base" != "$POST_MEETING_ONLY" ] && continue
  case "$base" in *.part|*_partial*) continue;; esac
  [ -f "$STATE_DIR/$stem.done" ] && continue
  # no pisar la transcripcion que Jibri ya lanza en finalize.sh
  if pgrep -f "transcribe\.py .*${stem}" >/dev/null 2>&1; then
    log "transcripcion en curso (finalize de Jibri): $base"; continue
  fi

  now=$(date +%s); mt=$(stat -c %Y "$f"); age=$(( now - mt ))
  [ "$age" -lt "${MIN_AGE_SECONDS:-60}" ] && { log "esperando: $base (edad ${age}s)"; continue; }
  s1=$(stat -c %s "$f"); sleep "${STABLE_SECONDS:-20}"; s2=$(stat -c %s "$f")
  [ "$s1" != "$s2" ] && { log "aún escribiéndose: $base"; continue; }

    dept=$("$WORK_PY" "$ROUTE" "$f" --lookup-python "$WORK_PY" \
        --lookup-script "$LOOKUP" --missing-exit-status 2>>"$LOG_FILE")
    route_status=$?
    archive_folder=""
    archive_status=4
    if [ -f "$ARCHIVE_POLICY" ] &&
        { [ "$route_status" -eq 3 ] || [ -d "$STATE_DIR/archive-work/$stem" ]; }; then
        archive_folder=$("$WORK_PY" "$ROUTE" "$f" --archive-config "$ARCHIVE_POLICY" 2>>"$LOG_FILE")
        archive_status=$?
    fi
    if [ "$archive_status" -ne 0 ] && [ "$archive_status" -ne 4 ]; then
        log "HOLD stage=routing meeting=$stem reason=archive-policy-error"
        continue
    fi
    if [ "$route_status" -ne 0 ] && { [ "$route_status" -ne 3 ] || [ -z "$archive_folder" ]; }; then
        log "HOLD stage=routing meeting=$stem reason=explicit-context-required"
        continue
    fi
    to=""; inbox=""; inbox_name=""
    if [ "$route_status" -eq 0 ]; then
        to=$(dept_email "$dept")
        entry=$(dept_inbox "$dept"); inbox="${entry%%|*}"; inbox_name="${entry#*|}"
        [ "$inbox_name" = "$entry" ] && inbox_name="$dept"
    fi
    if [ -z "$archive_folder" ] && { [ -z "$inbox" ] || [ -z "$to" ]; }; then
        log "HOLD stage=delivery meeting=$stem reason=department-destination-unavailable"
        continue
    fi
    artifact_dir="$REC_DIR"
    archive_args=()
    if [ -n "$archive_folder" ]; then
        artifact_dir="$STATE_DIR/archive-work/$stem"
        mkdir -p -m 700 "$artifact_dir" || continue
        archive_args=(--archive-state "$artifact_dir/drive.json")
        if [ "$route_status" -eq 3 ]; then
            archive_args+=(--archive-without-order)
        fi
        if { [ -z "$inbox" ] || [ -z "$to" ]; } && [ ! -f "$artifact_dir/delivery-pending" ]; then
            log "HOLD stage=delivery meeting=$stem reason=department-destination-unavailable canonical=enabled"
            touch "$artifact_dir/delivery-pending"
        fi
    fi
  audio_line=$(audio_report "$f"); audio_rc=$?
  log "$audio_line"
  [ "$audio_rc" -ne 0 ] && log "AVISO: la grabación $stem no tiene audio"

  extra=""
  [ "${TEST_NO_UPLOAD:-0}" = "1" ] && extra="--no-upload"
    if [ -z "$archive_folder" ] || [ ! -f "$artifact_dir/archive-complete" ]; then
        if ! POST_MEETING_RECORDINGS_DIR="$artifact_dir" "$WORK_PY" "$PROC" "$f" --keep \
            --folder "${archive_folder:-$inbox}" "${archive_args[@]}" $extra >>"$LOG_FILE" 2>&1; then
            log "ERROR stage=processing meeting=$stem"
            if [ -z "$archive_folder" ]; then
    log "ERROR: falló el post-proceso de $stem"
    printf 'To: %s\nFrom: %s\nSubject: [Grabaciones] fallo al procesar %s\nContent-Type: text/plain; charset=utf-8\n\nFalló el post-proceso de %s.\n%s\nRevisar %s\n' \
      "${ALERT_TO:-root@localhost}" "${MAIL_FROM:-grabaciones@example.org}" "$stem" "$stem" "$audio_line" "$LOG_FILE" \
      | /usr/sbin/sendmail -t -oi 2>>"$LOG_FILE"
            fi
            continue
        fi
        if [ -n "$archive_folder" ]; then
            [ "${TEST_NO_UPLOAD:-0}" = 1 ] && continue
            touch "$artifact_dir/archive-complete" || continue
            log "STATE stage=canonical-archive meeting=$stem result=verified"
        fi
    fi
  room="$stem"
    if [ -z "$archive_folder" ]; then
  case "$stem" in
    *_[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]-[0-9][0-9]-[0-9][0-9]-[0-9][0-9]) room="${stem%_*}" ;;
  esac
    fi
  # M7: informe de coherencia APARTE, a Secretaría (no al departamento).
  _coh="$artifact_dir/$room.coherencia.md"
    if [ -f "$_coh" ] && [ "${TEST_NO_UPLOAD:-0}" != 1 ] &&
        { [ -z "$archive_folder" ] || (set -o noclobber; : > "$artifact_dir/coherence-intent") 2>/dev/null; }; then
    _coh_to="${COHERENCIA_TO:-secretaria@example.org}"
    {
      printf 'To: %s\n' "$_coh_to"
      printf 'From: %s\n' "${MAIL_FROM:-grabaciones@example.org}"
      printf 'Reply-To: secretaria@example.org\n'
      printf 'Subject: [Coherencia] %s\n' "$stem"
      printf 'MIME-Version: 1.0\nContent-Type: multipart/mixed; boundary="AU-COH"\n\n'
      printf -- '--AU-COH\nContent-Type: text/plain; charset=utf-8\n\n'
      printf 'Informe de coherencia de la reunión %s.\n\nEs el material para la revisión de Secretaría: contrasta el acta borrador con las marcas de tiempo de la grabación. No se envía al departamento y no es un gate (si dice "no verificable", también se envía: es información para la revisión).\n\n— Sistema de grabaciones de Aquaponics United\n\n' "$stem"
      printf -- '--AU-COH\nContent-Type: text/markdown; charset=utf-8; name="%s"\nContent-Disposition: attachment; filename="%s"\nContent-Transfer-Encoding: base64\n\n' "$(basename "$_coh")" "$(basename "$_coh")"
      base64 -w 76 "$_coh"; echo
      printf -- '--AU-COH--\n'
    } | "$SENDMAIL" -t -oi 2>>"$LOG_FILE" \
      && { [ -z "$archive_folder" ] || touch "$artifact_dir/coherence-accepted"; log "informe de coherencia enviado a $_coh_to"; } \
      || log "ERROR: no se pudo enviar el informe de coherencia a $_coh_to"
  fi


    if [ -z "$inbox" ] || [ -z "$to" ]; then
        continue
    fi
    delivery_args=()
    if [ -n "$archive_folder" ]; then
        delivery_args=(--artifacts-dir "$artifact_dir")
        if [ -f "$artifact_dir/department-mail-intent" ]; then
            log "HOLD stage=delivery meeting=$stem reason=mail-outcome-requires-reconciliation"
            continue
        fi
    fi
  txt="$artifact_dir/$room.txt"; res="$artifact_dir/$room.resumen.md"
  segs=$(grep -cE '^\[[0-9]' "$txt" 2>/dev/null || echo 0)
  [ "$segs" -eq 0 ] && log "AVISO: $stem transcrito con 0 segmentos (posible silencio)"

  url=$(python3 "$MINT" "$base" --expires 168 2>>"$LOG_FILE" | tail -1)

  dest="$ENT_DIR/$(date +%Y-%m-%d)_${stem}"; mkdir -p "$dest"
  [ -f "$txt" ] && cp -a "$txt" "$dest/"
  [ -f "$res" ] && cp -a "$res" "$dest/"
  [ -f "$artifact_dir/$room.coherencia.md" ] && cp -a "$artifact_dir/$room.coherencia.md" "$dest/"
  for _p in acta resumen transcripcion; do
    [ -f "$artifact_dir/$room.$_p.pdf" ] && cp -a "$artifact_dir/$room.$_p.pdf" "$dest/"
  done
  printf '%s\n' "$url" > "$dest/grabacion.url"
  cat > "$dest/meta.json" <<JSON
{"room":"$stem","department":"$dept","bandeja":"$inbox_name","bandeja_id":"$inbox","aviso":"$to","processed":"$(date -u +%Y-%m-%dT%H:%M:%SZ)","segments":$segs,"audio":"$audio_line","recording_url":"$url"}
JSON

  # A deterministic Message-ID is the only handle that survives both channels:
  # sendmail leaves it alone and Gmail keeps the header, so the destination
  # mailbox can be asked for this exact message later.
  message_id="postmeeting.$(printf '%s' "$stem" | sha256sum | cut -c1-16)@example.org"

  # Prepare evidence before rendering; submit the exact frozen MIME bytes.
  message=$(mktemp "$dest/.mail-XXXXXX") || continue
  if "$WORK_PY" "$COTEJO" --prepare-delivery "$dest/meta.json" --recording "$f" "${delivery_args[@]}" >>"$LOG_FILE" 2>&1; then
  {
    printf 'To: %s\n' "$to"
    printf 'From: %s\n' "${MAIL_FROM:-grabaciones@example.org}"
    printf 'Reply-To: secretaria@example.org\n'
    printf 'Subject: [Grabación] %s\n' "$stem"
    printf 'Message-ID: <%s>\n' "$message_id"
    printf 'MIME-Version: 1.0\nContent-Type: multipart/mixed; boundary="AU-BOUNDARY"\n\n'
    printf -- '--AU-BOUNDARY\nContent-Type: text/plain; charset=utf-8\n\n'
    printf 'Reunión grabada: %s\nFecha de procesado: %s\n\n%s\nSegmentos de transcripción: %s\n\n' "$stem" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$audio_line" "$segs"
    printf 'Grabación (enlace temporal, 7 días): %s\nAdjuntos: transcripción, resumen y acta borrador (PDF con portada AU).\n\n— Sistema de grabaciones de Aquaponics United\n\n' "$url"
    for a in "$txt" "$res" "$artifact_dir/$room.acta.pdf" "$artifact_dir/$room.resumen.pdf" "$artifact_dir/$room.transcripcion.pdf"; do
      [ -f "$a" ] || continue
      case "$a" in
        *.pdf) _ct="application/pdf" ;;
        *)     _ct="text/plain; charset=utf-8" ;;
      esac
      printf -- '--AU-BOUNDARY\nContent-Type: %s; name="%s"\nContent-Disposition: attachment; filename="%s"\nContent-Transfer-Encoding: base64\n\n' "$_ct" "$(basename "$a")" "$(basename "$a")"
      base64 -w 76 "$a"; echo
    done
    printf -- '--AU-BOUNDARY--\n'
  } >"$message"
    if [ "${TEST_NO_UPLOAD:-0}" != "1" ] && { [ -z "$archive_folder" ] || (set -o noclobber; : > "$artifact_dir/department-mail-intent") 2>/dev/null; } && "$WORK_PY" "$COTEJO" --send-delivery "$dest/meta.json" --recording "$f" "${delivery_args[@]}" --message "$message" >>"$LOG_FILE" 2>&1; then
      log "STATE delivery=accepted-by-sendmail meeting=$stem archive=not-confirmed"
      # Acceptance only proves the message left this host. Arrival is observed
      # where it matters: the destination mailbox, by Message-ID.
      if "$WORK_PY" "$COTEJO" --verify-arrival "$dest/meta.json" >>"$LOG_FILE" 2>&1; then
        log "STATE arrival=verified meeting=$stem"
      else
        log "HOLD stage=arrival meeting=$stem reason=arrival-not-verified"
      fi
    else
      log "HOLD stage=delivery meeting=$stem reason=delivery-not-confirmed"
      if [ -n "$archive_folder" ]; then rm -f "$message"; continue; fi
    fi
  else
    log "HOLD stage=delivery meeting=$stem reason=delivery-evidence-unavailable"
    if [ -n "$archive_folder" ]; then rm -f "$message"; continue; fi
  fi
  rm -f "$message"

  # Legacy done means processing/delivery attempted, not registered/archived.
  log "STATE stage=processing-finished delivery=see-receipt registration=not-confirmed archive=not-confirmed meeting=$stem"
  : > "$STATE_DIR/$stem.done"
  printf '%s %s %s %s segments=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$stem" "$dept" "$to" "$segs" >> "$STATE_DIR/records.log"

  # Delivery alone never authorizes deletion, including legacy configurations.
  if [ "${CLEANUP_AFTER_DELIVERY:-0}" = "1" ]; then
    log "CLEANUP_AFTER_DELIVERY ignored: final per-file archival verification required"
  fi
done

# Run under the existing round lock; each artifact needs its own archive proof.
# A missing route map or legacy delivery metadata keeps local files intact.
if [ -z "${POST_MEETING_ONLY:-}" ]; then
# The same department is named in DEPT_MAP, DEPT_INBOX_MAP and
# CLEANUP_ARCHIVE_MAP. If they disagree, files land in the wrong final archive
# and no receipt can see it, so drift blocks the cleanup instead.
if ! POST_MEETING_CONFIG="$CONF" "$WORK_PY" "$MAPCHECK" >>"$LOG_FILE" 2>&1; then
  log "HOLD stage=cleanup reason=routing-maps-inconsistent"
else
case "${CLEANUP_MODE:-report}" in
  report|delete)
    cleanup_args=(--explain)
    if [ "${CLEANUP_MODE:-report}" = "delete" ]; then
      cleanup_args+=(--borrar)
    fi
    log "STATE stage=cleanup mode=${CLEANUP_MODE:-report}"
    if ! CLEANUP_ARCHIVE_MAP="${CLEANUP_ARCHIVE_MAP:-}" ARCHIVE_WORK_DIR="$STATE_DIR/archive-work" "$WORK_PY" "$COTEJO" "${cleanup_args[@]}" >>"$LOG_FILE" 2>&1; then
      log "HOLD stage=cleanup reason=verification-incomplete (motivo por fichero en $LOG_FILE)"
    fi
    ;;
  *)
    log "HOLD stage=cleanup reason=invalid-cleanup-mode"
    ;;
esac
fi
fi
log "fin de ronda"
