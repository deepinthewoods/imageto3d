# Pixal3D on Google Colab (`pixal3d_colab` backend) — design contract

Status: being built 2026-11-26 (user request). The same Pixal3D generator as the local backend
(`tools/pixal3d_pipeline/`, pixal3d.cpp `trellis-cli`, multi-view `raven38/pixal3d-q8_0-v1` Q8_0 weights, same args and
seeds), run on Colab GPU runtimes (L4 by default) driven by the official Colab CLI (`colab`, Windows install via
`uv tool install google-colab-cli`). Files move through Google Drive (rclone remote `gdrive_colab`, scope `drive.file`).
Generation, download and the local reduction are separate stages so the PC's slow connection never idles a runtime.

## Measured (2026-11-26 trial, dwarf_male magic_leather_08 body_armor, seed 42)

| GPU | per module | CU/h | CU/module | notes |
|---|---|---|---|---|
| RX 9070 local | ~265 s | 0 | 0 | |
| L4 (12 vCPU, 52 GB RAM, 22.5 GB VRAM) | 207 s | 2.33 | ~0.13 | GPU stages ~105 s, CPU post ~100 s |
| T4 (2 vCPU, 12 GB RAM) | 494-508 s | 1.24 | ~0.17 | slower than local; don't use |
| A100 / G4 | — | | | eligible, no capacity during the trial |
| H100 | — | | | not eligible on Google AI Pro |

Runtime start ~100 s (a "no capacity" answer takes ~200 s), bootstrap ~40 s (cached binary from Drive + weights from
Hugging Face, 7.6 GB in ~24 s). Peak host RAM of a run ~2 GB. GLB ~48-53 MB. Upload of the 4 views ~2 MB.

## Lessons that shape the design

- `colab exec` keeps a websocket to the kernel; on a flaky connection it dies ("Connection was lost") and the kernel
  runs one cell at a time, so a status check queues behind a long cell. **Never run long work through `colab exec`.**
  Use `colab ssh -s <name> -i ~/.ssh/colab_ed25519 -- <cmd>` (one-shot, exits with the command's status, ~6 s) and run
  long work detached on the VM (`nohup ... &`), polling small status files.
- `colab upload/download` (Jupyter contents API) fails on this connection even for small files. **All files go through
  Drive**; small text (rclone config, scripts) goes over `colab ssh` stdin.
- Colab reclaims idle runtimes; allocation can fail with `Service Unavailable` (capacity) or "not eligible" (H100).
- The PC's connection is slow (phone tether / NHS Wi-Fi, ~7 Mbit/s): downloads are a separate, bandwidth-limited stage.

## Build cache

`gdrive_colab:pixal3d_colab/cache/pixal3d_build.tgz` = `trellis-cli` + shared libs, built from
`https://github.com/raven38/pixal3d.cpp` commit `1f432fd` + `tools/pixal3d_pipeline/patches/pixal3d_cpp_1f432fd_local.patch`
(reproduces the local WSL build sources exactly: GPU-resident NAF conditioning etc.), `-DGGML_CUDA=ON
-DCMAKE_CUDA_ARCHITECTURES="75;80;89"` (T4/A100/L4; newer GPUs JIT from PTX). Building takes ~26 min on an L4.
`cache/build_info.json` records commit, patch sha256, archs, nvcc version, date. Weights are NOT taken from Drive by
default (Hugging Face is faster); `cache/weights/` is an optional mirror.

## Drive layout (`gdrive_colab:pixal3d_colab/`)

```
cache/pixal3d_build.tgz, cache/build_info.json
queue/pending/<qid>/   input/{front,front_three_quarter,back,back_three_quarter}.png  input/transforms.json  job.json  READY
queue/claimed/<qid>/   (whole folder moved here by the worker that claims it) + claim.json {vm, gpu, at}
queue/done/<qid>/      model.glb  result.json  DONE
queue/failed/<qid>/    error.json  run.log
workers/<vm>.json      heartbeat {vm, gpu, state: bootstrap|idle|busy|stopping, qid, since, at, jobs_done, last_error}
```

- `qid` = `<set>__<job_id>__<race>__<module>__s<seed>`, characters outside `[A-Za-z0-9_.-]` replaced by `_`.
- Writers write the marker file (`READY`, `DONE`) LAST; readers ignore folders without it.
- `job.json`: `{qid, seed, args, views:[...], created_at, local_out (informational)}`.
- `result.json`: `{qid, vm, gpu, seed, sha256, bytes, faces, seconds, started_at, finished_at, log_tail}`.
  The GLB in `done/` is the RAW trellis-cli output (not yet rotated); rotation happens locally with
  `pixal3d_backend.rotate_y180` so both pixal3d backends share one code path.

## Local module state (`<module out>/colab_state.json`)

`models/<set>/<job_id>/<race>/<module>/colab_state.json`:
`{qid, state, seed, updated_at, history:[{state, at, note}], error}` with `state` one of

`staged` (inputs staged locally, upload pending) → `queued` (in `queue/pending`) → `generating` (claimed by a worker) →
`generated` (in `queue/done`, waiting for download) → `downloading` → `downloaded` (`glb_pixal3d.glb` written, rotated,
sha verified, record `status: exported`) ; or `failed` (remote error; `error` filled).

`studio_submission.json` is the usual record: `{backend: "pixal3d_colab", status: "submitted"|"exported", qid, seed,
views, cameras, args, exports.GLB {path, bytes, sha256}, generation {vm, gpu, seconds, faces, downloaded_at}}`.
The output names match the local pixal3d backend: `pixal3d_input/`, `glb_pixal3d.glb`, then convert_job hard-links
`source.glb` and reduces.

## Components

1. `tools/pixal3d_colab_pipeline/colab_backend.py` (convert_job-facing CLI, like `pixal3d_backend.py`):
   - `submit <views_dir> <out_dir> [--seed-offset N]` — stage inputs (`pixal3d_backend.stage`), write the record
     (`status: submitted`) and `colab_state.json` (`staged`), then try the upload (→ `queued`). An upload failure is
     not an error: the manager retries `staged` modules. Exit 0.
   - `collect <out_dir>` — exit 0 if `downloaded` (idempotent; ensures the record says `exported`); exit **5**
     (NOT_READY) for `staged|queued|generating|generated|downloading`; exit 1 for `failed` (message = error).
   - `status <out_dir>` — print the state JSON.
2. `tools/pixal3d_colab_pipeline/colab_manager.py run` — the daemon the app runs as service `colab`. Each loop
   (~30 s; never blocks the loop on one slow transfer for long):
   a. **Submit ahead** (only while the Queue setting `tripo` is `pixal3d_colab`): for listed, owner-agreed, eligible
      staged jobs (reuse `convert_list` / `convert_queue` predicates), every unconverted module with no
      `studio_submission.json` and no live module lock gets `colab_backend submit` (under the module lock, record
      written atomically). Retry uploads of `staged` modules.
   b. **Remote state sync**: list `queue/{pending,claimed,done,failed}` and `workers/`; update local
      `colab_state.json` (`queued`→`generating`→`generated`/`failed`).
   c. **Scaling**: backlog = pending + claimed. Desired instances = `min(max_instances, ceil(backlog /
      backlog_per_instance))`; start one more L4 when below and `balance - cu_reserve > 0` (balance from `colab
      usage`); capacity failures back off (`capacity_backoff_s`). Instance start: `colab new -s p3dc-<n> --gpu L4`,
      push `~/.config/rclone/rclone.conf` (only the `[gdrive_colab]` section) and `worker.sh` over `colab ssh` stdin,
      start it detached. Stop (`colab stop -s`) an instance whose heartbeat is `idle` for `idle_stop_s`, or whose
      heartbeat is stale for `dead_after_s` (then move its `claimed/<qid>` back to `pending/`). Only sessions named
      `p3dc-*` are managed; others (manual tests) are never touched.
   d. **Download stage** (independent of generation): oldest `queue/done/<qid>` first, `download_parallel` at a time,
      rclone `--bwlimit` from config, optional `download_window` ("HH:MM-HH:MM" local time or null = always). Download
      to `<out>/glb_pixal3d_raw.glb.partial`, verify sha256 against `result.json`, rotate (`pixal3d_backend`), write
      `glb_pixal3d.glb`, update the record (`exported`, `exports.GLB`) and state `downloaded`, then delete the remote
      `done/<qid>`. A `qid` with no local module (deleted job) is left in Drive and reported.
   e. **Failures**: `queue/failed/<qid>` → state `failed`; requeue once automatically for infrastructure errors
      (worker died), otherwise leave for convert_job (exit 1 → normal `.fails` accounting).
   f. Writes `.codex_jobs/_batch/colab_status.json` (instances, backlog counts, downloads waiting/active, balance,
      rate, last events, mode) and appends `colab_events.log` (one line per event, like `convert_events.log`).
   - `colab_manager.py status` prints that JSON; `colab_manager.py stop-instances` stops every `p3dc-*` session;
     `colab_manager.py build-cache` (re)builds the Drive build cache on a fresh L4 (detached, polled).
3. `tools/pixal3d_colab_pipeline/remote/worker.sh` (VM side, detached): bootstrap (rclone, build cache, weights,
   verify `trellis-cli --help`), then loop: claim the oldest `pending/<qid>` with `READY` by a server-side
   `rclone moveto` to `claimed/<qid>` and confirm with `claim.json`; copy inputs; run trellis-cli with the job's args
   and seed (`LD_LIBRARY_PATH=<build>:$LD_LIBRARY_PATH`, keep Colab's own path for `libcuda`); upload `model.glb` +
   `result.json` to `done/<qid>`, `DONE` last; remove `claimed/<qid>`; errors → `failed/<qid>`. Heartbeat every 30 s.
   Never exits on its own (the manager stops the runtime); job timeout from config.
4. convert_job / convert_queue: backend `pixal3d_colab` routed explicitly (never the Studio fall-through);
   collect exit 5 = module waiting (release its module lock, continue other modules, job exits **5** = WAITING,
   never counted as a failure); convert_queue `--backend pixal3d_colab` only takes jobs that have at least one module
   in state `downloaded` and not yet reduced (or modules that still need a submission when the manager is off).
   The pixal3d regenerate loop (broken mesh → next seed) resubmits with `--seed-offset` and leaves the module waiting.
5. App: Queue setting `tripo` gains `pixal3d_colab` (worker flags `--backend pixal3d_colab`); a 4th managed service
   `colab` (`colab_manager.py run`); a Queue-tab Colab section (instances, backlog, downloads, CU balance/rate, Stop
   instances); per-module labels `colab: queued / generating / generated, waiting for download / downloading`; run
   estimate prices Colab modules in compute units (~0.13 CU per module on L4).

## `colab_status.json` (written by the manager every loop; read by the app)

```json
{"updated_at": "ISO", "pid": 123, "mode": "active|idle|paused|off", "paused_reason": null,
 "balance": 594.2, "rate_hourly": 2.33, "cu_reserve": 50,
 "instances": [{"name": "p3dc-1", "gpu": "L4", "state": "bootstrap|idle|busy|stopping|dead",
                "qid": "…", "since": "ISO", "heartbeat_at": "ISO", "jobs_done": 3}],
 "backlog": {"staged": 0, "queued": 4, "generating": 1, "generated": 2, "downloading": 1, "failed": 0},
 "downloads": {"active": [{"qid": "…", "bytes": 0, "total": 53000000}], "window": null, "bwlimit": null},
 "capacity_backoff_until": null, "events": [{"at": "ISO", "event": "START|STOP|SUBMIT|DOWNLOADED|FAILED|…", "detail": "…"}]}
```

The app's per-module labels come from each module's `colab_state.json` (not from this file).

## Gating (decision 2026-11-26, revisit with the user)

Colab generation does not load this PC's GPU. Submission, Colab generation and downloads honour `CONVERT_HOLD` and
the manual Queue modes **Pause conversions** / **Pause all**, but NOT the automatic user-active pause. The local
reduction (convert worker) keeps every existing gate unchanged.

## Safety

- Compute units are prepaid. `cu_reserve` (config) is never spent below; `max_instances` caps concurrency.
- Only `p3dc-*` sessions are started/stopped by the manager.
- The rclone config pushed to runtimes holds only the `drive.file`-scoped `gdrive_colab` token.
- The shared rclone client id is being retired during 2026 — create an own client id before then
  (https://rclone.org/drive/#making-your-own-client-id) and re-auth `gdrive_colab`.

## As built (2026-11-26) — additions to the contract above

Nothing above changed meaning; these are the details the implementation added (see `README.md` for operation).

- **Module registry**: `colab_backend.py submit` also writes `.codex_jobs/_batch/colab_jobs/<qid>.json`
  (`{qid, out_dir, seed, registered_at}`); the manager finds the modules in flight there (no scan of `models/`) and
  removes the file once the module is `downloaded` and its `queue/done/<qid>` is deleted. A registration whose module
  folder no longer holds that submission is dropped (the Drive folder is left and listed under `orphans`).
- **`colab_state.json`** also carries `requeues` (automatic requeues so far) and, for a failure, `failed_on` (the vm).
- **`queue/failed/<qid>/error.json`** = `{qid, vm, gpu, kind, error, at, log_tail}` with `kind` `job` (trellis-cli
  failed), `timeout` or `infra` (inputs / result transfer failed); it is uploaded LAST (the failure marker, like
  `DONE`). `infra` is requeued once (`max_requeues`); the others make the module `failed`.
- **Dead / lost claims**: a `claimed/<qid>` whose worker is gone (not in `colab sessions` for 2 syncs), never wrote
  `claim.json`, or whose live worker is not working on it for `dead_after_s`, goes back to `pending/` (claim.json
  removed first) once; the second time it is moved to `failed/` and the module fails. A queued module that vanished
  from Drive for 3 syncs is uploaded again from its local `pixal3d_input/`.
- **Pause marker**: while `CONVERT_HOLD` or a manual pause is in force the manager keeps `queue/pending/_PAUSE`;
  workers then claim nothing new (running generations finish; idle workers are stopped after `idle_stop_s` even with
  work pending). Manual pauses are read with `tools/preview/v2/modes.py manual_pause` (the pause modes, a PAUSE file
  that is not provably the supervisor's mirror, a supervisor pause that is not the idle rule); an unreadable mode file
  pauses.
- **Scaling and the Queue setting**: only submit-ahead depends on the setting `tripo` = `pixal3d_colab`. Modules
  already in the queue are generated and downloaded whatever the setting says (their records are this backend's).
  Without a readable balance (`colab usage` fails) nothing is started.
- **Worker bootstrap failure**: after 3 tries the worker writes heartbeat state `stopping` with `last_error`; the
  manager stops the runtime and applies `capacity_backoff_s`. A worker's name is not reused while its claim or
  heartbeat file still exists.
- **`colab ssh`** is always `colab ssh -s <name> -i <key> -- bash -s` with the script on stdin (files travel base64 in
  heredocs inside that script), so no argument-quoting layer is involved and the rclone token never appears on a
  command line.
- **`colab_status.json`** additionally has `setting`, `orphans`, `max_instances`, `downloads.waiting` and per
  instance `last_error`. `mode`: `paused` (gated) | `active` (modules in flight, instances or downloads) | `idle`
  (setting on, nothing to do) | `off` (setting not `pixal3d_colab`, nothing in flight).
- **Manager files**: single-instance lock `.codex_jobs/_batch/colab_manager.lock` (pid text + OS byte lock at offset
  1<<20, the supervisor's convention, so `services._lock_held` can probe it); graceful stop by signal or by creating
  `.codex_jobs/_batch/colab_manager.stop`; `colab_manager_state.json` keeps the capacity backoff and the instances it
  started across restarts. A stopping manager stops no runtime (use `stop-instances` / `--stop-on-exit`).
- **Extra commands / options**: `colab_backend.py requeue <out_dir>` (failed module back in the queue, same seed),
  `submit --no-upload`; `colab_manager.py --root DIR --namespace NAME run [--max-instances N] [--no-submit-ahead]
  [--exit-when-done] [--stop-on-exit] [--once]` (a private registry and a private Drive queue `ns/<NAME>/` for tests).
  `build-cache` uses a session named `p3dbuild-1` (not `p3dc-*`, so a running manager leaves it alone).
- **Downloads** wait while less than `min_free_gb` is free. A transfer error (connection, disk) is retried at every
  loop for as long as it takes and never fails the module; a download whose sha256 is wrong `download_retries` times
  makes the module `failed`.
- **`colab ssh` needs Windows' own OpenSSH**: the transport puts `%SystemRoot%\System32\OpenSSH` first on PATH and
  drops `SHELL` for every `colab` call (Git's ssh runs the ProxyCommand through bash and loses the backslashes of the
  Windows path: "exec: C:Users...python.exe: not found", seen in the live test).
- **Deletes skip the Drive trash** (`--drive-use-trash=false` for the manager's and the workers' purge / deletefile):
  a downloaded GLB's Drive copy is gone for good, instead of sitting in the trash for 30 days against the quota.

## Contract additions (user, 2026-11-26, later the same day)

- **Pre-uploaded inputs.** `upload_inputs.py` puts every unconverted module's inputs in
  `gdrive_colab:pixal3d_colab/inputs/<key>/{<view>.png..., transforms.json, inputs.json}` with `key` =
  `<set>__<job_id>__<race>__<module>` (the qid without `__s<seed>`; `colab_backend.key_for`), `inputs.json` =
  `{key, job, stage, race, module, files: {name: {bytes, sha256}}, transforms_source, uploaded_at}` uploaded LAST; local
  staging in `.codex_jobs/_batch/colab_inputs/<key>/`. `colab_backend` (submit, and the manager's uploads) first reads
  `inputs/<key>/inputs.json`: when it lists exactly the staged file names, every PNG has the same sha256 and the cameras are
  the same (transforms.json by sha256, else by parsed content: the two writers format the JSON differently), the inputs
  reach `queue/pending/<qid>/input` by a SERVER-SIDE Drive copy (`rclone copy` within the remote) and only `job.json` and
  `READY` are written from the PC. Missing, incomplete, different or unreadable = upload from the PC as before. The state
  note says which (`server-side copy of inputs/<key>` / `uploaded from this PC`). The pre-upload is never modified or
  deleted by the queue, and serves every seed of the module.
- **Downloads are deferred by default.** `download_enabled` (config, default `false`), overridden by the Queue setting
  `colab_downloads` (bool) in `.codex_jobs/_app/settings.json`, read every loop. While off, the download stage does
  nothing: results stay in `queue/done/` and modules stay `generated` (`collect` = 5). `colab_status.json`
  `downloads.enabled` says which. `colab_manager.py download [--bwlimit 500k]` downloads everything that is generated,
  whatever the setting says, then exits (its own lock `colab_download.lock`; refuses while a running manager has
  downloads on; respects `bwlimit`, the window, the gate and `min_free_gb`; starts and stops no runtime).
- **Scale.** `max_instances` = the Queue setting `colab_max_instances` (int, 1-32) when present, else config; read every
  loop, capped at 32. Up to `start_parallel` (4) `colab new` run at once. An HTTP 412 / "too many assignments" answer
  (event `LIMIT`) is handled like "no capacity" (`CAPACITY`): nothing more is requested for `capacity_backoff_s`, the
  runtimes that exist are kept. `max_cu_per_hour` (80): no start when `max(Colab's reported rate, gpu_cu_per_hour x live)
  + gpu_cu_per_hour x starting` would exceed it (`gpu_cu_per_hour` 2.33 for the L4); `cu_reserve` is unchanged.
  `colab_status.json` has `max_instances` (the effective value) and `max_cu_per_hour`. Heartbeat files are read in
  parallel and only when their modification time changed; a worker claims a random one of the 8 oldest pending modules
  (32 workers going for the single oldest would nearly all lose the claim).
- **Resubmission by convert_job** (broken mesh): the module folder is moved aside and `submit <views> <out> --seed-offset
  N` runs on the missing / empty out dir: a fresh record and state with the qid `...__s<seed+N>`. `collect` on a `failed`
  module exits 1 and prints the worker's error text.

## Worker slots, live upgrade and GPU fallbacks (2026-11-26, evening)

Measured on the first L4 worker: the GPU was >50 % busy in 27 of 120 samples over 240 s, peak VRAM 6.4 of 23 GB, ~70 s
with 0 MiB between jobs (claim + input copy + result upload were serial). And Colab's "precondition failed" LIMIT is
per GPU TYPE: with an L4 running, an A100 was READY in 32 s (~8.16 CU/h) and a T4 in 5 s (1.24 CU/h); G4 answered
Service Unavailable.

- **Slots** (`remote/worker_slots.sh`, replaces `worker.sh` for new runtimes): N independent claim -> generate ->
  upload loops (work dirs `job<slot>/<qid>/`, the random-of-8-oldest claim, claim.json now `{vm, gpu, slot, at}`), one
  heartbeat for all. N from `P3DC_SLOTS` (int, or `auto` from the runtime's VRAM / CPUs / RAM; see README). VRAM guard:
  no new trellis-cli while `nvidia-smi` reports < `min_free_vram_mb` free. I/O overlaps: the next job is claimed and
  fetched while one generates, results upload in the background. Heartbeat: the one-job fields unchanged (`state`
  bootstrap|idle|busy|stopping, `qid` = first busy slot's, `since`, `at`, `jobs_done` = total, `last_error`) plus
  `version` (sha256[:12] of the script + `-s<P3DC_SLOTS>`), `qids`, `vram_mb`, `slots`. The manager treats every qid
  in `qids` as held (no requeue). `result.json` adds `slot`.
- **Live upgrade**: when a heartbeat reports another `version` (or none: the one-job worker), the manager pushes the new
  worker + `upgrade.sh` to `/content/p3dc/new/` (`colab_manager.py upgrade-workers [--force]` by hand). `upgrade.sh`
  (one at a time, `upgrade.lock`): a slot worker gets `/content/p3dc/EXIT`, stops claiming, finishes and uploads what it
  holds (a prefetched job included) and exits; a one-job worker is SIGSTOPped while idle and killed only when it is not
  inside a claim; then the new worker starts (`worker.lock` keeps it single). Pushed again only after
  `upgrade_retry_s`. Proven by `sim/sim_worker.py` (handover + legacy scenarios).
- **GPU types**: config `gpus` (order of preference) and `gpu_profiles.<GPU>` {`cu_per_hour`, `worker_slots`,
  `expected_slots`}. Refusals (capacity, LIMIT, failed start, a worker that gave up) back off THAT type only
  (`colab_manager_state.json` `gpu_backoff`; an old `capacity_backoff_until` is read as the L4's). The next type is asked
  for only while the earlier ones back off or would break the hourly budget. `max_cu_per_hour` sums each runtime at its
  type's rate; an unknown rate counts as `unknown_cu_per_hour` until the first allocation of that type measures it
  (Colab's usage rate before / after, only while no other start runs; event `RATE`). Session names stay `p3dc-<n>`;
  `colab_manager_state.json` `instances.<name>.gpu` records the type.
- **Status additions**: `gpus`, `gpu_backoff`, `gpu_stats` (per GPU: modules and busy seconds from successive heartbeats
  of the same worker version -> `seconds_per_module` effective, `cu_per_module`), instance `gpu`, `cu_per_hour`,
  `version`, `qids`, `slots`, `vram_mb`, `upgrading`, top-level `worker_version`, `worker_slots` (the primary GPU's
  setting, may be `"auto"`). `capacity_backoff_until` = only when EVERY type backs off.

## Runtime reclaim and the keepalive cell (2026-11-26, night)

Every runtime the manager started ended ~21-22 min after its allocation (L4 22 / 21.5 min, T4 21 / 22 min, A100 21 min), its
claims requeued as "worker gone". Cause: the Colab CLI's own docs: "Sessions stay alive as long as the kernel is active". The
workers run detached over `colab ssh`; `colab new` starts no Jupyter kernel at all, so the backend saw an idle runtime. Fix:
`colab exec -s <name> --timeout 20` with a cell that loops for ever and prints once a minute (`KEEPALIVE` in
colab_manager.py), AND Colab's tunnel keep-alive: with the cell alone runtimes still ended 44-47 min after allocation (T4
p3dc-1, L4 p3dc-3), so every `keepalive_ping_s` (240) the manager sends `GET <colab>/tun/m/<endpoint>/keep-alive/` (header
`X-Colab-Tunnel: Google`) for each runtime, as Colab's own clients do (`colab_keepalive.py`, run with the CLI's own python for
its login and the sessions' endpoints; it answers 200 for a live endpoint, 404 for an unknown one, 401 for a wrong path;
event PING-FAILED, status `ping` / `pinged_at`). `build-cache` pings its session too. The CLI gives up after 20 s of silence and only closes its websocket; the kernel keeps executing
(`/api/kernels` on the VM: `execution_state: busy`, `last_activity` advancing, `connections: 0`). Verified: p3dc-3 (L4) lived
past its 21-min mark with the cell (it ended at 47 min for another reason, unknown, possibly capacity preemption; the
T4 / A100 with the cell lived on). The manager sends the cell right after a worker launch and to any live runtime without
one; the worker's heartbeat reports `kernel` (busy | idle | none, from localhost:8080/api/kernels) and the cell is sent again
when a later heartbeat says the kernel is not busy. A `colab exec` that times out means a cell is already running (the CLI's
setup cell waits behind it) and counts as started. `build-cache` sends the cell too. Claims of a runtime whose session ended
are requeued on their own budget (`gone_requeues`, `max_gone_requeues` 5), separate from `requeues` (`max_requeues` 1) for
a worker that misbehaved.

**Superseded in part (2026-11-26 23:00-23:40):** the busy cell and the tunnel pings do NOT keep a GPU runtime alive. A GPU
runtime ends ~22 min after the last NEW client connection to it (a `colab ssh` session or a `colab exec`), whatever its
kernel and pings do. Every GPU death of 2026-11-26 matched "last manager ssh/exec + 22-24 min" (launches, upgrades and keepalive
execs counted; the runtimes the manager kept upgrading lived ~50 min). Control: L4 p3dc-1 got its cell at 22:36:52, was
pinged ok every 4 min, kernel busy with `last_activity` advancing, and ended 22:58:50 (+22.0 min). Test: L4 p3dc-2 (last touch
22:59:31) got one `colab ssh -- uptime` at 23:18:13 and lived past its 23:21 deadline. Fix (colab_manager.py `touches`): every
`touch_interval_s` (600) a short `colab ssh -- true` to every managed runtime (launches, upgrades and keepalive execs count
as touches; status `touched_at` / `touch_ok`, event TOUCH on the first success per manager run, TOUCH-FAILED retried after
1 min). The cell and pings stay (harmless). A restarted manager adopts a runtime whose heartbeat says the kernel is busy
without a second cell (`keepalive_adopt_wait_s`).

## Account limits (measured 2026-11-26 22:10 - 2026-11-27 06:15, Google AI Pro)

Sources: colab_events.log, the Colab CLI's session history (`~/.config/colab-cli/history/*.jsonl`) and a 30-s
`colab sessions` poll. Test runtimes were named `p3dexp-*`; all are gone.

- **One runtime per GPU type.** A second L4 next to the batch L4 was refused at 23:38:17 with only 2 assignments on the
  account ("Allocation refused (precondition failed)"); a T4 was granted at 23:38:29 (3 assignments) and a second T4 refused
  at 23:38:34. The overnight batch hit the same LIMIT 5 times (always a second runtime of a type already running).
- **CPU runtimes have no per-type limit**: two standard CPU runtimes ran together (23:38:45), and CPU-HM runtimes ran beside
  them (two at once repeatedly).
- **No total cap seen up to 7.** Peak 7 concurrent sessions at 00:00:16 (A100 + L4 + T4 + 2 CPU-HM + 2 CPU), no refusal and
  no eviction; it stayed at 7 until 00:10.
- **Capacity**: A100 and G4 requests were refused with ColabRequestError (CAPACITY, 11 times overnight, e.g. 04:34-04:42,
  05:31-05:39) and the manager fell back to the T4 as configured; a refused type is retried after its backoff.
- **GPU lifetime with touches**: no GPU runtime ended on its own while touched. A100 p3dc-1 23:39-01:34 (115 min) and L4 p3dc-2
  22:59-01:33 (155 min) were stopped by the manager when the queue ran dry; later GPUs lived 25-85 min, all until an idle
  stop. T4 p3dexp-t4a (touched from a side script) lived 23:38-02:27 (169 min): the side script was killed at 02:06 (memory
  pressure on this PC), and the runtime ended at 02:27, 21 min after its last touch, the same rule again.
- **CPU runtimes are not reclaimed at 22 min**: p3dexp-1 (standard CPU) 22:13 - 05:07 (6.9 h) and p3dexp-2 23:38 - 05:07
  (5.5 h); their last touch was 02:06, so they outlived it by ~3 h (both pruned at 05:07, the time the CLI noticed, so the
  real end may be earlier). A second keepalive exec on p3dexp-1 at 22:41 did nothing.
- **No reason is ever given**: `ccu-info` has only balance, rate, assignment count and eligible GPUs; the assignments list
  only endpoint (its name encodes the region), accelerator and shape; the CLI logs an ended session as "pruned".
- **Consequences for scheduling**: the fleet is at most one runtime per GPU type (L4, A100, G4, T4) plus any number of CPU
  runtimes; a GPU type that is already running must not be requested again (it only earns a LIMIT backoff). CPU-HM
  runtimes do not cost GPU runtimes. Every GPU runtime needs a touch at least every ~20 min.

## GPU/CPU split (2026-11-26, night)

Measured per GPU before the split: A100 72 s/module, L4 138 s, T4 525 s (2 vCPU: CPU-bound). About half of a module is the
CPU post-processing after the neural stages (weld, hole fill, narrow-band remesh, clean, QEM decimation, UV bake, GLB). Colab
allows CPU runtimes beside the GPU ones, several at once: standard 2 vCPU / 12 GB / 0.08 CU/h, high-RAM (`--high-mem`)
8 vCPU EPYC / 50 GB / 0.26 CU/h.

- **pixal3d.cpp** (`tools/pixal3d_pipeline/patches/pixal3d_cpp_1f432fd_local.patch`, the 2026-11-18 version kept as
  `..._20261118.patch`): the MV path's post tail moved verbatim into `src/mv_post.cpp` (`trellis::mv_post_write`), called by
  trellis-cli as before. `PIXAL3D_POST_DUMP=<file>` makes trellis-cli write everything the tail needs right after the PBR
  decode (format `P3DPOST1`: the resolved tail parameters, the raw decoded mesh, its vertex colours, the PBR voxel coords and
  6-channel values; ~177 MB, ~95 MB gzip -1) and stop; `post-replay --mv <dump> <out.glb>` runs the same `mv_post_write`.
  `PIXAL3D_POST_DUMP_CONTINUE=1` writes the dump and carries on (A/B checks). The patch builds with CUDA, HIP (local) and
  CPU only.
- **Equivalence** (dwarf_female outfit, seed 42, local RX 9070, one generation with dump + continue): whole vs `post-replay`
  are identical through weld / fill / remesh / floater drop (same V/F at every step); the GPU QEM is not deterministic run to
  run (the same input gave 943,418 and 944,094 faces). Against the whole run, at 200k area-weighted samples a side: GPU-QEM
  split mean surface distance 1.20e-3 of the bbox diagonal, p95 2.08e-3 (sampling floor A vs A: 1.20e-3 / 2.08e-3), area
  ratio 1.00002, base colour |diff| 1.61 / 255 (floor 1.59); CPU-QEM split (the non-CUDA post-replay) 985,854 faces (+4.5 %),
  distance 1.20e-3 / 2.08e-3, area 1.00007, colour 1.61 (p95 4.33 vs 4.00). `compare_glb.py A.glb B.glb` reproduces it.
  Post timing here: GPU QEM build 233 s (QEM ~15 s, bake ~210 s), CPU build 344 s (QEM ~173 s, bake ~167 s); single-threaded.
- **Builds**: `colab_manager.py build-cache --kind gpu --runtime CPU-HM --cache pixal3d_build_split.tgz` (CUDA trellis-cli +
  post-replay; Colab's CPU runtimes have no nvcc, so build.sh installs `cuda-nvcc` + dev packages `cuda_apt` 13-0 from NVIDIA's
  apt repo, the GPU runtimes' own version) and `build-cache --kind cpu` (`pixal3d_post_cpu.tgz`, post-replay only, no CUDA,
  GGML_NATIVE off). Each has its `<name>_info.json`.
- **Local first (lead, 2026-11-26 night; replaces the first version, where every dump went through Drive and GPU runtimes
  only "helped" while `queue/post/_HELP` existed).** Each GPU runtime is a two-lane pipeline:
  - *GPU lane*: generation slots run trellis-cli with `PIXAL3D_POST_DUMP` and take the next job at once. `auto` = 1 slot, 2
    with at least `two_gpu_lanes_min_vram_mb` (40000) of VRAM (A100 / G4); the manager counts `split_expected_slots` per profile.
  - *Local CPU lane*: `local_post_slots` (profile; `auto` = vCPU - 1, at most RAM GB / 4; post-replay is single-threaded) run
    `post-replay --mv` (the GPU-QEM build already on the runtime) on this runtime's OWN dumps straight from the VM disk
    (`/content/p3dc/local/<qid>/`, no Drive round-trip; the claim stays in `claimed/`) and write `done/<qid>` as a whole run.
  - *Spill*: a new dump goes to `queue/post/<qid>/{post.dump.zst|.gz, job.json, gpu.json}` (`READY` last, `claimed/<qid>`
    removed) only when `local_queue_max` (1) dumps already wait locally, or the runtime has no local post slot (T4 profile
    `local_post_slots: 0`: 2 vCPU, it spills everything). With nothing local to do, a local post slot also takes spilled work
    (`gpu_takes_spilled_post`, true).
  - *Overflow*: CPU runtimes (`cpu_types`, CPU-HM) start only while `queue/post` holds work: `ceil((post + posting) /
    post_backlog_per_slot)` post slots, at most `max_cpu_instances` (config; NOT counted against `colab_max_instances`),
    `start_parallel_per_cpu` (3) at a time, the same per-type backoff and the same `max_cu_per_hour` budget. A post slot
    claims `post/<qid>` by moving it to `posting/<qid>` (+ claim.json, confirmed) and checks the dump's sha256 against
    gpu.json. Idle CPU runtimes stop when no post work waits.
  - *Results*: result.json has `vm`/`gpu`/`slot` of the generation, `seconds` = both stages, `split`, `gpu_seconds`,
    `post_seconds`, `post_where` (local | spilled), `post_vm`, `post_gpu`, `post_slot`. The module stays `generating` for the
    app until `done/`. A lost spilled claim goes back to `post/` (the generation is kept); a claim left in `claimed/` after its
    dump reached `post/` is just removed. A runtime that dies with local dumps loses them: their claims are requeued as gone.
  - *EXIT* (upgrade handover): the GPU lane stops claiming and hands off what it holds, the local lane post-processes every
    local dump, then the worker leaves.
- **Drive claim races (found live 2026-11-26 21:31-21:42, 7 modules failed)**: Drive allows two files of one name and a
  folder move succeeds twice, so two slots could both move `post/<qid>` and both write `claim.json`; `rclone cat` printed
  both and each confirmed ("the post dump is damaged" on the loser). Now slots of one worker never claim the same qid
  (`claiming/<qid>` lock) and between workers the smallest claim line wins. A copy right after the move can also see an
  incomplete folder (gpu.json / job.json missing): fetches are verified (job.json parses; the dump matches gpu.json) and
  copied again up to 5 times before a module fails.
- **Workers** (`remote/worker_split.sh`, installed on the VM as worker_slots.sh): `P3DC_ROLE` gpu | post, `P3DC_SPLIT`,
  `P3DC_LOCAL_POST_SLOTS`, `P3DC_LOCAL_QUEUE_MAX`, `P3DC_SHARED_POST`, `P3DC_TWO_LANES_MB`. CPU runtimes: post slots only,
  `auto` = CPUs - 1 (at most RAM GB / 4): 7 on a CPU-HM. A build without post-replay / PIXAL3D_POST_DUMP generates whole
  models. Heartbeat adds `role`, `split`, `generated`, `posts_done`, `local_waiting`, slot `kind` (gpu | local | post).
- **Manager / status**: `post_split` (config) switches it on. Status adds `post_split`, `cpu_types`, `post_backlog`
  {post, posting} and per instance `kind` (gpu | cpu), `role`, `split`, `posts_done`. `gpu_stats` per type: from the
  heartbeats `modules`, `busy_s`, `seconds_per_module` (effective), `cu_per_module` (the runtime itself); from every
  result.json in `done/` (state `module_stats`, counted once) `gpu_lane_s`, `post_local_s`/`_n`, `post_cpu_s`/`_n`,
  `post_other_gpu_n`, `whole_s` (unsplit), and `cu_per_module_total` = own CU/module + (share of its modules post-processed on
  CPU runtimes) x the CPU runtimes' CU per post (`cu_per_post` on the CPU type: their CU / their posts).

