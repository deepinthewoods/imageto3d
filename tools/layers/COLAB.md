# Layer builds on Colab CPU runtimes (`layer_location` = `colab` | `auto`)

User request 2026-12-04: "Can you port this whole algorithm to be able to run on Colab?" About 520 layer builds were queued and ran one at a
time while the user was at the PC (four when away). With the Queue setting **Layer builds** = `colab` or `auto` the app's `layers` tasks are
built on Colab high-RAM CPU runtimes, 8 at once per runtime, and the PC only checks and publishes the results. Default: `local` (nothing changes
until the setting is switched).

## What runs where (decision)

A layer task is two steps (`tools/preview/v2/orchestrator.py`): the post-select step (`tools/tripo_pipeline/post_select.py`: label edits / knife
cuts into the shadow module, deferred split / align / fit / winding) and the layer build (`tools/layers/build.py module`).

| step | where | why |
|---|---|---|
| post-select | **this PC** | Measured on the 538 queued tasks (2026-12-04): for 508 (94 %) the step is `current` / `existing` and takes no time; the build is all the cost. The 30 with work need Blender (wearable re-cut), the module's high-poly `wearcut/prep/prep.npz` from the offload drive (median 39 MB, up to 67 MB per unit, against 0.2 MB for the build) and write into `models/` and `post_select/`. Shipping that over a metered link for 6 % of the units is not worth it. Colab clients run the step ONE at a time on this PC (`colab_layers_post_select.lock`). |
| layer build | **Colab** (CPU high-RAM, 8 vCPU / 51 GB) | Single-process numpy / scipy, 75-225 s, 260-500 MB peak RAM, no Blender, no GPU needed (`--cpu`: the GPU path of `body_fit` gives the same bytes). It reads exactly the files of its fingerprint: four files of the build source (0.2 MB packed) plus the code and the race's body cache (the snapshot). |
| verify + publish | **this PC** | `build.py`'s own publish rules under its publish lock (below). Nothing a runtime made reaches `models/` unchecked. |
| bare layers (`bare` lane) | this PC | One short build per race, and the layers of a race wait for it. |

Later, if wanted: post-select on Colab too (the worker of the reduction stage already has Blender; the prep files would be uploaded once per
unit and cached in Drive).

## Flow

1. The orchestrator starts a queued `layers` task as a **Colab attempt** (same row, attempt token, detached wrapper `run_task.py`, claim / result
   files, Kill & retry, stall rule and retries as a local attempt; the attempt's task file says `"where": "colab"`). Its command is the client
   `tools/pixal3d_colab_pipeline/layers_task.py module <module_dir> --lod <lod> --out <module>/layers --root <project> [--expect-source-sha256 ..]
   --status-file <logs>/<id>-a<n>.colab.json`.
2. The client (a small local process, idle while it waits):
   a. runs `post_select.run` (as the local command does),
   b. lets `build.build_module` make the build's job object with its publish step replaced (`capture_job`): the module checks, the pinned source
      digest, the Mirror spec and the **fingerprint** are build.py's own, nothing is duplicated; a valid published build with that fingerprint is
      answered `current` at once,
   c. hands the build over: `layers_backend.submit` writes `.codex_jobs/_batch/colab_layers_jobs/<lid>/state.json` (`staged`; the build source, LOD,
      Mirror spec, source digest, fingerprint and the sha256 of the four input files). A job an earlier client of the SAME build left behind
      (same unit, LOD and fingerprint; a Kill & retry, an app restart) is taken over instead, so nothing is built twice,
   d. waits for `downloaded` / `failed` (a log line every 4 minutes; the status file feeds the Queue tab: "colab: processing"),
   e. unpacks the result (short scratch path, only `verdict.json` + `build/<id>/`), **verifies and publishes** it (next section), removes the job
      folder and prints the build record as its last stdout line, exactly like a local build.
3. The **layers manager** (`layers_manager.py`, a thread of the `colab` service beside the reduction stage's manager; it IS that manager class,
   `reduce_manager.ReduceManager`, working on layer jobs): uploads `queue/pending/<lid>/` = `inputs.tgz` + `job.json` in ONE `rclone copy`
   (READY last) and the code snapshot once per hash; scales CPU runtimes `l3dc-<n>`; requeues the claims of lost runtimes; downloads
   `result.tgz` (sha256 checked) into the job folder; cleans Drive; writes `colab_layers_status.json` (CU per build included).
4. A **worker** on each runtime (`remote/layers_worker.py` = the reduction worker `reduce_worker.py` with its bootstrap, fetch and job replaced:
   the bundled `remote/gdrive_io.py` Drive REST client + a venv with numpy 2.2.5 / scipy 1.15.3 / Pillow, no Blender) claims jobs in N slots, extracts the job's code snapshot to
   `/content/l3d/code/<hash>/imageto3d/`, puts the inputs into a private module folder `/content/l3d/jobs/<lid>/m/<set>/<job>/<race>/<module>/`
   (the last four path parts are the build's identity) and runs `layers_runner.py` = `tools/layers/build.py module <dir> --lod .. --out .. --cpu
   [--expect-source-sha256] [--mirror] [--arm-align]` from the snapshot (`--arm-align hand`, user 2026-12-10: the hand-aligned variant build of an
   outfit unit; the job's spec and `job.json` carry `arm_align` only then, its fingerprint gives it its own `lid`, and the client publishes
   it under its own pointer `current_<lod>__hand.json`). It publishes `queue/done/<lid>/{result.tgz, result.json, run.log}`, DONE last.
   `result.tgz` = `verdict.json` (the builder's verdict, timings, host) + `build/<build_id>/` (slot GLBs + JSONs, `scenes/`, `build.json`).

`lid` = `<set>__<job>__<race>__<module>__<lod>__<fingerprint[:12]>__r<attempt>`.

## Same code, same fingerprint

`layers_code.py` packs `tools/layers/*.py`, `tools/tripo_pipeline/*.py|json` (no tests), `tools/outfit_studio/core/`,
`experiments/body_mask_20261104/bm_core.py`, `tools/preview/cache/bases/*.npz|json` and `layers_runner.py` byte for byte into one tar.gz named by
the sha256 of its content (1.6 MB, 131 files; `cache/code/<hash>.tgz`, uploaded once per hash). That is a superset of `build.CODE_DEPS` + the
body caches, so `build.fingerprint_module` on the runtime gives the PC's fingerprint when (and only when) code, body cache and the four inputs
are the same (`test_the_extracted_snapshot_gives_the_local_code_fingerprint`). The runner refuses a build whose fingerprint is not the one the
client asked for (`inputs changed during build (retry)`), and so does the client.

**Never edit a `build.CODE_DEPS` file for this feature**: it would change the fingerprint of every published build (a rebuild of everything).
The client therefore uses build.py as it is (its `_publish_lock`, `_inputs_problem`, `_adopt`, `_free_id`, `validate_build`, `_rename_dir`,
`_write_json_atomic`).

## Verification and publication (always on this PC)

`layers_task.commit`, under `<module>/layers/.publish.lock`, the steps of build.py's own `_commit`:

1. `_inputs_problem`: the pinned source digest and the fingerprint are **recomputed from the local files now**. Changed meanwhile (a repaint, a new
   LOD file, a code edit, another body cache): the result is discarded, `inputs changed during build (retry)` (retryable; the app runs the task
   again with the new inputs) or `source changed` (final).
2. `_adopt`: an identical valid build that appeared meanwhile wins (`current`), the download is dropped.
3. The runtime's `build.json` must carry the job's fingerprint. Its `build_id` and slot paths are set to the id that is free here (a damaged folder
   in the way gives `<id>-r<n>`, as locally), `module` to the local relative path, and `built_on` = {where: colab, vm, lid, code, host, build_s,
   waited_s, result_bytes} is added (slot JSONs: their `module` field is set to the local path too; everything else is the runtime's bytes).
4. `validate_build(attempt, fp, build_id, expect kind / race / module / LOD)`: exactly the required (+ listed optional) slots, every GLB parsed
   whole with its morph target, face counts, and the **size + sha256 of every slot GLB** as the runtime recorded them.
5. `_rename_dir` to `<layers>/<build_id>/`, pointer `current_<lod>.json` replaced atomically, a matching `last_failure.json` removed.

The orchestrator then applies its usual check: the verdict's `build_id` must be the valid publication (`_publication_problem`).

### Byte identity on this PC (measured 2026-12-04)

Remote-style builds on this PC (snapshot extracted to a temp tree, shipped inputs, `layers_runner.py`, CPU path, then `commit` into a scratch
output) of four units against the local builds of the same fingerprint:

| unit | LOD | compared with | slot GLBs | `scenes/*.npz` |
|---|---|---|---|---|
| african_ceremonial_outfit_05 elf_female outfit (shadow) | 0p2 | the published build (GPU path) | 7 / 7 identical | 14 / 14 identical |
| african_ceremonial_outfit_04 orc_male outfit (shadow) | 0p4 | the published build (GPU path) | 7 / 7 identical | 14 / 14 identical |
| chain_mail_05 halfling_male body_armor (shadow) | 0p2 | a local CPU build | 1 / 1 identical | 2 / 2 identical |
| chain_mail_05 halfling_female right_gauntlet_boot (shadow) | 0p2 | a local CPU build | 8 / 8 identical | 16 / 16 identical |

What differs is not geometry: timings (`seconds`, `slot_seconds`, `notes.*.seconds`, `metrics.backfaces.<slot>.seconds`), `time`, `peak_rss_mb`,
`gpu` (false), `code_mtime` (0 in the snapshot) and `built_on`. The live Colab builds (Linux, Python 3.13, the same numpy / scipy pins) are NOT byte-identical: they are compared
in "Live smoke test" below.

## Failures and retries (the task row states are the local ones)

| what happens | client verdict | the app |
|---|---|---|
| the builder fails on the runtime (missing slot, no garment, bad input) | the builder's own failure record + `built_on` | classified like a local failure: final for invalid input, retried for `inputs changed` |
| inputs changed between the fingerprint and the upload / during the build | `inputs changed during build (retry)` | requeued (2 automatic retries, 60 s apart) |
| a runtime is lost | the manager puts the claim back (`max_gone_requeues` 3), another worker builds it; the task just keeps waiting | nothing to do |
| Google ends a runtime early (it is gone less than `early_gone_s` 180 s after it was assigned; 2026-12-12: CPU-HM runtimes taken back 20-120 s after assignment for hours) | the manager puts the claim back on its own budget (`max_early_requeues` 20, not the 3 of a lost runtime) and starts no new runtime for `early_backoff_s` 120 s, doubling per early death in a row up to `early_backoff_max_s` 900 s (`early_deaths` in its state; a runtime that lives past 180 s resets it); event "the session ended after N s (ended early, N in a row)" | nothing to do |
| the budget is used up, a job without a verdict (worker kind job / timeout / infra), an unreadable or corrupt result | `colab: ... (retry)`, retryable | requeued; after 3 attempts failed with the reason |
| the manager stops while a job waits | after 15 min: `the Colab layers manager is not running ... (retry)` | requeued; `auto` then builds locally, `colab` waits |
| Kill & retry, an app or client crash | the job stays in the queue for `client_grace_s` (15 min): the next attempt of the same build takes it over; else the manager withdraws it (Drive folders deleted) | as for a local attempt |
| Drive queue folders of no job (a worker finishing a withdrawn job) | - | swept by the manager after `orphan_after_s` (15 min) |

**Stitch packs** (user 2026-12-12, `tools/layers/README.md` "Stitch pack"): a unit's stitch pack is an ordinary `layers` task and goes to
Colab like any layer build: `colab_argv` adds `--stitch-pack`, the spec and `job.json` carry `stitch_pack: true` (own fingerprint, own `lid`),
`layers_runner.build_command` adds `--stitch-pack`, and the client publishes it under `current_<lod>__stitch.json`. **After editing
`layers_backend.py` or `reduce_manager.py` restart the `colab` service** (Queue tab): the running manager keeps the old code, and a runtime then
built a normal build for a pack job, which the client rejected ("inputs changed during build").

## Dispatch (orchestrator)

`layer_location` (Queue settings):

* `local` (default): as before.
* `colab`: every `layers` task is a Colab attempt. While Colab is not ready the tasks wait (queued).
* `auto`: the local pool is filled first (`layer_workers_present` / `layer_workers_away`), the rest goes to Colab; without Colab everything
  builds locally.

Colab is **ready** when `services.colab` is on, the layers manager wrote `colab_layers_status.json` in the last 3 minutes and is not paused
(CONVERT_HOLD, a manual pause of conversions: it uploads and starts nothing then), and the mode is not `Pause all`. Colab attempts do not take a local worker slot; their own limit is `colab_layer_instances` x 8 slots x 1.25 (uploads stay ahead of
free slots): 40 with the default 4 runtimes. Each waiting client is an idle Python process on this PC (about 60 MB).

The Queue tab shows `Colab <running>/<limit> (<location>)` beside the workers, `colab: <state>` on each Colab attempt and, in the Colab section,
"Layer builds on Colab CPU" (runtimes, slots, backlog, CU per build, events) from `colab_layers_status.json`.

## Settings

| key | default | meaning |
|---|---|---|
| `layer_location` | `local` | `colab` / `auto` send layer builds to Colab (above) |
| `colab_layer_instances` | 4 | 1-32: cap on concurrent CPU runtimes `l3dc-*` (8 builds each) |
| `colab_upload_bwlimit` | `''` | shared with the reduction stage: PC-side rclone `--bwlimit` of uploads; runtime Drive transfers use `remote/gdrive_io.py` |

Not used here: `colab_upload_window` (a task is `running` while it waits; inputs are 0.2 MB) and `colab_downloads` (a result is ~0.5-0.9 MB and its
task waits for it; the switch stays for the big generation / reduction results).

`layers_config.json`: runtime `CPU-HM` (8 vCPU / ~50 GB, 0.26 CU/h) or `CPU` (the standard runtime: 2 vCPU / 12.7 GB, 0.08 CU/h, 2 slots; a
build takes about as long as on CPU-HM, ~125 s; **a GPU type is refused**: the manager raises at start). **Since 2026-12-12 `CPU`** (user: "try
to do it with the standard CPUs for now"): Google answered every CPU-HM request with 503 Service Unavailable (`shape=hm`) for hours while
standard CPU runtimes were assigned in 10 s; set `runtime` back to `CPU-HM`, `cu_per_hour` 0.26 and `expected_slots` 8 and restart the
`colab` service (Queue tab) to go back. Slots = min(vCPU / `slot_cpus` 1,
RAM GB / `slot_ram_gb` 4, `max_slots` 8), `backlog_per_slot` 2 (a runtime per 16 waiting builds), `idle_stop_s` 600, `cu_reserve` 50,
`max_cu_per_hour` 10, `job_timeout_s` 2400, `client_grace_s`, `orphan_after_s`, the pip pins.

## Drive layout (`gdrive_colab:pixal3d_colab/layers/`)

```
cache/code/<hash>.tgz
queue/pending/<lid>/   inputs.tgz  job.json  READY (last)
queue/claimed/<lid>/   + claim.json
queue/done/<lid>/      result.tgz  result.json  run.log  DONE (last)
queue/failed/<lid>/    error.json  run.log          (a job without a verdict only)
workers/<vm>.json      heartbeat (slots, load, RAM, version)
```

## Paid safety

Compute units only (prepaid), CPU runtimes only: 0.26 CU per runtime hour, i.e. about 0.002 CU per build with 8 slots busy. The manager starts
no runtime while the balance cannot be read or is not above `cu_reserve`, never more than `colab_layer_instances`, stops idle ones after 10 min,
and CONVERT_HOLD / the manual pauses stop uploads, starts and downloads as for the reduction stage. Only sessions named `l3dc-*` are started or
stopped by it; "Stop Colab instances" (`colab_manager.py stop-instances`) stops them too. Runtime seconds and CU per build are in
`colab_layers_status.json` `stats` (`runtime_h`, `cu_spent`, `cu_per_module`, the last 10 builds with their seconds and peak RAM).

## Live smoke test

One CPU high-RAM runtime (`l3dct-*`, 8 vCPU, 51 GB, Python 3.13.18, numpy 2.2.5, scipy 1.15.3), a separate Drive prefix (`layers_colab_test`,
purged afterwards), a scratch root and scratch output folders: nothing was published into `models/`, the app and its colab service were not
touched. The real manager, worker, runner and the client's verify + publish were used (2026-12-04; `live_smoke.py` in the session scratchpad).
Two units, then the same two in four copies each so that all 8 slots were busy; all 10 builds passed the local check and were published into
scratch.

| | outfit (african_ceremonial_outfit_05 elf_female, 0p2, 7 slots) | body_armor (chain_mail_05 halfling_male, 0p2) |
|---|---|---|
| this PC, alone | 76 s (GPU path, the published build) | 161 s (CPU path) |
| Colab, 2 of 8 slots busy | 87 s | 137 s |
| Colab, 8 of 8 slots busy | 109-122 s (mean 116) | 157-170 s (mean 164) |
| peak RAM on the runtime | 0.35 GB | 0.55 GB |
| upload (inputs.tgz + job.json) | 0.33 MB | 0.56 MB |
| download (result.tgz) | 0.88 MB | 0.46 MB |

* **Throughput.** 8 slots give about 3.4 builds a minute per runtime (~205 an hour); this PC does 24 an hour at one build at a time and about 96
  with four. Runtime start in the 2026-12-04 measurement: allocated in 8 s, the worker up after 39 s, the first build claimed about 50 s later (then rclone + venv + pip).
* **Transfer.** Per build 0.2-0.6 MB up (60 queued units sampled: median 0.18 MB, mean 0.22, max 0.69) and 0.5-0.9 MB down, plus the code snapshot
  once per code change (1.6 MB) and rclone's API traffic (about seven short rclone calls per build from this PC). 520 builds: roughly 0.5 GB.
  Each upload / download takes 10-12 s whatever its size (three rclone calls), and about 10 uploads a minute get through however many run in
  parallel (`upload_parallel` 6 measured: 36 s each), which feeds about three busy runtimes. Batching the uploads of a tick into one rclone call
  is the next step if more is wanted.
* **Compute units.** 0.26 CU per runtime hour = about 0.0013 CU per build with the slots busy (the test: 0.058 CU for 13 minutes and 10 builds,
  start and idle time included). 520 builds: under 1 CU.
* **Not byte-identical on Colab.** The five Colab builds of each unit are identical to each other, but differ from this PC's build of the same
  fingerprint: same faces, vertex counts, roles and colours, and
  * body_armor torso: rest positions equal, the `fill` target differs by 0.001 mm on average, 0.03 mm at most;
  * outfit, outfit_above_knee / _ankle: rest positions equal, `fill` differs by 0.0002-0.0004 mm on average, 0.37-0.73 mm at most (single vertices);
  * forearm_gen.l: 6 of 342 vertex records differ at rest by up to 0.53 mm (`fill` up to 0.90 mm); forearm_gen.r, hand_gen.l/.r: identical bytes;
  * metrics: back-face pixel counts differ by 1-3 pixels (one `back_px_before` 52 against 0; `back_px_after` equal but for one pixel).

  The same snapshot and inputs run on this PC give identical bytes (table above), so the port is exact; the difference is floating point: Linux
  against Windows (the C library's maths functions, the BLAS kernels chosen for another CPU) under iterative solvers. It cannot be removed from
  here. A Colab build therefore has its own slot digests (recorded in its build.json like any build) and is `current` by fingerprint like a local
  one; rebuilding a unit in the other place gives geometry that differs by less than a millimetre.
* **Found by the test and fixed.** (1) `colab ssh` answered HTTP 403 on every fresh runtime (the reduction stage would have failed to start its
  next runtime too): the worker is now started through the kernel when ssh refuses (REDUCE.md). (2) Two uploads in parallel on a fresh Drive
  tree made twin `pending` folders (a job's READY in one, its files in the other; the worker could not fetch job.json and the job was requeued):
  the queue's parent folders are now created serially before the first upload (`LayersManager.ensure_tree`), and the code snapshot upload is
  under a lock (it had been uploaded twice). (3) A staged job whose lid was still in the Drive queue was never uploaded nor moved on: it now
  goes on from where the queue has it.
* **Seen, not changed.** The worker of a runtime that `colab stop` had ended (no session listed, usage rate 0) still claimed jobs for a few
  minutes. The manager puts such claims back (`its worker ... is gone`, `max_gone_requeues` 3), and it only stops runtimes that are idle with
  nothing ready, so in normal running there is nothing for such a worker to take. The fix of (2) was checked without a runtime (six parallel
  uploads into a fresh tree: no twin folders, one snapshot file) but not in a second full run: watch the first supervised run for a
  `REQUEUE ... inputs could not be fetched` event (it is harmless, the job is uploaded again once, but it should not happen any more). Never
  purge and recreate the Drive tree while a runtime may still write to it: that made twin folders in the test prefix.

## Operation

```
python tools/pixal3d_colab_pipeline/layers_manager.py status
python tools/pixal3d_colab_pipeline/layers_manager.py stop-instances
python tools/pixal3d_colab_pipeline/layers_backend.py list
python tools/pixal3d_colab_pipeline/layers_code.py [--list]
python tools/pixal3d_colab_pipeline/layers_manager.py --root <scratch> --namespace <name> run --max-instances 1 --exit-when-done --stop-on-exit
```

On a runtime: `/content/l3d/worker.log`, `/content/l3d/jobs/<lid>/run.log` while a build runs. Events: `.codex_jobs/_batch/colab_layers_events.log`.

## Files

| file | role |
|---|---|
| `tools/pixal3d_colab_pipeline/layers_task.py` | the local client of one Colab attempt (post-select, hand-over, wait, verify + publish) |
| `tools/pixal3d_colab_pipeline/layers_backend.py` | job folders and states, staging of the inputs, the dispatch limit / readiness for the orchestrator |
| `tools/pixal3d_colab_pipeline/layers_manager.py` | `LayersManager(ReduceManager)`: uploads, runtimes, downloads, withdrawals, sweep |
| `tools/pixal3d_colab_pipeline/layers_code.py` | the code + body cache snapshot |
| `tools/pixal3d_colab_pipeline/layers_runner.py` | on the runtime: build.py `--cpu`, the verdict record |
| `tools/pixal3d_colab_pipeline/remote/layers_worker.py` | on the runtime: the reduction worker with the layer job |
| `tools/pixal3d_colab_pipeline/layers_config.json` | Drive root, session prefix, slots, limits |
| `tools/preview/v2/orchestrator.py` | `_start_queued` (dispatch), `colab_pool`, `task_where`, `colab_step`, `colab_argv` |

Tests: `python -m pytest tools/pixal3d_colab_pipeline/test_colab_layers.py tools/preview/v2/test_layers_colab.py` (fake transport, the real worker
against a fake rclone-compatible CLI, the client with test_build's stub layer code, the orchestrator with the fake builder); `test_gdrive_io.py`
exercises `remote/gdrive_io.py` against its in-memory `_FakeDriveServer`.
