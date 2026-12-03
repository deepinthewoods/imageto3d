#!/bin/bash
# Pixal3D Colab worker with slots (tools/pixal3d_colab_pipeline/DESIGN.md "Worker slots"). Pushed to
# /content/p3dc/worker_slots.sh by colab_manager.py with /content/p3dc/worker.env and started detached. It replaces
# worker.sh (one job at a time: the L4 sat idle most of the time, 6 of 23 GB VRAM used).
#
#   slots      $P3DC_SLOTS independent loops, each: claim -> fetch inputs -> generate -> upload. Work dirs job<slot>/<qid>/.
#              P3DC_SLOTS=auto (default): decided after the bootstrap from the GPU, = min((VRAM total - $P3DC_SLOT_HEADROOM_MB) /
#              $P3DC_SLOT_VRAM_MB, CPUs / 2, RAM GB / 4, $P3DC_MAX_SLOTS), at least 1 (L4 3, A100 40 GB 5, T4 1).
#   overlap    the result is uploaded in the background, and while a slot generates it already claims and fetches its
#              next job, so the GPU does not wait on Drive.
#   VRAM       a generation starts only while nvidia-smi reports >= $P3DC_MIN_VRAM_MB free; starts are serialised
#              (gpu.lock, held $P3DC_GPU_SETTLE s after a start so the next check sees the memory in use).
#   heartbeat  workers/<vm>.json: {vm, gpu, version, state, qid, qids, since, at, jobs_done, last_error, vram_mb, slots: [...],
#              kernel: busy|idle|none|null, kernel_activity} (kernel = the runtime's Jupyter kernel: the manager keeps a cell
#              running in it, or Colab reclaims the runtime after ~20 min)
#              (state / qid / since / jobs_done as the one-job worker wrote them; qids = every job this worker holds).
#   exit       /content/p3dc/EXIT makes every slot stop claiming, finish and upload what it holds, and the worker exit
#              (upgrade.sh: the handover to a newer worker). Single instance: worker.lock; pid in worker.pid.
#   version    sha256 of this file (12 hex) + "-s<P3DC_SLOTS>" (-s3 / -sauto), written to worker.version and into the heartbeat.
#
# worker.env: P3DC_VM P3DC_GPU P3DC_QUEUE P3DC_WORKERS P3DC_CACHE P3DC_WEIGHTS_REPO P3DC_JOB_TIMEOUT P3DC_HEARTBEAT P3DC_POLL
# and optionally P3DC_SLOTS (auto) P3DC_SLOT_VRAM_MB (6500) P3DC_SLOT_HEADROOM_MB (2000) P3DC_MAX_SLOTS (8) P3DC_MIN_VRAM_MB (8192)
# P3DC_GPU_SETTLE (30) P3DC_PREFETCH (1). Log: worker.log.
# P3DC_DIR / P3DC_BUILD / P3DC_MODELS move the folders (tests).

D=${P3DC_DIR:-/content/p3dc}
. "$D/worker.env"
B=${P3DC_BUILD:-/content/pixal3d/build}
M=${P3DC_MODELS:-/content/pixal3d/models}/$(basename "$P3DC_WEIGHTS_REPO")
SLOT_SETTING=${P3DC_SLOTS:-auto}
SLOTS=0                               # decided after the bootstrap (decide_slots)
MIN_VRAM=${P3DC_MIN_VRAM_MB:-8192}
GPU_SETTLE=${P3DC_GPU_SETTLE:-30}
PREFETCH=${P3DC_PREFETCH:-1}
CLI=""
RC_FLAGS="--retries 3 --low-level-retries 10 --timeout 60s --contimeout 30s -q"
VERSION="$(sha256sum "$(readlink -f "$0")" | cut -c1-12)-s$SLOT_SETTING"
mkdir -p "$D/hold"
exec >>"$D/worker.log" 2>&1
exec 8>"$D/worker.lock"
flock -n 8 || { echo "$(date -u +%FT%TZ) another worker holds worker.lock; not starting"; exit 0; }
echo $$ > "$D/worker.pid"
echo "$VERSION" > "$D/worker.version"
rm -f "$D/EXIT" "$D"/hold/* "$D"/slot*.state "$D/vram_mb" "$D/slots"

utc() { date -u +%Y-%m-%dT%H:%M:%SZ; }
log() { echo "$(utc) $*"; }
err() { log "ERROR $*"; echo "$*" > "$D/hb_err"; }

cat > "$D/helper.py" <<'PY'
import glob, hashlib, json, os, pathlib, struct, sys, time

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

def kernel():
    # the runtime's Jupyter kernels: Colab reclaims a runtime whose kernel is idle (~20 min), so the manager keeps a cell running
    import urllib.request
    try:
        with urllib.request.urlopen(os.environ.get('P3DC_KERNEL_URL', 'http://127.0.0.1:8080/api/kernels'), timeout=2) as answer:
            rows = json.loads(answer.read().decode('utf-8'))
    except Exception:
        return None, None
    if not isinstance(rows, list) or not rows:
        return 'none', None
    state = 'busy' if any(k.get('execution_state') == 'busy' for k in rows) else 'idle'
    return state, max((str(k.get('last_activity') or '') for k in rows), default='') or None

def beat(d, vm, gpu, version, count):
    slots = []
    for i in range(1, int(count) + 1):
        state, qid, since = (read(f'{d}/slot{i}.state', 'idle||').split('|') + ['', ''])[:3]
        slots.append({'slot': i, 'state': state, 'qid': qid or None, 'since': since or None})
    held = sorted(os.path.basename(p) for p in glob.glob(f'{d}/hold/*'))
    phase = read(f'{d}/phase', 'bootstrap')
    working = [s for s in slots if s['state'] not in ('idle', 'exited')]
    state = phase if phase in ('bootstrap', 'stopping') else 'busy' if held or working else 'idle'
    last, since = (read(f'{d}/hb_top', '|').split('|') + [''])[:2]
    if last != state or not since:              # `since` changes only with the state (the manager's idle clock)
        since = utc()
        pathlib.Path(f'{d}/hb_top').write_text(f'{state}|{since}')
    first = next((s['qid'] for s in slots if s['qid']), None) or (held[0] if held else None)
    done = len([r for r in read(f'{d}/done.list').splitlines() if r.strip()])
    vram = read(f'{d}/vram_mb')
    kstate, kactive = kernel()
    print(json.dumps({'kernel': kstate, 'kernel_activity': kactive, 'vm': vm, 'gpu': gpu, 'version': version, 'state': state, 'qid': first, 'qids': held, 'since': since,
                      'at': utc(), 'jobs_done': done, 'last_error': read(f'{d}/hb_err') or None,
                      'vram_mb': int(vram) if vram.isdigit() else None, 'slots': slots}))

def main():
    command = sys.argv[1]
    if command == 'beat':
        beat(*sys.argv[2:7])
    elif command == 'args':
        job = json.loads(pathlib.Path(sys.argv[2]).read_text())
        for arg in list(job['args']) + ['--seed', str(int(job['seed']))]:
            if not isinstance(arg, str) or '\n' in arg:
                raise SystemExit('bad argument in job.json')
            print(arg)
    elif command == 'result':
        qid, glb, log, seconds, started, vm, gpu, job, slot = sys.argv[2:11]
        h = hashlib.sha256()
        with open(glb, 'rb') as handle:
            for block in iter(lambda: handle.read(8 << 20), b''):
                h.update(block)
        print(json.dumps({'qid': qid, 'vm': vm, 'gpu': gpu, 'slot': int(slot), 'seed': json.loads(pathlib.Path(job).read_text())['seed'],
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
  python3 "$D/helper.py" beat "$D" "$P3DC_VM" "$P3DC_GPU" "$VERSION" "$SLOTS" > "$f" || return 1
  rclone copyto "$f" "$P3DC_WORKERS/$P3DC_VM.json" $RC_FLAGS
  rm -f "$f"
}

phase() { echo "$1" > "$D/phase"; log "phase $1"; beat; }

slot_state() {   # slot_state <slot> <state> [qid]
  echo "$2|$3|$(utc)" > "$D/slot$1.state.tmp" && mv "$D/slot$1.state.tmp" "$D/slot$1.state"
}

bootstrap() {
  local out rc p1 p2
  nvidia-smi --query-gpu=name,memory.total --format=csv,noheader || { err "no GPU on this runtime (nvidia-smi failed)"; return 1; }
  mkdir -p "$B" "$M"
  CLI=$(find "$B" -name trellis-cli -type f | head -1)
  if [ -z "$CLI" ] || [ ! -e "$M/.p3dc_complete" ]; then
    ( rr copyto "$P3DC_CACHE" "$D/build.tgz" && tar xzf "$D/build.tgz" -C "$B" ) & p1=$!
    ( python3 -c "from huggingface_hub import snapshot_download; snapshot_download('$P3DC_WEIGHTS_REPO', local_dir='$M')" >/dev/null 2>"$D/weights.err" ) & p2=$!
    wait $p1 || { wait $p2; err "the build cache could not be fetched or unpacked ($P3DC_CACHE)"; return 1; }
    wait $p2 || { err "the weights could not be downloaded: $(tail -1 "$D/weights.err")"; return 1; }
    : > "$M/.p3dc_complete"
    CLI=$(find "$B" -name trellis-cli -type f | head -1)
  fi
  [ -n "$CLI" ] || { err "the build cache holds no trellis-cli"; return 1; }
  chmod +x "$CLI"
  if env LD_LIBRARY_PATH="$B:$B/bin:$LD_LIBRARY_PATH" ldd "$CLI" 2>/dev/null | grep "not found"; then
    err "trellis-cli misses shared libraries"; return 1
  fi
  out=$(env LD_LIBRARY_PATH="$B:$B/bin:$LD_LIBRARY_PATH" "$CLI" --help 2>&1); rc=$?
  if [ $rc -ge 126 ] || echo "$out" | grep -q "error while loading shared libraries"; then
    err "trellis-cli does not start (exit $rc): $(echo "$out" | tail -1)"; return 1
  fi
  log "bootstrap done: $CLI"
  return 0
}

decide_slots() {   # SLOTS from P3DC_SLOTS, or (auto) from the GPU's total VRAM, the CPUs and the RAM of this runtime
  local total cpus ram n
  total=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -dc '0-9')
  [ -n "$total" ] && echo "$total" > "$D/vram_mb"
  if [ "$SLOT_SETTING" != auto ]; then
    SLOTS=$SLOT_SETTING
  else
    cpus=$(nproc 2>/dev/null || echo 2)
    ram=$(awk '/^MemTotal:/ { print int($2 / 1048576) }' /proc/meminfo 2>/dev/null)
    n=$(( (${total:-0} - ${P3DC_SLOT_HEADROOM_MB:-2000}) / ${P3DC_SLOT_VRAM_MB:-6500} ))
    [ $((cpus / 2)) -lt $n ] && n=$((cpus / 2))
    [ -n "$ram" ] && [ $((ram / 4)) -lt $n ] && n=$((ram / 4))
    [ "${P3DC_MAX_SLOTS:-8}" -lt $n ] && n=${P3DC_MAX_SLOTS:-8}
    [ $n -lt 1 ] && n=1
    SLOTS=$n
  fi
  echo "$SLOTS" > "$D/slots"
  log "slots: $SLOTS (setting $SLOT_SETTING, VRAM ${total:-?} MiB, $(nproc 2>/dev/null || echo ?) CPUs, ${ram:-?} GB RAM)"
}

vram_ok() {   # true while a new generation fits (an unreadable answer does not block)
  local free
  free=$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -dc '0-9')
  [ -z "$free" ] || [ "$free" -ge "$MIN_VRAM" ]
}

next_job() {   # prints one of the 8 oldest pending qids that have READY (a random one, so workers and slots do not all go for
               # the same one); returns 2 while the queue is paused
  local list
  list=$(rclone lsf -R --files-only --format "tp" --separator "|" --include "/*/READY" --include "/_PAUSE" "$P3DC_QUEUE/pending" $RC_FLAGS 2>/dev/null) || return 1
  echo "$list" | grep -q '|_PAUSE$' && return 2
  echo "$list" | grep '/READY$' | sort | head -8 | shuf -n 1 | sed 's/^[^|]*|//; s#/READY$##'
  return 0
}

claim() {   # claim <qid> <slot>
  local qid=$1 f="$D/claim.$2.json"
  rclone moveto "$P3DC_QUEUE/pending/$qid" "$P3DC_QUEUE/claimed/$qid" $RC_FLAGS || return 1
  printf '{"vm": "%s", "gpu": "%s", "slot": %s, "at": "%s"}\n' "$P3DC_VM" "$P3DC_GPU" "$2" "$(utc)" > "$f"
  rr copyto "$f" "$P3DC_QUEUE/claimed/$qid/claim.json" || return 1
  sleep 3
  rclone cat "$P3DC_QUEUE/claimed/$qid/claim.json" $RC_FLAGS | grep -q "\"vm\": \"$P3DC_VM\", \"gpu\": \"$P3DC_GPU\", \"slot\": $2," || return 1
  return 0
}

fail_job() {   # fail_job <qid> <kind: job|timeout|infra> <message> <job dir>
  local qid=$1 kind=$2 message=$3 J=$4
  err "$qid: $message"
  mkdir -p "$J"
  [ -f "$J/run.log" ] || : > "$J/run.log"
  python3 "$D/helper.py" error "$qid" "$kind" "$message" "$J/run.log" "$P3DC_VM" "$P3DC_GPU" > "$J/error.json"
  rr copyto "$J/run.log" "$P3DC_QUEUE/failed/$qid/run.log"
  rr copyto "$J/error.json" "$P3DC_QUEUE/failed/$qid/error.json" && rr purge --drive-use-trash=false "$P3DC_QUEUE/claimed/$qid"
  echo "$qid failed" >> "$D/done.list"
  rm -f "$D/hold/$qid"
  find "$J" -delete 2>/dev/null
}

take_job() {   # take_job <slot>: claim a pending job and fetch its inputs into job<slot>/<qid>/in; prints the qid
  rm -f "$D/job$1/.taken"
  _take_job "$1" >&2 || return 1      # its log lines must not end up in the caller's $(...)
  cat "$D/job$1/.taken"
}

_take_job() {
  local i=$1 qid rc J
  qid=$(next_job); rc=$?
  if [ $rc -ne 0 ] || [ -z "$qid" ] || ! echo "$qid" | grep -Eq '^[A-Za-z0-9_.-]+$'; then return 1; fi
  if ! claim "$qid" "$i"; then
    log "slot $i: claim of $qid not confirmed (another worker or slot took it)"
    sleep $((1 + RANDOM % 4))
    return 1
  fi
  : > "$D/hold/$qid"
  J="$D/job$i/$qid"
  find "$J" -delete 2>/dev/null
  mkdir -p "$J"
  if ! rr copy "$P3DC_QUEUE/claimed/$qid" "$J/in"; then fail_job "$qid" infra "the inputs could not be downloaded" "$J"; return 1; fi
  log "slot $i: claimed $qid, inputs fetched"
  echo "$qid" > "$D/job$i/.taken"
}

finish_job() {   # finish_job <slot> <qid> <seconds> <started>: upload the result (runs in the background)
  local i=$1 qid=$2 J="$D/job$1/$2"
  if ! python3 "$D/helper.py" result "$qid" "$J/model.glb" "$J/run.log" "$3" "$4" "$P3DC_VM" "$P3DC_GPU" "$J/in/job.json" "$i" > "$J/result.json"; then
    fail_job "$qid" job "the generated GLB is unreadable" "$J"; return 1
  fi
  utc > "$J/DONE"
  if rr copyto "$J/model.glb" "$P3DC_QUEUE/done/$qid/model.glb" && rr copyto "$J/result.json" "$P3DC_QUEUE/done/$qid/result.json" \
      && rr copyto "$J/DONE" "$P3DC_QUEUE/done/$qid/DONE"; then
    rr purge --drive-use-trash=false "$P3DC_QUEUE/claimed/$qid"
    echo "$qid" >> "$D/done.list"
    rm -f "$D/hold/$qid"
    find "$J" -delete 2>/dev/null
    : > "$D/hb_err"
    log "slot $i: done $qid"
    return 0
  fi
  fail_job "$qid" infra "the result could not be uploaded" "$J"
  return 1
}

slot_loop() {
  local i=$1 qid="" next="" J t0 started rc seconds pid n
  local -a ARGS
  mkdir -p "$D/job$i"
  while true; do
    if [ -n "$next" ]; then
      qid=$next; next=""
    else
      [ -e "$D/EXIT" ] && break
      slot_state "$i" idle ""
      qid=$(take_job "$i") || { sleep "$P3DC_POLL"; continue; }
    fi
    J="$D/job$i/$qid"
    if ! python3 "$D/helper.py" args "$J/in/job.json" > "$J/args.txt"; then fail_job "$qid" job "job.json is unreadable" "$J"; continue; fi
    mapfile -t ARGS < "$J/args.txt"
    slot_state "$i" waiting_gpu "$qid"
    exec 9>"$D/gpu.lock"
    flock 9
    until vram_ok; do sleep 5; done
    slot_state "$i" generating "$qid"
    t0=$(date +%s); started=$(utc)
    log "slot $i: generate $qid: ${ARGS[*]}"
    ( cd "$J" && exec timeout -k 30 "$P3DC_JOB_TIMEOUT" env LD_LIBRARY_PATH="$B:$B/bin:$LD_LIBRARY_PATH" EGL_PLATFORM=surfaceless \
        "$CLI" --views "$J/in/input" --models "$M" "${ARGS[@]}" "$J/model.glb" ) > "$J/run.log" 2>&1 8>&- 9>&- &
    pid=$!
    n=0
    while [ $n -lt "$GPU_SETTLE" ] && kill -0 $pid 2>/dev/null; do sleep 1; n=$((n + 1)); done
    flock -u 9
    exec 9>&-
    if [ "$PREFETCH" != 0 ] && [ ! -e "$D/EXIT" ]; then next=$(take_job "$i") || next=""; fi   # the next job, while this one generates
    wait $pid; rc=$?
    seconds=$(( $(date +%s) - t0 ))
    log "slot $i: generate $qid: exit $rc after $seconds s"
    if [ $rc -eq 124 ] || [ $rc -eq 137 ]; then
      fail_job "$qid" timeout "generation timed out after $P3DC_JOB_TIMEOUT s" "$J"
    elif [ $rc -ne 0 ] || [ ! -s "$J/model.glb" ]; then
      fail_job "$qid" job "trellis-cli exited $rc: $(tr '\r' '\n' < "$J/run.log" | grep -v '^ *$' | tail -3 | tr '\n' ' ' | cut -c1-400)" "$J"
    else
      finish_job "$i" "$qid" "$seconds" "$started" &      # upload in the background: the slot goes on
    fi
  done
  slot_state "$i" uploading ""
  wait
  slot_state "$i" exited ""
  log "slot $i: exited"
}

# ------------------------------------------------------------------ main
log "worker $P3DC_VM ($P3DC_GPU) starting: version $VERSION, $SLOTS slots, pid $$"
command -v rclone >/dev/null 2>&1 || (curl -fsS https://rclone.org/install.sh | bash >/dev/null 2>&1)
command -v rclone >/dev/null 2>&1 || log "ERROR rclone could not be installed"
: > "$D/hb_err"; : > "$D/done.list"; rm -f "$D/hb_top"
phase bootstrap
( while true; do sleep "$P3DC_HEARTBEAT"; SLOTS=$(cat "$D/slots" 2>/dev/null || echo 0); beat; done ) 8>&- &
HB=$!

ok=0
for try in 1 2 3; do
  if bootstrap; then ok=1; break; fi
  sleep 20
done
if [ $ok -ne 1 ]; then
  phase stopping             # the manager reads last_error and stops the runtime
  while true; do sleep 60; done
fi
: > "$D/hb_err"
decide_slots
phase run

PIDS=""
for i in $(seq 1 "$SLOTS"); do
  slot_loop "$i" &
  PIDS="$PIDS $!"
  sleep 2
done
wait $PIDS
log "every slot exited (EXIT flag); worker $VERSION leaves"
kill $HB 2>/dev/null
rm -f "$D/worker.pid"
exit 0
