#!/bin/bash
# Pixal3D Colab worker (tools/pixal3d_colab_pipeline/DESIGN.md, component 3). Pushed to /content/p3dc/worker.sh by
# colab_manager.py together with /content/p3dc/worker.env and started detached; it never exits on its own (the
# manager stops the runtime).
#
#   bootstrap: rclone, the build cache from Drive, the weights from Hugging Face, a check of trellis-cli
#   loop:      claim the oldest queue/pending/<qid> that has READY (server-side move to queue/claimed/<qid>, confirmed
#              with claim.json), generate, upload queue/done/<qid>/{model.glb,result.json} and DONE last, remove the
#              claim; an error goes to queue/failed/<qid>/{run.log,error.json} (error.json last)
#   heartbeat: workers/<vm>.json every $P3DC_HEARTBEAT seconds and at every state change
#
# worker.env: P3DC_VM P3DC_GPU P3DC_QUEUE P3DC_WORKERS P3DC_CACHE P3DC_WEIGHTS_REPO P3DC_JOB_TIMEOUT P3DC_HEARTBEAT
# P3DC_POLL (the three paths are full rclone paths). Log: /content/p3dc/worker.log.

D=/content/p3dc
. "$D/worker.env"
B=/content/pixal3d/build
M=/content/pixal3d/models/$(basename "$P3DC_WEIGHTS_REPO")
J=$D/job
CLI=""
CUR=""
JOBS=0
RC_FLAGS="--retries 3 --low-level-retries 10 --timeout 60s --contimeout 30s -q"
mkdir -p "$D" "$J"
exec >>"$D/worker.log" 2>&1

utc() { date -u +%Y-%m-%dT%H:%M:%SZ; }
log() { echo "$(utc) $*"; }
err() { log "ERROR $*"; echo "$*" > "$D/hb_err"; }

cat > "$D/helper.py" <<'PY'
import hashlib, json, pathlib, struct, sys, time

def utc():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())

def read(path, default=''):
    try:
        return pathlib.Path(path).read_text(errors='replace').strip()
    except OSError:
        return default

def log_tail(path, lines=15):
    rows = [r.strip() for r in read(path).replace('\r', '\n').splitlines() if r.strip()]
    return rows[-lines:]

def faces(path):
    data = pathlib.Path(path).read_bytes()
    magic, version, length = struct.unpack_from('<III', data, 0)
    if magic != 0x46546C67:
        raise SystemExit('not a GLB')
    size, kind = struct.unpack_from('<II', data, 12)
    gltf = json.loads(data[20:20 + size].decode('utf-8'))
    total = 0
    for mesh in gltf.get('meshes', []):
        for prim in mesh.get('primitives', []):
            acc = prim['indices'] if 'indices' in prim else prim['attributes']['POSITION']
            total += gltf['accessors'][acc]['count'] // 3
    return total

def main():
    command = sys.argv[1]
    if command == 'beat':
        d, vm, gpu = sys.argv[2:5]
        state, qid, since = (read(d + '/hb_state', 'bootstrap||').split('|') + ['', ''])[:3]
        print(json.dumps({'vm': vm, 'gpu': gpu, 'state': state, 'qid': qid or None, 'since': since, 'at': utc(),
                          'jobs_done': int(read(d + '/hb_jobs', '0') or 0), 'last_error': read(d + '/hb_err') or None}))
    elif command == 'args':
        job = json.loads(pathlib.Path(sys.argv[2]).read_text())
        for arg in list(job['args']) + ['--seed', str(int(job['seed']))]:
            if not isinstance(arg, str) or '\n' in arg:
                raise SystemExit('bad argument in job.json')
            print(arg)
    elif command == 'result':
        qid, glb, log, seconds, started, vm, gpu, job = sys.argv[2:10]
        h = hashlib.sha256()
        with open(glb, 'rb') as handle:
            for block in iter(lambda: handle.read(8 << 20), b''):
                h.update(block)
        print(json.dumps({'qid': qid, 'vm': vm, 'gpu': gpu, 'seed': json.loads(pathlib.Path(job).read_text())['seed'],
                          'sha256': h.hexdigest(), 'bytes': pathlib.Path(glb).stat().st_size, 'faces': faces(glb),
                          'seconds': float(seconds), 'started_at': started, 'finished_at': utc(), 'log_tail': log_tail(log)}, indent=1))
    elif command == 'error':
        qid, kind, message, log, vm, gpu = sys.argv[2:8]
        print(json.dumps({'qid': qid, 'vm': vm, 'gpu': gpu, 'kind': kind, 'error': message, 'at': utc(), 'log_tail': log_tail(log)}, indent=1))

main()
PY

rr() {   # rclone with retries (transient Drive errors)
  local n
  for n in 1 2 3 4 5; do
    rclone "$@" $RC_FLAGS && return 0
    log "rclone $1 failed (try $n)"
    sleep $((n * 5))
  done
  return 1
}

beat() {
  local f="$D/hb.$BASHPID.json"
  python3 "$D/helper.py" beat "$D" "$P3DC_VM" "$P3DC_GPU" > "$f" || return 1
  rclone copyto "$f" "$P3DC_WORKERS/$P3DC_VM.json" $RC_FLAGS
}

set_state() {   # set_state <state> [qid]; `since` only changes with the state
  [ "$CUR" = "$1|$2" ] && return 0
  CUR="$1|$2"
  echo "$1|$2|$(utc)" > "$D/hb_state.tmp" && mv "$D/hb_state.tmp" "$D/hb_state"
  log "state $1 $2"
  beat
}

bootstrap() {
  local out rc p1 p2
  nvidia-smi --query-gpu=name,memory.total --format=csv,noheader || { err "no GPU on this runtime (nvidia-smi failed)"; return 1; }
  mkdir -p "$B" "$M"
  ( rr copyto "$P3DC_CACHE" "$D/build.tgz" && tar xzf "$D/build.tgz" -C "$B" ) & p1=$!
  ( python3 -c "from huggingface_hub import snapshot_download; snapshot_download('$P3DC_WEIGHTS_REPO', local_dir='$M')" >/dev/null 2>"$D/weights.err" ) & p2=$!
  wait $p1 || { wait $p2; err "the build cache could not be fetched or unpacked ($P3DC_CACHE)"; return 1; }
  wait $p2 || { err "the weights could not be downloaded: $(tail -1 "$D/weights.err")"; return 1; }
  CLI=$(find "$B" -name trellis-cli -type f | head -1)
  [ -n "$CLI" ] || { err "the build cache holds no trellis-cli"; return 1; }
  chmod +x "$CLI"
  if env LD_LIBRARY_PATH="$B:$B/bin:$LD_LIBRARY_PATH" ldd "$CLI" | grep "not found"; then
    err "trellis-cli misses shared libraries"; return 1
  fi
  out=$(env LD_LIBRARY_PATH="$B:$B/bin:$LD_LIBRARY_PATH" "$CLI" --help 2>&1); rc=$?
  if [ $rc -ge 126 ] || echo "$out" | grep -q "error while loading shared libraries"; then
    err "trellis-cli does not start (exit $rc): $(echo "$out" | tail -1)"; return 1
  fi
  log "bootstrap done: $CLI"
  return 0
}

next_job() {   # prints one of the 8 oldest pending qids that have READY (a random one: with many workers they would all
               # go for the very oldest and all but one would lose the claim); returns 2 while the queue is paused
  local list
  list=$(rclone lsf -R --files-only --format "tp" --separator "|" --include "/*/READY" --include "/_PAUSE" "$P3DC_QUEUE/pending" $RC_FLAGS 2>/dev/null) || return 1
  echo "$list" | grep -q '|_PAUSE$' && return 2
  echo "$list" | grep '/READY$' | sort | head -8 | shuf -n 1 | sed 's/^[^|]*|//; s#/READY$##'
  return 0
}

claim() {
  local qid=$1
  rclone moveto "$P3DC_QUEUE/pending/$qid" "$P3DC_QUEUE/claimed/$qid" $RC_FLAGS || return 1
  printf '{"vm": "%s", "gpu": "%s", "at": "%s"}\n' "$P3DC_VM" "$P3DC_GPU" "$(utc)" > "$D/claim.json"
  rr copyto "$D/claim.json" "$P3DC_QUEUE/claimed/$qid/claim.json" || return 1
  sleep 3
  rclone cat "$P3DC_QUEUE/claimed/$qid/claim.json" $RC_FLAGS | grep -q "\"vm\": \"$P3DC_VM\"" || return 1
  return 0
}

fail_job() {   # fail_job <qid> <kind: job|timeout|infra> <message>
  local qid=$1 kind=$2 message=$3
  err "$qid: $message"
  [ -f "$J/run.log" ] || : > "$J/run.log"
  python3 "$D/helper.py" error "$qid" "$kind" "$message" "$J/run.log" "$P3DC_VM" "$P3DC_GPU" > "$J/error.json"
  rr copyto "$J/run.log" "$P3DC_QUEUE/failed/$qid/run.log"
  rr copyto "$J/error.json" "$P3DC_QUEUE/failed/$qid/error.json" && rr purge --drive-use-trash=false "$P3DC_QUEUE/claimed/$qid"
}

run_job() {
  local qid=$1 t0 started rc seconds
  find "$J" -mindepth 1 -delete 2>/dev/null
  mkdir -p "$J"
  if ! rr copy "$P3DC_QUEUE/claimed/$qid" "$J/in"; then fail_job "$qid" infra "the inputs could not be downloaded"; return 1; fi
  if ! python3 "$D/helper.py" args "$J/in/job.json" > "$J/args.txt"; then fail_job "$qid" job "job.json is unreadable"; return 1; fi
  mapfile -t ARGS < "$J/args.txt"
  t0=$(date +%s); started=$(utc)
  log "generate $qid: ${ARGS[*]}"
  ( cd "$J" && timeout -k 30 "$P3DC_JOB_TIMEOUT" env LD_LIBRARY_PATH="$B:$B/bin:$LD_LIBRARY_PATH" EGL_PLATFORM=surfaceless \
      "$CLI" --views "$J/in/input" --models "$M" "${ARGS[@]}" "$J/model.glb" ) > "$J/run.log" 2>&1
  rc=$?
  seconds=$(( $(date +%s) - t0 ))
  log "generate $qid: exit $rc after $seconds s"
  if [ $rc -eq 124 ] || [ $rc -eq 137 ]; then fail_job "$qid" timeout "generation timed out after $P3DC_JOB_TIMEOUT s"; return 1; fi
  if [ $rc -ne 0 ] || [ ! -s "$J/model.glb" ]; then
    fail_job "$qid" job "trellis-cli exited $rc: $(tr '\r' '\n' < "$J/run.log" | grep -v '^ *$' | tail -3 | tr '\n' ' ' | cut -c1-400)"; return 1
  fi
  if ! python3 "$D/helper.py" result "$qid" "$J/model.glb" "$J/run.log" "$seconds" "$started" "$P3DC_VM" "$P3DC_GPU" "$J/in/job.json" > "$J/result.json"; then
    fail_job "$qid" job "the generated GLB is unreadable"; return 1
  fi
  echo "$(utc)" > "$J/DONE"
  if rr copyto "$J/model.glb" "$P3DC_QUEUE/done/$qid/model.glb" && rr copyto "$J/result.json" "$P3DC_QUEUE/done/$qid/result.json" \
      && rr copyto "$J/DONE" "$P3DC_QUEUE/done/$qid/DONE"; then
    rr purge --drive-use-trash=false "$P3DC_QUEUE/claimed/$qid"
    : > "$D/hb_err"
    log "done $qid"
    return 0
  fi
  fail_job "$qid" infra "the result could not be uploaded"
  return 1
}

# ------------------------------------------------------------------ main
log "worker $P3DC_VM ($P3DC_GPU) starting"
command -v rclone >/dev/null 2>&1 || (curl -fsS https://rclone.org/install.sh | bash >/dev/null 2>&1)
command -v rclone >/dev/null 2>&1 || log "ERROR rclone could not be installed"
: > "$D/hb_err"; echo 0 > "$D/hb_jobs"
set_state bootstrap ""
( while true; do sleep "$P3DC_HEARTBEAT"; beat; done ) &

ok=0
for try in 1 2 3; do
  if bootstrap; then ok=1; break; fi
  sleep 20
done
if [ $ok -ne 1 ]; then
  set_state stopping ""      # the manager reads last_error and stops the runtime
  while true; do sleep 60; done
fi
: > "$D/hb_err"
set_state idle ""

while true; do
  qid=$(next_job); rc=$?
  if [ $rc -ne 0 ] || [ -z "$qid" ] || ! echo "$qid" | grep -Eq '^[A-Za-z0-9_.-]+$'; then
    set_state idle ""
    sleep "$P3DC_POLL"
    continue
  fi
  if claim "$qid"; then
    set_state busy "$qid"
    run_job "$qid"
    JOBS=$((JOBS + 1)); echo "$JOBS" > "$D/hb_jobs"
    set_state idle ""
  else
    log "claim of $qid not confirmed (another worker took it)"
    sleep $((1 + RANDOM % 5))
  fi
done
