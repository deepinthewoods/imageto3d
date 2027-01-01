# The reduction stage on Colab CPU runtimes (`reduce_location` = `colab_cpu`)

User request 2026-11-27: "Set up the web app so we can do the conversion processing stage on Colab CPU instances." Generation goes
back to Hyper3D (browser automation on this PC). With the Queue setting **Processing** = `colab_cpu` the REDUCTION
(`reduce_model.py`: the three LODs, face labels, wearable cut; everything it writes: `reduced/`, `wearcut/`, the manifest) runs on Colab
high-RAM CPU runtimes instead of this PC, several modules in parallel, and the results come back into the module folder.

**Colour LODs too (user decision 2026-11-29: "we should do the colour LODs in the cloud as well ... always both the normal ones and the
colour ones"):** right after `reduce_model.py` the runner makes the four colour-guided levels on the runtime
(`convert_job.colour_lod_step` -> `colour_lod.py`, `0p8c` / `0p4c` / `0p2c` / `0p1c`; `tools/tripo_pipeline/README.md` "Colour-guided
LODs"). Their files (`reduced/lod_error_<lv>c.glb`, `_colors.npz`, `__wearable.glb`, `reduced/colour_lods.json`) and the log
`colour_lod_step.log` are part of the module folder, so they come back with the same download. A colour failure never fails the job:
it is recorded and convert_job makes the missing levels on this PC when it finishes the module.

**Scope (user, 2026-11-27):** split / align / fit / winding are NOT pre-processed, neither remotely nor right after the download:
the user picks a LOD in the 3D tab, its labels are cleaned, and only then do those steps run on the chosen LOD (a separate change).
A module reduced on Colab is finished by convert_job with split / align / winding recorded as `skipped` ("reduced on Colab CPU; runs
after the LOD is chosen"). The local path (`reduce_location` = `local`) is unchanged.

## Flow

1. `convert_job.py` collects the module as before (Hyper3D, Tripo, ...), links `source.glb`, decides the reduction flags (separable,
   piece colours, knee cops, omitted views, wearable method, feature labels), the split method and whether the align step runs —
   exactly what it would run locally — and, when `reduce_location` is `colab_cpu` and the module is not reduced yet, hands it over:
   `reduce_backend.submit` writes `<module>/colab_reduce.json` (state `staged`, the spec) and registers it in
   `.codex_jobs/_batch/colab_reduce_jobs/<rid>.json`. The module lock is released and the job exits **5 (WAITING)**, like a
   `pixal3d_colab` module (never a failure; convert_queue does not count it and treats the module as neither free nor busy).
   A module already handed over stays on Colab whatever the setting says later; a module whose remote processing failed is
   reduced locally when the setting is `local` again, and stops with an error (exit 1) while it is still `colab_cpu`
   (`reduce_backend.py requeue <module>` puts it back in the queue as a new attempt).
2. The `colab` service (`colab_manager.py run`) runs **reduce_manager.py** in a thread (own lock `colab_reduce_manager.lock`, own
   status, own runtimes `r3dc-*`; `--no-reduce` keeps it out). It uploads each staged module (inside the upload window, with the
   upload bandwidth limit), scales Colab CPU runtimes by queue depth, keeps them touched, downloads finished results while
   `colab_downloads` is on, and writes `colab_reduce_status.json`.
3. A worker (`remote/reduce_worker.py`) on each runtime claims modules from Drive, runs `reduce_runner.py` from the code snapshot
   in N parallel slots and publishes the results. The runner runs `reduce_model.py`, then the colour LOD step (unless the job's spec
   `colour_lod.enabled` is false; a spec of older code without that key follows the snapshot's `config.json` `colour_lod`), and writes
   `colab_reduce_steps.json` = {steps [reduce, colour_lod], colour_lod {status done | failed | skipped, levels, seconds, warnings, error?,
   where: colab}, timings {reduce_s, colour_lod_s, total_s}, host, ...}. Its exit code is the reduction's alone.
4. The download is unpacked into the module folder (`reduce_backend.install_results`): `reduced/` LAST (so `reduced/manifest.json`
   only appears complete), every runtime path in a `.json` mapped back to this checkout, anything local in the way moved to
   `.colab_reduce_replaced/<time>/`. State `downloaded`; the next convert worker run finds `reduced/manifest.json` and
   `colab_reduce_steps.json` (the runner's timings / host) and finishes the module without post_reduce_steps: job record
   `module_conversion.<race>/<module>` with split / align / winding `skipped` plus `processed_on {where: colab_cpu, rid, code, timings,
   host}`. The colour levels: when they came with the download the runner's record is copied to `module_conversion.<key>.colour_lod`
   (`where: colab`); when any is missing (a module that was in flight with a snapshot from before 2026-11-29, or a remote colour failure)
   convert_job runs `colour_lod.py` locally once (`where: local`, `remote` = what the runtime reported) before the module counts as
   converted. Either way a colour failure is only recorded.

## Same code

`reduce_code.py` packs every file the chain reads into one tar.gz named by the sha256 of its content: `tools/tripo_pipeline/*.py|json`
(no tests), `tools/lowpoly/*.py` + `lib/libmeshoptimizer.so`, `tools/paid_gate.py` (convert_job loads it), `tools/outfit_studio/core/`,
`tools/preview/cache/bases/*.npz|json` (align / fit), `base_views/<race>/` data (no PNGs) and `reduce_runner.py`; uploaded once per hash
to `cache/code/<hash>.tgz`. The worker extracts it to `/content/r3d/code/<hash>/imageto3d/` (= `ROOT` for every script there; the
module goes to `ROOT/models/<set>/<job>/<race>/<module>/`, the job's frozen `.base_views/<race>/` to `ROOT/processing/<job>/`).
`reduce_runner.py` imports convert_job from that tree and runs `convert_job.reduce_command` and `convert_job.colour_lod_step`, the functions the local path uses
(`colour_lod.py`, `colour_lod_blender.py`, `lod_levels.py` and what they import are all `tools/tripo_pipeline/*.py`, so they are in the
snapshot; they need numpy + scipy and Blender only, which the runtime has: the worker passes `$SEGMENT_FIRST_PYTHON` = the venv python
and `$BLENDER`, and the step hands both on explicitly). Blender 5.0.1 Linux (official tarball, cached in Drive as `cache/blender-5.0.1-linux-x64.tar.xz` by
the first runtime that downloads it) and a venv with the local versions (numpy 2.2.5, scipy 1.15.3, Pillow 11.1.0). body_fit's GPU
path is off by default (CPU path).

## Drive layout (`gdrive_colab:pixal3d_colab/reduce/`, `ns/<name>/` for tests and pilots)

```
cache/code/<hash>.tgz, cache/blender-5.0.1-linux-x64.tar.xz
queue/pending/<rid>/   source.glb.gz (gzip: ~35 % smaller)  inputs.tgz  job.json  READY (last)
queue/claimed/<rid>/   + claim.json {vm, slot, at, nonce}   (between workers the smallest claim line wins)
queue/done/<rid>/      result.tgz  result.json  run.log  DONE (last)
queue/failed/<rid>/    error.json {kind job|timeout|infra, error, log_tail}  run.log
queue/pending/_PAUSE   while CONVERT_HOLD or a manual pause is in force
workers/<vm>.json      heartbeat {state, slots[{slot, state, rid, step}], rids, version, cpus, ram_gb, ram_free_gb, load, jobs_done}
```

`rid` = `<set>__<job_id>__<race>__<module>__r<attempt>`. `job.json` = {rid, spec, code, module_rel, source_sha256, ...}.
`result.json` = {rid, vm, slot, seconds, timings {reduce_s, total_s}, host {cpus, ram_gb,
max_child_rss_mb}, bytes, sha256, remote_root}.

## Settings (Queue tab -> Settings; `.codex_jobs/_app/settings.json`)

| key | default | meaning |
|---|---|---|
| `reduce_location` | `local` | `colab_cpu` hands newly collected modules to Colab |
| `colab_cpu_max_instances` | 4 | cap on concurrent CPU runtimes (r3dc-*) |
| `colab_cpu_min_batch` | 8 | 1-50. With no CPU runtime running or starting, a new one starts only when this many modules wait (pending + uploading + queued); 1 = start for any backlog (the old behaviour) |
| `colab_cpu_max_wait_min` | 180 | 0-1440. ... or when the oldest waiting module has waited this long; 0 = never force one |
| `colab_upload_window` | `''` | `HH:MM-HH:MM` local time for the input uploads (~40-50 MB each); empty = any time |
| `colab_upload_bwlimit` | `''` | PC-side rclone `--bwlimit` for input uploads (`500k`, `2M`); empty = none. The runtime worker uses `remote/gdrive_io.py` for Drive REST transfers. |
| `colab_downloads` | false | shared with the generation results: processed modules wait in Drive while it is off |

`reduce_config.json`: runtime type (`CPU-HM`, 0.26 CU/h), `worker_slots` (`auto` = min(vCPU / `slot_cpus`, RAM GB / `slot_ram_gb`,
`max_slots`): 4 on a CPU-HM), `backlog_per_slot`, `max_cu_per_hour`, `cu_reserve`, idle / dead timeouts, download window / bwlimit,
`result_exclude` (paths of the result not to install), Blender URL and pip pins.

## Batching of new CPU runtimes (user request 2026-11-27)

"It might be wasteful to spin up a new one every time there's one mesh waiting ... wait for eight to do and then do them all in sequence.
But once the queue is fully empty it will process them even if there's only three." In the manager's scaling step, while NO `r3dc-*`
runtime is running or starting, the first one starts only if ONE of these holds (else the manager logs `WAIT backlog 3 < 8, upstream busy (...)`
once per change and starts nothing):

1. backlog >= `colab_cpu_min_batch` (1 skips every check below = the old behaviour); backlog = pending + uploading + queued, as the per-slot
   formula counts it;
2. the upstream is drained (`reduce_upstream.py`): no conversion running (no live job lock `convert_locks/*.lock` or module lock
   `models/<set>/<job>/.module_locks/*.lock`, the Hyper3D lane's tabs hold module locks) and no job of a listed set (`convert_sets.txt`) is in
   `processing_views/` (views being generated), or in `multiview_ready/` / `processing/` with an unconverted module that is not already handed to
   Colab (a `converted*` job and a job failed MAX_TRIES times are ignored). Read-only and root-scoped, a cheap equivalent of convert_queue's
   job selection (convert_queue is not imported into the colab service). Anything it cannot read counts as NOT drained; it does not check the
   set_namespace owner (an owner-refused job counts as waiting) and cannot see approved sets the supervisor has not claimed yet;
3. the oldest waiting module (its latest `staged` history entry) has waited more than `colab_cpu_max_wait_min` minutes (the backstop for 2).

Runtimes that already run keep claiming work, scaling beyond the first one keeps the per-slot formula (cap `colab_cpu_max_instances`) and idle
stop is unchanged. Uploads are NOT gated: the inputs go to Drive ahead (bandwidth only, no compute units), so a batch starts at once.
The decision is in `colab_reduce_status.json` `batch` ({min_batch, max_wait_min, backlog, oldest_wait_s, waiting, decision wait|start, detail,
upstream {drained, why}}), also as `reduce.batch` of the app's colab status; events `WAIT` and, when a held-back runtime starts, `BATCH`.
Config defaults when a setting is absent or invalid: `min_batch` 8, `max_wait_min` 180 in `reduce_config.json`.

## Gating and safety

CONVERT_HOLD and the manual pauses stop uploads, runtime starts and downloads and set `queue/pending/_PAUSE`; the automatic
user-active pause does not (nothing here loads this PC). No paid step (compute units only). Only sessions named `r3dc-*` are
started or stopped by this manager; `colab_manager.py stop-instances` stops them too. A stopped manager stops no runtime.

## Operation

```
python tools/pixal3d_colab_pipeline/reduce_manager.py status
python tools/pixal3d_colab_pipeline/reduce_manager.py stop-instances
python tools/pixal3d_colab_pipeline/reduce_backend.py status|requeue|forget <module dir>
python tools/pixal3d_colab_pipeline/reduce_manager.py --root <scratch> --namespace <name> run --max-instances 1 --downloads on --exit-when-done --stop-on-exit
```

On a runtime: `/content/r3d/worker.log`, `/content/r3d/jobs/<rid>/run.log` while a module runs.
Tests: `python -m pytest tools/pixal3d_colab_pipeline/test_colab_reduce.py` (fake transport, the runner with a fake reduction and colour step,
and the real worker against a fake rclone-compatible CLI); `test_gdrive_io.py` tests `remote/gdrive_io.py` against its in-memory `_FakeDriveServer`.

## Shared with the layer builds, and the kernel start (2026-12-04)

`reduce_manager.ReduceManager` is also the manager of the app's layer builds on Colab (`layers_manager.LayersManager`, `tools/layers/COLAB.md`): what
a stage is made of are class attributes (`rb` = its backend module, `code` = its snapshot module, `worker_files`, the status / event / state /
lock file names, `default_prefix`, `remote_base`, `tag`, `label`); the reduction stage's values are the ones it always had (the worker version
hash is unchanged). `start_thread(root, stop_event, namespace, cls=...)` starts either.

**ssh refused.** On 2026-12-04 `colab ssh` answered `Forbidden (HTTP 403): ... the runtime-proxy token may lack permission` on every fresh runtime
(CLI 0.8.0, the latest; `colab exec`, the keep-alive and `colab new` / `stop` worked). A start whose two ssh tries fail now sends the same launch
script through the runtime's Jupyter kernel (`kernel_bash`: one short `colab exec` cell that pipes it to `bash -s`; the worker detaches itself),
event `START-VIA-KERNEL`; such a runtime's 10-minute touch is a kernel connection too. Only when the kernel refuses as well is the start failed
as before (the runtime is stopped, `capacity_backoff_s`). Long work still never goes through `colab exec`.
