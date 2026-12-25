#!/usr/bin/env bash
# restore_serving.example.sh [--dry-run]
#
# Portable example of the mutually exclusive model-switching restore pattern:
# after a scheduled training window, make sure exactly one target serving unit is
# running on the serving port and is healthy, switching away from any other
# known serving unit first. Never starts the target on top of another server.
#
# Configuration: PIPELINE_CONFIG (default: <repo>/config/pipeline.example.json)
# Test overrides (not needed in production):
#   SYSTEMCTL_BIN, NVIDIA_SMI_BIN, SS_BIN, CURL_BIN
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG="${PIPELINE_CONFIG:-$HERE/../config/pipeline.example.json}"
SYSTEMCTL_BIN="${SYSTEMCTL_BIN:-systemctl}"
NVIDIA_SMI_BIN="${NVIDIA_SMI_BIN:-nvidia-smi}"
SS_BIN="${SS_BIN:-ss}"
CURL_BIN="${CURL_BIN:-curl}"

DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    *) echo "Unknown arg: $arg" >&2; exit 2 ;;
  esac
done

log() { echo "[$(date '+%Y-%m-%dT%H:%M:%S%z')] restore_serving: $*"; }

cfg() { python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); v=d.get(sys.argv[2], sys.argv[3] if len(sys.argv)>3 else ""); print("\n".join(v) if isinstance(v, list) else v)' "$CONFIG" "$@"; }

TARGET="$(cfg serving_unit)"
HEALTH_URL="$(cfg serving_health_url http://localhost:8080/v1/models)"
TARGET_MODEL="$(cfg target_model_id)"
WAIT_SECS="$(cfg serving_restore_wait_seconds 180)"
VRAM_THRESH="$(cfg vram_free_threshold_mib 1000)"
VRAM_WAIT="$(cfg vram_wait_seconds 60)"
PORT="$(cfg serving_port 8080)"
mapfile -t KNOWN < <(cfg known_serving_units)

[[ -n "$TARGET" ]] || { echo "serving_unit missing in $CONFIG" >&2; exit 2; }

is_active() { "$SYSTEMCTL_BIN" --user is-active --quiet "$1"; }

# Known units from config plus loaded units matching serving_unit_patterns.
discover_units() {
  local u pat
  mapfile -t pats < <(cfg serving_unit_patterns)
  { printf '%s\n' "${KNOWN[@]}" "$TARGET"
    if (( ${#pats[@]} )); then
      "$SYSTEMCTL_BIN" --user list-units --all --plain --no-legend "${pats[@]}" 2>/dev/null | awk '{print $1}'
    fi
  } | while read -r u; do
    [[ -z "$u" ]] && continue
    [[ "$u" =~ (watch|timer|switch) ]] && continue
    [[ "$u" == *.service ]] || continue
    echo "$u"
  done | sort -u
}

active_non_target() {
  local u
  while read -r u; do
    [[ "$u" == "$TARGET" ]] && continue
    if is_active "$u"; then echo "$u"; fi
  done < <(discover_units)
}

port_busy() { "$SS_BIN" -ltnH 2>/dev/null | awk '{print $4}' | grep -qE "[:.]${PORT}\$"; }
vram_used() { "$NVIDIA_SMI_BIN" --query-gpu=memory.used --format=csv,noheader,nounits 2>/dev/null | head -n 1 | tr -d ' '; }
served_models() { "$CURL_BIN" -s --max-time 5 "$HEALTH_URL" 2>/dev/null | python3 -c 'import json,sys
try:
    d=json.load(sys.stdin)
    print("\n".join(m.get("id","") for m in d.get("data",[])))
except Exception:
    pass' || true; }
http_code() { "$CURL_BIN" -s -o /dev/null -w '%{http_code}' --max-time 5 "$HEALTH_URL" 2>/dev/null || true; }
model_ok() { [[ -z "$TARGET_MODEL" ]] && return 0; served_models | grep -qxF "$TARGET_MODEL"; }

critical() {
  log "CRITICAL_SERVING_DOWN - $*" >&2
  exit 1
}

# Wait until the port is free and GPU memory is below the threshold.
wait_clear() {
  local deadline=$(( $(date +%s) + VRAM_WAIT )) used
  while true; do
    used="$(vram_used)"
    if ! port_busy && { [[ -z "$used" ]] || (( used < VRAM_THRESH )); }; then
      log "port $PORT free and GPU memory clear (${used:-n/a} MiB used)"
      return 0
    fi
    if (( $(date +%s) >= deadline )); then
      log "WARN: port $PORT busy=$(port_busy && echo yes || echo no), VRAM used=${used:-unknown} MiB after ${VRAM_WAIT}s"
      return 1
    fi
    sleep 2
  done
}

mapfile -t OTHERS < <(active_non_target)
TARGET_ACTIVE=0
is_active "$TARGET" && TARGET_ACTIVE=1

if [[ $DRY_RUN -eq 1 ]]; then
  log "DRY-RUN: target=$TARGET target_model_id=${TARGET_MODEL:-<none>} target_active=$TARGET_ACTIVE"
  log "DRY-RUN: known/discovered units: $(discover_units | tr '\n' ' ')"
  log "DRY-RUN: active non-target units: ${OTHERS[*]:-<none>}"
  log "DRY-RUN: port $PORT busy=$(port_busy && echo yes || echo no) vram_used=$(vram_used) MiB http=$(http_code) served_models=$(served_models | tr '\n' ' ')"
  if (( ${#OTHERS[@]} )); then
    log "DRY-RUN: would stop ${OTHERS[*]}, wait for port/VRAM, then start $TARGET"
  elif (( TARGET_ACTIVE )); then
    log "DRY-RUN: would verify $TARGET health/model (restart only if unhealthy)"
  else
    log "DRY-RUN: would start $TARGET"
  fi
  exit 0
fi

if (( ${#OTHERS[@]} )); then
  for u in "${OTHERS[@]}"; do
    log "MODEL_SWITCH: switching from $u to $TARGET; stopping $u"
    "$SYSTEMCTL_BIN" --user stop "$u" || true
  done
  wait_clear || true
elif (( TARGET_ACTIVE )); then
  code="$(http_code)"
  if [[ "$code" == "200" ]] && model_ok; then
    log "$TARGET already active and healthy (HTTP 200, model ${TARGET_MODEL:-unchecked}); leaving untouched"
    exit 0
  fi
  log "$TARGET active but unhealthy (HTTP ${code:-000}, served: $(served_models | tr '\n' ' ')); restarting $TARGET"
  "$SYSTEMCTL_BIN" --user restart "$TARGET" || true
fi

mapfile -t STILL < <(active_non_target)
if (( ${#STILL[@]} )); then
  critical "Competing serving unit(s) still active after stop: ${STILL[*]}; not starting $TARGET"
fi

if ! is_active "$TARGET"; then
  if port_busy; then
    wait_clear || critical "Port $PORT still busy after stopping competing units; not starting $TARGET"
  fi
  log "starting $TARGET..."
  "$SYSTEMCTL_BIN" --user start "$TARGET" || true
fi

deadline=$(( $(date +%s) + WAIT_SECS ))
while true; do
  code="$(http_code)"
  if [[ "$code" == "200" ]] && model_ok; then
    log "$TARGET healthy (HTTP 200 on $HEALTH_URL, model ${TARGET_MODEL:-unchecked})"
    exit 0
  fi
  if (( $(date +%s) >= deadline )); then
    critical "$TARGET failed health check after ${WAIT_SECS}s (last HTTP ${code:-000}, served: $(served_models | tr '\n' ' '))"
  fi
  sleep 2
done
