#!/bin/bash
# Hand a runtime over to a newer worker without losing or duplicating a job (colab_manager.py upgrade-workers).
# Pushed to /content/p3dc/upgrade.sh with new/worker_slots.sh and new/worker.env, started detached; log upgrade.log,
# result in upgrade.status (last line DONE <version> or FAILED ...).
#
#   slot worker (worker.pid + worker.version)  touch EXIT: its slots stop claiming, finish and upload what they hold, and
#                                              the worker exits by itself; this script waits for that.
#   legacy worker.sh (no EXIT flag)            it is frozen (SIGSTOP) while idle and inspected: when it is not inside a
#                                              claim (no `rclone moveto` / claim.json child, not in the claim's `sleep 3`)
#                                              its whole session is killed; otherwise it continues and is looked at again.
#                                              A busy worker is left alone until its job is uploaded.
# Then the new files are installed and worker_slots.sh is started. One upgrade at a time (upgrade.lock).

D=${P3DC_DIR:-/content/p3dc}
exec >>"$D/upgrade.log" 2>&1
exec 7>"$D/upgrade.lock"
flock -n 7 || { echo "$(date -u +%FT%TZ) another upgrade is running"; exit 0; }
log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $*"; }
alive() { [ -d "/proc/$1" ] && ! grep -q '^State:[[:space:]]*Z' "/proc/$1/status" 2>/dev/null; }   # a zombie is gone
status() { log "$*"; echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $*" >> "$D/upgrade.status"; }
: > "$D/upgrade.status"
[ -s "$D/new/worker_slots.sh" ] && [ -s "$D/new/worker.env" ] || { status "FAILED the new worker files are missing"; exit 1; }

legacy_main() {   # the session leader running `bash <D>/worker.sh`
  ps -eo pid=,sid=,args= | awk -v want="bash $D/worker.sh" '$1 == $2 { line = $0; sub(/^ *[0-9]+ +[0-9]+ +/, "", line); if (line == want) { print $1; exit } }'
}

legacy_in_claim() {   # legacy_in_claim <pid>: a direct child shows it is inside claim()
  ps -o args= --ppid "$1" 2>/dev/null | grep -Eq 'rclone moveto|claim\.json|^sleep 3$'
}

stop_legacy() {
  local pid seen="" stamp
  pid=$(legacy_main)
  [ -z "$pid" ] && { log "no legacy worker runs"; return 0; }
  log "legacy worker pid $pid: waiting until it is idle and outside a claim"
  while alive "$pid"; do
    if grep -q '^idle|' "$D/hb_state" 2>/dev/null; then
      kill -STOP "$pid"
      if grep -q '^idle|' "$D/hb_state" && ! legacy_in_claim "$pid"; then
        stamp=$(stat -c %Y "$D/claim.json" 2>/dev/null || echo 0)
        if [ "$D/claim.json" -nt "$D/hb_state" ] && [ "$seen" != "$stamp" ]; then
          seen=$stamp                  # a claim began after it went idle: if it succeeded the state is `busy` in a moment
          kill -CONT "$pid"; sleep 3; continue
        fi
        pkill -KILL -s "$pid"
        kill -KILL "$pid" 2>/dev/null
        log "legacy worker stopped while idle"
        return 0
      fi
      kill -CONT "$pid"
    fi
    sleep 1
  done
  log "legacy worker is gone"
}

if [ -s "$D/worker.pid" ] && [ -s "$D/worker.version" ] && alive "$(cat "$D/worker.pid")"; then
  pid=$(cat "$D/worker.pid")
  log "slot worker pid $pid ($(cat "$D/worker.version")): EXIT flag set, waiting for it to finish what it holds"
  : > "$D/EXIT"
  while [ -e "$D/worker.pid" ] && alive "$pid"; do sleep 3; done
  log "slot worker exited"
else
  stop_legacy
fi

mv -f "$D/new/worker.env" "$D/worker.env" && mv -f "$D/new/worker_slots.sh" "$D/worker_slots.sh" || { status "FAILED could not install the new worker"; exit 1; }
chmod +x "$D/worker_slots.sh"
cd "$D" || exit 1
setsid nohup bash "$D/worker_slots.sh" > "$D/worker.out" 2>&1 < /dev/null 7>&- &
sleep 3
if [ -s "$D/worker.pid" ] && alive "$(cat "$D/worker.pid")"; then
  status "DONE $(cat "$D/worker.version")"
else
  status "FAILED the new worker did not start (see worker.out / worker.log)"
  exit 1
fi
