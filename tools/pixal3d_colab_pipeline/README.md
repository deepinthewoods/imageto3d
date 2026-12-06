# Pixal3D on Google Colab (`pixal3d_colab` backend)

The same generator as the local Pixal3D backend (`tools/pixal3d_pipeline/`: pixal3d.cpp `trellis-cli`, multi-view
`raven38/pixal3d-q8_0-v1` Q8_0 weights, the same `args` and seeds), run on Colab GPU runtimes (L4) instead of this PC's
GPU. `DESIGN.md` is the contract (Drive layout, state machine, status file); this file is how to set it up and run it.

Generation, download and the local reduction are three separate stages: a module is uploaded (4 views, ~2 MB), a Colab
worker generates it (~3.5 min on an L4), the manager downloads the GLB (~50 MB) when the connection allows, and only
then does `convert_job.py` reduce it locally as usual. A slow download never keeps a runtime busy.

## Cost and speed (2026-11-26 trial, dwarf_male magic_leather_08 body_armor, seed 42)

| GPU | per module | CU/h | CU/module | notes |
|---|---|---|---|---|
| RX 9070 local | ~265 s | 0 | 0 | |
| L4 (12 vCPU, 52 GB RAM, 22.5 GB VRAM) | 207 s | 2.33 | ~0.13 | GPU stages ~105 s, CPU post ~100 s |
| T4 (2 vCPU, 12 GB RAM) | 494-508 s | 1.24 | ~0.17 | slower than local; don't use |
| A100 / G4 | - | | | eligible, no capacity during the trial |
| H100 | - | | | not eligible on Google AI Pro |

Compute units are prepaid. A runtime costs its rate while it exists, busy or not: starting takes ~100 s (a "no capacity"
answer ~200 s), the bootstrap ~40 s, and an idle worker is stopped after `idle_stop_s` (300 s), so a burst of modules costs
about 0.13 CU each plus ~0.3 CU of start / idle overhead per runtime. `cu_reserve` (50) is never spent below, and at
most `max_instances` (2) runtimes exist at once.

Live end-to-end test through the manager (2026-11-26, one module, private namespace, rclone's shared client id being
rate-limited that afternoon): two "no capacity" answers (~205 s each), then an L4 in 100-180 s; worker launch over ssh
14 s; bootstrap 120 s; trellis-cli 209 s (the worker was busy 347 s with the input download and the result upload);
GLB download 88 s for 53 MB; the idle runtime was stopped after 341 s. 0.65 CU in all, including a second runtime that
was started and stopped at once. Uploading the 4 views took 167 s and single Drive writes 40-60 s while throttled (they
take a few seconds otherwise), which is why an own rclone client id is worth making (step 3).

## Setup (once per PC)

1. **Colab CLI**: `uv tool install google-colab-cli`, then `colab usage` (the first call opens the browser sign-in).
   `colab usage` must print the balance; `colab --logtostderr usage` shows the eligible GPUs.
2. **ssh key** for `colab ssh`: `ssh-keygen -t ed25519 -f ~/.ssh/colab_ed25519 -N ""` (config `ssh_key`).
3. **rclone remote** `gdrive_colab` with scope `drive.file` (it can only see files it created):
   `rclone config create gdrive_colab drive scope=drive.file`, sign in, then `rclone lsf gdrive_colab:` must work.
   The section of that remote (its token) is pushed to every runtime's `/root/.config/rclone/rclone.conf`; nothing else
   of the local rclone config leaves the PC. rclone's shared Google client id is being retired during 2026 and is
   rate-limited (`rateLimitExceeded` now and then; everything retries): make an own client id
   (https://rclone.org/drive/#making-your-own-client-id) and re-auth the remote.
4. **Build cache** in Drive (`pixal3d_colab/cache/pixal3d_build.tgz`): exists since 2026-11-26. To rebuild it (new
   pixal3d.cpp commit or patch): `python tools/pixal3d_colab_pipeline/colab_manager.py build-cache` (a fresh L4 named
   `p3dbuild-1`, ~26 min, ~1 CU; clones `raven38/pixal3d.cpp` at `1f432fd`, applies
   `tools/pixal3d_pipeline/patches/pixal3d_cpp_1f432fd_local.patch`, builds with CUDA archs 75;80;89, uploads the tgz
   and `cache/build_info.json`, stops the runtime).

## Running

Normal operation is through the preview app: Queue setting **Backend** = `pixal3d_colab` and the managed service `colab`
(`colab_manager.py run`). By hand:

```
python -X utf8 -u tools/pixal3d_colab_pipeline/colab_manager.py run            # the daemon (one per checkout)
python tools/pixal3d_colab_pipeline/colab_manager.py status                    # colab_status.json + whether it runs
python tools/pixal3d_colab_pipeline/colab_manager.py stop-instances            # stop every p3dc-* runtime NOW
python tools/pixal3d_colab_pipeline/colab_backend.py status <module out dir>   # one module's colab_state.json
python tools/pixal3d_colab_pipeline/colab_backend.py requeue <module out dir>  # put a failed module back in the queue
```

Stopping the daemon: Ctrl-C / SIGTERM / SIGBREAK, or create `.codex_jobs/_batch/colab_manager.stop` (it leaves at the
next second and removes the file). **A stopped manager stops nothing on Colab**: running workers finish what they
claimed and then idle until a manager is back to stop them, so after stopping the service for good run
`colab_manager.py stop-instances` (or `--stop-on-exit`) and check `colab sessions`.

```
python tools/pixal3d_colab_pipeline/upload_inputs.py [--bwlimit 2M]            # pre-upload every unconverted module's inputs
python tools/pixal3d_colab_pipeline/colab_manager.py download [--bwlimit 500k] # fetch every generated result now, then exit
```

**Inputs are pre-uploaded** (`upload_inputs.py` -> `pixal3d_colab/inputs/<set>__<job_id>__<race>__<module>/`, marker
`inputs.json` last). A submission whose staged files match that marker (same names, same PNG sha256s, same cameras) is
put in the queue by a server-side Drive copy, so nothing but `job.json` and `READY` leaves the PC; otherwise the 4
views (~2 MB) are uploaded from here. A module's `colab_state.json` history says which happened.

**Downloads are off by default** (user, 2026-11-26: results are fetched later). Results wait in Drive
(`queue/done/<qid>/`, module state `generated`) until the Queue setting `colab_downloads` (or config
`download_enabled`) is on, or `colab_manager.py download` is run by hand. Nothing is reduced locally before that.

**Scale**: the Queue setting `colab_max_instances` (1-32; config `max_instances` when absent) caps the runtimes;
`start_parallel` of them are requested at once; `max_cu_per_hour` (80) and `cu_reserve` (50) are the budget guards. 32
L4 are ~75 CU/h and ~9 modules a minute; the whole 350-module backlog is ~45 CU of generation plus start / idle overhead.

What the daemon does each loop (30 s) is in the module docstring and `DESIGN.md`:

- **Submit ahead** (only while the Queue setting `tripo` is `pixal3d_colab`): every unconverted module of a listed,
  owner-agreed staged job with no `studio_submission.json` and no live module lock is staged under the module lock and
  uploaded. Modules `convert_job.py --backend pixal3d_colab` submits itself are handled the same from then on.
- **Sync**: `colab_state.json` of each module follows the Drive queue (`staged` -> `queued` -> `generating` ->
  `generated` -> `downloading` -> `downloaded`, or `failed`).
- **Scaling**: enough runtimes for `ceil((pending + claimed) / backlog_per_instance)` worker SLOTS (a runtime counts
  with the slots its heartbeat lists, before that its GPU's `expected_slots`), at most `max_instances`; `start_parallel`
  starts at once. GPU types are asked for in the order of `gpus` (L4, A100, G4, T4): a "no capacity" or "too many
  assignments" (412) answer, or a failed start, stops requests for THAT type for `capacity_backoff_s` and the next type
  is tried (the runtimes that exist are kept); a type with nothing running yet gets `start_parallel_per_gpu` (1)
  requests at a time, one that runs up to as many as it has running. An idle worker is stopped after `idle_stop_s`, a
  silent one after `dead_after_s` (its claimed modules go back to pending once, then fail). Only sessions named
  `p3dc-*` are ever listed, started or stopped.
- **Downloads** (only while enabled): oldest first, `download_parallel` at a time, optional `bwlimit` (rclone syntax, e.g. `"500k"`) and
  `download_window` (`"01:00-07:00"` local time). sha256 against the worker's `result.json`, then the same 180 degree turn
  as the local backend, `glb_pixal3d.glb`, record `exported`; the Drive copy is removed only after that.
- **Status**: `.codex_jobs/_batch/colab_status.json` (instances, backlog, downloads, balance) and `colab_events.log`.
- **Worker upgrade**: a runtime whose heartbeat reports another `version` than the current `remote/worker_slots.sh`
  (+ slot setting) gets the new worker pushed with `remote/upgrade.sh` (again after `upgrade_retry_s` if it still
  reports the old one). `colab_manager.py upgrade-workers [--force]` does it by hand.

**Worker slots and GPU types (2026-11-26).** `remote/worker_slots.sh` runs N independent claim -> fetch -> generate ->
upload loops on one runtime (one L4 job used the GPU <50 % of the time and 6.4 of 23 GB VRAM). N = `P3DC_SLOTS`: the
GPU profile's `worker_slots`, else config `worker_slots`; `auto` = min((VRAM - `slot_headroom_mb`) / `slot_vram_mb`,
CPUs / 2, RAM GB / 4, `max_worker_slots`) decided on the runtime (L4 3, A100 40 GB 5, T4 forced 1). A generation starts
only while `nvidia-smi` shows >= `min_free_vram_mb` free (starts are serialised, `gpu_settle_s` apart); each slot
claims and fetches its next job while generating and uploads its result in the background. The heartbeat keeps the
one-job fields (`state`, `qid` = the first busy slot's, `jobs_done` = total) and adds `version`, `qids` (every job held),
`vram_mb` and `slots: [{slot, state, qid, since}]`. Handover (`upgrade.sh`): a slot worker gets an `EXIT` flag, stops
claiming, finishes and uploads what it holds and exits; the one-job `worker.sh` is frozen and killed only while idle and
outside a claim; then the new worker starts. `gpu_profiles.<GPU>.cu_per_hour` prices each runtime in the
`max_cu_per_hour` guard (a type without one counts as `unknown_cu_per_hour` until the first allocation measures it from
the `colab usage` rate: event `RATE`, kept in `colab_manager_state.json`). `colab_status.json` adds `gpus`,
`gpu_backoff` {gpu: until}, `gpu_stats` {gpu: modules, busy_s, seconds_per_module, cu_per_hour, cu_per_module} and per
instance `gpu`, `cu_per_hour`, `version`, `qids`, `slots`, `vram_mb`, `upgrading`; `capacity_backoff_until` is only set
while EVERY type is backing off. **A manager older than the slot worker must not run alongside slot workers** (it only
knows the single `qid` and would requeue the other slots' claims after `dead_after_s`).

Gating: `CONVERT_HOLD` and the manual pauses (Queue modes **Pause conversions** / **Pause all**, a manual `PAUSE` file)
stop submissions, uploads, runtime starts and downloads, and a marker in Drive (`queue/pending/_PAUSE`) makes the
workers claim nothing new (they finish the module they are on; idle ones are stopped after `idle_stop_s`). The automatic
user-active pause does NOT stop Colab work: it does not load this PC's GPU. The local reduction keeps all its gates.

## convert_job contract (`colab_backend.py`)

- `submit <views_dir> <out_dir> [--seed-offset N] [--no-upload]`: stages `pixal3d_input/` (the local backend's
  staging), writes `studio_submission.json` (`backend: pixal3d_colab`, `status: submitted`, `qid`, seed) and
  `colab_state.json` (`staged`), registers the module in `.codex_jobs/_batch/colab_jobs/<qid>.json`, then tries the
  upload (`queued`). An upload failure is not an error (the manager retries). Exit 0; exit 1 for bad inputs or an
  existing record.
- `collect <out_dir>`: **0** = `downloaded` (`glb_pixal3d.glb` exists, the record says `exported`), **5** = not ready
  yet (`staged|queued|generating|generated|downloading`; never a failure), **1** = failed (the message is the error) or
  not this backend's record. It never waits and never talks to Drive or Colab.
- A broken mesh is regenerated like the local backend: move the module folder aside, `submit --seed-offset 1` (a new
  `qid` ending `__s43`), and the module waits again.

## Files

| file | what |
|---|---|
| `config.json` | everything tunable (remote, GPU, limits, timeouts, generator `args` = the local backend's) |
| `colab_backend.py` | submit / collect / status / requeue |
| `colab_manager.py` | run / status / stop-instances / build-cache |
| `upload_inputs.py` | pre-uploads the inputs of every unconverted module of the convert list |
| `colab_transport.py` | the only place that runs `rclone` and `colab` (timeouts on every call; faked in the tests) |
| `remote/worker_split.sh` | the worker on a runtime (installed there as worker_slots.sh): GPU lane, local post lane, CPU-runtime post slots (GPU/CPU split), heartbeat |
| `remote/worker_slots.sh` | the slot worker before the split (kept for managers started before it) |
| `compare_glb.py` | compares two GLBs (counts, bbox, surface distance, texture colour): the split's equivalence check |
| `remote/upgrade.sh` | hands a running runtime over to a newer worker (no job lost or claimed twice) |
| `remote/worker.sh` | the first one-job worker (kept for reference and the handover test) |
| `sim/sim_worker.py` | runs the real remote scripts on WSL / Linux against a fake Drive, GPU and trellis-cli (used by the tests) |
| `remote/build.sh` | the build-cache build |
| `reduce_backend.py`, `reduce_manager.py`, `reduce_code.py`, `reduce_runner.py`, `remote/reduce_worker.py`, `reduce_config.json` | the conversion processing stage on Colab CPU runtimes (Queue setting `reduce_location` = `colab_cpu`): see `REDUCE.md` |
| `layers_task.py`, `layers_backend.py`, `layers_manager.py`, `layers_code.py`, `layers_runner.py`, `remote/layers_worker.py`, `layers_config.json` | the app's layer builds on Colab CPU runtimes (Queue setting `layer_location` = `colab` / `auto`; runtimes `l3dc-*`, Drive `pixal3d_colab/layers/`, a third manager thread of `colab_manager.py run`, `--no-layers` keeps it out): **`tools/layers/COLAB.md`**; tests `test_colab_layers.py` |
| `test_colab_pipeline.py` | offline tests (`python -m pytest tools/pixal3d_colab_pipeline/test_colab_pipeline.py`) |

`config.json` keys worth knowing: `gpus`, `gpu_profiles` (`cu_per_hour`, `worker_slots`, `expected_slots` per GPU),
`start_parallel_per_gpu`, `unknown_cu_per_hour`, `worker_slots`, `slot_vram_mb`, `slot_headroom_mb`, `max_worker_slots`,
`min_free_vram_mb`, `gpu_settle_s`, `prefetch`, `upgrade_retry_s`, `max_instances`, `start_parallel`, `max_cu_per_hour`, `gpu_cu_per_hour`,
`download_enabled`, `upload_parallel`, `backlog_per_instance`, `idle_stop_s`, `dead_after_s`,
`capacity_backoff_s`, `cu_reserve`, `job_timeout_s`, `download_parallel`, `bwlimit`, `download_window`,
`download_retries` (wrong sha256 only; connection errors retry for ever), `min_free_gb` (downloads wait below it), `staged_retry_s` (how long a module staged by a
`convert_job` is left to its own upload), `max_requeues`, `submit_per_loop`, `namespace` (a private queue
`<remote_root>/ns/<name>` for tests).

## On the runtime

`/content/p3dc/` holds `worker_slots.sh`, `worker.env`, `worker.log`, `worker.pid`, `worker.version`, `upgrade.log` (and
`job<slot>/<qid>/run.log` of the modules in work);
the build is in `/content/pixal3d/build`, the weights in `/content/pixal3d/models/pixal3d-q8_0-v1`. To look:
`colab ssh -s p3dc-1 -i ~/.ssh/colab_ed25519 -- tail -n 30 /content/p3dc/worker.log`. Never use `colab exec`,
`colab upload` or `colab download` for this (see `DESIGN.md` "Lessons").

## Trying it without touching the real queue

`colab_manager.py --root <scratch folder> --namespace <name> run --max-instances 1 --no-submit-ahead --exit-when-done
--stop-on-exit` runs a manager with its own registry, lock and status under `<scratch>/.codex_jobs/_batch` and its own
queue in Drive (`pixal3d_colab/ns/<name>/`); submit a module into it by calling `colab_backend.submit(views, out,
config=dict(load_config(), namespace=<name>), root=<scratch>)`. The build cache is shared.

## Keepalive and the GPU/CPU split (2026-11-26)

- Colab reclaims a runtime whose Jupyter kernel is idle (~21 min). The manager keeps a cell running in every runtime's
  kernel (`colab exec`, event `KEEPALIVE`); the heartbeat's `kernel` field shows it (`busy`). See DESIGN.md "Runtime
  reclaim". Claims of a runtime that ended are requeued up to `max_gone_requeues` (5) times.
- `post_split: true` (config) splits every GPU runtime into a GPU lane (generation, 1 at a time, 2 on >= 40 GB) and a local
  CPU lane that post-processes its own dumps from the VM disk (vCPU - 1 slots). A dump spills to `queue/post/` only past the
  local backlog (`local_queue_max`, 1) or on a runtime without local post slots (T4); cheap CPU runtimes (`cpu_types`, CPU-HM
  0.26 CU/h, 7 post slots, own cap `max_cpu_instances`) start only for that overflow.
  Needs `build_cache` = a split build (`build-cache --kind gpu --runtime CPU-HM --cache pixal3d_build_split.tgz`) and
  `post_cache` (`build-cache --kind cpu`). Status: `post_backlog`, instances with `kind: cpu`. DESIGN.md "GPU/CPU split" has
  the equivalence check (`compare_glb.py`) and the numbers.

