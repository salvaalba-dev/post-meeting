#!/usr/bin/env bash
# parity-check.sh — comprueba que el repo y el despliegue no han divergido.
#
#   ./tools/parity-check.sh                    # contra root@72.62.179.111
#   ./tools/parity-check.sh root@otro-host     # otro despliegue
#   LOCAL_TREE=/tmp/copia ./tools/parity-check.sh   # sin red, contra una copia
#
# Lee tools/parity.manifest: cada fichero declara si debe ser idéntico
# (same), diferir solo en constantes saneadas (sanitized), vivir solo en el
# despliegue (vps-only) o solo en el repo (repo-only). Lo que no esté
# declarado se denuncia como NO-DECLARADO.
#
# Sale 0 si todo cuadra, 1 si algo se apartó de lo declarado. No escribe
# nada en el despliegue: solo lee (tar por ssh a un directorio temporal).
#
# Fuera del alcance, por diseño:  config, routing-catalog.json,
# archive-routing.json, backups/, releases/, *.bak*, drive.md,
# Readme_pipelines.md, departamentos/ y referencia/ (llevan IDs, buzones o
# historia de parcheo y no se transfieren).

set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MANIFEST="$REPO/tools/parity.manifest"
HOST="${1:-root@72.62.179.111}"
VPS_DIR="${VPS_DIR:-/opt/post-meeting}"
LOCAL_TREE="${LOCAL_TREE:-}"

EXC=(
  __pycache__ .git .venv venv '*.bak*' '*.pyc'
  backups releases
  config routing-catalog.json archive-routing.json
  drive.md Readme_pipelines.md departamentos referencia
)

[ -r "$MANIFEST" ] || { echo "falta $MANIFEST" >&2; exit 2; }

TMP="$(mktemp -d)" || exit 2
trap 'rm -rf "$TMP"' EXIT
TREE="$TMP/tree"
mkdir -p "$TREE"

if [ -n "$LOCAL_TREE" ]; then
  tar -czf - -C "$LOCAL_TREE" "${EXC[@]/#/--exclude=}" . 2>/dev/null | tar xzf - -C "$TREE" || {
    echo "no puedo leer $LOCAL_TREE" >&2; exit 2; }
else
  remote=""
  for e in "${EXC[@]}"; do remote+="--exclude='$e' "; done
  ssh -o ConnectTimeout=10 "$HOST" "cd '$VPS_DIR' && tar czf - $remote ." 2>/dev/null \
    | tar xzf - -C "$TREE" || { echo "no puedo leer $VPS_DIR en $HOST" >&2; exit 2; }
fi

declare -A DECLARED=()
fail=0; n_same=0; n_sanit=0; n_sanit_diff=0; n_vps=0; n_repo=0

say() { printf '%-14s %-42s %s\n' "$1" "$2" "$3"; }

while IFS=$'\t' read -r state path reason; do
  case "$state" in ''|\#*) continue ;; esac
  [ -n "${path:-}" ] || continue
  DECLARED["$path"]=1
  v="$TREE/$path"; r="$REPO/$path"
  case "$state" in
    same)
      if [ ! -f "$v" ]; then say FALTA-VPS "$path" "$reason"; fail=$((fail+1))
      elif [ ! -f "$r" ]; then say FALTA-REPO "$path" "$reason"; fail=$((fail+1))
      elif cmp -s "$v" "$r"; then n_same=$((n_same+1))
      else say DIVERGE "$path" "declarado idéntico: $reason"; fail=$((fail+1)); fi ;;
    sanitized)
      if [ ! -f "$v" ]; then say FALTA-VPS "$path" "$reason"; fail=$((fail+1))
      elif [ ! -f "$r" ]; then say FALTA-REPO "$path" "$reason"; fail=$((fail+1))
      elif cmp -s "$v" "$r"; then n_sanit=$((n_sanit+1))
        say AVISO "$path" "ya no difiere; revisa el manifiesto ($reason)"
      else n_sanit=$((n_sanit+1)); n_sanit_diff=$((n_sanit_diff+1)); fi ;;
    vps-only)
      if [ ! -f "$v" ]; then say FALTA-VPS "$path" "$reason"; fail=$((fail+1))
      elif [ -f "$r" ]; then say PUBLICADO "$path" "está en el repo y no debía"; fail=$((fail+1))
      else n_vps=$((n_vps+1)); fi ;;
    repo-only)
      if [ ! -f "$r" ]; then say FALTA-REPO "$path" "$reason"; fail=$((fail+1))
      elif [ -f "$v" ]; then say COPIADO "$path" "está en el despliegue y no debía"
      else n_repo=$((n_repo+1)); fi ;;
    *) say MANIFIESTO "$path" "estado desconocido: $state"; fail=$((fail+1)) ;;
  esac
done < "$MANIFEST"

# Lo que existe en un lado y no está declarado. Solo se miran ficheros
# regulares: los directorios son envoltorio.
while IFS= read -r f; do
  f="${f#./}"
  [ -n "$f" ] && [ -z "${DECLARED[$f]:-}" ] && { say NO-DECLARADO "$f" "aparece en el despliegue"; fail=$((fail+1)); }
done < <(cd "$TREE" && find . -type f | sort)

while IFS= read -r f; do
  f="${f#./}"
  case "$f" in .git/*|*/.DS_Store) continue ;; esac
  [ -n "$f" ] && [ -z "${DECLARED[$f]:-}" ] && { say NO-DECLARADO "$f" "aparece en el repo"; fail=$((fail+1)); }
done < <(cd "$REPO" && find . -type f -not -path './.git/*' | sort)

echo
echo "idénticos: $n_same   saneados: $n_sanit ($n_sanit_diff con diferencias)   solo-VPS: $n_vps   solo-repo: $n_repo   fallos: $fail"
if [ "$fail" -eq 0 ]; then
  echo "EN SINCRONÍA con tools/parity.manifest"
  exit 0
fi
echo "DIVERGE: revisa las líneas de arriba antes de dar por bueno el despliegue"
exit 1
