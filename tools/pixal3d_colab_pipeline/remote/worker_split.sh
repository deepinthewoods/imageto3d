#!/bin/bash
# Pixal3D Colab worker with slots and the GPU/CPU split (tools/pixal3d_colab_pipeline/DESIGN.md "Worker slots" and "GPU/CPU
# split"). Pushed to /content/p3dc/worker_slots.sh by colab_manager.py with /content/p3dc/worker.env and started detached.
#
#   roles      P3DC_ROLE=gpu (default): a GPU runtime. P3DC_ROLE=post: a CPU runtime with post slots only (the overflow).
#   split      P3DC_SPLIT=1 and a build with post-replay turn a GPU runtime into a two-lane pipeline:
#              GPU lane     $P3DC_SLOTS generation slots (auto: 1, or 2 with >= $P3DC_TWO_LANES_MB of VRAM) run trellis-cli
#                           with PIXAL3D_POST_DUMP (it stops after the PBR decode) and take the next job at once.
#              local lane   $P3DC_LOCAL_POST_SLOTS post slots (auto: CPUs - 1, at most RAM GB / 4; post-replay is single-
#                           threaded) run `post-replay --mv` (the CLI's own multi-view tail, GPU QEM) on this runtime's OWN
#                           dumps straight from the VM disk (local/<qid>/; the claim stays in claimed/) and upload queue/done
#                           exactly as a whole run does. With nothing local to do they take spilled work from queue/post
#                           (P3DC_SHARED_POST=1).
#              spill        a new dump goes to queue/post/<qid>/{post.dump.zst|.gz, job.json, gpu.json} (READY last, claimed/
#                           removed) only when $P3DC_LOCAL_QUEUE_MAX dumps already wait locally, or the runtime has no local
#                           post slot (a T4: 2 vCPU). CPU runtimes (and idle local lanes) claim it by moving it to
#                           queue/posting/<qid> (+ claim.json, confirmed).
#              result.json carries both stages: gpu_seconds, post_seconds, post_where (local | spilled), post_vm, post_gpu.
#              Without the split a generation slot writes queue/done itself (whole models).
#   overlap    uploads run in the background, and while a slot generates it already claims and fetches its next job.
#   VRAM       a generation starts only while nvidia-smi reports >= $P3DC_MIN_VRAM_MB free; starts are serialised
#              (gpu.lock, held $P3DC_GPU_SETTLE s after a start so the next check sees the memory in use).
#   heartbeat  workers/<vm>.json: {vm, gpu, role, version, state, qid, qids, since, at, jobs_done, generated, posts_done,
#              last_error, vram_mb, kernel, kernel_activity, split, local_waiting, slots: [{slot, kind: gpu|local|post, state,
#              qid, since}]} (state / qid / since / jobs_done as the one-job worker wrote them; qids = every job this worker
#              holds in any stage; kernel = the runtime's Jupyter kernel, which the manager keeps busy).
#   exit       /content/p3dc/EXIT: the GPU lane stops claiming and finishes what it holds, the local lane post-processes every
#              local dump, then the worker exits (upgrade.sh: the handover to a newer worker). Single instance: worker.lock.
#   version    sha256 of this file (12 hex) + "-s<P3DC_SLOTS>" [+ "-post" for a CPU runtime] [+ "-split"].
#
# worker.env: P3DC_VM P3DC_GPU P3DC_QUEUE P3DC_WORKERS P3DC_CACHE P3DC_WEIGHTS_REPO P3DC_JOB_TIMEOUT P3DC_HEARTBEAT P3DC_POLL
# and optionally P3DC_ROLE (gpu) P3DC_SPLIT (0) P3DC_POST_CACHE P3DC_POST_SLOTS (auto, role post) P3DC_LOCAL_POST_SLOTS (auto)
# P3DC_LOCAL_QUEUE_MAX (1) P3DC_SHARED_POST (1) P3DC_TWO_LANES_MB (40000) P3DC_POST_TIMEOUT (1800) P3DC_SLOTS (auto)
# P3DC_SLOT_VRAM_MB (6500) P3DC_SLOT_HEADROOM_MB (2000) P3DC_MAX_SLOTS (8) P3DC_MIN_VRAM_MB (8192) P3DC_GPU_SETTLE (30)
# P3DC_PREFETCH (1). Log: worker.log. P3DC_DIR / P3DC_BUILD / P3DC_MODELS move the folders (tests).

D=${P3DC_DIR:-/content/p3dc}
. "$D/worker.env"
B=${P3DC_BUILD:-/content/pixal3d/build}
M=${P3DC_MODELS:-/content/pixal3d/models}/$(basename "$P3DC_WEIGHTS_REPO")
ROLE=${P3DC_ROLE:-gpu}
SPLIT=${P3DC_SPLIT:-0}
SLOT_SETTING=${P3DC_SLOTS:-auto}
POST_SETTING=${P3DC_POST_SLOTS:-auto}
LOCAL_SETTING=${P3DC_LOCAL_POST_SLOTS:-auto}
LOCAL_QUEUE_MAX=${P3DC_LOCAL_QUEUE_MAX:-1}
SHARED_POST=${P3DC_SHARED_POST:-1}
SLOTS=0                               # generation slots, decided after the bootstrap (decide_slots)
POST_SLOTS=0                          # post slots: role post (CPU runtime), or the local lane of a split GPU runtime
MIN_VRAM=${P3DC_MIN_VRAM_MB:-8192}
GPU_SETTLE=${P3DC_GPU_SETTLE:-30}
PREFETCH=${P3DC_PREFETCH:-1}
POST_TIMEOUT=${P3DC_POST_TIMEOUT:-1800}
CLI=""
POST=""
ZIP=""                                # zstd or gzip (decided at the bootstrap)
RC_FLAGS="--retries 3 --low-level-retries 10 --timeout 60s --contimeout 30s -q"
VERSION="$(sha256sum "$(readlink -f "$0")" | cut -c1-12)-s$SLOT_SETTING"
[ "$ROLE" = post ] && VERSION="$VERSION-post"
[ "$SPLIT" = 1 ] && VERSION="$VERSION-split"
mkdir -p "$D/hold"
exec >>"$D/worker.log" 2>&1
exec 8>"$D/worker.lock"
flock -n 8 || { echo "$(date -u +%FT%TZ) another worker holds worker.lock; not starting"; exit 0; }
echo $$ > "$D/worker.pid"
echo "$VERSION" > "$D/worker.version"
rm -f "$D/EXIT" "$D"/hold/* "$D"/slot*.state "$D"/slot*.kind "$D/vram_mb" "$D/slots" "$D/split" "$D/gpu_lanes_done"
find "$D/claiming" -mindepth 1 -delete 2>/dev/null
mkdir -p "$D/local" "$D/claiming"                   # dumps waiting for the local lane: local/<qid>/{post.dump, gpu.json, job.json} (+ .ready)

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

def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(8 << 20), b''):
            h.update(block)
    return h.hexdigest()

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

def beat(d, vm, gpu, version, count, role):
    slots = []
    for i in range(1, int(count) + 1):
        state, qid, since = (read(f'{d}/slot{i}.state', 'idle||').split('|') + ['', ''])[:3]
        slots.append({'slot': i, 'kind': read(f'{d}/slot{i}.kind', 'gpu'), 'state': state, 'qid': qid or None, 'since': since or None})
    held = sorted(os.path.basename(p) for p in glob.glob(f'{d}/hold/*'))
    phase = read(f'{d}/phase', 'bootstrap')
    working = [s for s in slots if s['state'] not in ('idle', 'exited')]
    state = phase if phase in ('bootstrap', 'stopping') else 'busy' if held or working else 'idle'
    last, since = (read(f'{d}/hb_top', '|').split('|') + [''])[:2]
    if last != state or not since:              # `since` changes only with the state (the manager's idle clock)
        since = utc()
        pathlib.Path(f'{d}/hb_top').write_text(f'{state}|{since}')
    first = next((s['qid'] for s in slots if s['qid']), None) or (held[0] if held else None)
    # done.list: "<qid>" (whole model), "<qid> posted", "<qid> failed"; gpu.list: "<qid> dumped" (generated, handed to post)
    rows = [r for r in (read(f'{d}/done.list') + '\n' + read(f'{d}/gpu.list')).splitlines() if r.strip()]
    vram = read(f'{d}/vram_mb')
    kstate, kactive = kernel()
    print(json.dumps({'vm': vm, 'gpu': gpu, 'role': role, 'version': version, 'state': state, 'qid': first, 'qids': held,
                      'since': since, 'at': utc(), 'jobs_done': len(rows),
                      'generated': len([r for r in rows if ' ' not in r.strip() or r.endswith(' dumped')]),
                      'posts_done': len([r for r in rows if r.endswith(' posted')]),
                      'last_error': read(f'{d}/hb_err') or None, 'vram_mb': int(vram) if vram.isdigit() else None,
                      'kernel': kstate, 'kernel_activity': kactive, 'split': read(f'{d}/split') == '1',
                      'local_waiting': len(glob.glob(f'{d}/local/*/.ready')), 'slots': slots}))

def main():
    command = sys.argv[1]
    if command == 'beat':
        beat(*sys.argv[2:8])
    elif command == 'args':
        job = json.loads(pathlib.Path(sys.argv[2]).read_text())
        for arg in list(job['args']) + ['--seed', str(int(job['seed']))]:
            if not isinstance(arg, str) or '\n' in arg:
                raise SystemExit('bad argument in job.json')
            print(arg)
    elif command == 'result':
        qid, glb, log, seconds, started, vm, gpu, job, slot = sys.argv[2:11]
        print(json.dumps({'qid': qid, 'vm': vm, 'gpu': gpu, 'slot': int(slot), 'seed': json.loads(pathlib.Path(job).read_text())['seed'],
                          'sha256': sha256(glb), 'bytes': pathlib.Path(glb).stat().st_size, 'faces': faces(glb),
                          'seconds': float(seconds), 'started_at': started, 'finished_at': utc(), 'log_tail': log_tail(log)}, indent=1))
    elif command == 'gpujson':          # the generation half of a split job (queue/post/<qid>/gpu.json)
        qid, dump, log, seconds, started, vm, gpu, job, slot = sys.argv[2:11]
        print(json.dumps({'qid': qid, 'vm': vm, 'gpu': gpu, 'slot': int(slot), 'seed': json.loads(pathlib.Path(job).read_text())['seed'],
                          'dump': os.path.basename(dump), 'dump_bytes': pathlib.Path(dump).stat().st_size, 'dump_sha256': sha256(dump),
                          'gpu_seconds': float(seconds), 'started_at': started, 'gpu_finished_at': utc(), 'log_tail': log_tail(log)}, indent=1))
    elif command == 'dumpname':         # which file of a post folder is the dump, and that it is the one gpu.json describes
        folder = pathlib.Path(sys.argv[2])
        info = json.loads((folder / 'gpu.json').read_text())
        name = info['dump']
        if '/' in name or not name.startswith('post.dump') or sha256(folder / name) != info['dump_sha256']:
            raise SystemExit('the post dump does not match gpu.json')
        print(name)
    elif command == 'postresult':       # result.json of a split job: both stages
        qid, glb, log, seconds, started, vm, gpu, slot, gpujson, where = sys.argv[2:12]
        first = json.loads(pathlib.Path(gpujson).read_text())
        post = float(seconds)
        print(json.dumps({'qid': qid, 'vm': first.get('vm'), 'gpu': first.get('gpu'), 'slot': first.get('slot'), 'seed': first.get('seed'),
                          'sha256': sha256(glb), 'bytes': pathlib.Path(glb).stat().st_size, 'faces': faces(glb),
                          'seconds': round(float(first.get('gpu_seconds') or 0) + post, 1), 'started_at': first.get('started_at'),
                          'finished_at': utc(), 'split': True, 'gpu_seconds': first.get('gpu_seconds'),
                          'gpu_finished_at': first.get('gpu_finished_at'), 'post_seconds': post, 'post_started_at': started,
                          'post_vm': vm, 'post_gpu': gpu, 'post_slot': int(slot), 'post_where': where, 'dump_bytes': first.get('dump_bytes'),
                          'gpu_log_tail': first.get('log_tail'), 'log_tail': log_tail(log)}, indent=1))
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
  python3 "$D/helper.py" beat "$D" "$P3DC_VM" "$P3DC_GPU" "$VERSION" "$(( SLOTS + POST_SLOTS ))" "$ROLE" > "$f" || return 1
  rclone copyto "$f" "$P3DC_WORKERS/$P3DC_VM.json" $RC_FLAGS
  rm -f "$f"
}

phase() { echo "$1" > "$D/phase"; log "phase $1"; beat; }

slot_state() {   # slot_state <slot> <state> [qid]
  echo "$2|$3|$(utc)" > "$D/slot$1.state.tmp" && mv "$D/slot$1.state.tmp" "$D/slot$1.state"
}

fetch_cache() {   # fetch_cache <rclone path>: unpack a build cache into $B
  rr copyto "$1" "$D/build.tgz" && tar xzf "$D/build.tgz" -C "$B" && rm -f "$D/build.tgz"
}

check_binary() {   # check_binary <path> <name>: present, every library found, starts
  local out rc
  [ -n "$1" ] || { err "the build cache holds no $2"; return 1; }
  chmod +x "$1"
  if env LD_LIBRARY_PATH="$B:$B/bin:$LD_LIBRARY_PATH" ldd "$1" 2>/dev/null | grep "not found"; then
    err "$2 misses shared libraries"; return 1
  fi
  out=$(env LD_LIBRARY_PATH="$B:$B/bin:$LD_LIBRARY_PATH" "$1" --help 2>&1); rc=$?
  if [ $rc -ge 126 ] || echo "$out" | grep -q "error while loading shared libraries"; then
    err "$2 does not start (exit $rc): $(echo "$out" | tail -1)"; return 1
  fi
  return 0
}

bootstrap() {
  local p1 p2
  mkdir -p "$B"
  command -v zstd >/dev/null 2>&1 || (apt-get install -y -q zstd >/dev/null 2>&1 || (apt-get update -q >/dev/null 2>&1 && apt-get install -y -q zstd >/dev/null 2>&1))
  if command -v zstd >/dev/null 2>&1; then ZIP=zstd; else ZIP=gzip; fi
  if [ "$ROLE" = post ]; then              # a CPU runtime: the non-CUDA post-replay only
    POST=$(find "$B" -name post-replay -type f | head -1)
    if [ -z "$POST" ]; then
      fetch_cache "${P3DC_POST_CACHE:-$P3DC_CACHE}" || { err "the post build cache could not be fetched or unpacked (${P3DC_POST_CACHE:-$P3DC_CACHE})"; return 1; }
      POST=$(find "$B" -name post-replay -type f | head -1)
    fi
    check_binary "$POST" post-replay || return 1
    log "bootstrap done: $POST ($ZIP)"
    return 0
  fi
  nvidia-smi --query-gpu=name,memory.total --format=csv,noheader || { err "no GPU on this runtime (nvidia-smi failed)"; return 1; }
  mkdir -p "$M"
  CLI=$(find "$B" -name trellis-cli -type f | head -1)
  if [ -z "$CLI" ] || [ ! -e "$M/.p3dc_complete" ] || { [ "$SPLIT" = 1 ] && [ ! -e "$B/.p3dc_cache" ]; } \
      || { [ -e "$B/.p3dc_cache" ] && [ "$(cat "$B/.p3dc_cache")" != "$P3DC_CACHE" ]; }; then
    ( fetch_cache "$P3DC_CACHE" && echo "$P3DC_CACHE" > "$B/.p3dc_cache" ) & p1=$!
    ( [ -e "$M/.p3dc_complete" ] || python3 -c "from huggingface_hub import snapshot_download; snapshot_download('$P3DC_WEIGHTS_REPO', local_dir='$M')" >/dev/null 2>"$D/weights.err" ) & p2=$!
    wait $p1 || { wait $p2; err "the build cache could not be fetched or unpacked ($P3DC_CACHE)"; return 1; }
    wait $p2 || { err "the weights could not be downloaded: $(tail -1 "$D/weights.err")"; return 1; }
    : > "$M/.p3dc_complete"
    CLI=$(find "$B" -name trellis-cli -type f | head -1)
  fi
  check_binary "$CLI" trellis-cli || return 1
  POST=$(find "$B" -name post-replay -type f | head -1)
  if [ "$SPLIT" = 1 ] && { ! grep -q PIXAL3D_POST_DUMP "$CLI" || ! check_binary "$POST" post-replay 2>/dev/null; }; then
    log "this build cannot split (no PIXAL3D_POST_DUMP in trellis-cli or no usable post-replay): generating whole models"
    SPLIT=0; POST=""; : > "$D/hb_err"
  fi
  log "bootstrap done: $CLI (split $SPLIT, $ZIP)"
  return 0
}

decide_slots() {   # SLOTS / POST_SLOTS from the settings, or (auto) from the GPU's total VRAM, the CPUs and the RAM of this runtime
  local total cpus ram n
  cpus=$(nproc 2>/dev/null || echo 2)
  ram=$(awk '/^MemTotal:/ { print int($2 / 1048576) }' /proc/meminfo 2>/dev/null)
  if [ "$ROLE" = post ]; then
    SLOTS=0
    if [ "$POST_SETTING" != auto ]; then
      POST_SLOTS=$POST_SETTING
    else
      n=$((cpus - 1))                       # post-replay is single-threaded (~3 GB peak): one per core, one core for I/O
      [ -n "$ram" ] && [ $((ram / 4)) -lt $n ] && n=$((ram / 4))
      [ $n -lt 1 ] && n=1
      POST_SLOTS=$n
    fi
  else
    total=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -dc '0-9')
    [ -n "$total" ] && echo "$total" > "$D/vram_mb"
    if [ "$SLOT_SETTING" != auto ]; then
      SLOTS=$SLOT_SETTING
    elif [ "$SPLIT" = 1 ]; then          # the GPU lane: one job after another; two only on a big GPU
      SLOTS=1
      [ "${total:-0}" -ge "${P3DC_TWO_LANES_MB:-40000}" ] && SLOTS=2
    else
      n=$(( (${total:-0} - ${P3DC_SLOT_HEADROOM_MB:-2000}) / ${P3DC_SLOT_VRAM_MB:-6500} ))
      [ $((cpus / 2)) -lt $n ] && n=$((cpus / 2))     # whole models: the CPU half of every job is here too
      [ -n "$ram" ] && [ $((ram / 4)) -lt $n ] && n=$((ram / 4))
      [ "${P3DC_MAX_SLOTS:-8}" -lt $n ] && n=${P3DC_MAX_SLOTS:-8}
      [ $n -lt 1 ] && n=1
      SLOTS=$n
    fi
    POST_SLOTS=0
    if [ "$SPLIT" = 1 ]; then            # the local lane: post-replay is single-threaded, one per core but one
      if [ "$LOCAL_SETTING" != auto ]; then
        POST_SLOTS=$LOCAL_SETTING
      else
        n=$((cpus - 1))
        [ -n "$ram" ] && [ $((ram / 4)) -lt $n ] && n=$((ram / 4))
        [ $n -lt 1 ] && n=1
        POST_SLOTS=$n
      fi
    fi
  fi
  echo "$SPLIT" > "$D/split"
  echo "$(( SLOTS + POST_SLOTS ))" > "$D/slots"
  log "slots: $SLOTS generation + $POST_SLOTS post (role $ROLE, split $SPLIT, setting $SLOT_SETTING/$POST_SETTING, VRAM ${total:-?} MiB, $cpus CPUs, ${ram:-?} GB RAM)"
}

vram_ok() {   # true while a new generation fits (an unreadable answer does not block)
  local free
  free=$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -dc '0-9')
  [ -z "$free" ] || [ "$free" -ge "$MIN_VRAM" ]
}

pick() {   # one of the 8 oldest READY folders of an `lsf -R --format tp` listing (random, so workers do not collide)
  grep '/READY$' | sort | head -8 | shuf -n 1 | sed 's/^[^|]*|//; s#/READY$##'
}

next_job() {   # a pending qid with READY; returns 2 while the queue is paused
  local list
  list=$(rclone lsf -R --files-only --format "tp" --separator "|" --include "/*/READY" --include "/_PAUSE" "$P3DC_QUEUE/pending" $RC_FLAGS 2>/dev/null) || return 1
  echo "$list" | grep -q '|_PAUSE$' && return 2
  echo "$list" | pick
  return 0
}

next_post() {   # a spilled post qid with READY; 2 while the queue is paused
  local list
  list=$(rclone lsf -R --files-only --format "tp" --separator "|" --include "/*/READY" "$P3DC_QUEUE/post" $RC_FLAGS 2>/dev/null) || return 1
  echo "$list" | grep -q '/READY$' || return 0
  rclone lsf --files-only --include "/_PAUSE" "$P3DC_QUEUE/pending" $RC_FLAGS 2>/dev/null | grep -q '^_PAUSE$' && return 2
  echo "$list" | pick
  return 0
}

claim() {   # claim <qid> <slot> <from> <to>: server-side move, then claim.json, confirmed
  # Drive allows two files of one name and a folder move succeeds twice: two claimers can both move the folder and both
  # write a claim.json (rclone cat then prints both). Slots of this worker never race (claiming/<qid> lock); between
  # workers the smallest claim line wins, which every claimer decides alike once both files are visible.
  local rc
  mkdir "$D/claiming/$1" 2>/dev/null || return 1
  _claim "$@"; rc=$?
  rmdir "$D/claiming/$1" 2>/dev/null
  return $rc
}

_claim() {
  local qid=$1 f="$D/claim.$2.json" lines
  rclone moveto "$P3DC_QUEUE/$3/$qid" "$P3DC_QUEUE/$4/$qid" $RC_FLAGS || return 1
  printf '{"vm": "%s", "gpu": "%s", "slot": %s, "at": "%s"}\n' "$P3DC_VM" "$P3DC_GPU" "$2" "$(utc)" > "$f"
  rr copyto "$f" "$P3DC_QUEUE/$4/$qid/claim.json" || return 1
  sleep 3
  lines=$(rclone cat "$P3DC_QUEUE/$4/$qid/claim.json" $RC_FLAGS | grep '"vm": ') || return 1
  echo "$lines" | LC_ALL=C sort | head -1 | grep -qF "\"vm\": \"$P3DC_VM\", \"gpu\": \"$P3DC_GPU\", \"slot\": $2," || return 1
  return 0
}

publish() {   # publish <job dir> <queue folder> <qid> <file>...: upload the files as queue/<folder>/<qid>/ in ONE rclone process.
  # Drive allows two folders of one name, and a second rclone process right after the first does not see the folder the
  # first created yet: one `copyto` per file split a post folder into twins (2026-11-27: 11 modules "the post dump is
  # damaged", gpu.json in the other twin). One copy creates the folder once; one transfer at a time, largest first, so the
  # small marker (READY / DONE) still arrives last.
  local J=$1 folder=$2 qid=$3 stage f
  shift 3
  stage="$J/pub.$folder"
  find "$stage" -delete 2>/dev/null
  mkdir -p "$stage"
  for f in "$@"; do ln -f "$f" "$stage/" 2>/dev/null || cp -f "$f" "$stage/" || return 1; done
  rr copy "$stage" "$P3DC_QUEUE/$folder/$qid" --transfers 1 --order-by size,descending || return 1
  find "$stage" -delete 2>/dev/null
  return 0
}

fail_job() {   # fail_job <qid> <kind: job|timeout|infra> <message> <job dir> [<claim folder: claimed|posting>]
  local qid=$1 kind=$2 message=$3 J=$4 from=${5:-claimed}
  err "$qid: $message"
  mkdir -p "$J"
  [ -f "$J/run.log" ] || : > "$J/run.log"
  python3 "$D/helper.py" error "$qid" "$kind" "$message" "$J/run.log" "$P3DC_VM" "$P3DC_GPU" > "$J/error.json"
  publish "$J" failed "$qid" "$J/run.log" "$J/error.json" && rr purge --drive-use-trash=false "$P3DC_QUEUE/$from/$qid"
  echo "$qid failed" >> "$D/done.list"
  rm -f "$D/hold/$qid"
  find "$J" -delete 2>/dev/null
}

fetch_checked() {   # fetch_checked <remote folder> <dest> <test...>: copy until the test passes. Drive lists a folder that was
  # just moved (claimed) late, so a first copy can miss files; 1 = the copy failed, 2 = still incomplete after 5 copies
  local src=$1 dest=$2 n
  shift 2
  for n in 1 2 3 4 5; do
    rr copy "$src" "$dest" || return 1
    "$@" && return 0
    log "copy of $src incomplete (try $n), copying again"
    sleep $((n * 4))
  done
  return 2
}

job_complete() { python3 "$D/helper.py" args "$1/job.json" > /dev/null 2>&1; }
post_complete() { python3 "$D/helper.py" dumpname "$1" > /dev/null 2>&1; }

take_job() {   # take_job <slot>: claim a pending job and fetch its inputs into job<slot>/<qid>/in; prints the qid
  rm -f "$D/job$1/.taken"
  _take_job "$1" >&2 || return 1      # its log lines must not end up in the caller's $(...)
  cat "$D/job$1/.taken"
}

_take_job() {
  local i=$1 qid rc J
  qid=$(next_job); rc=$?
  if [ $rc -ne 0 ] || [ -z "$qid" ] || ! echo "$qid" | grep -Eq '^[A-Za-z0-9_.-]+$'; then return 1; fi
  if ! claim "$qid" "$i" pending claimed; then
    log "slot $i: claim of $qid not confirmed (another worker or slot took it)"
    sleep $((1 + RANDOM % 4))
    return 1
  fi
  : > "$D/hold/$qid"
  J="$D/job$i/$qid"
  find "$J" -delete 2>/dev/null
  mkdir -p "$J"
  fetch_checked "$P3DC_QUEUE/claimed/$qid" "$J/in" job_complete "$J/in"; rc=$?
  if [ $rc -eq 1 ]; then fail_job "$qid" infra "the inputs could not be downloaded" "$J"; return 1; fi
  if [ $rc -ne 0 ]; then fail_job "$qid" job "job.json is unreadable" "$J"; return 1; fi
  log "slot $i: claimed $qid, inputs fetched"
  echo "$qid" > "$D/job$i/.taken"
}

finish_job() {   # finish_job <slot> <qid> <seconds> <started>: upload the whole result (runs in the background)
  local i=$1 qid=$2 J="$D/job$1/$2"
  if ! python3 "$D/helper.py" result "$qid" "$J/model.glb" "$J/run.log" "$3" "$4" "$P3DC_VM" "$P3DC_GPU" "$J/in/job.json" "$i" > "$J/result.json"; then
    fail_job "$qid" job "the generated GLB is unreadable" "$J"; return 1
  fi
  utc > "$J/DONE"
  if publish "$J" done "$qid" "$J/model.glb" "$J/result.json" "$J/DONE"; then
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

hand_off() {   # hand_off <slot> <qid> <seconds> <started>: a fresh dump goes to the local lane, or spills to queue/post
  local i=$1 qid=$2 J="$D/job$1/$2" waiting
  if ! python3 "$D/helper.py" gpujson "$qid" "$J/post.dump" "$J/run.log" "$3" "$4" "$P3DC_VM" "$P3DC_GPU" "$J/in/job.json" "$i" > "$J/gpu.json"; then
    fail_job "$qid" job "gpu.json could not be written" "$J"; return 1
  fi
  exec 7>"$D/local.lock"
  flock 7
  waiting=$(ls "$D"/local/*/.ready 2>/dev/null | wc -l)
  if [ "$POST_SLOTS" -gt 0 ] && [ "$waiting" -lt "$LOCAL_QUEUE_MAX" ]; then
    mv "$J" "$D/local/$qid" && : > "$D/local/$qid/.ready"
    flock -u 7; exec 7>&-
    echo "$qid dumped" >> "$D/gpu.list"
    log "slot $i: $qid generated, post-processed here ($waiting waiting)"
    return 0
  fi
  flock -u 7; exec 7>&-
  log "slot $i: $qid generated, spilled to queue/post ($waiting waiting here, local slots $POST_SLOTS)"
  finish_dump "$i" "$qid"
}

finish_dump() {   # finish_dump <slot> <qid>: hand the post dump to the shared post queue (runs in the background)
  local i=$1 qid=$2 J="$D/job$1/$2" z
  if [ "$ZIP" = zstd ]; then z="$J/post.dump.zst"; zstd -q -3 -T2 --rm "$J/post.dump" -o "$z" || z=""
  else z="$J/post.dump.gz"; gzip -1 "$J/post.dump" || z=""; fi
  [ -n "$z" ] && [ -s "$z" ] || { fail_job "$qid" job "the post dump could not be compressed" "$J"; return 1; }
  if ! python3 - "$J/gpu.json" "$z" <<'PY'; then
import hashlib, json, os, sys
path, dump = sys.argv[1:3]
info = json.load(open(path))
h = hashlib.sha256()
with open(dump, 'rb') as handle:
    for block in iter(lambda: handle.read(8 << 20), b''):
        h.update(block)
info.update(dump=os.path.basename(dump), dump_bytes=os.path.getsize(dump), dump_sha256=h.hexdigest())
json.dump(info, open(path, 'w'), indent=1)
PY
    fail_job "$qid" job "gpu.json could not be updated" "$J"; return 1
  fi
  utc > "$J/READY"
  if publish "$J" post "$qid" "$z" "$J/in/job.json" "$J/gpu.json" "$J/READY"; then
    rr purge --drive-use-trash=false "$P3DC_QUEUE/claimed/$qid"
    echo "$qid dumped" >> "$D/gpu.list"
    rm -f "$D/hold/$qid"
    find "$J" -delete 2>/dev/null
    : > "$D/hb_err"
    log "slot $i: $qid generated, post dump queued ($(stat -c %s "$z" 2>/dev/null) bytes)"
    return 0
  fi
  rr purge --drive-use-trash=false "$P3DC_QUEUE/post/$qid"     # a half-uploaded post folder (no READY) must not linger
  fail_job "$qid" infra "the post dump could not be uploaded" "$J"
  return 1
}

slot_loop() {   # a generation slot
  local i=$1 qid="" next="" J t0 started rc seconds pid n out
  local -a ARGS
  mkdir -p "$D/job$i"
  echo gpu > "$D/slot$i.kind"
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
    log "slot $i: generate $qid${SPLIT:+ (split $SPLIT)}: ${ARGS[*]}"
    if [ "$SPLIT" = 1 ]; then out="$J/post.dump"; else out=""; fi
    ( cd "$J" && exec timeout -k 30 "$P3DC_JOB_TIMEOUT" env LD_LIBRARY_PATH="$B:$B/bin:$LD_LIBRARY_PATH" EGL_PLATFORM=surfaceless \
        PIXAL3D_POST_DUMP="$out" "$CLI" --views "$J/in/input" --models "$M" "${ARGS[@]}" "$J/model.glb" ) > "$J/run.log" 2>&1 8>&- 9>&- &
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
    elif [ $rc -ne 0 ] || { [ -n "$out" ] && [ ! -s "$out" ]; } || { [ -z "$out" ] && [ ! -s "$J/model.glb" ]; }; then
      fail_job "$qid" job "trellis-cli exited $rc: $(tr '\r' '\n' < "$J/run.log" | grep -v '^ *$' | tail -3 | tr '\n' ' ' | cut -c1-400)" "$J"
    elif [ -n "$out" ]; then
      hand_off "$i" "$qid" "$seconds" "$started" &        # local lane or spill, in the background: the slot goes on
    else
      finish_job "$i" "$qid" "$seconds" "$started" &
    fi
  done
  slot_state "$i" uploading ""
  wait
  slot_state "$i" exited ""
  log "slot $i: exited"
}

take_local() {   # take_local <slot>: the oldest local dump, moved into post<slot>/<qid>; prints the qid
  local i=$1 qid
  exec 7>"$D/local.lock"
  flock 7
  qid=$(ls -1tr "$D"/local/*/.ready 2>/dev/null | head -1 | xargs -r dirname | xargs -r basename)
  if [ -n "$qid" ]; then
    mkdir -p "$D/post$i"
    find "$D/post$i/$qid" -delete 2>/dev/null
    rm -f "$D/local/$qid/.ready"
    mv "$D/local/$qid" "$D/post$i/$qid" || qid=""
  fi
  flock -u 7; exec 7>&-
  [ -n "$qid" ] && echo "$qid"
}

take_post() {   # take_post <slot>: claim a spilled post job and fetch it into post<slot>/<qid>; prints the qid
  rm -f "$D/post$1/.taken"
  _take_post "$1" >&2 || return 1
  cat "$D/post$1/.taken"
}

_take_post() {
  local i=$1 qid rc J name
  qid=$(next_post); rc=$?
  if [ $rc -ne 0 ] || [ -z "$qid" ] || ! echo "$qid" | grep -Eq '^[A-Za-z0-9_.-]+$'; then return 1; fi
  if ! claim "$qid" "$i" post posting; then
    log "slot $i: post claim of $qid not confirmed (another worker or slot took it)"
    sleep $((1 + RANDOM % 4))
    return 1
  fi
  : > "$D/hold/$qid"
  J="$D/post$i/$qid"
  find "$J" -delete 2>/dev/null
  mkdir -p "$J"
  fetch_checked "$P3DC_QUEUE/posting/$qid" "$J/in" post_complete "$J/in"; rc=$?
  if [ $rc -eq 1 ]; then fail_job "$qid" infra "the post dump could not be downloaded" "$J" posting; return 1; fi
  if ! name=$(python3 "$D/helper.py" dumpname "$J/in" 2>"$J/run.log"); then fail_job "$qid" job "the post dump is damaged" "$J" posting; return 1; fi
  case "$name" in
    *.zst) zstd -q -d --rm "$J/in/$name" -o "$J/post.dump" ;;
    *.gz)  gzip -dc "$J/in/$name" > "$J/post.dump" && rm -f "$J/in/$name" ;;
    *)     mv "$J/in/$name" "$J/post.dump" ;;
  esac || { fail_job "$qid" job "the post dump could not be unpacked" "$J" posting; return 1; }
  cp "$J/in/gpu.json" "$J/gpu.json"
  log "slot $i: claimed spilled post $qid"
  echo "$qid" > "$D/post$i/.taken"
}

finish_post() {   # finish_post <slot> <qid> <seconds> <started> <claim folder: claimed (local) | posting (spilled)>: upload (background)
  local i=$1 qid=$2 J="$D/post$1/$2" from=$5 where=spilled
  [ "$from" = claimed ] && where=local
  if ! python3 "$D/helper.py" postresult "$qid" "$J/model.glb" "$J/run.log" "$3" "$4" "$P3DC_VM" "$P3DC_GPU" "$i" "$J/gpu.json" "$where" > "$J/result.json"; then
    fail_job "$qid" job "the post-processed GLB is unreadable" "$J" "$from"; return 1
  fi
  utc > "$J/DONE"
  if publish "$J" done "$qid" "$J/model.glb" "$J/result.json" "$J/DONE"; then
    rr purge --drive-use-trash=false "$P3DC_QUEUE/$from/$qid"
    echo "$qid posted" >> "$D/done.list"
    rm -f "$D/hold/$qid"
    find "$J" -delete 2>/dev/null
    : > "$D/hb_err"
    log "slot $i: done $qid (post, $where)"
    return 0
  fi
  fail_job "$qid" infra "the result could not be uploaded" "$J" "$from"
  return 1
}

post_loop() {   # post_loop <slot> <kind: local (a split GPU runtime) | post (a CPU runtime)>
  local i=$1 kind=$2 qid J t0 started rc seconds from
  mkdir -p "$D/post$i"
  echo "$kind" > "$D/slot$i.kind"
  while true; do
    slot_state "$i" idle ""
    qid="" from=""
    if [ "$kind" = local ]; then
      qid=$(take_local "$i") && [ -n "$qid" ] && from=claimed
    fi
    if [ -z "$qid" ]; then
      if [ -e "$D/EXIT" ]; then            # local dumps are all taken: leave once the GPU lane has handed off its last one
        [ "$kind" = post ] && break
        [ -e "$D/gpu_lanes_done" ] && [ -z "$(ls "$D"/local/*/.ready 2>/dev/null)" ] && break
        sleep 2; continue
      fi
      if [ "$kind" = post ] || [ "$SHARED_POST" = 1 ]; then
        qid=$(take_post "$i") && from=posting
      fi
    fi
    if [ -z "$qid" ]; then sleep "$P3DC_POLL"; continue; fi
    J="$D/post$i/$qid"
    slot_state "$i" posting "$qid"
    t0=$(date +%s); started=$(utc)
    ( cd "$J" && exec timeout -k 30 "$POST_TIMEOUT" env LD_LIBRARY_PATH="$B:$B/bin:$LD_LIBRARY_PATH" \
        "$POST" --mv "$J/post.dump" "$J/model.glb" ) > "$J/run.log" 2>&1 8>&- 9>&-
    rc=$?
    seconds=$(( $(date +%s) - t0 ))
    log "slot $i: post $qid ($from): exit $rc after $seconds s"
    if [ $rc -eq 124 ] || [ $rc -eq 137 ]; then
      fail_job "$qid" timeout "post-processing timed out after $POST_TIMEOUT s" "$J" "$from"
    elif [ $rc -ne 0 ] || [ ! -s "$J/model.glb" ]; then
      fail_job "$qid" job "post-replay exited $rc: $(tr '\r' '\n' < "$J/run.log" | grep -v '^ *$' | tail -3 | tr '\n' ' ' | cut -c1-400)" "$J" "$from"
    else
      rm -f "$J/post.dump"
      finish_post "$i" "$qid" "$seconds" "$started" "$from" &
    fi
  done
  slot_state "$i" uploading ""
  wait
  slot_state "$i" exited ""
  log "slot $i: exited"
}

# ------------------------------------------------------------------ main
log "worker $P3DC_VM ($P3DC_GPU, role $ROLE) starting: version $VERSION, pid $$"
command -v rclone >/dev/null 2>&1 || (curl -fsS https://rclone.org/install.sh | bash >/dev/null 2>&1)
command -v rclone >/dev/null 2>&1 || log "ERROR rclone could not be installed"
: > "$D/hb_err"; : > "$D/done.list"; : > "$D/gpu.list"; rm -f "$D/hb_top"
phase bootstrap
( while true; do sleep "$P3DC_HEARTBEAT"; SLOTS=$(cat "$D/slots" 2>/dev/null || echo 0); POST_SLOTS=0; beat; done ) 8>&- &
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

GPU_PIDS="" POST_PIDS=""
for i in $(seq 1 "$SLOTS"); do
  slot_loop "$i" &
  GPU_PIDS="$GPU_PIDS $!"
  sleep 2
done
for i in $(seq $((SLOTS + 1)) $((SLOTS + POST_SLOTS))); do
  if [ "$ROLE" = post ]; then post_loop "$i" post & else post_loop "$i" local & fi
  POST_PIDS="$POST_PIDS $!"
  sleep 1
done
[ -n "$GPU_PIDS" ] && wait $GPU_PIDS
: > "$D/gpu_lanes_done"                  # every hand-off is done: the local lane may leave once it has post-processed them
[ -n "$POST_PIDS" ] && wait $POST_PIDS
log "every slot exited (EXIT flag); worker $VERSION leaves"
kill $HB 2>/dev/null
rm -f "$D/worker.pid"
exit 0
