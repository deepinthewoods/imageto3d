# Preview app v2 - phase 4 contract (the server runs the pipeline services; Queue tab v1; cut-over)

Extends DESIGN_ORCHESTRATOR.md §1. The principle: **adopt and manage** the three existing daemons; do not rewrite them.

## A. Service manager (`v2/services.py`, driven by the orchestrator thread on the writer server)
- **Services** (name → command, matcher), all started with the repo root as cwd:
  - `supervisor`: `python -X utf8 -u tools/pipeline_supervisor.py run`. Matched by a cmdline containing `pipeline_supervisor.py` and
    `run`.
  - `views`: `python -u tools/view_batch.py run --parallel <settings.view_parallel, default 8>`. Matched by `view_batch.py` and `run`.
  - `convert`: `python -X utf8 -u tools/convert_queue.py --sets-file .codex_jobs/_batch/convert_sets.txt --worker 1` plus `--no-tripo`
    when `settings.tripo == "off"` (2026-11-26: `pixal3d` adds `--backend pixal3d`, `auto_pixal3d` adds `--fallback pixal3d`, `pixal3d_colab` adds `--backend pixal3d_colab`, `auto` adds nothing). Tripo is off in November 2026: there are no credits. Matched by `convert_queue.py`.
- **Adopt before start.** Every 30 s, scan processes with psutil for python processes whose cmdline matches. A match is recorded in
  `.codex_jobs/_app/services/<name>.json` as `{pid, create_time, cmdline, adopted: true|false, since}`.
  - A service is started only when `settings.services.<name>` is true and no instance runs.
  - Two instances of the same service is an error shown in the Queue tab. It is never "fixed" automatically.
- **Start.** Detached (`DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`), stdout/stderr appended to
  `.codex_jobs/_batch/<name>_win.out.log` / `.err.log`, env `PYTHONUTF8=1`. Restarting the web server never stops a service.
- **Stop** (Queue tab button, with a confirmation):
  - `supervisor`: `python tools/pipeline_supervisor.py stop` (its own stop file). It resumes frozen processes on exit.
  - `views`: by PID, after re-checking the PID's cmdline and create_time. Running Codex jobs continue and are re-adopted by the next
    runner through their `.done` markers.
  - `convert`: **graceful only.**
    1. Add a stop-file check to `convert_queue.py`'s loop: `.codex_jobs/_batch/convert_worker.stop` makes it exit before taking the
       next job, and it deletes the file.
    2. The button writes that file. "Stop now" is not offered while a `convert_job.py` child runs.
    3. The adopted old worker without this code can only be stopped by PID when no `convert_job.py` runs.
- **Crash restart.** An enabled service that is not running restarts after 60 s, then 5 min, then holds with an error ("restart
  failed 3 times") until the user presses Start. A clean exit counts too, unless a stop was requested. The convert worker exits by
  itself when idle with no view runner; that is a clean idle exit, and it is restarted only when work appears: staged jobs exist.
- **Settings** in `.codex_jobs/_app/settings.json` (missing keys take defaults):
  `{"services": {"supervisor": true, "views": true, "convert": true}, "view_parallel": 8, "tripo": "off", "layer_workers_present": 1,
  "layer_workers_away": 4, "allowed_hosts": [], "paid_budget_hyper3d": 0}`. The Queue tab edits them.

## B. Convert eligibility (approval = processing request)
- The worker already re-reads `.codex_jobs/_batch/convert_sets.txt` every loop. v2 appends a set id line under a lock (atomic
  rewrite) when the supervisor claims a set the user approved in v2, i.e. when `approve` reaches `approved/`. The set's
  `_gnome`-suffixed ids follow the base pattern: the worker matches on `job.name.split('--')[0]`, so a `<set>_gnome_female` job needs
  its own line or a `<set>*` pattern. ~~Write `<set>` and `<set>_*`.~~ Superseded by I.6: exact ids only, never a wildcard.
- Jobs in `multiview_ready/` or `processing/` whose set matches no pattern show in Approved and Queue as **held: not in the convert
  list**, with **Release**, which appends the lines. Existing `!` excludes are respected and shown.
- Paid work stays under the mode/PAUSE authority. Today the mode is `pause-conversions` (the user's manual pause); v2 never changes
  the mode by itself.

## C. Mode and pause controls (Queue tab header, also a compact indicator in the main header)
- Buttons write `.codex_jobs/_batch/supervisor_mode.json` `{mode, since}`; the supervisor reads it every tick:
  - **Auto** = `views-run`: images always run; conversions only when the user is away.
  - **Pause conversions** = `pause-conversions`.
  - **Pause all** = `pause`.
  - **Run everything now** = `run`.
- Shows the `PAUSE` file (reason, scope, since), the user idle seconds, the layer pool limit and why. If the supervisor is not
  running, the mode has no effect on conversions; the indicator says "supervisor not running".

## D. Supervisor fix (claim lock gap from the phase 1 fix)
`pipeline_supervisor.py` moves race folders into `approved/<set>` before it runs `workflow.py claim` (gate 1, around lines
635-722). It must hold `tripo_pipeline/claim_lock.py`'s lock for the set from before the first move until claim returns. v2
unapprove already takes that lock. The running supervisor picks this up only after a restart; the Queue tab offers **Restart**,
which runs stop and then start.

## E. Queue tab v1 (extends v0)
1. **Services**: name, state (running, adopted or started, stopped, crashed, held), PID, uptime, last 20 log lines (expandable),
   Start / Stop / Restart.
2. **Mode / pause** (section C), **disk free**, **credits**:
   - Tripo: "off (no credits this month)" plus a **Check balance** button. It runs `node tools/tripo_pipeline/studio.mjs balance` only
     when no `convert_job.py` runs, because it uses the same browser profile; the result is cached in `.codex_jobs/_app/credits.json`.
   - Hyper3D: the last balance recorded in any `studio_submission.json` (`balances`), with its time.
3. **Views** (`.codex_jobs/_batch/tasks` and `status`): counts by state; running tasks with elapsed time; failed tasks with the last
   job's log tail and **Retry**. Retry sets the status to `pending` with attempts 0; it is the runner's own resume path.
4. **Conversions**: the current job and module (from `convert_locks/*.lock` holders and the module locks), the
   `convert_events.log` tail, jobs with `.fails` > 0 with **Reset** (deletes the `.fails` file), and held jobs with **Release**.
5. **Holds** (supervisor_state.json `holds`): reason and set. **Accept** uses the supervisor's existing accept path where one exists
   (`accept_drift` for colour drift); others link to the Approved modal. Read the supervisor code to see what each hold kind needs.
6. **Layer builds** (phase 3 table).

## F. Approved tab progress
Per race/module, the unit status: views x/4 from the task status files, `held` with the reason, `not in convert list`,
`converting <step>`, `failed` with the error. Badges on cards: `views 3/11`, `converting 2/11`, `held`, `failed`.

## G. Cut-over (needs the user's OK; Claude runs it)
1. Commit everything. Write `tools/preview/v2/CUTOVER.md` with these steps and a rollback.
2. Stop the old site: the python process running `tools/preview/serve.py`, by PID after checking its cmdline.
3. Start v2 on port 8765, detached: `python -X utf8 -u tools/preview/v2/server.py --port 8765 --manage-services`. Tailscale serve already
   forwards to 8765. (Service management is off without `--manage-services`; see H.)
4. v2 adopts supervisor, views and convert. Check the Queue tab.
5. Restart the supervisor from the Queue tab, so it picks up the claim-lock fix in section D.
6. **Rollback:** stop v2 by PID and start `python -u tools/preview/serve.py`. The services keep running either way.
- Optional: `tools/preview/v2/install_logon_task.ps1` registers a Windows scheduled task, "Imageto3D Preview", that starts v2 at
  logon. The user decides whether to run it.

## H. Integration contract (phase 4B; uses the part-A modules settings, services, credits, convert_list, modes)
### Orchestrator
- **Services thread.** A second daemon thread on the writer server runs `services.tick(root, settings.load(root))` every 30 s. The
  first psutil scan takes about 6 s, which is why this is not part of the 3 s loop.
  - It keeps the last snapshot in memory for the API.
  - HTTP start/stop/restart requests run on this thread, never on the HTTP thread, because `stop(wait=...)` blocks.
- **Convert list.** v2 `approve` into `approved/` (direct, and provisional -> approved) calls `convert_list.add_sets(root, [set])`
  after the move, writing the exact family ids of I.6 (no wildcard). If that fails the response carries a warning and the move stands.
- **Settings.** `settings.load` becomes the only settings reader: replace the orchestrator's direct reads of settings.json for
  `layer_workers_*` and `build_stall_minutes`.

### GET /api/v2/queue (extends phase 3)
Adds these keys:
- `services`: `services.status`.
- `mode`: `modes.snapshot` (mode, pause, idle_seconds, supervisor_running).
- `credits`: `credits.snapshot`.
- `disk`: free bytes on the root drive.
- `views`: `{counts: {state: n}, running: [{name, job, elapsed}], failed: [{name, attempts, log_tail}]}`, from
  `.codex_jobs/_batch/tasks` and `status`.
- `conversions`: `{current: [{job, module, holder_pid}], events_tail: [...], fails: [{job, count}], held: convert_list.held_jobs}`.
- `holds`: from supervisor_state.json, as `[{key, reasons, set}]`.
- `settings`: `settings.load`.

### POST /api/v2/queue ops (extends phase 3)
| op | args | effect |
| --- | --- | --- |
| `service` | `{name, action: start\|stop\|restart}` | restart keeps PAUSE (part A) |
| `mode` | `{mode: auto\|pause-conversions\|monsters-only\|pause\|run}` | |
| `settings` | `{patch}` | 400 with the `SettingsError` problems |
| `check_tripo` | | |
| `release` | `{set}` | `convert_list.add_sets` |
| `view_retry` | `{name}` | status -> pending, attempts 0, jobs kept |
| `convert_reset` | `{job}` | deletes `convert_locks/<job>.fails` |
| `convert_with_views`, `view_exclude`, `view_regenerate` | `{set, race, module[, view]}` | the user's view choices (H.2, 2026-11-28) |

Every op uses the existing token/host rules and is logged as an event.

### Approved tab progress (catalog)
- Each unit gets `progress`:
  - `views_done` / `views_total`, from the view task status;
  - `held_reason`: a supervisor hold, `not in convert list` or `excluded`;
  - `converting_step`, from the module lock holder and `module_conversion`;
  - `error`.
- Card badges: `views a/b`, `converting n/m`, `held`, `not in convert list`, `failed`.

### Frontend
- **Queue tab v1.** These sections sit above the phase 3 task table:
  1. Services, with Start / Stop / Restart and log tails.
  2. Mode buttons with plain labels: Auto (images always, conversions when away), Pause conversions, Pause all, Run everything
     now. A pause chip shows the reason and since when.
  3. Credits with Check balance, and disk free.
  4. Views: counts, running, failed with Retry.
  5. Conversions: current, events tail, fails with Reset, held jobs with Release.
  6. Holds.
  7. Settings: an editable form for `view_parallel`, `layer_workers_present`, `layer_workers_away`, `build_stall_minutes`,
     `tripo` (off/auto/pixal3d/auto_pixal3d/pixal3d_colab, 2026-11-26) and the services toggles (supervisor, views, convert, colab; `colab` defaults to off).
- **Header.** A compact status chip (`mode · paused? · services ok/n problems`) that links to Queue.
- **Approved modal.** Shows `progress` per unit, plus Release when a set is held as not in the convert list.

### H.2 View choices in the Approved modal (user request 2026-11-28; `actions.py` "view choices", `progress.view_choices`)
The USER decides per race/module what happens with its views; agents never call these ops. Three more ops of POST /api/v2/queue (token /
host rules and the event log as for every op; refusals are 409 `views` with the reason, `busy` while a Codex job launches, 400 for a
malformed request, 404 for an unknown set / unit):

| op | args | effect |
| --- | --- | --- |
| `convert_with_views` | `{set, race, module}` | convert with the views that exist: three (one non-front view missing) or two (front + back) |
| `view_exclude` | `{set, race, module, view}` | "Don't use": set a non-front view aside, then as `convert_with_views` with what remains |
| `view_regenerate` | `{set, race, module, view}` | set the view aside and have the module's views task generate it again |

- **Allowed** only while the set is in Approved, the unit's job is in `processing_views/`, no Codex job of the module is `launching` /
  `running`, and nothing of the module's conversion exists under `models/`. A job in `multiview_ready/` is refused: `workflow.py ready`
  froze its `view_hashes` and each `views_omitted.json` sha256 in the job record, so nothing may change under it. The supported view sets
  are exactly the ones of `tools/tripo_pipeline/views_omitted.py` (`progress.omission_for`); e.g. front + one three-quarter is refused.
- **What `convert_with_views` / `view_exclude` write** (all under the set's decision lock; a failure before the marker puts everything back,
  and the op is safe to repeat):
  1. the module's live views task(s) are withdrawn the view runner's own way: the descriptor moves from `tasks/` to
     `.codex_jobs/_batch/tasks_withdrawn/` (a task without its descriptor is never launched), the status file stays with its `jobs` history
     and becomes `{state: "cancelled", reason: "task withdrawn: user chose to convert with N views (Approved tab)", state_before, replaced_by}`.
     After the move the statuses are read again: a `running` task (or a `launching` one that did not settle in 3 s) puts the descriptors back
     and answers 409 `busy` (the runner writes `launching` before it re-reads the descriptor, so one of the two sides always sees the other);
  2. `view_exclude` only: `<view>.png` moves to `<race>/.concept_notes/<module>_<view>.excluded-<stamp>.png` (never deleted, never a view);
  3. `views_omitted.json` `{omitted, reason: "user chose to convert with N views (Approved tab)", date, chosen_by, views}` (validated by
     `views_omitted.parse` before it is written);
  4. a stand-in task `views--<job prefix>--<race>--<module>-chosen<N>v`: outputs = exactly the views used, the original prompt with a note
     not to generate the omitted view(s), `chosen_views` = what was chosen. Its status is written `done` BEFORE the descriptor (the runner
     never sees it pending) with `checks` = the framing flags of each view (`tools/check_framing.py` against the job's frozen base, what
     `view_batch.complete` records).
- **Why a stand-in and no supervisor change:** gate 2 of `pipeline_supervisor.py` only acts on jobs that have task descriptors (the set
  trash relies on it) and reads the framing record from a task's status. With the stand-in the module is an ordinary finished module with
  a `views_omitted.json`: no "views task failed" hold (the failed task has no descriptor any more), the usual image / framing / colour
  checks on the views that are used, `workflow.py ready`, then the convert list and the worker as always. The set trash withdraws the
  stand-in like every descriptor. Tests: `tools/test_pipeline_supervisor.py` (`choose_views`), `test_phase4b.py` `ViewChoicesTest`.
- **`view_regenerate`** moves `<view>.png` to `.concept_notes/<module>_<view>.regenerated-<stamp>.png` and sets the status of the module's
  newest live views task to `pending`, attempts 0, jobs kept (the `view_retry` rule for any state but launching / running). The runner's
  resume path then starts a normal Codex job for the missing outputs only, with the other views as references; gate 2 clears the job's hold
  while a task is not done and evaluates the job again (framing, colour drift: accepted drift is hash-bound, so a new image is checked
  anew) when it is. On a three- / two-view module the task is the stand-in, so an omitted view is never generated again. Refused when the
  task has no prompt or does not write that view.
- **`unit.progress`** (units whose job is in `processing_views/` or `multiview_ready/`, else null): `convert_with` `{views, omitted}` |
  null, `convert_with_blocked` (the reason, when the views are incomplete and cannot be converted as they are), `view_actions`
  `{view: {exclude: {views, omitted} | null, exclude_blocked, regenerate: bool, regenerate_blocked}}`, `views_blocked` (a reason that blocks
  every choice), `views_omitted` (the marker's views). The same function (`progress.view_choices`) decides in the op.
- **Frontend** (`approved.js`): "Convert with N views" in the unit's progress line; "Don't use" / "Regenerate" as hover buttons on each
  view image (click on the image is still full size); each asks with `confirmDialog`; a blocked button is dimmed and says why.

### H.1 Backend as built (phase 4B; additive: nothing above changes meaning, these are the exact shapes)
- **`--manage-services`** (server flag, default OFF; `create_server(manage_services=...)`). Only a writer server with the flag runs the services thread
  (`orchestrator.ServiceManager`, tick every 30 s, the first one at start). Without it nothing adopts, starts, stops or signals a service, and the
  `service` op answers **409 `code: "services_off"`**, error `service management is off (start the server with --manage-services)`. CUTOVER.md and
  `install_logon_task.ps1` pass the flag.
- **`GET /api/v2/state`** adds `status = {mode: {mode, label, since}, paused: false | {reason, since, scope}, services: null | {ok, problems: [text]},
  queue_health, pause_reason, services_problems}` (the shape the phase 4 client reads; `pause_reason` / `services_problems` are flat copies).
  `services` is `null` without `--manage-services`; `problems` come from the last tick: states `duplicate` / `held` / `crashed`, and an enabled
  service that is `stopped` without a stop request (`<name>: not running`) or `waiting` for anything but the supervisor's first tick
  (`<name>: not started (...)`); `ok` = no problems. With the flag `services` also carries `managed: true` and `scanned` (false until the first
  services tick: the header can say "services scanning..."). `state.server` adds `manage_services` and `pid` (CUTOVER.md checks them).
- **`GET /api/v2/queue`** keys:
  - `services`: without the flag `{managed: false, message, services: {}, convert_jobs: null, errors: [], problems: null}`; with it
    `services.status(...)` = `{services: {name: {name, enabled, state, message, pid, uptime, adopted, since, error, fails, restart_in, stop_pending,
    duplicates, command, running_command, command_differs, convert_jobs, logs: {out_file, err_file, out, err, events}}}, convert_jobs: null, errors,
    hold, settings}` plus `{managed: true, scanned,
    last_tick, interval, pending: [{id, name, action, time, running?}], events: [{time, kind: "tick"|"request", text, request?, name?, action?, ok?,
    pending?}], manager_errors, problems}`. A service request's outcome is the `events` entry with its `request` id.
  - `mode`: `modes.snapshot` (`{mode: {mode, since, label}, pause, idle_seconds, idle_source, away, supervisor_running, supervisor_pid, warning}`).
  - `credits`: `credits.snapshot` (`{tripo: {mode, text, credits, checked_at, ok, error}, hyper3d: {credits, at, stage, source}}`, reused 20 s) plus
    `check: {running, started, finished, last}` (`last` = `{status: ok|busy|error, credits?, checked_at?, message?}`).
  - `disk`: `{free, total, path}` (bytes).
  - `views`: `{counts: {state: n}, by_kind: {views|fronts|concepts: {state: n}}, running: [{name, job, started, elapsed}], failed: [{name, attempts,
    job, exit, log_tail}], total}` (log tail = `.codex_jobs/<job>/log.txt`).
  - `conversions`: `{current: [{job, module: "race/module"|null, holder_pid, step}], events_tail: [lines], fails: [{job, count, stuck}],
    held: convert_list.held_jobs, excludes: ["!..."], max_tries: 3}` (`stuck` = count >= the worker's MAX_TRIES: it no longer takes the job).
  - `holds`: `[{key, reasons, set, job, gnome, drift, images}]` (`job` = the key when it is a job folder name, else null; `drift` = a colour DRIFT
    reason; `images` = `[{path, sha256, race}]` of the drifted images inside the hold's scope with their CURRENT digests, `[]` without drift: exactly
    the pairs `accept_drift` accepts).
  - `settings`: `settings.load`; `settings_health`: `settings.health` (`{error, problems, source: file|defaults|last_valid|none, hold_starts}`).
  - `convert_hold`: `services.hold_state` (`{since, reason, owner_pid, owner: "this server"|"another live process"|"a process that exited",
    message}`) or null (I.1).
- **`POST /api/v2/queue` ops** (all logged as queue events, kind `op`):
  - `service {name, action}` -> `{ok, pending: true, request, name, action}`; 400 for an unknown name / action; 409 `busy` while a request for that
    service is waiting or running; 409 `services_off` without the flag. Stop / Restart of the supervisor write the conversion hold first (I.1;
    the old PAUSE is also put straight back after the exit). Stop of the convert worker follows I.2 (pending until the worker exits; never killed
    on a timeout).
  - `mode {mode: auto|pause-conversions|monsters-only|pause|run}` -> `{ok, mode: modes.read_mode}` (auto writes `views-run`; `monsters-only` keeps monster conversions available while pausing character conversions).
  - `settings {patch}` -> `{ok, settings}`; a bad patch is **400 with `problems: [...]`** and writes nothing. New `allowed_hosts` are accepted at once
    (removing one needs a restart); with the flag the services thread ticks at once.
  - `check_tripo` -> HTTP 200 in the `credits.check_tripo` shape: `{ok: true, status: "running", pending: true}` when the check started on its
    worker thread, `{ok: false, status: "busy", message}` while a check runs, the Tripo browser lock (I.3) is held or a `convert_job.py` /
    `studio.mjs` of this checkout runs. Only exit 0 with a numeric `credits` counts; anything else is `error` and keeps the last good balance. The
    result (up to ~300 s
    later): `queue.credits.check.last` (`{status: ok|busy|error, credits | message}`) and, when ok, `queue.credits.tripo.credits`.
  - `release {set}` -> `{ok, set, added, present, excluded, warning?}`; 400 for a name outside `serve.NAME`; 404 unless the set EXACTLY is the set
    of a staged job (`catalog.job_set` of its folder name) or a catalog set (a prefix such as `plate` of `plate_01` is not); writes the family ids
    of I.6 plus the exact prefix of each staged job of the set; `warning` when a `!` exclude still matches.
  - `accept_drift {key, images: [{path, sha256}], note?}` -> `{ok, key, accepted: [{path, sha256}], already: [...], advance}`: the Accept of a
    colour-drift hold (E.5). Each image must be one of the hold's `images` (400 otherwise; 404 for an unknown hold) and its current bytes must
    hash to the given sha256 (409 `changed`). The digests are appended to `.codex_jobs/_batch/advance.json` `accepted_drift` in the supervisor's
    own format (`{sha256, image, note, date}`, as `pipeline_supervisor.py accept-drift`); the supervisor re-opens the hold at its next pass.
  - `view_retry {name}` -> `{ok, name, state: "pending", attempts_before, jobs}`; only a `failed` task (400 otherwise), 404 for an unknown task.
  - `convert_reset {job}` -> `{ok, job, count_before}`; 404 when the job has no `.fails` file.
- **Approve -> convert list.** Direct approve, provisional -> approved, the legacy promote and a Recovery Complete of an interrupted legacy
  approve add the exact family ids of I.6; the response carries
  `convert_list: {added, present, excluded} | null` and, on a failure or a matching exclude, a `warning` (the move stands).
- **Unit progress** (`item.units[*].progress`; `null` only on a fresh single-set derivation): `{views_done, views_total, views_state, views_task,
  views_attempts, fronts_state, fronts_task, held_reason, held_kind, held_detail, converting_step, converting_pid, convert_fails, error}`.
  - views: in `processing_views` from the newest `views--<job prefix>--<race>--<module>[-suffix]` task (total = its outputs + the views already there,
    4 without a task; done = the views present, all when the task is `done`); before claim 0/4 plus `fronts_state` of `fronts--<set>--<race>*`;
    past views done = total.
  - `held_kind` / `held_reason`: `supervisor` (the hold reasons that name this unit, or the job-wide ones; gate-1 set holds for unclaimed races) >
    `held_conversions` (`held for review (held_conversions/)`) > `excluded` (`excluded`, `held_detail` names the pattern) > `convert_list`
    (`not in convert list`).
  - `converting_step` (only while the job lock and the module lock have a live holder): `submitting`, `<backend>: <stage|status>` from
    studio_submission.json, `reducing`, `post-processing (split / align / winding)`.
  - `error`: the unit's conversion error, else `views task failed after n attempt(s): <task>`, `fronts task failed: <task>`, or (at >= 3 `.fails`)
    `conversion failed n times; the convert worker no longer takes this job (Reset in the Queue tab)`. 1-2 fails only set `convert_fails`.
- **Approved card badges** (with progress): `reduced a/b` (as before), `views a/b` (units whose views are complete; only while some are not),
  `converting n/m` (units in processing not yet converted), `held n` (supervisor + held_conversions), `not in convert list`, `excluded from convert
  list`, `failed n` (status failed or a progress error), plus the plain `ready n`, `missing n`, `pin missing n`.
- **`card.progress`** (Approved tab) = `{race: {module: {status, views_done, views_total, held_reason, converting_step, error}}}` (the unit progress
  record above, trimmed); a bare status text only when a derivation carried no progress (the client accepts both).
- Settings: `settings.load` is the only reader (orchestrator pool limits and `build_stall_minutes`, builds' stall check, the server's `allowed_hosts`).

## I. Paid-safety mechanisms (phase 4 review fixes, review_v2_phase4_20261125; shared by the daemons and v2)
These names and semantics are fixed. Both the daemon-side fixes and the v2-side fixes implement them.

1. **Conversion hold: `.codex_jobs/_batch/CONVERT_HOLD`.** JSON `{since, reason, owner_pid, owner_create_time}`.
   - **Who writes it.** v2's service manager writes it (atomically):
     - BEFORE it stops or restarts the supervisor;
     - at manager start, before it starts or adopts a convert worker.
   - **Who removes it.** The manager removes it only when the supervisor is running AND has completed a tick after the last
     (re)start. The supervisor writes `.codex_jobs/_batch/supervisor_tick.json` (`{pid, create_time, time, mode, paused}`) at the end of
     every tick, so "completed a tick" means the file's pid is the current supervisor and its time is after the hold's `since`.
   - **Without a supervisor.** If the supervisor is disabled or held, the hold stays. Conversions then need the supervisor running;
     this is documented.
   - **Stale holds.** A hold whose owner pid/create_time is dead and older than 10 min may be cleared by the next manager start, which
     then writes its own.
   - **What readers do:**
     - `convert_queue.py` starts no job while CONVERT_HOLD or PAUSE (scope conversions) exists, the same as PAUSE today.
     - `convert_job.py` waits, logging once, while CONVERT_HOLD or PAUSE (scope conversions) exists before EVERY paid step: Tripo
       submit, Hyper3D submit, and Hyper3D collect with --allow-paid. Today it only waits before a new submission. A collect of an
       existing submission must wait too.
     - Heavy local steps are still governed by the supervisor's freeze as today.
2. **Per-worker graceful stop.**
   - **The request.** `.codex_jobs/_batch/convert_worker<N>.stop` with `{pid, create_time, request, time}` naming the worker process
     to stop.
   - **Which worker obeys.** Worker N honours only a file naming its own pid and create_time. A file for a dead process is deleted by
     the manager.
   - **The worker's response:**
     1. On honouring it, the worker writes `convert_worker<N>.stopping` (`{pid, time}`).
     2. It finishes its current job, including finish() and offload.
     3. It exits, then removes both files.
   - **The manager.** It waits for the process to exit and never kills on timeout; a stop just stays pending, visible in the Queue.
   - **Legacy workers** (no stop support, i.e. the live worker at cut-over) are stopped only when no `convert_job.py` of this checkout
     runs AND the worker's last event in `convert_events.log` is `PAUSED`, `IDLE` or `LOW DISK` after its last `CONVERT`. That means it
     is sleeping. Otherwise the stop stays pending.
3. **Tripo browser lock: `.codex_jobs/_batch/browser_tripo.lock`.** A cross-process byte lock in the style of `claim_lock`, taken by
   every python caller of `tools/tripo_pipeline/studio.mjs` around each call:
   - convert_job's studio calls;
   - `convert_queue.tripo_balance`;
   - `v2.credits.check_tripo`, which returns `busy` immediately on contention.
4. **Hyper3D browser lock** (`.codex_jobs/_batch/browser_hyper3d.lock`):
   - It moves down into the function(s) that actually open the Firefox profile (`native_browser` / `workflow.py` profile launch), so
     every entry point is covered.
   - It is re-entrant within one process (module-level depth counter), and the process that opens the profile holds it.
   - Lanes and parents never hold it while waiting on a child.
   - **Paid-record lock:** each output dir gets `.record.lock`, held for the whole submit / collect / inspect command. A second command
     on the same output stops with `another process is handling this output`. The record is re-read after acquiring the lock, and
     record creation is exclusive.
5. **View runner single instance.**
   - **Instance lock:** `tools/view_batch.py run` takes `.codex_jobs/_batch/view_runner.lock` (byte lock); a second instance exits.
   - **Launch reservation:** before Popen it writes the task status `{state: "launching", job, started}`. On (re)start, a `launching`
     task whose `.codex_jobs/<job>` (or monster root job dir) exists is adopted as running; otherwise it goes back to `pending`.
6. **Convert list without wildcards.** Approve and Release write exact ids only:
   - `<set>`, plus `<set>_<race>` for every race in `base_views/*/palette.json`. These are the only family job names the supervisor
     creates.
   - Release accepts only a set id that exactly equals a staged job's set (via `catalog.set_of`) or a catalog set. One name grammar
     (`serve.NAME`) is used for approve and release.
   - Existing user patterns (e.g. `plate_basic_05*`) are left as they are.

### I.7 As built on the v2 side (review_v2_phase4_20261125)
- **Conversion hold (I.1)**, `services.py`: `begin_management` (the services thread's first step) writes ours, replacing a dead owner's hold and
  never touching a live other owner's; `stop` / `restart` of the supervisor renew it BEFORE `pipeline_supervisor.py stop`; every tick re-asserts
  it while no supervisor (exactly one verified instance) runs, so a crashed or disabled supervisor also holds conversions. The tick removes it
  only when it is ours (or a dead owner's older than 10 min) and `supervisor_tick.json` names the running supervisor (pid, and create_time
  when present) with a `time` (epoch, or ISO) after the hold's `since_unix`. The file is `{since (ISO, ms), since_unix, reason, owner_pid,
  owner_create_time}`. Start order: supervisor, views, then the convert worker only once the running supervisor ticked after its own start
  (a user Restart of the worker is not delayed; the hold covers it).
- **Process identity (F5)**: `services.identify` parses the interpreter options (`-c` / `-m` / stdin = no script), the exact script path of this
  checkout, the sub-command (`run`; `run --dry-run` is not the daemon), `--root` (supervisor) and `--worker` (`N`, `=N`, argparse prefixes, last
  wins, default 1). Unresolvable relative scripts are `unverified`: never adopted or signalled, and they block a start, as do a held
  `supervisor.lock` / `view_runner.lock`. Signals go to one re-verified `psutil.Process` handle. The server keeps `server.lock` while the services
  thread is still running at shutdown (`ServiceManager.stop` returns False), so no second manager can start.
- **Convert stop (I.2)**: `convert_worker1.stop` = `{pid, create_time, request, time}`; the shared `convert_worker.stop` is never written (and
  removed when no stop is pending). Legacy = the worker started before the current `convert_queue.py` was written, or that file lacks
  `.stopping`. Every tick re-evaluates a pending stop; nothing is killed on a timeout. Stop/stopping files naming a dead process are deleted.
- **Tripo browser lock (I.3)**: `credits.check_tripo` holds `browser_tripo.lock` (claim_lock-style byte at 1 << 20) around `studio.mjs balance`
  (busy at once on contention); `TripoCheck.request` probes it first. credits.json writes are per-key read-merge-writes under
  `.codex_jobs/_app/credits.lock`.
- **View runner (I.5)**: the manager probes `view_runner.lock` before starting a runner; `launching` tasks count as running in the Queue.
- **Convert list (I.6)**: the family ids are `<set>`, `<set>_<race>` for every `base_views/*/palette.json` race and `<set>_<gnome family>`
  (`<set>_gnome`, the historical gnome-only job name that catalog.job_set and finish_sets.set_of map back to the set). `convert_list.NAME` is
  `serve.NAME` (a test compares them). `has_work` (waking an idle worker) uses `convert_list.eligible_jobs`: listed, fewer than MAX_TRIES fails,
  at least one module that is unconverted and not held by a live module lock.
- **Settings (F16)**: a missing file = defaults; an unreadable / invalid existing file keeps the last valid policy of the process; with none,
  `settings.health().hold_starts` makes the manager start nothing. An invalid `services.<name>` flag counts as the last valid flag or off.
- **Aligned approve (F11)**: under the publish locks, right before ready.json, the pinned GLB is rehashed and the module / bare fingerprints are
  recomputed against the pointers just read: a change is 409 `stale`.
- **Queue recovery (F12)**: every new database identity merges the surviving attempts by attempt identity (`taskqueue.adopt_attempt`:
  inserted / known / merged into a queued-failed-cancelled-done row / conflict), whatever rows it holds. run_task writes its result only after
  the builder exited (`builder_pid`, `builder_create`, `builder_exited`; a log write failure drains the pipe and waits); a result whose builder
  still runs keeps the slot (orphan).
- **Legacy recovery (F13)**: the promotion is located by its mark in `approved/<set>` and in every claimed job folder; a claimed promotion
  cannot be rolled back (409), several places are ambiguous (409), an intent without a promotion id is never completed by folder name (409,
  manual check). Complete applies the convert-list update.
- **Damaged sets (F14)**: record fields of the wrong type are ignored and listed as unit warnings; a job / model folder whose scan raises, or a
  set whose derivation raises, becomes a damaged set (`derive_error`, read-only, badge `damaged: ...`) that reconcile skips (no queueing,
  cancelling or revoking because of it).
- **Progress (F19)**: a unit's views task must write into the unit's own job folder (its outputs' `<job>/<race>/<module>/<view>.png`); a failed
  task's log is read under the launcher's project (`"launcher": "monsters"` = `$IMAGETO3D_MONSTERS` or `characters/monsters/aaa`).

### I.8 Click-time paid gate (phase 5 review finding 2): `tools/paid_gate.py`
- **Why.** A caller's gate check before spawning is not enough: the child can wait minutes for the browser profile or a provider
  stage before it clicks.
- **The re-check.** Every paid-capable child calls `paid_gate.check()` immediately before writing a credit-capable intent and before
  the click. That covers the Hyper3D submit/geometry/texture clicks in rodin_backend, and the Tripo submit in studio.mjs callers.
- **How the caller passes the gate.** Through the env var `IMAGETO3D_PAID_GATE` (`paid_gate.env_for(root, override_pause, cmd)`):
  - The base checks are CONVERT_HOLD (never overridable) and PAUSE covering conversions (ignored only with `override_pause`).
  - The optional `cmd` adds an extra check. The monster lane passes its mode/idle/Run-now gate as a CLI here.
  - No env var means a manual run: the explicit `--allow-paid` is the authority.
- **On a closed gate.** The child raises `GateClosed`, leaves the record unchanged (no intent written, nothing clicked) and exits
  `paid_gate.EXIT_GATE_CLOSED` (4).
  - `convert_job.py` treats exit 4 as "wait for the gate and resume".
  - The monster lane requeues the task (not a failure; waiting reason shown).

### I.9 As built: phase 4 review rows left open at 8ebc5cd (review_v2_phase5_20261125 rows 2, 3, 6, 12, 17, 18, 20; v2 side)
- **Hold release bound to the supervisor generation (row 2, amends I.1).** The hold file gains `retiring: [{pid, create_time}]`: every
  supervisor a stop / restart is sent to is named there BEFORE `pipeline_supervisor.py stop` runs (`services.assert_hold(..., retiring=inst)`);
  a rewrite (a renew, a manager start, a stale replacement) keeps the entries whose process still lives. `release_hold` removes the hold only
  when, besides the I.1 tick rule, the ticking supervisor is NOT a retiring one, the supervisor record has no stop pending for that very
  process (the restart transition completed) and no legacy convert drain needs the hold (`services.release_blocker`). A failed `stop`
  command leaves its supervisor in `retiring` (fail closed: Restart it, or start a successor). `hold_state` adds `retiring: [pid]` and its
  message names the generation it waits to be replaced.
- **Startup hold before the monster dispatcher (finding 2 coordination).** `ServiceManager.hold_asserted` (threading.Event) is set by the
  services thread right after the startup hold exists (ours, or a live other owner's); a failed write is retried every 5 s before any tick or
  request runs. The monster dispatcher waits for it.
- **Family namespace (row 3, amends I.6).** Approve (direct, provisional -> approved, and the legacy promote's set id) refuses a set id with
  **409 `code: "namespace"`** (`actions.NamespaceTaken`, `convert_list.namespace_conflict`) when the id is a recorded family id of another
  set, ends in `_<race>` / `_<gnome family>` of an existing set (a concept-stage folder, a recorded set, a job's set prefix or a models/
  folder), or when an independent set `<id>_<race>` exists (a concept-stage folder or a recorded set). `add_sets` records the approved /
  released sets and the family ids it writes in `.codex_jobs/_app/set_namespace.json` = `{sets: {S: time}, families: {S_<race>: S}}` and never
  writes a family id that is an independent set or another set's family id: such ids come back in `skipped: {set: [{id, reason}]}` (the
  approve response turns them into a `warning`). `catalog.job_set(name, races, root, parent)` uses a recorded owner first: the job record's
  `parent_set` (when a claim writes one), else set_namespace.json; only an unrecorded id falls back to the suffix rule.
- **Legacy worker drain (row 6, amends I.2).** For a legacy worker the manager writes the conversion hold FIRST (record `drain_hold: true`;
  release_blocker keeps the hold while the drain is pending), waits until no convert_job.py of this checkout runs and the event log says the
  worker sleeps, then `services.frozen_stop`: the verified handle is SUSPENDED, the frozen worker is re-checked (no child process, no
  convert_job.py, no `convert_locks/*.lock` naming its pid, still asleep in its log) and only then terminated; if anything shows it woke it is
  resumed untouched and the stop stays pending. Nothing is killed on a timeout.
- **Older view runner (row 17).** `services.legacy_runner` = no launch reservation (`'launching'` missing from view_batch.py, started before
  the file was written, or view_runner.lock not held). Its Stop / Restart goes through `frozen_stop` too: allowed only while every child is a
  `codex_imagegen.sh <job>` that a status file already records as running / launching and there is no other child; otherwise pending, and
  every tick re-evaluates a pending views stop. A current runner is still stopped at once (its reservation covers the gap). CUTOVER.md orders
  the cut-over: drain the legacy convert worker, replace the view runner, only then restart the supervisor; its listener stop and its drain /
  runner checks are a script (exactly one listener; script path resolved against the process's cwd = this checkout).
- **Queue repair liveness (row 12, amends F12).** `orchestrator.receipt_builder(result, claim, row, now)` is the one rule for "a receipt whose
  builder may still run", used by `_check_active` and by `adopt_claims` (a replaced / repaired database): an attempt with such a receipt is
  adopted as `orphan` with the receipt's builder recorded (slot taken), never skipped. A `kill_requested` orphan with an early receipt is
  killed (`_kill(task, result)` targets the builder the receipt names) instead of being held as `alive`.
- **Service request ids to the end (row 18, server side).** A request whose first outcome is `pending: true` stays in `queue.services.pending`
  (`{id, name, action, time, running: true, waiting: true}`) until it ends. `services.tick` returns `completed: [{name, request, action, ok,
  pending: false, text}]` for pending stops / restarts that ended (the request id is the record's `stop_request_id`); the manager turns each
  into the terminal `events` entry `{kind: "request", request, name, action, ok, pending: false, text}`. A request that ends without such a
  record (the service no longer shows `stop_pending`) gets its terminal event from the status; a new request for the same service supersedes
  a pending one (terminal text `superseded by request N`). Drift decisions: `accept_drift` writes advance.json under the byte lock
  `.codex_jobs/_batch/advance.lock` (claim_lock style, offset 1 << 20) and re-reads its digests after the write; the supervisor takes the same
  lock around its own advance.json read-modify-writes (auto-waiver, `accept-drift`).
- **Tripo profile reservation (finding 8 follow-up, amends I.3 / I.7).** `credits.check_tripo` and `tripo_browser_busy` use
  `tripo_browser_lock.tripo_browser_lock(root, wait=0)` (the checkout lock AND the reservation keyed by the resolved Firefox profile; busy at
  once) and pass the env it yields (`IMAGETO3D_TRIPO_PROFILE_LOCK` / `_TOKEN`) to the `node studio.mjs balance` child; the old bare byte lock
  around a bare node call would make studio.mjs wait on its own reservation. Tests set `XDG_DATA_HOME` to the temp root, so they never touch
  the real profile's reservation. `services.python_script` is `tools/proc_cmdline.python_script` (loaded by path; the local copy is the
  fallback), the parser the supervisor uses.
- **Wake-up predicate (row 20).** `convert_list.eligible_jobs` asks the worker's own read-only predicate `convert_queue.job_eligible(root,
  job_name) -> (bool, reason)` (imported lazily, `worker_predicate`); without it, its copy of the rule: a free module AND (no live job-lock
  holder, or in processing/ another worker's convert_job holds one of its modules). A held job lock with every module free is no work. Each
  entry adds `reason`.

### I.10 As built: pre-cut-over review (review_v2_recheck_cutover_20261125 findings 1, 2, 7, 20 and the phase-4 row 6 residual)

**Drain without a deadlock (finding 1).** Stopping intake and draining a job are separate. Files, all under `.codex_jobs/_batch/`:

| File | Writer | Meaning |
|---|---|---|
| `CONVERT_HOLD` | manager | intake stopped (I.1); written FIRST |
| `CONVERT_DRAIN` = {since, since_unix, reason, owner_pid, owner_create_time, worker: {pid, create_time}} | manager (`services.write_drain`), only after the hold | gate-waiters leave; the file alone also closes the gate (`convert_job.conversion_gate`, `convert_queue.conversions_blocked`) |
| `gate_wait/<pid>.json` = {pid, create_time, job, module, step, since} | `convert_job.py` while it is blocked in `wait_for_gate` / `wait_for_child_gate` | nothing paid in flight in that process; removed when it leaves the gate |
| `drain_exits/<pid>_<ms>.json` = {pid, create_time, ppid, job, module, step, reason, time, fails_before, parent_aware, lock_released} | `convert_job.leave_for_drain` | one drain exit; consumed by `services.settle_drain_exits` |
| `convert_drain.log` (JSON lines) | manager | what was restored per job |

- `convert_job.py`: blocked at the gate with `CONVERT_DRAIN` present, it releases the module lock it holds, writes
  `deferred.<race>/<module>` = {time, step, reason, pid} into the job record (no state change; removed when the module converts), records the
  exit and exits **76** (`DRAIN_EXIT`; 75 is a busy Tripo browser profile). A process past its gate is never affected.
- `convert_queue.py` (current): sets `$IMAGETO3D_DRAIN_AWARE` for its children, reports exit 76 as `DEFERRED <job>` (no `.fails`, no
  fallback backend, no balance re-read) and starts nothing while `CONVERT_DRAIN` exists.
- Manager (`services._convert_stop_step`, legacy worker): hold, then drain file, then per tick
  1. no `convert_job.py` runs and the worker sleeps -> `frozen_stop` with the strict check of I.9 (unchanged);
  2. else, when the worker keeps taking jobs (`_cycling`: a drain exit of a child whose parent is not drain-aware) -> `frozen_stop` with
     `_drain_idle_problem`: frozen, its children are waited for while they are leaving (at the gate, or younger than `DRAIN_YOUNG`; at most
     `DRAIN_SETTLE`), it must have NO child and its last event must be in `DRAIN_SAFE_EVENTS` (PAUSED / IDLE / LOW DISK / `CONVERT ` /
     FAILED / DEFERRED / SHARED / HOLD / BALANCE / PARTIAL / OWNER; never CONVERTED / FINISH / OFFLOAD / an exit announcement, after which
     the worker moves sets in-process). A child doing real work makes it resume and wait;
  3. else wait (the message says whether a job works or gate-waiters are leaving).
- `services.settle_drain` (end of every tick, end of `stop()`, `begin_management`): once the drain is no longer pending it restores
  `<job>.fails` for the exits an older worker counted (`max(lowest fails_before, now - exits)`, never up, file removed at 0; exits of
  drain-aware parents restore nothing), removes the job locks naming the drained worker when it is gone, deletes `CONVERT_DRAIN` and records
  `drain_restored` / `drain_unlocked` / `drain_finished` in the convert record. `status()['drain']` shows a pending drain and its gate-waiters.
  PAUSE is never read or written by any of this.
- Known limit: a convert_job.py process started from code older than this section (no gate_wait record, no drain exit) cannot acknowledge
  the drain: while one runs the drain waits for it as before (message: convert_job.py runs now) and it is never killed. At the cut-over none
  runs (the old worker sleeps in PAUSED); every child the old worker starts afterwards is current code.
- Known limit: a cycling worker frozen in the instant between a child's exit 0 and its own `CONVERTED` line is terminated before its
  `finish()`; the next worker's `finish_sets` pass moves the set.

**Suspension record (row 6 residual).** `frozen_stop` writes `.codex_jobs/_app/services/suspensions.json` = {items: [{pid, create_time,
service, time, terminated, owner_pid}]} before `suspend()`, marks `terminated` before `terminate()`, and removes the entry once the process is
resumed or gone (a failed record write means it is not suspended). `begin_management` -> `recover_suspensions`: an entry whose process still
runs as this checkout's service (`verified_handle`) and is still suspended is resumed (also one a terminate was already sent to, so a POSIX
SIGTERM is delivered); a dead process's entry is dropped; a pid that is something else is never touched. **Indeterminate identity (final
verification, new finding 2):** `_suspended_identity` answers gone (no process, zombie, other create time = pid reused) / other (the command
line and cwd were read and it is not this checkout's service) / match / **unknown** (AccessDenied or another inspection failure, an unreadable
cwd that would decide, no recorded create time). An unknown entry, and one whose `status()` / `resume()` failed, is KEPT with `retries`,
`last_error`, `last_try` and tried again by `begin_management` and by every `tick` (which calls `recover_suspensions` first whenever
suspensions.json exists) until exit, pid reuse or a successful resume is established; its event is reported once. Nothing is signalled while
the identity is unknown.

**Registered ownership (finding 2).** `convert_list.add_sets` now does everything under `convert_sets.lock`: `read_namespace_strict`
(`NamespaceUnreadable` when set_namespace.json exists but is not `{"sets": {...}, "families": {id: set}}`: nothing is written, the file is
never replaced; `namespace_conflict` refuses the approval with the same text), then `id_claims` over processing_views, multiview_ready,
processing, completed, failed, held_conversions and `models/<id>`. A family id (or a release's `extra` job prefix) already used there is
written for set S only when `claim_problem` finds it provably S's: the job record says `"parent_set": "S"`, or the id is already registered
as S's family id. **Both maps are required (final verification row 2):** `read_namespace_strict` and the worker's
`convert_queue.read_namespace` treat a file without `sets` or without `families`, a map of the wrong type, a key that is not a set id / an
empty string or a family owner that is not a string exactly like invalid JSON: UNREADABLE (a missing map is never an empty map). Unreadable =
registration refused (`NamespaceUnreadable`, the file never replaced) AND no job authorised at dispatch: `owner_allows` answers
`set_namespace.json is unreadable: the owner of <id> cannot be verified` for every job, with or without `parent_set` (a parentless family
job whose owner is excluded by `!S` would otherwise pass). A file that does not exist is not unreadable (the list and the record decide).
A record naming another parent (itself included) = an independent set: skipped / approval refused. No recorded parent, or
a `models/<id>` folder no job record accounts for = AMBIGUOUS: skipped / approval refused, never guessed from the suffix (to adopt such a
legacy job, add `parent_set` to its `.tripo-job.json`). Dispatch: `convert_queue.owner_allows(root, job, record, patterns)` (called from
`next_job` through `owner_ok`, and by `convert_list.pending_jobs` / `eligible_jobs` / `held_jobs` reason `owner` with `detail`, and
`progress` `held_kind: owner`): a job with `parent_set` X needs X on the list and, when the namespace records an owner of the job's prefix,
that owner must be X; a job without `parent_set` whose prefix is registered as a family id of S needs S on the list; an unreadable namespace
= cannot be verified = nothing dispatched (above). The worker reports a refusal once: `OWNER <job>: not converted: ...`.

**Supervisor stop delivery (finding 7).** The supervisor record carries `stop_delivery` = {state: requested | delivered | unconfirmed |
failed, time, pid, create_time, why?}. `requested` is saved before the hold names the supervisor in `retiring` and before the stop command
runs. The command failing (non-zero exit, timeout, cannot run) with no `supervisor.stop` file and the supervisor still alive is
NON-DELIVERY (`_stop_not_delivered`): the request is withdrawn (`stop_requested`, `then_start`, `pause_backup`), the supervisor is taken out
of the hold's `retiring` (`withdraw_retiring`; owner, reason and `since` kept) and the call fails with a ServiceError; that supervisor's next
tick releases the hold. A failed command whose stop file exists counts as delivered. The tick reconciles a pending stop too: the same
supervisor still running with no stop file `STOP_DELIVERY_GRACE` (15 s) after the request is non-delivery as well (`completed` entry with
ok false for the request). **Crash-safe cleanup (final verification row 7):** `_stop_not_delivered` writes in the order (1)
`withdraw_retiring`, (2) the record (`stop_requested` cleared, `stop_delivery.state` failed). A manager that dies in between leaves a
pending stop (`release_blocker`: "still pending") with no stop file and no `retiring` entry: the next manager's tick reconciles it after the
grace into the same call (the withdrawal is idempotent) and the supervisor's ticks release the hold. The state the old order (record first)
could leave - `stop_delivery` failed, nothing pending, the hold still naming that very {pid, create_time} in `retiring` - is repaired at
manager start: `begin_management` -> `replay_stop_cleanup` withdraws it (a later real stop of the same process sets `stop_delivery` to
`requested` before it is named, so the combination only means an interrupted withdrawal).

**Rollback checker (final verification, new finding 3).** CUTOVER.md's checker has one enumeration of convert workers, `workers()` = every
process of the checkout running `tools/convert_queue.py` (any `--worker N`), used by `drained` and by `rollback`; `rollback` tests each
one with `services.legacy_worker` (`old_workers()`; a worker whose start time cannot be read counts as old) and answers `REFUSED: keep the
hold: ...` (exit 1) for a live older worker of any number. `services.scan(['convert'])` sees the managed worker 1 only and is not used there.

**Restart outcome (finding 20).** `services.stop(then_start=True)` returns `replacement` = {pid, create_time} or raises. In the tick a
finished stop with a pending restart no longer reports at once: the record keeps `restart_request` = {id, text} until the start decision of
the same pass, and the `completed` entry is `ok: true` with `replacement` (after `_start` returned the new instance), or `ok: false` with
`restart failed: ...` / `restart blocked: ...` (it still starts by itself once the blocker is gone). A pending Restart starts the service like
Start does, also when it is disabled or was held. `ServiceManager._settle_outstanding` resolves a restart as ok only when the status shows a
running instance with another pid than the stopped one.

### I.11 As built: post-cut-over review (review_v2_post_cutover_20261126; blockers 1 supervisor side, 2, 3, 6, 7)

This section is also the CONTRACT between the pause files' writers and readers (the monster lane's consent rule reads it).

**The gate transition lock (blocker 2).** `paid_gate.transition_lock(root, wait=10.0, what='')`: same name and context-manager API
as before (`GateBusy` when it stays busy for `wait` seconds, `.owned()`), new mechanism.
- It is an OS byte lock on `.codex_jobs/_batch/gate.lock` (`msvcrt.locking` on Windows, `fcntl.flock` elsewhere; byte `1 << 20`,
  the `claim_lock.py` convention). The lock file is never deleted. `gate.lock.owner.json` beside it ({pid, time, what}) is
  information only: `paid_gate.lock_owner(root)` (None when free) and `paid_gate.lock_busy(root)`.
- It **never expires**. While its owner lives nobody else gets it, however long the owner stalls. The kernel releases it when the
  owner exits or dies, so there is nothing to reclaim. Two handles exclude each other inside one process too (threads).
  The former `gate_mutex/` directory (mkdir, reclaimed after 30 s) is gone: that expiry let a second holder in while a stalled
  first one was still between its gate check and its click.
- **Clickers.** `paid_gate.checked_dispatch(dispatch)` holds it from the final gate check until `dispatch()` has returned
  (Hyper3D: `rodin_backend._click`, control look-up included; `hyper3d_pipeline/workflow.py`). A busy lock is a closed gate:
  `GateClosed`, nothing clicked.
- **node.** node cannot take a byte lock. `paid_click.mjs takeGateMutex(root, {wait, what, python})` (async) starts
  `python tools/paid_gate.py hold --root R --wait S --what TEXT`. The helper takes the lock, prints `held` and keeps it until its
  stdin closes; `busy` + exit 3 when it could not be taken. `release()` closes the pipe and waits for the helper to exit. If node
  dies the pipe closes by itself and the helper leaves. If the helper dies, `owned()` is false and `gatedPaidClick` answers
  `gate_closed` before the intent. `studio.mjs` holds it from the final check through the intent write and the Generate dispatch.
- **Writers.** Every write and removal of CONVERT_HOLD, CONVERT_DRAIN, PAUSE, supervisor_pause.json and supervisor_mode.json takes
  the lock: `services.gate_transition`, `pipeline_supervisor.gate_transition` (4 tries x 10 s) and `modes.write_mode`.
  **A writer never writes without it.** When it stays busy, `services.gate_transition` raises `ServiceError` (the hold / drain is
  not reported as written), the supervisor logs `ERROR pause-write` once, keeps freezing and tries again next tick, and
  `pipeline_supervisor.py mode <value>` prints `mode NOT changed` and exits 1. (Before, a writer wrote anyway after 40 s.)
- Readers never take the lock. The click-time gate command (`paid_gate.py check`, the monster lane's `gate`) runs while its
  caller holds it.

**The three independent pauses (blockers 1 and 3).** Three things under `.codex_jobs/_batch/` pause conversions. Each closes the paid
gate by itself (`paid_gate.file_reason`, `convert_job.conversion_gate`), and only `override_pause` (a confirmed Run now of the
monster lane) passes them. CONVERT_HOLD and CONVERT_DRAIN are not pauses and are never overridden.

| File | Writer | Meaning |
| --- | --- | --- |
| `supervisor_mode.json` | the app (`modes.write_mode`), `pipeline_supervisor.py mode` | the manual mode; `pause` / `pause-conversions` pause conversions |
| `supervisor_pause.json` | the supervisor only | the supervisor's OWN pause: the idle rule (`user active`, `user active (views keep running)`) or its reflection of the mode (`manual pause`, `manual pause-conversions`) |
| `PAUSE` | anybody (a manual / maintenance pause), or the supervisor as a mirror | the file the older readers look at (`convert_queue.py`, `view_batch.py`) |

- **Blocker 3: the mode closes the gate at once.** `paid_gate.mode_reason` reads `supervisor_mode.json` in every gate check, so
  also in the final check under the dispatch lock. `modes.write_mode` writes under that lock. So once a Queue Pause is
  acknowledged no character payment is dispatched: the write lands before a click's check (closed) or after its dispatch. The
  supervisor's reflection, up to 30 s later, is not waited for. A mode file that exists but cannot be read counts as a pause;
  no file is the default mode.
- **Blocker 1: `supervisor_pause.json`** = `{"since", "reason", "scope", "pid", "mirror"}`. The supervisor writes it whenever it
  pauses and removes it when it resumes or exits. `scope` is as in PAUSE (a list; unreadable = everything). `mirror` is the
  sha256 (hex) of the PAUSE bytes the supervisor wrote, or `null` when PAUSE is not its own.
- **PAUSE keeps its shape** (`since`, `reason`, `scope`, nothing else) when the supervisor writes it, so its readers are unchanged.
- **The supervisor only touches a PAUSE that is its own** (`pipeline_supervisor.pause_is_own`):
  - with a `supervisor_pause.json`: PAUSE is its own only when its bytes hash to `mirror`;
  - with no `supervisor_pause.json` at all (an older supervisor's file, or the PAUSE the app put back after a restart): PAUSE is
    its own only when it has exactly the supervisor's shape (only since / reason / scope, one of the four reasons above, a list
    scope). The first tick then records it (`mirror`).
  - Any other PAUSE is foreign. The supervisor never overwrites or removes it: not on a tick, not when the mode changes, not on
    resume, not on exit. It logs `PAUSE FOREIGN (<reason>)` once, keeps its own pause in `supervisor_pause.json` with
    `mirror: null`, and mirrors into PAUSE again once the foreign file is gone.
- **Write order.** Under one hold of the lock the supervisor writes `supervisor_pause.json` first, then PAUSE. A reader that
  takes no lock can see the new record with the old PAUSE for a moment: an unproven PAUSE, which a reader must treat as a pause.
- **Consent rule for readers (the monster lane; `modes.py`).** A consent to run while paused must cover every independent pause
  in force: (1) the pause mode; (2) the supervisor's own pause when it is neither the idle rule nor the reflection of the current
  mode; (3) every PAUSE covering conversions that is not provably the supervisor's mirror (`mirror` == sha256 of the bytes read),
  whatever its reason says. A PAUSE that replaces a confirmed one is a new pause. Nothing in a PAUSE file's content proves whose
  it is.

**Failed resume (blocker 6).** `Supervisor.resume()` removes a record from `paused_pids.json` only when its process was resumed or is
confirmed gone (no process has the pid, or the pid has a known other start time; a pid whose start time cannot be read is not
confirmed). A resume that raised keeps its record: every tick, the exit path and the next start try again. The failed pids are
never in the returned list; the event log says `RESUME FAILED <pid>:<name> (<error>)` once per change of the failing set, and the
RESUME line adds `N process(es) could NOT be resumed and stay on record`.

**Kill & retry (blocker 7).** `Orchestrator._terminate` verifies (create time, command line) and kills ONE `psutil.Process` object
(`_verified_handle`), as `services._terminate` does. psutil binds the object to (pid, create time), so a pid reused between the
check and the signal is not killed: the outcome is `gone`. Both the generic path (`_kill`) and the monster path use it.

**What needs a restart.** A running process keeps the lock code it loaded. Until the supervisor, the convert worker (and its
`convert_job.py` / `studio.mjs` / `rodin_backend.py` children, which start fresh per job) and the v2 server all run this code, an
old process still uses `gate_mutex/` and a new one `gate.lock`: the two do not exclude each other. Restart all three together.
An old supervisor still overwrites a foreign PAUSE.

### I.12 Colab backend in the app (2026-11-26; contract: `tools/pixal3d_colab_pipeline/DESIGN.md`)
- **Setting**: `tripo` = `pixal3d_colab` -> convert worker flags `--backend pixal3d_colab` (`services.CONVERT_TRIPO_FLAGS`); the saved change restarts a running
  convert worker like every other mode. It does NOT switch the `colab` service on.
- **Service `colab`** (4th managed service): `python -X utf8 -u tools/pixal3d_colab_pipeline/colab_manager.py run`, logs `colab_win.out/err.log`, events
  `colab_events.log`, default `services.colab = false` (a name missing from a settings dict takes its default). It does not wait for the supervisor's tick (the manager honours
  `CONVERT_HOLD` and the manual pause modes itself). Stop = the manager process by its verified handle; the Colab runtimes keep running until the manager
  stops them or the Queue tab's **Stop Colab instances** (`POST /api/v2/queue {op: "colab_stop_instances"}` -> `colab_manager.py stop-instances` on a worker thread, `colab_status.StopInstances`;
  refused on a read-only server) is pressed.
- **GET /api/v2/queue `colab`** (`colab_status.view`): `.codex_jobs/_batch/colab_status.json` normalised (missing / corrupt / partial files never raise:
  `file` missing|corrupt|ok, `manager` running|stale|not running after 120 s without an update), `show` (file exists or service enabled), instances
  with heartbeat age and `stale`, backlog counts, downloads, backoff, the last 10 events, `stop` (the last Stop run). The Queue tab shows it as the Colab section.
- **Per-module labels**: a module's `colab_state.json` -> `colab: uploading inputs | queued | generating | generated, waiting for download | downloading | failed (<error>)`
  in `module_step` and in the unit progress (`colab_state`, `colab_step`; shown without a module lock); `downloaded` falls through to reducing / post-processing.
- **Run estimate**: `pixal3d_colab` = every module on Colab, 0 Tripo / Hyper3D credits, ~0.13 compute units and ~207 s per module divided by `max_instances`
  (tools/pixal3d_colab_pipeline/config.json, default 2); the download time is not included and says so.
- **Colab settings (user, 2026-11-26)**: `colab_downloads` (bool, default false: finished results stay in Drive, a `generated` module is labelled
  `colab: generated, in Drive (download later)` and the Colab section says "Downloads paused (results kept in Drive): N waiting") and `colab_max_instances`
  (1 to 32, default 2; also the instance count of the run estimate). The manager reads both from `.codex_jobs/_app/settings.json` itself.
  The `colab` service has `lock_file` `colab_manager.lock` (probed before a start); its Stop first creates `.codex_jobs/_batch/colab_manager.stop` and terminates
  by the verified handle only after `services.COLAB_STOP_GRACE` (20 s). The instances table folds into a summary by state above 8 runtimes.

### I.13 Hyper3D multi-tab lane (2026-11-27; design: `tools/hyper3d_pipeline/LANE.md`; shipped inert)
- **Setting**: `hyper3d_parallel` (1 to 10, default 1). `tools/convert_queue.py` reads it from `.codex_jobs/_app/settings.json` itself, every loop (no worker
  restart for a change, no worker flag in `services.py`). 1 = the serial Hyper3D path, unchanged.
- **Not a managed service.** Above 1 the convert worker starts `tools/hyper3d_pipeline/lane.py run` (detached; `hyper3d_lane/lane.lock` = one lane per checkout)
  when modules are queued for it and the gate is open; the lane leaves by itself (nothing queued, the gate closed for 60 s, its stop file). A graceful stop of
  the worker asks the lane to drain (no new tab; its open tabs run to their end). The worker's lane lines go to its own log, never to `convert_events.log`
  (I.2 / I.10 read that log to tell whether a worker sleeps).
- **Interlocks of section I, per tab**: the click-time gate (I.8: `_step` / `_click` under the transition lock, with the lane's own `$IMAGETO3D_PAID_GATE`), no new
  tab and no stage action while CONVERT_HOLD / CONVERT_DRAIN / a pause closes the gate, the receipt before every click, each module's `.record.lock` (I.7) for
  its tab only, the Hyper3D browser lock (I.4) for as long as the window is open. A module in a tab also holds `convert_job.py`'s module lock, so the set
  actions' "is being converted" checks see it. A module waits like a Colab module (`convert_job.py` exit 5, `WAITING`).
- **Not yet in the app**: the Queue tab does not show the lane (`hyper3d_lane/status.json`, `python tools/hyper3d_pipeline/lane.py status`).

## J. Approve (views only) (user request 2026-12-05)

The user wants to generate a batch of multi-views without converting the sets to 3D yet. **Approve (views only)** is the ordinary Approve with
`args.views_only: true` on the same `POST /api/v2/action` (Concepts, Provisional and Archive cards, hover and modal; also the flat legacy entries; characters
only, monsters keep their own flow and have no button): same checks, same folder move, same claim / fronts / views. The only difference is that the set
is **marked views-only instead of being put on the convert list** (`actions._land`, `legacy_approve`; the UI verb `approve_views_only` is turned into
approve + `views_only` by `web/views_only.js` `serverVerb`, called from `actions.js` `runAction`). `views_only` is checked (a non-boolean is a 400, any
verb but approve with it is a 400).

* **The chain does not read the convert list.** `pipeline_supervisor.py` `gate_promoted` (claim, other races' fronts, `add_views`), `view_batch.py`
  (fronts / views tasks) and `workflow.py claim / ready` contain no reference to `convert_sets.txt` (grep). Only the convert worker (`convert_queue.py`
  `listed` / `next_job` / `owner_allows`), the Colab manager and uploader (`convert_list.pending_jobs`), `reduce_upstream.py` and the app's estimates read it,
  and all of them honour `!` excludes. A set outside the patterns of `advance.json` is never auto-`ready`d (gate 2 only handles those); that is unchanged.
* **What keeps the worker off a views-only set** is the list itself, because the real `convert_sets.txt` holds wildcards (`noble_outfit_*`, `magic_*`,
  `srd_*`): not adding the set would not be enough. `convert_list.mark_views_only` writes the exact `!<id>` exclude lines of the set's family ids (the
  ones `add_sets` would have written, same skip rules through the shared `_family_lines`; an exclude beats every allow pattern) and records them in
  **`.codex_jobs/_app/views_only.json`** `{"version": 1, "sets": {S: {"time", "excludes": [the lines THIS marker added]}}}` (next to `set_namespace.json`: both
  are app records about sets that exist before they have a job folder, which is why it is not a `models/<set>` decision file). The marker owns only the
  lines it added (an exclude the user wrote is never removed). The marker is written first, then the lines, under the convert-list lock; the set is registered
  in `set_namespace.json` like an approval. An unreadable record makes every writer refuse (fail closed, nothing moved); readers show nothing, the
  exclude lines protect the set either way.
* **Order**: mark BEFORE the move (a failure refuses the approval; a failed move or promotion takes the marker away again); a legacy approve records
  `views_only` in its intent, so a Recovery Complete marks instead of listing and a Roll back clears.
* **Every `add_sets` caller**: `actions.add_to_convert_list` (after an ordinary approve and a Recovery Complete of an ordinary legacy approve) and
  `actions.release_set` (op `release`) are the only ones; no startup migration, supervisor, `finish_sets`, worker, retry / reset op or `set_trash`
  restore writes `convert_sets.txt` allow lines (`set_trash` only adds / removes its own `!` lines; the marker's lines are "present", so the trash does
  not own them and a Restore leaves them). An ordinary Approve of a set with a stale marker ends the marker first (`_clear_views_only_result`).
* **Display** (`progress.unit_progress`): `progress.views_only`; once the job is staged (`multiview_ready` / `processing`) and the set is not listed,
  `held_kind: "views_only"`, `held_reason: "views only - Release to convert"`. `Facts.views_only` reads the marker once per derivation. Card badges:
  `views only` while views are made, `views only: done, not converted` when every live unit's views are complete (`progress.views_only_state` /
  `unit_views_complete`: a views total, all made, no error, no supervisor hold, unit status `views` or `ready`); `card.views_only = {state: "waiting"
  | "done"}`. An unclaimed `approved/` card gets the `views only` badge. Queue tab held rows: reason `views_only` (Release goes through the set `views_only`).
  The Approved modal shows a views-only block with Release.
* **Release** (op `release`, `actions.release_set`): `add_sets` first (while the marker's excludes still hold the set back), then `clear_views_only`
  (removes exactly the marker's lines, then the record); an exclude of the user that still matches is reported as before. **Release all views-only**
  (header button of the Approved tab, `web/release_all.js`; op `release_views_only {sets?}` -> `release_views_only`): releases through `release_set`
  every marked set whose `views_only_state` is `done` (and that is in the client's confirmed `sets`, when given); answer `{released, skipped: {set: why},
  failed: {set: error}}`.
* **Unapprove** (before the claim) clears marker and lines (`views_only_cleared`), and its undo is `approve` with `args.views_only` so an Undo never turns
  the set into a converting approval. A claimed set cannot be unapproved; **trash** keeps the marker (Restore returns the set as it was; Release refuses a
  trashed set).
* Tests: `test_views_only.py` (marker, wildcard, release, release-all, approve flows), `test_views_only.mjs` (the pure helpers).
