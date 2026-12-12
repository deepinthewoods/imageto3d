# Preview app v2 - phase 3 contract (3D approval, layer builds, Aligned, Completed, Mix, Queue v0)

Extends `DESIGN.md` §4 "Phase 3+". The orchestrator principles are in `DESIGN_ORCHESTRATOR.md` §2. The user's decisions are in
`PIPELINE_V2_PLAN.md` §13:
- one Approve covers the whole set;
- Amount: armour has body + limbs per race, outfits have one per race;
- layer builds run one at a time while the user is at the PC, in parallel when away.

## A. Backend (tools/preview/v2/)

### taskqueue.py
SQLite at `.codex_jobs/_app/queue.sqlite3`, using the schema in DESIGN_ORCHESTRATOR §2. Do not name it `queue.py`: that shadows the
stdlib module.
- API:
  - `enqueue(lane, key, set_name, unit, args, priority=5, max_attempts=3) -> id`. Idempotent per key: a queued, running or done
    task with that key is returned unchanged; a failed one is returned unchanged unless `retry=True`.
  - `next_queued(lane, n)`, `mark_running(id, pid, create_time, log)`, `finish(id, ok, result, error)`, `retry(id)`,
    `cancel(id)`, `tasks(filter...)`, `events(after_id)`.
- Thread-safety: a single module-level lock. The orchestrator thread is the only one that starts or finishes tasks; HTTP threads
  only enqueue, retry or cancel.

### run_task.py
`python tools/preview/v2/run_task.py <task json path>`:
1. Read `{id, argv, env, log, result}`.
2. Run `argv` with output appended to `log`.
3. Write `result` atomically as `{exit, last_json, finished}`.

`last_json` is the last stdout line that parses as JSON. The orchestrator starts this wrapper detached
(`DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`).

### orchestrator.py
A thread started by `server.py` (unless `--no-orchestrator`). It takes a single-instance lock at `.codex_jobs/_app/orchestrator.lock`
(msvcrt byte lock, as `pipeline_supervisor.lock_try` does). If another server already holds it, this server runs read-only and the
UI shows a banner.

**Startup.** Adopt running tasks: the PID is alive and its create_time matches. Anything else in state `running` whose result
file exists is finished; one without a result file is failed with "lost".

**Loop (every 3 s):**
- **Finish.** Read result files of running tasks and finish them. On failure with attempts below max and an error that isn't
  `invalid input`, re-queue it with a 60 s backoff.
- **Start.** Start queued tasks while `running < limit(lane)`.
  - `limit('bare')` and `limit('layers')` share one pool: `settings.layer_workers_present` (default 1) while the user is present,
    `settings.layer_workers_away` (default 4) when away.
  - The limit is 0 when the supervisor mode is `pause`.
  - Presence: `C:\Users\niall\.claude\presence.json` when `updated_unix` is under 30 s old, using `user_idle_seconds >= 300` for
    away; else `pipeline_supervisor.win_idle_seconds()`.
- **Dependencies.** A `layers` task waits until the `bare` task of its race is done, or until a current bare build exists.
- **Task argv:**
  - layers: `[sys.executable, 'tools/layers/build.py', 'module', <module_dir>, '--lod', <lod>]`
  - bare: `[sys.executable, 'tools/layers/build.py', 'bare', <race>]`
  - env: `BODY_FIT_GPU=1`, `PYTHONUTF8=1`, `OMP_NUM_THREADS=1`
- **Stale scan.** Every 10 min, and at start, run the stale scan described below.

### Decisions and verbs (`set:S`)
**`approve` in 3d**, with `rev`:
1. Every required unit is reduced or dropped, otherwise 400 listing the missing units.
2. For each unit without a saved `chosen_lod.json`, write the LOD the client shows: `args.lods` = `{"race/module": lod}` from the
   client, and the server checks it is one of the unit's levels.
3. Snapshot `lod_approval` = `{time, units: {"race/module": {job, lod, glb_sha256}}}`.
4. Enqueue bare tasks for the races of the set, and layer tasks per unit.

Task keys:
- `layers:S:race/module:lod:job:<glb sha12>`
- `bare:race:<body npz sha12>`

Response: `{ok, undo: {verb: 'unapprove', id, args: {to: '3d'}}}`.

**`unapprove`:**
- In 3d while building, or in aligned (`args.to: '3d'`): clear `lod_approval` and cancel queued layer tasks of the set. Running
  tasks finish and their builds are kept.
- In completed (`args.to: 'aligned'`): clear `aligned_approval` and delete `ready.json` (rename it to `ready.json.revoked-<time>`).

**`approve` in aligned**, with `rev` and `args.amount` = the full amount map the client shows:
1. Every approved unit has a published build.
2. Write `aligned_approval` = `{time, units: {"race/module": {job, lod, build_id}}, amount}` and the `amount` decision.
3. Write `models/S/ready.json`. Its schema is in DESIGN.md §3. Slots carry relative paths and sha256 of the GLBs in the build dir.
   `bare` maps each race to the relative dir of the bare build used.

**`rebuild`** (`args.race?`, `args.module?`): re-enqueue with `retry=True` for failed tasks. Stale units get a new key, because the
fingerprint changed. A current build stays current; `build.py` returns `current` quickly.

**`POST /api/v2/amount`** `{id, race, group, value, rev}`:
- The group must match the kind: outfit sets use `outfit`, armour sets use `body` and `limbs`.
- `value` is an integer from 0 to 100.
- It bumps the rev (a value equal to the saved one writes nothing and keeps the rev). **Backend as built:** it does NOT move the set to
  another stage; while `aligned_approval` exists, a changed amount keeps the set in Completed with the card badge "amount changed since
  approval" (`item.card.badges`), and the user approves again from there (`approve` is accepted in aligned AND completed). It needs the 3D approval
  (400 otherwise).

**Build status per unit**, added as `item.builds["race/module"]`:
```json
{"status": "published|building|queued|failed|stale|none", "build_id": "0p2-abc...", "lod": "0p2",
 "slots": {"torso": "/files/models/.../layers/<build_id>/torso.glb", "...": "..."}, "warnings": [], "metrics": {},
 "error": "last_failure.json text tail or task error", "task": {"id": 12, "state": "running", "elapsed": 31.0}}
```
- **published**: `layers/current_<approved lod>.json` (one pointer per LOD, written by tools/layers/build.py under its publish lock;
  phase 2 review fix) names a valid ok build. There is no single `current.json` any more.
- **stale**: published, but the stale scan found the fingerprint is no longer current.
- `item.bare[race]` = `{slot: url}` from the bare pointer in `tools/preview/cache/layers/<race>/` (see tools/layers/README.md).
- **Stage rule 3** (DESIGN.md §2): the set stays in **3d** with a "building n/m" badge (tone info) or "build failed n" (tone error)
  until every approved unit is published or stale.
- **Completed** requires that `aligned_approval` build ids equal the current published ids.

**Stale scan.** Uses `build.fingerprint(module_dir, lod)`; expose it in build.py if it doesn't exist. Cache it in memory keyed by
the mtimes of the inputs. Only published units of sets in 3d, aligned or completed are scanned.

### GET /api/v2/layers?race=R
```json
{"race": "human_male", "bare": {"head": "url", "torso": "url", "lower_arm.l": "url", "lower_arm.r": "url",
                                "lower_leg.l": "url", "lower_leg.r": "url"},
 "layers": [{"set": "S", "title": "...", "kind": "armour", "module": "right_gauntlet_boot", "slot": "lower_arm.r",
             "url": "...", "stage": "aligned|completed|3d", "build_id": "...", "amount": 100}]}
```
- Lists every published build of race R in sets in 3d (building), aligned or completed.
- `amount` is the set's saved amount for the group of that slot: torso → body, lower_* → limbs, outfit → outfit; default 100.
- Cached per race by mtimes.

### GET /api/v2/queue
`{"tasks": [{id, lane, set, unit, state, attempts, started, finished, elapsed, error, log_tail}], "workers": {"limit": n,
"running": n, "present": bool}}`. It lists running and queued tasks, plus failed and done tasks from the last 24 h, newest first.

`POST /api/v2/queue {op: "retry"|"cancel", id}`. Phase 4 extends both.

## B. Frontend (tools/preview/web/)

### 3D modal
- **Approve** (key A) opens a confirmation listing the race × module LODs, then sends `approve` with `args.lods` for the unsaved
  cells.
- After approval the modal shows a progress bar "Building layers n/m". The set card stays in 3D with its badge. Failed units show
  their error tail and a **Retry** button (`rebuild`).

### Aligned modal
`aligned.js`, ported from `experiments/shell_slots_20261122/out/layers/mix.html` and using the shared `viewer.js`.
- **Top bar:** race select, ◀ ▶ through the filtered Aligned list, and the set title.
- **Composition:** always the bare head, then either the outfit layer, or torso + lower_arm.l/r + lower_leg.l/r. Missing slots
  fall back to the race's bare layers. Gnomes have no leg slots.
- **Amount sliders**, 0 to 100, set from `item.decisions.amount[race]` (default 100), and they drive the morph `fill` weight live:
  - outfit sets: one slider for the outfit layer;
  - armour sets: two sliders, **Body** (torso layer) and **Gloves & boots** (lower_* layers of THIS set).
  - Values save on release with POST amount.
- **Gloves** and **Boots** dropdowns, each with ◀ ▶:
  - options: "Own" (this set, the default), every other set's published `lower_arm.r` / `lower_leg.r` layers for this race from
    `/api/v2/layers`, and "Bare";
  - choosing a set loads both sides (`.l` and `.r`) of that slot;
  - **Own pieces** resets both dropdowns;
  - donor layers use the donor's own saved limbs amount and do not follow this set's slider.
- **Hold Space** to show every layer at Amount 0. Releasing restores the slider values.
- **Toggles:** red backs (default on), wireframe, colour by layer.
- **Notes panel:** per loaded layer, its slot, set and faces, plus build warnings and metrics (wall crossings left, boundary edges).
- **Buttons:** **Rebuild** (`rebuild`), **Back to 3D** (`unapprove` `to: 3d`), and **Approve**. Approve sends `approve` with the
  amount map of every race and moves on to the next set.
- **Back to 3D hands over to Paint (user 2026-12-04):** after the unapprove succeeds the 3D tab opens the set's 3D modal at once, on the
  race the Aligned modal showed (module: the 3D modal's own default for that race, the one last shown there, else the race's first) and in
  Paint mode (router handoff `host.openIn('3d', {race, paint: true})`, also reachable as `#3d/<id>?race=<race>&paint=1`; main.js).
- **Approving again builds only what changed (user 2026-12-04):** the 3D Approve (`ensure_set_tasks(..., rebuild_changed=True)`) queues a
  layer task only for a unit without a valid publication or whose published build is not current (`builds.build_problem`): another LOD /
  job / source digest / Mirror choice (no pointer for it), a changed fingerprint (code, game body, align, LOD file, manifest), or label
  edits the build does not carry (`builds.edits_problem`: the post-select record `<module>/post_select/lod_<lod>.json` must be a finished
  run keyed with the sha256 of the edits file as it is now; the edited shadow's fingerprint cannot see a repaint, because only the layer
  task's post-select step rewrites the shadow). Unchanged units keep their builds (no task), the bare layers are only built when missing,
  and the Aligned choices (Amounts, Shoes, Hands, fits) are top-level keys of pipeline_v2.json that Back to 3D never clears. The same rule
  marks a repainted unit `stale` (with `stale_reason`) in the item, the stale scan (`kind: edits`), Rebuild / Rebuild stale and the
  Aligned approval; label edits added to / cleared from a built unit switch its build source, so its old build shows as not built (never
  `damaged`) and is queued. The answer of Approve says which units are rebuilt (`building`, `queued`, `kept`).
- **Camera:** carries over between sets and races.

### Completed modal
The same viewer, with no sliders except a read-only display of the approved amount. It has **Unapprove** (to aligned). If the
saved amount differs from the approved one it shows "amount changed".

### Mix tab
A free composition over `/api/v2/layers`, like mix.html:
- race select, then outfit / armour body select over all published layers;
- gloves, boots, random, and same set;
- one global Amount slider, preview only, never saved;
- red backs and wireframe toggles.

### Queue tab, v0
A table of `/api/v2/queue` tasks with state, elapsed time, error tail and Retry / Cancel. It refreshes every 3 s while visible.
Phase 4 adds services, modes and credits.

## C. Compatibility with the phase 1 review fixes (DESIGN.md section 6)
- **Approve in 3d** snapshots `lod_approval` = `{time, units, required_races}`: `required_races` = the set's `required_races` at that moment
  (DESIGN.md section 2); the catalog uses that frozen list from then on. It runs under `decisions.set_lock` and writes through
  `decisions.mutate` (rev check, history, cross-process lock); enqueueing tasks happens after the write.
- A LOD write is refused (409 `locked`) once `lod_approval` exists, so the "unsaved cells" the client sends in `args.lods` are the only LOD data the
  approve may add; it must write those `chosen_lod.json` files and `lod_approval` in ONE `guard.apply_transaction`.
- `unapprove` of a set already exists in phase 1 (`decisions.send_back`): phase 3 only adds the queued-task cancel and the `ready.json` revocation to
  `actions.set_action`. `pin_missing` units block both approve verbs (400).
- The orchestrator thread starts only in a server that holds `.codex_jobs/_app/server.lock` (`server.ctx['read_only']` false); a read-only server
  also skips `orchestrator.lock`.
- Layer builds read the model of a unit from `unit.model_set` (the physical dir), never from the card's set name.

## D. Backend as built (phase 3, `tools/preview/v2/`)
**Superseded in parts by sections F and G** (phase 3 review and re-check fixes): the approval request shapes (D.2, D.5), task states and attempts (D.3), the
Completed rule and build statuses (D.4), the queue endpoint and ops (D.7). Where D and F differ, F is the contract.
Where the backend settled a detail the contract left open (the frontend can rely on all of it):
1. **Files.** `taskqueue.py` (SQLite WAL queue; `for_root(root)`), `run_task.py` (detached wrapper), `orchestrator.py` (thread, adoption, pool,
   stale scan, `queue_state`), `builds.py` (pointers, URLs, fingerprint cache, task keys, per-unit status), plus `decisions.approve_3d /
   approve_aligned / set_amount`, `actions.approve_3d / approve_aligned / rebuild_set / set_amount / queue_op`, `catalog.layers_for_race`.
   The `tasks` table has one extra column, `not_before REAL` (the retry backoff). `create_server(..., run_orchestrator=False)`: only
   `server.py main()` turns it on (`--no-orchestrator` turns it off); the state's `server.orchestrator` says whether this server runs it.
   A writer server that cannot get `orchestrator.lock` becomes read-only with a banner message.
2. **`approve` in 3d** (`rev` required): `args.lods` = `{"race/module": lod}` for the units with no saved pick (400 when one is missing; an
   unknown unit or an invalid LOD is a 400; a lod that contradicts a SAVED pick is **409 `code: lod`**), optional `args.jobs` =
   `{"race/module": job}` (the conversions the client displayed; mismatch = 409 `code: job`). A set that is already approved is **409
   `code: approved`**. Units that are not reduced / dropped, or a set still in `approved`, are a 400 that lists them (`race/module (status)`).
   Response `{ok, rev, stage, queued: <units>, undo: {verb: "unapprove", id, args: {to: "3d"}, rev}}`. The snapshot is written by
   `decisions.approve_3d` in ONE `guard.apply_transaction` (the unsaved `chosen_lod.json` files + `pipeline_v2.json`); tasks are queued
   afterwards, still under the set lock; if queueing fails the approval is cleared again (400 "rolled back").
3. **Task keys / queue rules.** Layers `layers:<S>:<race>/<module>:<lod>:<job>:<glb sha12>`, bare `bare:<race>:<game body npz sha12>`; a
   `rebuild` of a stale / unpublished unit appends `:<fingerprint[:12]>` (a done task whose build is no longer current gets that new key).
   Approve and Rebuild retry failed tasks of the same key (fresh attempts) and re-queue cancelled ones. **Bare dependency:** a layers task
   waits while a bare task of its race is queued or running and no CURRENT bare build exists; a FAILED bare task does not block the layers
   (they build independently; Aligned approval then reports the missing bare layers). Bare tasks have `set_name` null, so `unapprove` never
   cancels them. Automatic retries: 2 (60 s backoff) for a lost task, `inputs changed during build`, `retryable` results, crashes without a
   verdict and error texts matching `PermissionError|timed out|MemoryError|out of memory|device lost|GPU|CUDA|Errno|busy|lost`; none for
   `missing input|no garment found|required slot|invalid race|unknown module|argument error|must be one of|module dir not found|...`
   and for any other build error text (deterministic).
4. **`item.builds["race/module"]`** exists for every approved, reduced, non-dropped unit: `{status, build_id, lod, slots: {slot: url},
   warnings, metrics, error, task: {id, state, elapsed}|null}`. `status`: published and stale win over a running / queued rebuild (the
   old build stays visible, `task` shows the new one); without a published build: `building` (task running), `queued`, `failed` (newest
   task failed; `error` = `layers/last_failure.json` text when it is about this unit, else the task error), `none` (no task, e.g. cancelled).
   `item.bare` = `{race: {slot: url}}` for the live races (only when approved); `server.orchestrator` in `/api/v2/state`.
   Card badges: `building n/m` (info), `build failed n` (error), `not built n` (warn), `stale n` (warn), `amount changed since approval` (warn).
   A unit whose approved conversion is `pin_missing` has no build and does not count for rule 3.
5. **`approve` in aligned / completed**: the set must be in `aligned` (or `completed`, to approve again after an amount change); 400 when a
   unit has no published build, a pin is missing, or a race has no bare build. `args.amount` = `{race: {group: 0..100}}` (missing values
   keep the saved amount, default 100); the merged map is stored in `aligned_approval.amount` AND `amount`. Response `{ok, rev, stage:
   "completed", undo: {verb: "unapprove", id, args: {to: "aligned"}, rev}}`. `ready.json` paths (`races.<race>.units.<module>.slots.<slot>.glb`,
   `bare.<race>`) are **relative to the project root** (posix); the bare dir is `tools/preview/cache/layers/<race>/<bare build id>`.
   `unapprove` clears `aligned_approval` in every case and renames an existing `ready.json` to `ready.json.revoked-<time>`; response adds
   `{cancelled: <queued tasks cancelled>, revoked: <file name>|null}`.
6. **`rebuild`** response `{ok, queued: n, actions: {"race/module" | "bare:<race>": "queued|retried|running|current|failed"}}`; 400 when the
   set is not approved in 3D or no unit matches the filters. It writes no decision (the `rev` must be present but is not compared).
7. **`/api/v2/queue`** adds `key` and `max_attempts` per task and `workers: {limit, running, present, mode, idle, orchestrator}`; `POST`
   `retry` needs a failed / cancelled task, `cancel` a queued one (a running build cannot be stopped from here yet); errors are 400, an unknown
   id 404.
8. ~~`/files/tools/preview/cache/layers/...` served from the real repo for a fixture root~~: removed by the re-check (section G.1, R13).
9. **Stale scan** (`orchestrator.scan_stale(root)`, every 10 min and at start, in its own thread) writes `.codex_jobs/_app/stale.json`
   (`{time, units: {"S/race/module": {build_id, lod, fingerprint, current}}, bare: {race: ...}}`); the catalog reads it (also in a read-only
   server). Only published units of locked sets are scanned; fingerprints are cached by the mtimes of their inputs.

## E. Phase 3 review fixes: what the frontend sends and expects (findings 1, 12-15)
The frontend was changed first; the backend has to accept and CHECK these shapes. Fixture server for the browser tests:
`scratchpad/v2_fixture_p3/fixture_server_p3.py` implements them and answers 409 when they differ; the flows are in `flows3.mjs`.

### E1. Approve in 3D (`POST /api/v2/action {id: "set:S", verb: "approve", rev, args}`)
```json
{"rev": 4, "args": {
  "units": {"human_male/body_armor": {"job": "9ba3b6ee4095", "lod": "0p2"}, "...": "ONE ENTRY FOR EVERY UNIT THE CONFIRMATION SHOWS"},
  "lods":  {"human_male/body_armor": "0p2"}}}
```
- `units` = the conversion (`job`) and LOD the reviewer SAW in the confirmation, for every live (non-dropped) unit, saved or not. It is the contract
  for what gets approved: compare it, under the set lock, with the job the catalog resolves now and the LOD that would be frozen (the saved pick, else
  the unsaved default). The key set must equal the live unit set exactly.
- `lods` (unchanged from section D.2) = only the cells whose LOD was never saved: the units whose LOD the server must write with the approval. For
  those cells it always equals `units[key].lod`; nothing else about the units is sent.
- **409** `{ok: false, error, code: "changed", changes: ["race/module: job a -> b, lod 0p2 -> 0p1", ...], item}` when any entry differs (newer
  conversion, another saved LOD, a unit added or removed). The client also treats `code` `rev`, `job`, `lod` (and no code) as "reload and look again".
  On such a 409 the client KEEPS the dialog open, reloads the item (`GET /api/v2/item`), redraws the table with the changed cells highlighted and the
  differences listed (computed by the client from its snapshot; the `changes` strings are shown only when the client finds no difference itself) and
  needs a fresh confirm. Any other 409 code (`approved`, `locked`, `unreadable` ...) closes the dialog and reloads. Nothing is written on a 409.

### E2. Approve in Aligned (`verb: "approve"`, set in `aligned`)
```json
{"rev": 9, "args": {
  "builds": {"human_male/body_armor": "0p2-869db65548b6", "...": "EVERY unit of EVERY race of the set"},
  "bare":   {"human_male": "bare-697f1bde9abc", "...": "every race of the set"},
  "amount": {"human_male": {"body": 100, "limbs": 100}, "...": "every race"}}}
```
- `builds` = the published build id shown for each unit (the id the reviewer's composition was made of); `bare` = the id of the bare build shown per
  race (the directory name under `tools/preview/cache/layers/<race>/`).
- Compare both with the CURRENT published ids under the lock and refuse stale builds / stale bare builds: **409** `{code: "changed" | "stale",
  changes: [...], item}` (`stale`: a unit or bare build is published but the stale scan found it out of date; `changed`: an id differs or the key
  sets differ). The client then reloads, lists what changed (build and bare ids, old -> new) in the layer notes and STAYS on the set (it advances only
  after a 200). Nothing is written on a 409. A missing `builds` or `bare` is a 400.
- The Approve button is disabled until every unit of every race has a published build, the bare layers exist, AND the composition on screen is
  complete (the bare head and the set's own slots all loaded, no load failure, own pieces selected - not a donor's gloves).

### E3. Item additions the frontend reads (requested)
- `item.bare_builds = {race: {status: "published|stale|building|queued|failed|none", build_id, error?, task?: {id, state, elapsed, error?}}}`. When it
  is missing, the bare build id is parsed from the bare layer URL (`/layers/<race>/<build id>/<slot>.glb`) and no bare status is shown. A stale or
  failed bare build is shown as a warning in the Aligned notes.
- `build.task.state` is one of `queued | running | stalled | failed`; `build.task.error` for a failed one. The Aligned viewer polls the item every
  2.5 s while ANY build or bare build of the set has a task in `queued | running | stalled` or a status of `queued | building`, shows
  `rebuild failed - <error>` for `task.state == "failed"` next to a still-published older build, and re-reads the layer files when a published
  `build_id` (and so the file URLs) changes.
- A queue task `state` may be `stalled` (a running task past its progress deadline).

### E4. Queue operations the frontend sends (`POST /api/v2/queue`)
| body | meaning | response |
| --- | --- | --- |
| `{op: "kill_retry", id}` | for a `stalled` task: kill the wrapper AND the builder, then queue a fresh attempt (400 when the task is not stalled) | `{ok: true}` |
| `{op: "rebuild_stale"}` | **chosen instead of a per-set action**: re-queue the rebuild of every stale published layer build (and stale bare build) of all sets in 3d / aligned / completed, i.e. what `rebuild` with `args: {stale: true}` would do for each set; no `id`, no `rev` | `{ok: true, queued: <n builds>, sets: [<set names>]}` |

Queue tab: **Rebuild stale** is enabled while a card of the 3D / Aligned / Completed tabs carries a `stale n` badge; **Kill & retry** is shown on
rows in state `stalled`.

### E5. State addition
`GET /api/v2/state` may carry `queue_health`: `null` / `true` / `{ok: true}` when healthy, otherwise a string, a list of strings, or
`{ok: false, errors: [...]}` (`error` / `message` are also accepted). The errors are shown in a banner on every tab and at the top of the Queue tab.

### E6. Keyboard and sliders (client-only rules)
- No mutation shortcut (A, Enter, P, Esc-reject) acts on a repeated key event, or on a key that already fired one before it was released
  (`modal.js` `mutationKey`); opening a confirmation or advancing to another card spends the key. Aligned approve advances only after the 200.
- Amount sliders are bound to the set and race they were drawn for and are disabled synchronously when the race changes; a release on a stale slider
  never POSTs. `POST /api/v2/amount` bodies keep the shape of section A.
- A layer that fails to load removes the mesh it was to replace; the Aligned notes name slot, URL and error; a bare fallback is labelled
  "bare (fallback)".

## F. Phase 3 review fixes: backend as built (findings 1-11, 16, 17; supersedes section D where they differ)
Section E is the frontend's side of the same contract; this section is what the backend checks. Findings 12-15 are frontend-only.

1. **3D approval binding (F1).** `args.units` = `{"race/module": {job, lod}}` for EVERY live unit (400 when missing / malformed / a bad LOD) and
   `args.lods` = the never-saved cells (each must equal `units[key].lod`, else 400). Under the set lock: the resolved job and the saved-or-default LOD
   of every live unit must equal `units`, with exactly the same key set, and `lods` must name exactly the units that have no saved pick; anything else
   is **409 `changed`** with `changes: [text, ...]` (and the current `item`). Nothing is written on a 409. `args.jobs` is gone. The server writes the
   unsaved picks (the default LOD) in the approval's transaction. The tasks are queued after the transaction, best effort: an enqueue failure no longer
   rolls the approval back; the response then carries `queue_error` and the orchestrator's reconcile step queues the work (F7).
2. **Aligned approval binding + recheck (F1, F2, F4).** `args.builds` = `{"race/module": build_id|null}` for every live unit, `args.bare` =
   `{race: bare build_id|null}` for every live race (400 when either is missing), `args.amount` = the FULL map (every live race, exactly the kind's
   groups; another race set is 409 `changed`, a missing / unknown group or a bad value 400). Order of checks under the set lock: rev; stage; a
   `pin_missing` unit (400); the displayed ids vs the published ids (409 `changed` + `changes`); the amount; a unit whose pinned source changed (409
   `stale`); unpublished units / missing bare builds (400); then, synchronously (~1 s per set), every module fingerprint and every bare fingerprint is
   recomputed (uncached) and every approved source GLB rehashed: a stale build or a digest mismatch is **409 `stale`** + `changes`. ONE transaction then
   writes `aligned_approval = {time, approval_id (uuid hex), units: {key: {job, lod, build_id}}, amount, bare: {race: build_id}}`, the merged `amount`,
   and `models/<S>/ready.json` (with the same `approval_id`; an older ready.json is kept as a revoked copy). Every ready.json path is RESOLVED, checked to
   lie inside its build folder (slots) / the bare root (bare dirs), and written relative to the project root (`builds.rel_path` raises for anything
   outside the project; never an absolute path). Response adds `approval_id`.
3. **Completed (F3).** A set is `completed` only when (catalog.completed_problems is empty): `aligned_approval.units` key set == the live unit set (of
   the frozen required races) == `lod_approval.units` key set; every live unit's build is published (or stale) with exactly the approved build id; for
   every live race `aligned_approval.bare[race]` is the published bare build id; and `models/<S>/ready.json` exists with the approval's `approval_id`.
   The item lists the reasons in `not_completed`. `drop_race` / `undrop_race` answer **409 `approved`** while `lod_approval` exists (Back to 3D first).
   The orchestrator's reconcile step (never a GET) revokes a ready.json whose set is not Completed: renamed to `ready.json.revoked-<time>` under the set
   lock (a guard transaction), queue event `revoke`, `tools/preview/actions.jsonl` entry `revoke_ready`.
4. **Pointer validation (F4).** A module pointer counts as published only when `builds.pointer_problem` is None: status ok; `kind`, `race`, `lod` and
   `module` equal the module's own (module = `build._rel(module_dir)`: the repo-relative path, or the absolute posix path outside the repo; exact
   equality, no suffix match); `required` and the slot map are exactly `build.required_slots(kind, race)`; the build folder is a real folder directly in
   the output root; the pointer equals that folder's `build.json`; every slot path is `<build_id>/<slot>.glb`, resolves inside the build folder and
   exists. Bare pointers the same (`kind: bare`, `module: bare:<race>`, `lod: null`). A damaged pointer shows `none`; the reconcile step queues a build,
   and the builder repairs the pointer from build.json under its publish lock (`current`).
5. **Source digest (F2).** Layer tasks carry `args.glb_sha256`; the builder runs with `--expect-source-sha256` (checked before building and under the
   publish lock: `source changed: ...`, never retried); the dispatcher compares the digest before starting (mismatch: the queued task is failed with that
   error). `item.builds[key].status = "source_changed"` when the approved LOD file's sha256 is no longer the pinned one (old layers still listed in
   `slots` for viewing; `error` says to send the set back to 3D); the unit gets `source_changed: true`, the card a `source changed n` (error) badge, the
   set stays in 3D (not built), `rebuild` answers `source_changed` for it and never queues it. A 3D-approved unit always shows the FROZEN LOD of
   `lod_approval` (`frozen: true`), never the mutable chosen_lod.json (phase 1 review #12).
6. **Attempts (F5, F6).** Task states: `queued -> starting -> running -> done | failed`, `queued -> cancelled`. Starting an attempt: (a) the
   approval is checked again (withdrawn: the queued task is cancelled; also on every automatic retry / lost requeue: a withdrawn task is failed, not
   requeued), (b) `claim` = `UPDATE ... WHERE state='queued'` (rowcount 1, else nothing starts) with a new uuid `token`, attempts + 1 and the attempt's
   files `logs/<id>-a<n>.log / .err.log / .result.json / .claim.json / .task.json` (n stays unique also after a manual reset), (c) the detached wrapper
   `run_task.py <task json> --token <token>` writes the claim file {token, attempt, task: {key, lane, set, unit, args, max_attempts}, wrapper_pid,
   wrapper_create} first and adds builder_pid / builder_create after starting the builder, (d) the row becomes running with the wrapper's pid. Adoption:
   a `starting` row with a live claim (or, without one, a live process whose command line has the token) becomes running; otherwise it is lost. Results
   and `finish` / `requeue` apply only to the row that still carries the attempt's token (a build finishes once). New columns: `token`, `builder_pid`,
   `builder_create`, `kill_requested` (added by ALTER TABLE to an older database).
7. **Verdict (F10).** The wrapper keeps stderr in `<id>-a<n>.err.log` and reads the verdict from STDOUT only. `done` needs exit 0, a verdict
   `ok` / `current` AND that verdict's build_id being the valid publication now (module pointer / bare pointer); exit 0 without a verdict is
   `failed` ("the builder exited 0 without a verdict on stdout", not retried); a verdict without its publication is failed (retried while attempts last).
8. **Stalled builds (F10).** Heartbeat = the mtime of the attempt's two logs. A starting / running attempt whose logs have not grown for
   `settings.json build_stall_minutes` (integer >= 1, default 30; the phase 4 settings module should accept the key) is shown as state `stalled`
   (queue rows: `state: "stalled"`, `stored_state`, `stalled: true`, `last_output`; `item.builds[*].task.state` / `item.bare_builds[*].task.state`).
   `POST /api/v2/queue {op: "kill_retry", id}` (400 unless the task is stalled) sets `kill_requested`; the orchestrator then kills the builder and then
   the wrapper, each by PID only after its create time and command line (builder: the claim's argv; wrapper: the token) were checked, and queues a fresh
   attempt (attempts reset; error "killed by the user (Kill & retry): ..."); with the approval withdrawn it fails the task instead.
9. **Queue = derived cache (F7, F9).** Reconcile (orchestrator start + every loop; ~0.1 s on the real 102-set catalog): (a) a damaged database
   (`file is not a database`, `malformed`, ...) is renamed `queue.sqlite3[-wal|-shm].corrupt-<time>`, a fresh one created, and every surviving
   wrapper (claim file, live wrapper, no result) re-inserted as a running row with its token; (b) interrupted file transactions are recovered (item
   10); (c) for every approved set: a bare task for each live race without a bare pointer, and a layers task for each approved unit whose build status
   is `none` (no valid publication, no live / queued task; failed units are NOT retried automatically, stale ones are NOT rebuilt automatically);
   (d) queued tasks without a matching approval (job, LOD and digest of `lod_approval`) and bare tasks no approved set needs are cancelled; (e) the
   ready.json revocation of item 3. Readers never raise on a damaged database: they return empty results and record `queue_health`;
   `GET /api/v2/state` has `queue_health` (null when fine, `{ok: false, errors: [..], corrupt, since}`, or `{ok: true, repaired: <kept file>}` after a
   repair), `GET /api/v2/queue` has `queue_health` (the raw health record). Unapprove is ONE transaction (pipeline_v2.json + the ready.json
   revocation, the rev checked before anything is renamed); its queued-task cancel is best effort (reconcile cancels the rest).
10. **Recovery (F8).** Every `files_tx` intent names its `set` and keeps, per file, `before_sha256` and `after_sha256`. Recovery (server start and every
   orchestrator loop) runs under the set lock and restores the backups only when every file holds either what the transaction wrote or its old content;
   otherwise nothing is touched and the intent is marked `conflict` (`conflict_files`): its Recovery card offers `complete` (keep the files as they are
   now) and `rollback` (restore the backups anyway). While a set has an unresolved intent every write of it (LOD, amount, approvals, unapprove, races) is
   **409 `recovering`**; the item has `recovering: [{id, label, conflict}]` and the card a `recovering: read-only` badge.
11. **Repair (F11).** `_ensure` revalidates the publication of every done key; a done fingerprint key whose publication is still missing / invalid is
   reset to queued (attempts kept, event `repair`), for module and bare builds alike. An already-queued key answers `waiting` (new action value in
   `rebuild` / reconcile output; `queued` now means "queued by this call").
12. **Queue totals (F16).** `GET /api/v2/queue` adds `totals` ({state: count} over the whole table), `workers.running` = SQL count of starting + running,
   `page` = `{open_limit, open_total, open_shown, recent_limit, recent_total, recent_shown, recent_since, truncated}`, `stalled` and `stall_minutes`.
   `POST {op: "rebuild_stale"}` (no id): for every approved set in 3d / aligned / completed, rebuild every published unit the stale scan marked stale
   and the stale bare builds of its races; response `{ok, queued, sets}`.
13. **Item additions.** `item.bare_builds = {race: {status: published|stale|building|queued|failed|none, build_id, error?, task?: {id, state, elapsed,
   error?}}}` for the live races of an approved set; `item.builds[*].task` gains `error` for a failed task and shows `stalled`; units gain `frozen` and
   `source_changed`; the item gains `not_completed` and `recovering`.
14. **Promotion id (phase 1 review #3, #4).** A legacy approve writes `approved/<set>/.preview-promotion.json` `{promotion_id}` (it travels with the folder
   into its job when claimed) and records the same `promotion_id` in the origin sidecar and the flat-move intent. Undo (`restore trashlegacy`) withdraws
   only the folder with that promotion id (a folder without a mark, or with another one, is refused: "a later promotion"). Recovery `complete` of an
   interrupted legacy approve also succeeds when the promotion was already claimed (a job folder `<set>--<id>` carrying that promotion id).
15. **Decision files (phase 1 review #10).** `pipeline_v2.json` validation covers nested records (dropped entries, amount values 0..100, approval units
   with job / lod / build_id, required_races, bare map, approval_id); invalid UTF-8 is an unreadable file too.

## G. Phase 3 re-check fixes: backend as built (R2-R13, server parts of R14-R16; supersedes D and F where they differ)
Review: `.codex_jobs/review_v2_phase3_recheck_20261125/result.md`. Frontend parts of R1 / R14 / R16 are done in `tools/preview/web/`.

1. **Bare layers belong to the project root (R13).** Output AND lookup root: `<root>/tools/preview/cache/layers/<race>/` (`builds.bare_root(root)`; on the
   real root this is the builder's default). The dispatcher always passes `--out` (bare: that folder; module: `<module_dir>/layers`). No fallback reads
   another root: `/files/` no longer serves the real repository's cache for a fixture root (D.8 is gone) and `builds.file_url` / `rel_path` raise outside
   the root (ready.json `bare.<race>` = `tools/preview/cache/layers/<race>/<build id>`, relative to the project root).
2. **Slot digests and publication = the builder's validator (R3).** The builder writes `size` + `sha256` of every slot GLB into build.json (= the pointer)
   at publication; `build.validate_build` requires and checks them (an older build without digests is invalid and is rebuilt as `-r<n>`). A pointer counts
   as published only when `builds.pointer_problem` passes, which now ends with `build.validate_build(folder, expect_id, expect)` (cached by the
   (mtime, size, inode) of build.json and every slot file; `fresh=True` uncached: the dispatcher's verdict check and the Aligned approval). A pointer that
   exists but fails is status **`damaged`** (`item.builds[*]` and `item.bare_builds[*]`, with `error`; card badge `damaged build n`, tone error); it counts
   as not built (stage 3d), reconcile queues its rebuild (the builder never reuses it). Certification: the Aligned approval re-reads every pointer uncached
   (bytes rehashed) under the publish locks (item 3) and writes the verified `sha256` into ready.json; Completed derivation uses the cached validation.
3. **One pointer snapshot; approval under the builders' publish locks (R2).** `builds.snapshot()` reads a pointer ONCE and returns (pointer | None,
   problem); `item.builds[*]` (status, id, slot URLs) and the item's bare URLs + `bare_builds` ids each come from one read per derivation
   (`info.bare_snaps`). The Aligned approval, after its checks and still under the set lock, takes `tools/layers/build.py`'s `.publish.lock` of EVERY
   output root it certifies (module layers folders + bare race folders, sorted path order, waiting up to 30 s, else 409 `busy`; the builder never takes a
   set lock), re-reads every pointer uncached, compares with the displayed `args.builds` / `args.bare` (any difference, damaged bytes, or a bare build
   republished since the fingerprint check: **409 `changed`** with `changes`), writes the decision + ready.json, then releases.
4. **ready.json bound to the approval (R4).** `aligned_approval.ready_sha256` = sha256 of the exact ready.json bytes written in the same transaction
   (`decisions.ready_bytes` / `ready_digest`). Completed also requires ready.json to exist, parse (an object with `approval_id`), carry the approval id and
   have exactly that digest (`not_completed`: `ready.json is not the manifest this approval wrote ...`). Reconcile, under the set lock, **quarantines**
   (renames to `ready.json.quarantine-<time>`, bytes kept, queue event `quarantine`, actions.jsonl `quarantine_ready`) an active ready.json whose
   decisions are unreadable, or whose aligned approval exists but whose bytes / approval id are not its own; any other no-longer-Completed set is
   revoked as before (`ready.json.revoked-<time>`). Reconcile output gains `quarantined`.
5. **Lost queue adopts first (R5).** Whenever the database is missing or empty (once per database identity) or was repaired, `Orchestrator.adopt_claims()`
   runs BEFORE reconcile queues anything: every attempt task file (`<id>-a<n>.task.json`) without a result whose claim names a live wrapper (identity
   checked), or, with no usable claim, whose token is on a live process's command line (`--token`), is re-inserted as a running row (key, token, args,
   `approval_gen`); a claim whose wrapper died while its builder lives is adopted as `orphan`. The attempt's task file `task` now carries `approval_gen`.
   Reconcile output gains `adopted`.
6. **Worker slots and Kill & retry (R6).** New task state **`orphan`** (`taskqueue.ACTIVE` = starting | running | orphan; OPEN adds queued): a dead
   wrapper whose builder (claim / row pid + create time) is still alive is not lost: the row becomes `orphan`, keeps its slot, shows `state: "orphan"`,
   `orphan: true` in the queue, and is lost / requeued only once the builder is gone too. `POST /api/v2/queue {op: "kill_retry", id, token}`: `token`
   (the attempt the client saw; queue rows carry `token` for active attempts) is REQUIRED (400 without, 409 `changed` when the row runs another attempt);
   allowed for a stalled or an orphan task. The orchestrator stops the builder, then the wrapper: a process is `gone` (not alive, or its pid now has
   another create time), `killed` (identity + command line verified, killed, confirmed gone), `unverified` (alive but not verifiable: not touched) or
   `survived`. Only when both are gone / killed is a fresh attempt queued; otherwise the row keeps its state and slot, `kill_requested` is cleared and
   `error` says why ("Kill & retry could not stop the attempt: ...", event `kill_failed`).
7. **Legacy promotion identity (R7).** `workflow.py promote --promotion-id <32 hex>` writes `.preview-promotion.json` into its STAGING folder before the
   atomic rename into approved/ and returns `promotion_id`; `actions.legacy_approve` passes it and refuses a promote result without it (it never writes
   into approved/ afterwards). Withdrawal (Undo `restore`, Recovery roll-back of an interrupted approve) needs POSITIVE evidence: the folder must carry
   exactly that promotion id; an entry without a promotion id (written before the fix) withdraws nothing and fails with "manual check needed ...".
8. **Persistent Cancel (R8).** A Queue Cancel stores `cancel_gen` on the row (layers: the set's current 3D approval generation; bare: `manual`). Reconcile
   never re-queues a row cancelled for the current generation; the unit's build status is **`cancelled`** (counts as not built; no automatic work).
   Retry (queue), Rebuild (set) and a new 3D approval clear it. Automatic cancels (unapprove, reconcile, dispatcher) leave `cancel_gen` empty, as before.
9. **Builder adoption rechecks (R9).** See tools/layers/README.md "Publishing": every adoption path rechecks the source digest and fingerprint under the
   publish lock; pointer repair tries the generation the damaged pointer names first, then the newest valid `-r<n>`.
10. **Digests on pins (R10).** `decisions.approve_3d` refuses a unit without a 64-hex `glb_sha256`; validation rejects a malformed one (unreadable card)
   but accepts an absent one (an older pin): such a unit's build status is **`needs_review`** (`unit.needs_review`, card badge `needs 3D review n`, error
   tone; `rebuild` answers `needs_review`), it is never queued or built, and the set needs Back to 3D. Reconcile handles each set on its own: an exception
   is logged (`out.errors`, orchestrator `errors`) and the pass continues.
11. **Full unit identity (R11).** `lod_approval.approval_id` (uuid hex, new in every 3D approval; older approvals use their `time`) is the approval
   GENERATION (`decisions.approval_gen`). Task rows carry `approval_gen` (set when `_ensure` queues / re-queues / retries the row; a waiting queued row is
   re-tagged). `item.builds[*].task` / status and Retry match the FULL identity: set, unit, job, LOD, source digest AND generation (`builds.task_matches`);
   an older generation's attempt never shows on a newer approval, and its failed row is retried for the new approval by reconcile. The dispatcher's
   approval check also refuses a row tagged with another generation. A running attempt of an older generation with the SAME key (same inputs) is not
   re-tagged: its success publishes the identical build, its failure is not shown and the row is retried for the new approval.
12. **Pre-fix intents (R12).** `guard.intent_set(rec)`: the intent's `set`, else the set of the decision file it recorded (`models/<set>/pipeline_v2.json`
   or `models/<set>/ready.json*`). Used by `set_intents` (409 `recovering`), recovery (set lock, the same conflict guard: an old intent without
   `after_sha256` whose file changed is a conflict), the item's `recovering` and the Recovery card.
13. **Stale bare builds (R14, server).** `build_counts.stale_bare`; the card badge `stale n` counts stale units + stale bare races; `GET /api/v2/state`
   adds `stale = {units, bare: [race], sets: [set]}` (what Rebuild stale would rebuild); the stale scan covers the bare build of every live race of every
   approved set in 3d / aligned / completed; `rebuild_stale` rebuilds a stale bare race even when no unit is stale.
14. **Approval payloads (R15, server).** 3D: `args.lods` keys must be EXACTLY the never-saved live units (an extra or unknown key: 409 `changed`).
   Routing is by payload: `args.builds` / `args.bare` -> the Aligned approval, `args.units` -> the 3D approval, whatever the stage became; an Aligned
   payload for a set no longer in aligned / completed is **409 `stale`** (a pinned source changed / needs review) or **409 `changed`** (`stage: aligned
   displayed, <stage> now`), never 400.
15. **Queue listing (R16, server).** Rows: EVERY active attempt (starting / running / stalled / orphan; never truncated) first, then queued (newest first,
   at most `open_limit`), then the recent terminal rows. `page` adds `active_total`, `active_shown`, `queued_total`, `queued_shown` (`open_shown` =
   active + queued shown); totals unchanged. Rows add `orphan` and `token` (active attempts only).

## G. Outfit shoes (user decisions 2026-11-28)

Outfits are generated with footwear on the right foot only. The layer build (tools/layers/README.md "Outfit shoes") makes the shoes separate layers
at two joins, both always built on a body with legs; the app adds a per-race **Shoes** control, a `shoes` Amount group and the choice in the
approval. Hands: section M (2026-12-03).

1. **Builds.** An outfit build (contract 2) has the slots `outfit`, `outfit_above_knee`, `outfit_above_ankle` (required) and, when the right leg has
   footwear below that join, the pairs `lower_leg.l/.r` (knee) and `foot.l/.r` (ankle) (build.json `optional`). `metrics.shoes = {join, barefoot,
   reason, shaft, shoe_role, evidence}` is the builder's default. Bare builds gain `foot.l/.r`. `builds.pointer_problem` uses the builder's own
   `build.contract_problems`: **a build.json without `contract` (contract 1, before the change) stays a valid publication** (one `outfit` layer, bare
   without feet). Such builds are stale (the layer code changed) and are rebuilt with **Rebuild** / **Rebuild stale**, never automatically.
2. **Item.** `item.shoes = {race: {joins: {knee|ankle: {outfit: bool, own: bool}}, auto: {join, source, reason}, saved: {join, source} | null,
   choice: {join, source}}}` for the races of an outfit set whose build has the joins (`catalog.shoes_state`); absent for a gnome and for a contract-1
   build (the single `outfit` layer is shown as before, with a note to rebuild). `source`: `own` | `bare` | `set:<another outfit set>`. `choice` =
   `saved` when its join is built, else `auto`; `own` without an own pair at that join becomes `bare`.
3. **`POST /api/v2/shoes`** `{id, race, join, source, rev}`: saves `pipeline_v2.json` `shoes[race] = {join, source}` (`decisions.set_shoes`: same lock,
   rev check and history as an Amount; the same value writes nothing). `join: null` clears the saved choice (back to `auto`). 400: not an outfit set,
   not approved in 3D, a race without shoe joins, a join that is not built, `own` without an own pair, a donor without a published pair for that race
   at that join. 409 on a rev mismatch. Response `{ok, rev, shoes, stage, state}` (`state` = the race's new `item.shoes` entry).
4. **Amount.** `AMOUNT_GROUPS['outfit'] = ('outfit', 'shoes')`: `POST /api/v2/amount` accepts `group: "shoes"` for outfit sets, and the Aligned
   approval's `args.amount` carries both groups for every race (also a race without shoes: 0). A donor shoe is moved by the TARGET set's `shoes`
   Amount. `GET /api/v2/layers`: an outfit's `lower_leg.*` / `foot.*` rows have the set's `shoes` amount, and every row of an outfit with joins
   carries `shoes` = the set's shown `{join, source}` (the Mix tab composes that combination).
5. **Approve.** `args.shoes = {race: {join, source}}` for exactly the races in `item.shoes` (another race set: 409 `changed`; a choice that is not
   built: 400). Absent: the saved choice, else the default, is approved. The approval stores `aligned_approval.shoes` and merges it into `shoes`;
   `ready.json` gets `races.<race>.shoes = {join, source, outfit_slot, slots: [<low>.l, <low>.r]}`: with `own` the slots are in
   `races.<race>.units.outfit.slots`, with `bare` in the race's bare build folder (`bare.<race>`), and a donor adds `donor: {set, job, lod, build_id,
   slots: {slot: {glb, sha256}}}` (re-read and rehashed at approval; a donor's later rebuild does not move the approval: build folders are immutable).
   `ready.json` `races.<race>.amount` has both groups. Nothing else reads `ready.json` yet (the export is manual). A saved choice that differs from
   the approved one gives the card badge `shoes changed since approval`.
6. **Aligned modal** (`aligned.js`). Outfit composition = bare head + the outfit layer above the chosen join + the two shoe slots (own / donor / bare).
   **Shoes** box: **Join** stepper (Ankle / Knee), **Shoes** stepper (Own, other outfit sets with a pair at that join, Barefoot), **Auto** (clears the
   saved choice) and the auto pick with its reason. Sliders: Outfit and Shoes. Approve needs the outfit layer above the join (own) and both shoe slots
   on screen. Completed shows the approved combination and its text. The armour Boots dropdown lists armour sets only (an outfit's `lower_leg.*` are its
   knee-join shoes). The client sends the `shoes` Amount group and `args.shoes` only to a server whose item has `shoes` (a page opened against an app
   that was not restarted yet keeps working as before).

## H. Mirror of an outfit unit (user decisions 2026-11-29)

Geometry and build contract: `tools/layers/README.md` "Mirrored outfits" and `tools/layers/outfit_mirror.py`. The app's side:

1. **The choice** is per unit, stored like a LOD pick beside `chosen_lod.json`: `models/<set>/<job>/<race>/outfit/mirror_choice.json` =
   `{"mirror": "left" | "right", "snap": <% of the height>, "updated"}`; no file = None. It is a build input (the layer task's post_select reads
   it and passes `--mirror`), so `builds.fingerprint_module` / `builds.source_fingerprint` include it and `builds.module_expect` expects the
   pointer's `mirror` to be its spec: a published build of another choice is `other mirror`, i.e. not this unit's build (status `none`, queued
   again by Approve / the reconcile step; never shown in Aligned, never approved).
2. **`POST /api/v2/mirror`** `{id: "set:S", race, module, job, rev, mirror: "none" | "left" | "right", snap?, hand_join?: "mirrored" | "wrist" | "elbow"}` (`actions.set_mirror` ->
   `decisions.write_mirror`: the set lock, ONE transaction of the choice file and the bumped `pipeline_v2.json`, history action `mirror`).
   400: not an outfit unit, a bad side / snap (limits: `outfit_mirror.SNAP_MAX`) / hand join, not reduced. `hand_join` (Left only, default wrist,
   ignored with Right) is stored as `"hand_join"` in `mirror_choice.json`; the choice dict only carries it when it is `mirrored` / `elbow`. 409: `rev`, `job` (another conversion than the
   displayed one), `locked` (approved in 3D: the choice is frozen with the LODs). The same value writes nothing. Answer `{rev, mirror, previous}`.
3. **Item / editor**: `item.units[].mirror` = `{side, snap[, hand_join]} | null` (an approved unit: the frozen one). `GET /api/v2/label_edits` adds `mirror`
   and `mirror_info` (the model plane in the GLB's own coordinates, `per_pct`, `left_sign`, one part code per face for the hands: 1 `hand.r`, 2 `forearm_stretch.r`, 3 `hand.l`, 4 `forearm_stretch.l`;
   `paint_labels.mirror_info`). **The edits file is unchanged**: face indices of the GLB, both halves' paint kept.
4. **Approve in 3D**: `args.units[key].mirror` = the spec the confirmation showed (`"left:1.0"` | null; optional for an older page) is
   compared with the saved choice (409 `changed`; `"left:1.0:elbow"` carries the hand join, the wrist has no suffix); `lod_approval.units[key].mirror = {side, snap[, hand_join]}` freezes it. **Approve in Aligned** refuses
   when the module folder's choice is not the frozen one, or the build's `mirror` is not its spec; `ready.json`
   `races.<race>.units.outfit.mirror = {side, snap[, hand_join]}` (absent = unmirrored).
5. **Frontend** (`model3d.js`, `mirror3d.js`, `facepaint.js`): three radio buttons None / Left / Right, the snap slider and, with Left only, a
   **Hand join** group of three text radio buttons **Mirrored / Wrist / Elbow** (default Wrist, remembered per unit while the dialog is open) beside the LOD
   selector, only for outfit units, disabled (view-only) once approved; optimistic like a LOD pick (the model switches at once, a 409 reloads).
   The plain viewer and Paint show the mirrored model with the saved paint; the slider previews live in Paint and is applied on release in the
   plain viewer, and saved on release. In Paint every shown triangle maps to its source face: selection, Assign, marks, hide, lips and undo act
   on source faces, so both sides always show the same and the half that is not shown keeps its paint and marks untouched (it cannot be
   selected; Clear marks and Select all only reach shown faces). "Mirror X" (nearest face across x = 0) is switched off while the unit's own
   mirror is shown. The grid and the Approve confirmation show `mirror L / R` (and the join: `mirror L elbow`). **Hands (user 2026-11-29):** with Left the build
   follows the **hand join**: Wrist (default) cuts the right hand at the game body's wrist ring, Elbow the right forearm + hand at the elbow
   ring, and welds it and its mirror into the outfit layers; Mirrored keeps the left half's own hand (no cut); Right is always the plain half +
   reflection (`tools/layers/README.md`, "The hands"; no new slots, nothing changes for Aligned / Mix / `ready.json`). The editor shows the same
   region by body part: with Left + Wrist the faces labelled `hand.l` are not shown and every `hand.r` face is shown whole, in its place and
   reflected, so painting either hand paints the right hand's faces; Elbow does that with `forearm_stretch.*` too; Mirrored shows the kept half
   as it is. There is no ring snap and no stitching in the preview (it shows holes; the built layers join on the game body's ring).
6. **Label review**: unchanged, it reviews the original faces of both halves at the selected LOD and ignores the Mirror choice (the half the
   outfit does not use is reviewed too; its edits are simply not used by the build).

## I. Glove hand fit (user 2026-12-01)

Generated gloves sometimes point straighter than the game body's hand. Every `right_gauntlet_boot` layer build (tools/layers) therefore also publishes an
optional slot pair `lower_arm_handfit.r` / `lower_arm_handfit.l` (same format as `lower_arm.r/.l`: GLB + JSON, morph `fill`, sha256 in build.json `slots`,
listed in build.json `optional`): the glove's hand bent at the wrist onto the body's hand. `build.json` `metrics.hand_fit = {status: "ok" | "skipped", reason?,
angle_deg, capped, tip_offset_mm, centre_offset_mm_before, centre_offset_mm_after, stations}`. A build from before the change has no pair (it stays a valid
contract-2 build), and neither has a build whose fit was skipped. The per-race **Fit glove hands** checkbox in Aligned chooses whether the set's OWN gloves use
the pair instead of `lower_arm.r/.l`. Boots, other sets' gloves and the Mix tab (which keeps using the plain `lower_arm.*`) are unaffected.

1. **Decision.** `pipeline_v2.json` `hand_fit = {race: bool}`. **Default ON (user 2026-12-02; superseded: "absent race = off", only ON races stored):** a race
   with no saved choice uses the fitted pair whenever its published build has it; unticking saves an explicit `false`, ticking an explicit `true` (the
   validation takes a `{race: bool}` object, anything else makes the file unreadable like a bad `shoes`; files written before keep meaning what they
   say: a stored `true` is on, an absent race is now the default). `decisions.set_hand_fit` (same lock, rev check and history action `hand_fit` as
   `set_shoes`; the same value writes nothing). `aligned_approval.hand_fit = {race: bool}` freezes the value of every race with gloves.
2. **Item.** `item.hand_fit = {race: {on, frozen, available, status, reason, angle_deg, capped, slots}}` (`catalog.hand_fit_state`) for every live race of an
   armour set (after its 3D approval) that has a gauntlet build: `on` = the EFFECTIVE value (the saved one, else `available`), `saved` = the saved
   true / false or null, `frozen` = what the Aligned approval froze (null before it),
   `available` = the published build has both variant slots, `status` / `reason` / `angle_deg` / `capped` from `metrics.hand_fit` (`reason` is "rebuild to
   get the hand-fitted gloves" for a build without the pair and without a metric), `slots` = `{lower_arm.r: lower_arm_handfit.r, lower_arm.l: lower_arm_handfit.l}`
   when available. `{}` for outfit sets. `GET /api/v2/layers` lists the pair like any slot, in the Amount group `limbs` (`catalog.SLOT_GROUP`), with
   `variant_of: "lower_arm.r"` / `"lower_arm.l"`; the Mix tab and the Aligned donor lists only look at the plain slot names, so a variant is never offered as a
   glove set of its own. The card badge `glove hand fit changed since approval` shows when a saved value differs from the frozen one.
3. **`POST /api/v2/hand_fit`** `{id: "set:S" (or set: "S"), race, on, rev}` (`actions.set_hand_fit`). 400: not an armour set with a `right_gauntlet_boot`
   module, not approved in 3D, a race without a gauntlet build, `on` that is not true / false, and **`on: true` for a race whose published gauntlet build has
   no hand-fitted pair** (the message says to rebuild; off is always allowed). 409 on a rev mismatch. Response `{ok, rev, hand_fit, stage, state}`. Like the
   Shoes choice (and the Amount) it is not locked by the Aligned approval: the stage stays and Completed shows the badge until the set is approved again.
4. **Approve (Aligned).** `args.hand_fit = {race: bool}` for exactly the races in `item.hand_fit` (`actions._hand_fit_arg`): a different set of races, or a value
   that differs from the saved one, is a 409 `changed`; a non-boolean a 400; absent = the saved values (a client from before the control). When a race is on,
   its published gauntlet build must carry the pair (409 `changed` with a message to rebuild, also re-checked under the publish locks). `ready.json` gets
   `races.<race>.hand_fit = {"on": bool}` for every race with gloves and, when on, `"slots": {"lower_arm.r": "lower_arm_handfit.r", "lower_arm.l": "lower_arm_handfit.l"}`: the
   variant slots with their sha256 are in `races.<race>.units.right_gauntlet_boot.slots` (the plain gloves stay there too). The approval freezes
   `aligned_approval.hand_fit` and saves the values into `hand_fit`. Outfit sets get no `hand_fit` keys.
5. **Aligned modal** (`aligned.js`). Armour sets with a server that sends `item.hand_fit`: a **Glove hands** box with the checkbox **Fit glove hands** under the
   Gloves / Boots pickers. Tooltip / hint: "Bends the glove's hand X deg at the wrist to line up with the body's hand" (X = `angle_deg`, "(capped)" when capped; it says
   the choice does not apply while another set's gloves are picked in the Gloves dropdown). Disabled when the build has no pair, with the reason as the tooltip
   ("rebuild to get the hand-fitted gloves", or the builder's skipped reason); a saved ON whose build lost the pair stays enabled (so it can be unticked) and
   blocks Approve with a message. A toggle is saved at once (one write at a time with the rev, like a shoe pick) and the viewer composes the own gloves from the
   variant slots under the SAME keys `lower_arm.r/.l` (so the approval check and the own-slot check are unchanged). Approve sends `args.hand_fit`. Completed
   (read-only) shows the frozen value as text and composes the frozen choice, with a "changed: now ..." note when the saved value moved.

## J. Boot foot fit (user 2026-12-01)

The boot counterpart of section I; everything works the same with the key `foot_fit` and the boot pair. Every `right_gauntlet_boot` build on a race with
legs also publishes the optional slot pair `lower_leg_footfit.r` / `lower_leg_footfit.l` (the boot's foot moved, turned and lengthened about the ankle onto
the game foot, `geodiv.fit_boot_foot`, tools/layers/README.md "Boot foot fit"), `metrics.foot_fit = {status, reason?, yaw_deg, across_mm, along_mm, stretch,
capped, foot_out_pct {before, after}, ...}`. The per-race **Fit boot feet** checkbox in Aligned chooses whether the set's OWN boots use the pair instead of
`lower_leg.r/.l`. Gloves, other sets' boots and the Mix tab are unaffected.

1. **Decision.** `pipeline_v2.json` `foot_fit = {race: bool}` (absent = the default, ON whenever the build has the pair, since 2026-12-02), validated and saved like `hand_fit` (`decisions._fit_problem`, `_fit_saved`,
   `set_foot_fit`, history action `foot_fit`); `aligned_approval.foot_fit = {race: bool}` freezes the value of every race with legs.
2. **Item.** `item.foot_fit = {race: {on, frozen, available, status, reason, yaw_deg, shift_mm, stretch, capped [names], foot_out_pct {before, after}, slots}}`
   (`catalog.foot_fit_state`) for every live race of an armour set after its 3D approval that has a gauntlet build AND whose game body has legs
   (`catalog._race_has_legs`; the gnome has no entry and the client shows no control). `shift_mm` = the move along + across the foot. `reason` is "rebuild to get
   the foot-fitted boots" for a build without the pair and without a metric. `slots` = `{lower_leg.r: lower_leg_footfit.r, lower_leg.l: lower_leg_footfit.l}` when
   available. `GET /api/v2/layers` lists the pair in the Amount group `limbs` with `variant_of: "lower_leg.r"` / `"lower_leg.l"`. Card badge: `boot foot fit changed
   since approval`.
3. **`POST /api/v2/foot_fit`** `{id | set, race, on, rev}` (`actions.set_foot_fit`, sharing `_set_fit` with the hand fit): the same 400 / 409 rules as section I, and a
   400 for a race without legs (no state), for either value of `on`.
4. **Approve (Aligned).** `args.foot_fit = {race: bool}` for exactly the races in `item.foot_fit` (`actions._foot_fit_arg`, the same rules as `args.hand_fit`; a race
   without legs is not in it). `ready.json` gets `races.<race>.foot_fit = {"on": bool}` and, when on, `"slots": {"lower_leg.r": "lower_leg_footfit.r", "lower_leg.l":
   "lower_leg_footfit.l"}` (the variant slots with their sha256 are in the unit's slot list); the approval freezes `aligned_approval.foot_fit`. Races without legs and
   outfit sets get no `foot_fit` key.
5. **Aligned modal** (`aligned.js`, shared with the glove fit through the `FITS` table). A **Boot feet** box with the checkbox **Fit boot feet** next to **Glove hands**,
   only on a race with the control (none for the gnome). Tooltip / hint: "Moves, turns and lengthens the boot's foot about the ankle to cover the body's foot (turn, shift,
   stretch, foot outside the boot before to after)"; disabled with the reason when the build has no pair; a saved ON whose build lost the pair blocks Approve. The viewer
   composes the own boots from the footfit URLs under the plain keys `lower_leg.r/.l` while it is on and the Boots dropdown is on own. Approve sends `args.foot_fit`.
   Completed shows the frozen value as text with a "changed: now ..." note.

### I/J as changed on 2026-12-02 (default on)
- `_fit_arg` (Approve) compares `args.hand_fit` / `args.foot_fit` with the EFFECTIVE value (409 `changed` otherwise; absent arg = the effective values), and
  `aligned_approval.<key>` / `ready.json races.<race>.<key>` record the effective value. The approval writes `pipeline_v2.json` `<key>` only for races that
  already have a saved choice (an unsaved race stays on its default). The badge `... changed since approval` compares the effective value with the frozen
  one (`catalog._fit_changed`, computed in `catalog.apply_auto`). The Aligned checkbox shows `item.<key>[race].on` (the effective value).

## K. Auto Amount and review order (user 2026-12-02)

The user: the Amount is mostly needed when the outfit mesh is too small (gnome outfits are often far too spherical and need a lot); a little garment
inside the body is fine, pushing everything out looks baggy. So every layer build measures how much garment is inside the game body along the slider,
the app shows an AUTOMATIC Amount wherever none is saved, and the Aligned tab is reviewed worst fit first.

1. **Builder.** `layers.inside_curve` (tools/layers/README.md "Inside curve"): per slot (incl. the shoe pairs and the hand / foot fitted variants)
   build.json `metrics.inside[slot] = {depth_mm, curve, curves: {"0" | "2" | "5" | "10" | "15" | "20" | "30": [21 shares]}, p90_mm: [21], garment_cm2,
   samples}`: the share of the slot's garment surface more than D mm inside the body at Amount t = 0, 0.05, ..., 1 (positions as the viewer shows them).
   Changing the builder made every build stale (accepted: they are being rebuilt anyway). A build without it stays valid.
2. **Rule** (`tools/preview/v2/auto_amount.py`, the ONE place to retune; the app reads it at start, no rebuild needed while the depth is a recorded one):
   `AUTO_DEPTH_MM` = 10, `AUTO_SHARE` = 0.08, `FROM_FLOOR` = true, `ROUND_TO` = 5. A slot's auto Amount = the smallest t whose share at AUTO_DEPTH_MM,
   minus the curve's own minimum (FROM_FLOOR: garment the slider never moves out - slab inner walls, garment kept hidden inside the body, the ring tapers,
   the gnome's blob body - does not count), is at most AUTO_SHARE; rounded up to 5; 100 when never. A group's auto Amount = the largest over the slots the
   race SHOWS in that group (`from_slot` names it). Calibration below.
3. **Shown slots** (`catalog.shown_amount_slots`): armour `body` = torso; `limbs` = both gloves and (with legs) both boots, the hand / foot fitted variants
   where the race's effective Fit glove hands / Fit boot feet is on; outfit `outfit` = the layer above the shown shoe join (or the single `outfit` layer),
   `shoes` = the own pair at that join, another set's pair (that set's curve; resolved with all sets derived, `catalog._derive_all` / approve), Barefoot =
   `{value: 0, barefoot: true}`, no joins = null. Donor gloves / boots of armour sets keep the donor's own shown Amount (`GET /api/v2/layers`).
4. **Item.** `item.auto_amount = {race: {group: {value, share_at_0, p90_at_0, from_slot} | null}}` (null: a shown slot has no curve, an old build: the client
   shows DEFAULT_AMOUNT 0 and "rebuild for auto"); `share_at_0` = area-weighted share of the group's garment inside at Amount 0 (raw, at AUTO_DEPTH_MM),
   `p90_at_0` = the largest p90 depth; `item.fit_scores = {race: {score, raw, auto}}` (item 7); `item.auto_rule = {depth_mm, share}` (tooltips). `{}` before the 3D approval.
   **The shown Amount** everywhere on the server (`catalog.effective_amount`): the saved value, else the auto value, else DEFAULT_AMOUNT
   (`GET /api/v2/layers` rows, `amount changed since approval`).
5. **`POST /api/v2/amount`** `{..., value: null}` deletes the saved Amount (back to auto; a request without `value` is a 400; nothing saved = nothing written, the rev stays; history detail
   `value: null`). The answer adds `auto` = the race's `{group: entry}`.
6. **Approve (Aligned).** Unchanged contract: `args.amount` = the full map the client displays (saved, else auto, else 0), frozen whole into
   `aligned_approval.amount` and `ready.json races.<race>.amount`, so ready.json records the Amount actually used. **Decision on the consistency check:** there
   is still no displayed-vs-saved 409 for Amounts (there never was: the builds, bare builds, shoes and fits that determine the auto value are each checked
   and 409 when they changed, so an auto value cannot silently differ). What is SAVED into `amount`: a group that already has a saved value, or whose
   approved value differs from the server's auto value (a slider moved but not yet saved); a group approved at its auto value stays unsaved (keeps its
   "auto" mark and reset). `amount changed since approval` = the shown value (saved, else auto) differs from the frozen one.
7. **Review order.** A race's badness `score` = the area-weighted share of the garment of ALL its shown slots more than AUTO_DEPTH_MM inside the body at
   Amount 0 ABOVE each curve's own floor (FROM_FLOOR, like the auto Amount: the part the slider can fix, so a race never reads "inside 40% · auto 0";
   coordinator 2026-12-02, superseding the first version's raw share), `auto_amount.race_score`; null when a shown slot has no curve. `item.fit_scores =
   {race: {score, raw, auto}}` also carries `raw` = the plain share at Amount 0, floors included (data only; the badge, the race order and the sort use
   `score`). `card.fit = {score, race, auto, races: {race: {score, raw, auto}}}` = the WORST race (`catalog.fit_summary`), and Aligned cards get the badge `inside 23% · auto 60` (warn from auto 50).
   **Aligned tab:** sort **Worst fit first** (default) or **Name** in the filter row (`filters.alignedSort`, remembered; `filters.sortCards`); sets without a
   score come last by name; the modal's < > follows the shown order (main.js `visible`). **Aligned modal:** the race selector lists races worst first with
   "inside 23% · auto 60", and with Worst fit first the modal opens on the worst race. Monsters are not affected (no score; sorted last, they are not in
   Aligned anyway).
8. **Aligned modal** (`aligned.js`): an unsaved slider shows the auto value marked `auto` (tooltip: the share / p90 at Amount 0 and the slot that needs
   it most); a saved or moved one shows a small **auto** button that resets it (POST value null). `rebuild for auto` when the build has no curve. A page
   against a server without `item.auto_amount` behaves as before. Agents never save or reset Amounts on the user's behalf.

### K calibration (2026-12-02)
Measured: the published builds of all 36 sets in 3D / Aligned / Completed (528 units, 1186 slots, from their `scenes/*__a0/__a100.npz`; the builds carry no
curve yet), run through the app's own `catalog.auto_amounts` (scratch scripts `measure.py` / `analyse.py`). The user had saved only 21 Amounts (5 sets) and
said they are a weak reference (they will set more later), so the constants were chosen from the sanity checks, not fitted to those 21: gnome outfits
must get a lot, most other sets little, and nothing is pushed out to bagginess to clear a few mm.

- A plain share threshold (no floor) pushes most units to 100 (e.g. 10 mm / 5 %: untouched median 55, 39 % at 80 or more), because the curves keep a
  floor at Amount 100. FROM_FLOOR fixes that on every measure.
- Grid with FROM_FLOOR (MAE vs the 21 user values; gnome outfit median / min; other races' untouched groups: median, share >= 50, share >= 80):
  5 mm 3 %: 28.0, 90 / 80, 65, 0.70, 0.21 | 5 mm 5 %: 32.3, 85 / 70, 50, 0.51, 0.05 | 5 mm 8 %: 32.9, 75 / 50, 30, 0.29, 0
  10 mm 3 %: 32.6, 85 / 70, 45, 0.46, 0.07 | 10 mm 5 %: 33.5, 80 / 65, 25, 0.26, 0 | **10 mm 8 %: 35.3, 70 / 55, 5, 0.12, 0**
  15 mm 3 %: 34.5, 80 / 60, 25, 0.25, 0.01 | 15 mm 5 %: 36.2, 70 / 50, 5, 0.13, 0 | 15 mm 8 %: 38.0, 62.5 / 40, 0, 0.03, 0
  The 21 values agree with no setting (MAE 28-41 everywhere: e.g. breastplate human_female body 100 next to elf_female body 100 with 3 % inside).
- **Chosen: 10 mm, 8 %, FROM_FLOOR.** Distribution (q25 / median / q75 / max): gnome outfits 65 / 70 / 75 / 85 (24 units, all 55-85); other outfits
  0 / 20 / 45 / 70; their shoes 0 / 5 / 25 / 70; armour body (non-gnome) 0 / 0 / 20 / 55, limbs 0 / 0 / 10 / 65; gnome armour body 55 / 60 / 70 / 75.
  The worst races by raw share are all gnomes (0.43-0.63 inside at Amount 0), the best elves (0.01-0.03); the review score is the above-floor share (item 7).

| set | race | group | user | auto (10 mm, 8 %) | share@0 | p90@0 mm | from slot |
| --- | --- | --- | --- | --- | --- | --- | --- |
| african_ceremonial_outfit_23_kings_guard_full_dress | halfling_female | outfit | 0 | 0 | 0.113 | 29.6 | outfit_above_ankle |
| breastplate_07_hand_me_down_cuirass | dwarf_female | limbs | 100 | 25 | 0.182 | 52.4 | lower_leg.r |
| breastplate_07_hand_me_down_cuirass | dwarf_male | body | 23 | 0 | 0.081 | 71.6 | torso |
| breastplate_07_hand_me_down_cuirass | dwarf_male | limbs | 56 | 0 | 0.125 | 54.9 | lower_arm.r |
| breastplate_07_hand_me_down_cuirass | elf_female | body | 100 | 0 | 0.028 | 14.9 | torso |
| breastplate_07_hand_me_down_cuirass | human_female | body | 100 | 15 | 0.116 | 28.1 | torso |
| breastplate_07_hand_me_down_cuirass | human_female | limbs | 41 | 0 | 0.000 | 6.6 | lower_arm.r |
| breastplate_07_hand_me_down_cuirass | human_male | body | 3 | 0 | 0.019 | 13.8 | torso |
| breastplate_07_hand_me_down_cuirass | human_male | limbs | 31 | 0 | 0.065 | 27.7 | lower_arm.r |
| chain_mail_05_stable_mail_tunic | dwarf_female | body | 55 | 0 | 0.055 | 16.4 | torso |
| chain_mail_05_stable_mail_tunic | dwarf_female | limbs | 0 | 45 | 0.272 | 39.0 | lower_leg.l |
| chain_mail_05_stable_mail_tunic | human_female | body | 64 | 0 | 0.093 | 22.4 | torso |
| chain_mail_05_stable_mail_tunic | human_male | limbs | 35 | 20 | 0.122 | 18.4 | lower_leg.l |
| colonial_warm_outfit_20_kenya_safari_shirtdress | orc_male | outfit | 59 | 60 | 0.309 | 60.3 | outfit_above_ankle |
| hide_04_scrap_fur_jerkin | dwarf_female | body | 0 | 20 | 0.170 | 32.4 | torso |
| hide_04_scrap_fur_jerkin | dwarf_female | limbs | 0 | 0 | 0.136 | 56.4 | lower_arm_handfit.r |
| hide_04_scrap_fur_jerkin | human_female | body | 41 | 30 | 0.143 | 30.4 | torso |
| hide_04_scrap_fur_jerkin | human_female | limbs | 30 | 0 | 0.020 | 30.2 | lower_arm.r |
| hide_04_scrap_fur_jerkin | human_male | body | 0 | 0 | 0.039 | 41.3 | torso |
| hide_04_scrap_fur_jerkin | human_male | limbs | 53 | 0 | 0.078 | 34.0 | lower_arm.r |
| hide_04_scrap_fur_jerkin | orc_male | body | 88 | 55 | 0.279 | 48.3 | torso |

(The limbs rows already use the default-on hand / foot fit, as the app now shows them; the published builds mostly have no fitted pairs yet.)
Retune in `tools/preview/v2/auto_amount.py` once the user has set more Amounts; restart the app to load it.

**These numbers predate the coherent Amount fill (2026-12-02, `tools/layers/README.md` "The Amount fill"):** they were measured on builds made with
the old per-vertex fill. The curves at Amount 0 do not change, but the floors at Amount 100 and the Amount at which the curves drop do (gnome garment
more than 10 mm inside at Amount 100: median 12.3 % -> 3.4 %). The auto constants (10 mm, 8 %, FROM_FLOOR) stay as they are; re-check this
calibration after the rebuild with the new fill.

## L. Shoulders slider (user 2026-12-03)

User: "This works great for the normal models, but on the gnome the new expansion method expands the shoulders a lot more than I'd like. Can we make
an alternative just for the gnomes - a separate slider for the shoulders and neck region."

1. **Builder** (`tools/layers/README.md` "Shoulder split"; `layers.SHOULDER_SPLIT_RACES = ('gnome_female',)`, `SHOULDER_SPLIT_SLOTS` = the outfit
   layers and the armour `torso`). The final Amount displacement `D` of such a layer (what `fill` held before) is written as two morph targets in this
   order: `fill` = `(1 - w) D` and `fill_shoulders` = `w D`, with `w` in [0, 1] the smooth shoulder + neck region weight (torso from about the armpit
   up, the upper arm near the shoulder, the head; defined on the game body and carried to each vertex by its closest body point). Amount `a`, Shoulders
   `b`: `base + a (1 - w) D + b w D`; `a = b` is exactly the single-target shape. Every other race / slot is byte for byte as before (one target).
   build.json `metrics.shoulders[slot]` = the region stats (its presence = "this layer has the Shoulders slider"), `metrics.inside_shoulders[slot]` =
   the region's inside curve; `metrics.inside[slot]` of a split slot is then the REST's curve (garment weighted by `1 - w`). Both curves are
   measured along `a = b = t` (decision: the same positions every curve has always used; the region's share hardly depends on the Amount where
   `w` is near 1, and the blend zone counts half in each). Fold safety: no face turns over at any (a, b) of a 5 x 5 grid (the guard evens out `w`
   on faces that would; counts in `shoulders.folds`).
2. **Group.** `catalog.amount_groups(info, race)` = `AMOUNT_GROUPS[kind]` + `'shoulders'` when the race's SHOWN main layer (an outfit's `outfit` /
   `outfit_above_*` layer, an armour's `torso`) has the split; `item.amount_groups = {race: [groups]}`. Saving (`POST /api/v2/amount`, group
   `shoulders`, `null` = auto) and Approve (`args.amount[race]` must hold exactly the race's groups) are per race; other races are refused the group.
3. **Auto value** of `shoulders`: the same rule and constants as every group (`auto_amount.group_auto` on `metrics.inside_shoulders`, section K);
   a split without a region curve (its garment under 1 cm2) has the slider but no auto value (`rebuild for auto`), and this never voids the race's
   score. **Review order:** the race's score also counts the region's curve (area-weighted by the region's weighted garment area), so the score
   still covers the whole garment (rest + region = the slot's garment area).
4. **Approval / ready.json:** `aligned_approval.amount[race]` and `ready.json races.<race>.amount` carry `shoulders` for a race that has it
   (e.g. `{"outfit": 70, "shoulders": 30}`). **For the game export:** a layer GLB with the targets `fill` and `fill_shoulders` is shown with the
   weights (amount.outfit or amount.body) / 100 and amount.shoulders / 100; a GLB with only `fill` uses its group's amount as before. An approval
   (or ready.json) without `shoulders` for such a race was made before the split: the region moved with the main group, so `shoulders` = that
   group's value (`catalog.frozen_amount`; the "amount changed since approval" check and the Completed view use the same fallback).
5. **Client.** `aligned.js`: a "Shoulders" slider right under the Amount / Body slider (`groupsFor(kind, shoes, shoulders)`), with the auto mark,
   reset and save like the others (`.amount-row` keeps the slider's min width); the composed outfit / torso layer of such a race carries
   `morphShoulders` and `viewer.setLayerMorph(key, amount, shoulders)` drives `fill` and `fill_shoulders`; a layer without `fill_shoulders` is
   unaffected; Hold Space puts both at 0. `viewer.js`: without a Shoulders weight, `fill_shoulders` follows `fill` (the single-target shape): Mix
   (one preview slider) and any other caller need no change. `GET /api/v2/layers` adds `amount_shoulders` to split layers (data only).
6. Agents never save, reset or approve a Shoulders value on the user's behalf. A gnome unit gets the target only after a rebuild with this code.

## M. Outfit arm fit and hand joins (user decisions 2026-12-03)

User: "do both, with a checkbox to switch the hand stitching off". An outfit's arms and hands were the GENERATOR's, placed only by the body
alignment: on some units the generated hand lay 50-110 mm from the game hand (gnome peasant smock: the arm posed differently; ragged goatherd gnome:
the arm short; human_female: long). Geometry: `tools/layers/README.md` "Outfit arm fit" and "Outfit hand joins". The app's side:

1. **Builder.** Every outfit build first retargets both generated arms onto the game arms (`geodiv.fit_outfit_arms`, `metrics.arm_fit`). An
   UNMIRRORED outfit unit on a body with whole arms (every race, the gnome included) is then built with the **hand joins** (build.json contract 3):
   its outfit layers (`outfit`, `outfit_above_knee`, `outfit_above_ankle`) end at the game body's ELBOW rings, and its generated arm ends are optional
   slots of their own, each side its own (nothing is mirrored), each slot on its own (no pair rule: a cut-off cuff can leave a forearm with nothing
   of its own; a full sleeve across the elbow is divided at the elbow and wrist by body part, user report 2026-12-05, `layers.SLEEVE_SPLIT`): `forearm_gen.r/.l` (elbow ring to wrist ring) and `hand_gen.r/.l` (below the wrist ring). `metrics.hands = {active: true, join,
   reason, evidence, pieces}` is the builder's default join (`layers.pick_hands`: the elbow when both generated forearms are at least 75 % bare
   skin, else the wrist). Bare builds (contract 3) gain `hand.l/.r`. A mirrored unit (Left / Right) records `metrics.hands = {active: false,
   reason}` and keeps its Mirror hand join (section H; its outfit layers keep their welded hands). A contract-2 build (before this) stays a valid
   publication: one outfit layer per join with its own hands, no Hands box ("rebuild for hand joins" in the Layers notes).
2. **Item.** `item.hands = {race: {auto: {join, game: true, reason}, saved: {join: auto | wrist | elbow, game} | null, choice: {join: wrist |
   elbow, game}, frozen: {join, game} | null, own: {slot: true}, bare_hands: bool, pieces: [[slot, own | bare], ...]}}` for the races whose outfit
   build has `metrics.hands.active` (`catalog.hands_state`). `choice` = the saved one (a saved join `auto` and an unsaved race take the builder's
   join; an unsaved race has Game hands on). `pieces` (`catalog.hand_pieces`, the same rule as `aligned.js handPieces`), per side right then left:
   Game hands + wrist = own `forearm_gen.<s>` (when built) + bare `hand.<s>`; Game hands + elbow = bare `lower_arm.<s>`; own hands = own
   `forearm_gen.<s>` (when built) + own `hand_gen.<s>` (bare `hand.<s>` when it was not built). A bare build without `hand.l/.r` (contract 2):
   `bare_hands: false`, the wrist + Game hands pieces fall back to the own hands, and Approve refuses that choice (rebuild the bare layers).
3. **`POST /api/v2/hands`** `{id, race, join: auto | wrist | elbow, game: bool, rev}`: saves `pipeline_v2.json` `hands[race] = {join, game}`
   (`decisions.set_hands`: same lock, rev check and history as the Shoes; the same value writes nothing); `join: null` clears it (the default: Game
   hands on, the builder's join). 400: not an outfit set, not approved in 3D, a race without the hand joins, a bad value; 409 on a rev mismatch.
   Response `{ok, rev, hands, stage, state}`.
4. **Amount.** No new group: the own arm ends move with the outfit's Amount (`slot_group` -> `outfit`). `catalog.shown_amount_slots` adds the own
   pieces of the shown choice to the `outfit` group, so the automatic Amount and the worst-fit-first score measure what is shown (the bare game
   pieces have no curve and need none). The shoulder split is unchanged (only the outfit layers have it; the arm ends are below the shoulder band).
5. **Approve.** `args.hands = {race: {join: wrist | elbow, game}}` for exactly the races in `item.hands`, equal to their shown `choice` (another race
   set or another choice: 409 `changed`; a value of the wrong form, e.g. `auto`: 400; Game hands at the wrist without bare hand layers: 409).
   Absent: the shown choices. Under the publish locks the pieces are recomputed from the approved unit build and the freshly read bare build and
   must equal the shown ones. Stored: `aligned_approval.hands` (the saved choices are not rewritten: what was approved is the shown value);
   `ready.json races.<race>.hands = {join, game, pieces: [[slot, own | bare], ...]}` (own slots are in `races.<race>.units.outfit.slots`, bare ones in
   the race's bare build folder `bare.<race>`). **For the game export:** with `hands` present the outfit layers end at the elbows and the listed
   pieces complete the arms; without it the outfit layers carry their own hands. A shown choice that differs from the frozen one gives the card
   badge `hands changed since approval` (Completed shows `hands changed: now ...`).
6. **Aligned modal** (`aligned.js`). A **Hands** box per race (only with `item.hands[race]`): **Game hands** checkbox (default on) and **Join**
   stepper Auto (the builder's join; its reason is the tooltip and the hint) / Wrist / Elbow (disabled while Game hands is off: the join only
   matters for the game pieces); a change is shown at once and saved in the background (POST /api/v2/hands; the default clears the saved choice).
   Composition: the outfit layer (above the shoe join, or the single one) + the pieces. Approve needs the own pieces on screen as own layers and the
   bare ones loaded; it sends `args.hands`. The Base outline skips the bare `hand.*` layers (they are the hands of `lower_arm.*`). Completed shows the
   frozen choice as text. **Mix:** an outfit's layer rows carry `hands = {join, game, pieces}` (the set's shown choice) and Mix composes those pieces.
7. Agents never set the Game hands checkbox or the join, and never approve them, on the user's behalf. An outfit unit gets the hand joins only after a
   rebuild with this code; the bare layers of a race get `hand.l/.r` only after their rebuild.

### M as changed on 2026-12-10 (cuffs, body sleeves, Arm ends from)

User report (african_tribal_outfit_05_sahel_indigo_farmer human_male): with Game hands at the wrist the left wrist's yellow cuff was missing, and
with the Elbow join the game forearm poked through the robe's sleeve. Geometry and numbers: `tools/layers/README.md` "Outfit hand joins".

1. **Builder, cuffs.** An arm-end piece goes with `hand_gen` only when at least 80 % of it is on the hand (`layers.HAND_WHOLE`); a cuff across the
   wrist stays with `forearm_gen`, and a left / right pair of pieces is decided together from the mean of its two hand shares. (Before: half of the
   piece's arm-end share, per side, so the same cuff at 47 % / 53 % went to `forearm_gen.r` and to `hand_gen.l`, which Game hands at the wrist
   hides.) A divided sleeve's faces past the wrist go to `forearm_gen` too.
2. **Builder, body sleeves.** A robe / coat whose sleeves are one colour piece with its body is divided at the elbows per face
   (`layers.BODY_SLEEVE_SPLIT`): its forearm + hand faces go to `forearm_gen`, so every outfit layer ends at the elbow rings and Game hands at the
   elbow shows the game forearm with no sleeve round it. Wrist + Game hands shows the same whole sleeve as before (outfit + `forearm_gen`).
3. **Builder, the other side's arm ends (build contract 4).** Every unit with the hand joins also builds the reflection of each arm end as an
   optional slot, each on its own: `forearm_gen_fromr.l`, `hand_gen_fromr.l` (the right arm's, worn on the left) and `forearm_gen_froml.r`,
   `hand_gen_froml.r` (the left arm's, worn on the right); `metrics.hands.mirrored` says which were built. A contract-3 build has none and stays valid.
4. **Item.** `item.hands[race]` gains `from_sides = {right, left: bool}` (the build has reflections of that arm's ends) and `own` lists the mirrored
   slots too. The hands choice gains the optional key `from: right | left` (**Arm ends from**; Own is stored as NO key, so every saved, frozen
   and approved choice from before means Own and compares equal to an Own choice made now). `choice` carries `from` only when it is saved and
   `from_sides` has it (a saved Right on a build without the reflections shows Own). `pieces` (`catalog.hand_pieces`, `aligned.js handPieces`):
   with `from: right` the LEFT arm's own pieces are `forearm_gen_fromr.l` / `hand_gen_fromr.l` in place of `forearm_gen.l` / `hand_gen.l`, with
   `from: left` the right arm's are the `_froml.r` slots; source `own` (slots of the same unit build); the bare game pieces are unchanged, so with
   Game hands at the elbow the choice changes nothing. A mirrored piece that was not built (its source arm has none) is simply absent: the side's
   own piece is never shown in its place.
5. **`POST /api/v2/hands`** takes `from: own | right | left` (absent = own); 400 for another value and for an arm whose reflections the published
   build does not have. `join: null` still clears the whole saved choice.
6. **Approve.** `args.hands[race]` may carry `from` and must equal the shown choice as before; `aligned_approval.hands` and `ready.json
   races.<race>.hands = {join, game[, from], pieces}` freeze it. **For the game export:** nothing new to read: `pieces` already names the slots
   (the mirrored ones are in `races.<race>.units.outfit.slots` like every own slot).
7. **Aligned modal.** The Hands box gains the stepper **Arm ends from**: Own (default) / Right / Left, listing only the arms in `from_sides`;
   shown only when the build has reflections and the outfit's own arm ends are in use (Game hands at the wrist, or Game hands off); saved at once
   with the hands choice. The text forms (`handsText`: the layer notes, Completed, the "hands changed" notes) add "arm ends from the right / left".
   Mix composes `hands.pieces` as before.
8. Agents never set Arm ends from on the user's behalf. A unit gets the new rules and the mirrored slots only after a rebuild with this code.
9. **Builder, the elbow border.** A divided sleeve is cut on the plane of the game body's elbow ring (faces split there), nothing moves that
   border at Amount 0, and it has one Amount move in every layer (the full `outfit` layer's, imposed on the outfit layers above the shoe joins
   and on `forearm_gen`), so the outfit and the own forearm meet at every Amount (measured 0.00 mm at 0 / 50 / 100 on three units; before: up to
   55 mm apart at Amount 100, 8.5 mm at Amount 0). A mirrored forearm's border vertices are put on the other arm's border line and move along
   it. Nothing for the app: the slots, the contract and the composition are the same.

## U. Align arms by hand (user request 2026-12-10)

**What the user gets.** In the Aligned modal's **Hands** box, per race, a checkbox **Align arms by hand** (default OFF; only for an unmirrored
`outfit` unit of a race with arms). Ticked the first time, the server queues a second layer build of that race's outfit unit at its approved LOD
at once: the HAND-ALIGNED VARIANT, whose arm fit anchors on the visible generated bare hand instead of the faces labelled hand
(`tools/layers/README.md` "Hand-aligned arm fit": wide sleeves whose hands sit too high). The box says "Building hand-aligned arms..." and the
normal build stays on screen; when the variant is published every layer of the unit comes from it. Unticking shows the normal build again at
once, ticking again the variant at once: both builds are kept. **Agents never set it on the user's behalf.**

**Storage.**

- Layers: the variant is a build of its own beside the normal one: `build.py --arm-align hand`, fingerprint + `arm_align=hand`, build id
  `<lod>__hand-<fp12>`, pointer `<module>/layers/current_<lod>__hand.json` (in the post-select shadow like every unit build). The normal
  pointer `current_<lod>.json` is never replaced by it.
- Decisions: `pipeline_v2.json` `hand_align` = `{race: true}` (an off race is absent), `decisions.set_hand_align`, history entry `hand_align`.
  Frozen by the Aligned approval as `aligned_approval.hand_align` = `{race: bool}` for every race that has the checkbox.
- `ready.json`: `races.<race>.hand_align` (bool) and, when true, the outfit unit's entry IS the variant build: its `build_id`, slot files and
  hashes, plus `arm_align: "hand"`.

**Server.**

- `POST /api/v2/hand_align {id, race, on, rev}` (`actions.set_hand_align`): outfit set, approved in 3D, a live race whose unit can have the
  variant (`catalog.hand_align_possible`), else 400; a stale rev 409. `on: true` saves and calls `_ensure_layers(..., variant='hand')`: a
  missing / out-of-date variant gets a `layers` task (key `layers:<set>:<unit>:<lod>__hand:<job>:<sha12>[:fp12]`, `args.arm_align = "hand"`), a
  current one is reused (`build: "current"`). It is an ordinary task of the `layers` lane: the Queue setting **Layer builds** (local / colab /
  auto), the local pool's one-at-a-time-while-present rule, Pause all, Retry / Cancel and the publication check apply unchanged
  (`Orchestrator.default_argv` / `colab_argv` add `--arm-align hand`; `_publication_problem` reads the variant's pointer). `on: false` saves
  and builds nothing; the reconcile step cancels a still-queued variant task (`actions.variant_wanted`).
- `catalog`: `info['builds'][key]` is the build SHOWN: the variant while the choice is on AND both builds are published (its record has
  `variant: "hand"`), else the normal one. `info['build_parts'][key] = {normal, hand}` exists only while the choice is on;
  `catalog.build_records(info, key)` lists the builds the rebuild / stale logic may touch. So GET `/api/v2/layers`, the Hands / Shoes / Amount
  states, Mix and Completed read the chosen build without knowing about variants. `item.hand_align[race]` = `{on, shown, status, build_id,
  normal_build_id, error, task, queue, frozen, arm_fit}`.
- Approve (`actions.approve_aligned`): `args.hand_align` = the shown value of every race with the checkbox (absent = the saved values); another
  value than the saved one, or an ON race whose variant is not the build shown yet, is a 409 `changed`. The fingerprint / snapshot / slot
  checks run against the pointer of the build shown.
- Completed: the set is certified against the build the approval froze (`catalog._approved_record`), so ticking / unticking afterwards does
  not take it out of Completed; the card says "arm alignment changed since approval" until it is approved again (like the Shoes and Hands).
- Stale / rebuild: Rebuild, Rebuild stale, Back to 3D's re-approval, the reconcile step and the stale scan work on `build_records`: the
  variant only while its race's choice is on (stale key `<set>/<race>/outfit#hand`). A missing or old variant of an off race is never
  reported, queued or rebuilt. `restamp.py` treats variant pointers as entries of their own.

**Client** (`web/aligned.js`): the checkbox and its hint line in the Hands box (`drawAlign`), `pickAlign` (save, then reload), `watch()` polls
while a wanted variant is queued / building (status "Building hand-aligned arms..."), Approve is off while an ON race's variant is not shown
and sends `hand_align`. The Queue tab marks the task "hand-aligned arms". Completed shows "Arms aligned by hand: yes / no".

**Tests.** `tools/layers/test_build.py` `ArmAlignTest`, `test_arm_fit_by_the_visible_hand`; `tools/preview/v2/test_phase3.py`
`HandAlignTests`; `test_layers_colab.py` / `tools/pixal3d_colab_pipeline/test_colab_layers.py` (the option reaches Colab).

## V. Mirror in Aligned (user request 2026-12-10)

User: "We should be able to enable mirroring in the Aligned screen modal, ideally without a load of rebuilding... But I don't want it to make
the other rebuilding stage take twice as long." The 3D tab's Mirror (section about the 3D modal; `outfit_mirror.py`) is an input of the layer
build. This one mirrors the LAYERS that are already built (`tools/layers/layer_mirror.py`, `tools/layers/README.md` "Mirror in Aligned"): a few
seconds per race, on demand, and nothing is added to the normal layer build.

**The choice.** Per race of an outfit set, for an outfit unit that is NOT mirrored in 3D: None (default) / Left / Right plus a centre snap (%
of the height, 0 to 3, step 0.1, default 1.0). `pipeline_v2.json` `aligned_mirror` = {race: {side, snap}} (a race that is not mirrored is
absent); `POST /api/v2/aligned_mirror {id, race, side: none | left | right, snap, rev}` (`actions.set_aligned_mirror`,
`decisions.set_aligned_mirror`; history action `aligned_mirror`). A unit mirrored in 3D has no such choice: its box says "Mirrored in 3D"
(read-only; Back to 3D changes that one) and the POST is a 400. Not locked by the Aligned approval (like the Shoes): a Completed set stays
Completed and shows the badge "mirror changed since approval" until it is approved again.

**The mirror build.** `layers/current_<lod>[__hand]__m<side>.json` beside the layer build's pointer, build id `<lod>[__hand]__m<side>-<fp12>`,
`aligned_mirror` = {side, snap, source_build_id, ...} in its build.json. `builds.mirror_snapshot` / `mirror_build` / `mirror_usable` /
`mirror_outdated` / `mirror_by_id` read it with the same validation as any publication (`pointer_problem`, the identity of the unit's layer
build). It is the mirror of ONE layer build: the one shown (the normal build, or the hand-aligned variant while "Align arms by hand" is on),
with one side and one snap. It is not a task of the layer queue, has no stale mark and is not in `stale.json`.

**The lane** (`mirror_lane.py`). One worker thread in the server process, one mirror build at a time, each a child process
`python tools/layers/layer_mirror.py <module>/layers --lod L --side S --snap P [--source-variant hand]`. It is NOT the `layers` lane of the task
queue, so a mirror build never waits behind a layer build (and never holds one up); the pauses and the one-at-a-time-while-present rule of the
layer builds do not apply to it (seconds of CPU). State in memory only: `request` / `state` / `ensure_set`. A failed build is remembered for
its exact input and not started again by itself; picking the side again retries it. Three things request a build: the POST (a side whose
build is missing or out of date), and the orchestrator's reconcile step (`_reconcile_set` -> `mirror_lane.ensure_set`) for a wanted mirror
build that is not there because its layer build was rebuilt, or that older mirror code made and no approval froze.

**What is shown** (`catalog._unit_builds`, `_mirror_record`, `aligned_mirror_state`). `info['mirror_parts'][key]` = {source: the layer
build's record, mirror: the mirror build's state (published | outdated | queued | building | failed | none | waiting)}. Once the mirror build
is published, `item.builds[key]` is the source record with the mirror build's `build_id`, `slots`, `warnings` and `metrics` and
`aligned_mirror` = {side, snap, source_build_id}; status, task and stale reason stay the layer build's (that is what Rebuild rebuilds). So the
viewer, the Amount / auto Amount, the Shoes and Hands boxes, Mix (`/api/v2/layers`) and Completed all follow without knowing. Until then the
unmirrored build stays shown and the box says "Mirroring...". None shows the unmirrored build at once; a side whose build exists shows it at
once. Everything about the layer builder's own publication reads `catalog.source_record(info, key)` instead (`build_records`: rebuilds and
the stale scan; a shoe donor's pointer). `item.aligned_mirror[race]` = {possible, in_3d, choice, shown, status, build_id, source_build_id,
error, frozen, snap_default, snap_max, snap_step}.

**Approve** sends `args.mirror` = {race: null | {side, snap}} for every race with the control (absent: the saved values) and the shown build
ids as always. Another value than the saved one is a 409 `changed`; a side whose mirror build is not the one shown yet is a 409 (the approval
freezes the build that is shown). The layer build's staleness checks are unchanged; under the publish locks the layer build's pointer is re-read
(it must still be the build the mirror was made from) and then the mirror pointer (fully validated, bytes rehashed; it must be the displayed
id, mirrored from that build with that side and snap). Frozen: `aligned_approval.units.<key>.build_id` = the mirror build,
`aligned_approval.mirror` = {race: {side, snap, build_id}}; `ready.json` `races.<race>.mirror` = {side, snap, build_id} and the unit entry
(`races.<race>.units.outfit`) with the mirror build's id, slot files and hashes plus `aligned_mirror` = {side, snap, source_build_id}. (The
unit's own `mirror` key remains the 3D tab's choice.) Completed certifies the frozen build BY ID (`builds.mirror_by_id`: its folder must still
be a valid publication mirrored from the approved layer build), so changing the saved side or snap afterwards does not end Completed.

**The Aligned modal** (`aligned.js`): a **Mirror** box per race under Hands: the None / Left / Right picker, the Centre snap slider (saved on
release) and a status line ("Saving...", "Mirroring... The unmirrored build is shown meanwhile.", "Mirrored layers shown (...)", the failure
text); `watch()` polls while a mirror build is on its way. On a mirror build the Hands box offers no "Arm ends from" (both arm ends are the
chosen side's). Completed shows the approved choice as text, with "changed: now ..." when the saved one differs.

**Agents never set, change or approve a race's Mirror in Aligned choice on the user's behalf.**

Tests: `tools/preview/v2/test_aligned_mirror.py` (the lane outside the layer queue, None / side / snap switching, failure and retry, a rebuilt
layer build mirrored again by the reconcile step, the hand-aligned variant's own mirror build, Approve / ready.json / Completed, validation).

## N. Knife cuts in Paint (user request 2026-12-04)

"Click a start and an end point and it creates edges in between, across as many faces as are in the way, with a preview of where the cut will
happen." Purpose: paint is per face, low-poly faces are big; the Knife adds the edges a colour border should follow, and the layers then have
exactly those borders.

1. **Principles.** A LOD file is never rewritten. Cuts are an ordered list of ops stored with the unit + LOD's label edits (the same file: one
   atomic save, one optimistic check, one history copy, one sha256 for the post-select key / `builds.edits_problem`). ONE implementation applies
   them: `tools/tripo_pipeline/mesh_cuts.py` (the README there, "Knife cuts", has the file contract and the geometry rules). The browser only
   computes the preview line; the committed mesh always comes from the server.
2. **Endpoints** (`paint_labels.py`). `POST /api/v2/cut_mesh {id, race, module, lod, job?, source_sha256?, cuts: [ops]}` -> the effective mesh
   (`faces`, `source_faces`, `mesh_sha256`, base64 `parent` / `origin` int32, `edge_flags` uint8, `positions` float32 x 9 per face). It computes
   only and writes nothing, so a read-only server answers it too (`server.COMPUTE_POSTS`); meshes are cached per (GLB sha, ops), a commit applies
   one op to the cached mesh before it. `POST /api/v2/label_edits` takes `cuts` (the painter always sends it; `[]` removes the cuts) and checks
   the face numbers against the effective mesh; a save without the key on a file that has cuts (of the current GLB) is 409 `cuts`. `GET` keeps
   `faces` / `primitives` = the GLB's and adds `effective_faces`, `knife = {version, available, reason}` (not available when the GLB's file order
   is not the order the pipeline reads it in), and `edits.cuts`. `item.units[].label_edits.<lod>.cuts` = the number of cuts.
3. **Painter** (`facepaint.js`, helpers in `knife.js`). Button **Knife** / key **K**. First click = start point, mouse move = live preview
   (yellow polyline: the plane through the two points and the eye, walked over the mesh from the start to the point under the mouse; red and
   straight when there is no cut: not connected, the same point, or only along existing edges), second click = commit, **Shift+click** = commit
   and go on from that point (the vertex it became), **Esc** = drop the start point, then leave.
   **End points never lie inside a triangle (user change 2026-12-04).** Every point (start, end, each chained one) is the ray pick SNAPPED
   (`knife.js snapHit`): by default to the nearest VERTEX of the face under the mouse (`{face, corner}`, yellow marker); while **Ctrl** is held to
   the nearest point on the nearest EDGE of that face, the pick's projection clamped to the edge (`{face, edge, t}`, light blue marker; within
   3 % of an end of the edge it is that vertex, the server's `END_TOL`). The marker under the mouse shows the target live, also when Ctrl goes
   down / up without a mouse move. The preview line and the plane use the snapped points. So a cut adds vertices only on existing edges and
   no face is fanned round an end point. Ctrl does nothing else while the Knife is on: the left button is the Knife's (no Ctrl+click
   "remove from selection", no box), `nav.js` never navigates with the painter's left button (`leftNavigates: false`; Ctrl+right-drag still
   dollies), and Ctrl+Z / Ctrl+S keep their meaning. `cuts.version` is 2; files of version 1 (end points anywhere in a face) still load, show
   and build as they were. The commit posts all ops so far + the new one and swaps the model's arrays for the
   returned mesh; the first piece keeps the face's number and the others are appended, so role / mark / selection / hidden state and the undo stack
   stay valid (new faces copy the state of the face they were split from). A cut is ONE undo step (undo = the mesh before, truncated state).
   The edges cuts made are drawn as thin light lines. The stash of a failed save carries its cuts. Off (with the reason as the button's tooltip
   / a toast): approved set, Original shown, a GLB the pipeline numbers differently, and **while the unit's mirrored view is shown** (switch Mirror
   to None to cut; existing cuts stay and are shown mirrored: `mirror_info.parts` is expanded by the parent face in the browser).
4. **Plain viewer** (`model3d.js`): when the saved edits have cuts it asks for the same mesh (cached per saved `mesh_sha256`) and shows it with
   the paint, plain or mirrored; the face line adds "n cuts". When the cuts cannot be applied it shows the uncut model without the paint.
5. **Builds.** Nothing new: the edits file changes -> `edits_sha256` differs from the post-select record -> exactly that unit is stale and is
   rebuilt at the next approval; the post-select step writes the cut mesh into the shadow (README "Knife cuts"). Cuts without any painted face do
   not make the edits active.
6. **Label review**: a unit whose selected LOD has cuts is left out by `full_pass.py` (said in its log and summary); its helper scripts cannot
   write to such a unit (409 `cuts`). The user's Mirror choice, LOD picks and approvals are untouched by any of this; agents never cut a unit.
7. **Tests**: `tools/tripo_pipeline/test_mesh_cuts.py`, `test_label_edits.py` (KnifeCuts), `tools/preview/v2/test_paint_labels.py` (KnifeTests),
   `test_back_to_3d.py` (a cut rebuilds exactly that unit), `test_label_review_lane.py` (cut units skipped), `node --test
   tools/preview/v2/test_knife.mjs`.

## O. Clean hems (user decision 2026-12-04)

An analysis of the user's paint on 35 units found that most garment "spikes" on bare forearms, ankles and feet come from two labelling rules
(`off_body`, the hem `riser`) and from garment on an outfit's bare left foot. The user chose BOTH fixes: the rules are vetoed in new reductions
(`tools/tripo_pipeline/hem_rules.py`, run by `reduce_model.py`; README "Hem rules") and existing sets get a suggestion pass in the 3D dialog.

1. **Button.** **Clean hems** beside Colour LODs (`tools/preview/web/cleanhems.js`, wired in `model3d.js`), shown for a set in the 3D stage that is
   not approved; disabled with the reason otherwise (`item.clean_hems.blocked`, the label review's rule + not in the trash). A confirmation says
   what it does; it then flushes unsaved paint and pending LOD writes and posts `{op: "clean_hems", set}` to `/api/v2/queue`.
2. **Server** (`clean_hems.py`, `actions.queue_op`). Synchronous (about a second per unit, numpy only, no lane): every unit (body_armor,
   right_gauntlet_boot, outfit) at its SELECTED LOD (`unit.lod`), `hem_rules.apply` on the current labels (GLB + saved edits) with the edited
   faces frozen (they still count as neighbours), parameters = `hem_rules.DEFAULTS` + `config.json hem_rules` (variant A+B of the analysis; the
   optional S variant is not implemented). The faces it turns to base are added to the edits and saved through `paint_labels.save`, so every
   check of the painter applies (GLB sha256, job, set lock, `base_updated_at`, history copy). A unit whose edits changed meanwhile, has knife cuts,
   stale edits, or no evidence arrays in its `_colors.npz` is skipped with the reason; one broken unit never stops the others.
3. **Record.** `.codex_jobs/clean_hems/<set>/clean_hems_run.json` (and a copy per run under `runs/`): version, parameters, totals, per unit the
   LOD, job, status / reason, counts per rule (`anchor_foot`, `orphans`, `offbody_vetoed`, `riser_vetoed`), every face `{from, to, why}` and the
   edits stamps before / after. `GET /api/v2/clean_hems?id=set:<S>` returns it with the status; `item.clean_hems` = {can_run, blocked, can_undo,
   last: {at, totals, undone, units}, summary}.
4. **Undo.** The toast after a run and the dialog's note ("Clean hems 5 min ago: 42 faces set to base in 6 units · details · Undo") offer Undo
   (`{op: "clean_hems_undo", set}`): the faces of the last run are taken out of the edits where they still have the role the pass gave them;
   paint made since stays; the record gets `undone`. The painter's own undo (Ctrl+Z) does not reach these faces (they were not painted in that
   session); the edits history keeps the file before the run.
5. **Effects.** Only label edits change (never a LOD pick, the Mirror choice or an approval). A changed unit is stale like after a repaint
   (`builds.py`). **Agents never run Clean hems or its Undo on the user's behalf.**
6. **Validation** (2026-12-04): on the 35 painted units with their edits ignored the pass makes exactly the prototype's changes (238 faces the
   user also changed / 29 the user kept); with the saved edits frozen it would add 18 faces there (the user had already painted the rest).
   Tests: `tools/preview/v2/test_clean_hems.py`, `tools/tripo_pipeline/test_hem_rules.py`.

## P. Rebuild status on the Aligned cards and in the modal (user request 2026-12-04)

A stale layer build (code or inputs changed, a repaint, ...) is rebuilt by its queued layers / bare task; the app used to show only "stale n" and a
generic "Rebuilding." line. Now:

1. **One queue read.** `catalog.layer_queue(root)` reads `taskqueue.open_tasks()` ONCE (priority, id) and returns `{task id: {state: queued |
   running, position, of, after_bare}}` for the layer pool lanes `bare` + `layers` (`catalog.LAYER_POOL`; both share the orchestrator's pool and
   start in the order of `taskqueue.next_queued`: priority, then id). `position` is 1-based among the QUEUED tasks (a running one has none and no
   longer counts), `of` how many are queued, `after_bare` = a layers task whose race still has an open bare task (the orchestrator skips it until
   that bare build is current, so its position is only an upper bound). The map is cached with the catalog's own TTL (`_cached('layerq')`,
   dropped by `catalog.invalidate()`, which every task start / finish / enqueue already calls) and `derive_set` reads it once for the units and the
   bare builds of a set. A `not_before` backoff is ignored (positions are the order, not a time estimate).
2. **Records.** `catalog.attach_queue` adds `queue` to `item.builds[key]` and `item.bare_builds[race]` when the record's task is open (`builds.task_brief`
   state queued / running / stalled / orphan); absent otherwise.
3. **`item.rebuild`** (None when nothing is being rebuilt): over the unit builds of the set (+ its bare builds while they are stale themselves), the STALE ones with an open task:
   `{total, current (published), waiting (queued), running, position (best queue position of a waiting one)}`.
4. **Card tag** (`catalog.rebuild_badge`, info tone): `rebuilding: 9 of 12 current, 1 running[, 2 queued]` while one runs, else
   `rebuild queued: 9 of 12 current, first at #7`. Those builds are no longer counted in the `stale n` badge (it shows stale builds nobody has
   queued; the Queue tab's Rebuild stale therefore only lights up for those).
5. **Modal** (`aligned.js`): a set line "Rebuilding stale layers: ...", and per module / bare race "<why>. Rebuild running now." / "Rebuild queued,
   position N of M[, after the bare layers of its race]." / "Not queued: use Rebuild."; the layer row says `rebuild queued #N/M`.
6. Tests: `test_back_to_3d.py` `RebuildStatusTests` (none, queued with positions across another set's task, running, mixed + bare, one read per
   derivation).

## Q. Layer builds on Colab (user request 2026-12-04; `tools/layers/COLAB.md`)

"Can you port this whole algorithm to be able to run on Colab?" The layer pool keeps its rows, attempts, tokens, wrapper, claim / result files,
Kill & retry, stall rule, retries and publication check; what is new is a second kind of ATTEMPT for a `layers` task:

1. **Settings** (`settings.py`): `layer_location` = `local` (default) | `colab` | `auto`, `colab_layer_instances` (1-32, default 4).
2. **Dispatch** (`orchestrator._start_queued`): `colab_pool(root, mode)` = `layers_backend.dispatch` (the setting, `services.colab`, a
   `colab_layers_status.json` younger than 3 min, not `Pause all`) gives {location, limit, ready, why}; limit = runtimes x 8 slots x 1.25. Colab
   attempts are counted on their own (`task_where(task)` reads `"where"` of the attempt's task file), so they never take a slot of the local
   pool and the local limits (`layer_workers_present` / `_away`) mean what they meant. `colab`: every layers task is a Colab attempt (it stays
   queued while Colab is not ready); `auto`: local slots first, then Colab; `bare` tasks are always local. The bare-first rule, the approval
   recheck and the pinned source digest are checked before either kind of start.
3. **The attempt** (`_spawn(task, 'colab')`): command `colab_argv(task)` = `tools/pixal3d_colab_pipeline/layers_task.py module <module_dir> --lod
   <lod> --out <module>/layers --root <root> [--expect-source-sha256 ..]` + `--status-file <logs>/<id>-a<n>.colab.json`; the task file gets
   `"where": "colab"`. The client does post-select here, hands the build to the colab service's layers manager, waits, and verifies + publishes
   with build.py's own rules; its last stdout line is the build record, so `_finish` / `classify` / `_publication_problem` are unchanged.
4. **Queue view**: a Colab attempt has `where: "colab"` and `step` = `colab: <state>` (`colab_step`: the client's status file);
   `workers.running` counts local attempts only and `workers.colab` = {location, limit, ready, why, running}; `colab.layers` of the Colab
   section = the manager's status (`colab_status.read_reduce(..., LAYERS_STATUS_FILE)`), drawn by `queue_sections.js` `reduceNodes(.., LAYERS_STAGE)`.
5. Tests: `test_layers_colab.py` (settings, colab / auto / not ready / pause / bare, the limit, the task file and command, the queue view,
   done and failed through the usual verdict + publication rules).

## R. Remove in Paint (user request 2026-12-05)

"Add a new color to the 3D paint mode. Call it remove." Faces painted with it are deleted from the unit's mesh and the hole is closed.

1. **Role** (`paint_labels.py`): `REMOVE = 'remove'`, swatch `REMOVE_HEX` #2B2B2B. GET `/api/v2/label_edits` answers `remove_role` and
   `colors.remove`; `roles` (and the saved file's `roles`) stay the palette's, so every automatic writer that picks from `roles` cannot pick it.
   POST accepts it on any face (`_faces(..., roles + [REMOVE])`), cut meshes included; nothing else about the file changes (no new schema).
2. **Painter** (`facepaint.js`): the role is appended to the model's roles when the server names it (`model.removeRole`; an older server: no
   swatch) and is assignable like any role (click / box / Assign, Mirror X, both sides of a mirrored unit, undo / redo, stash, save). The
   count line says `N to remove`. **Hide removed** (`paint.hideRemoved`): `gone(i)` faces are left out of the index buffer, the overlays, the
   pick and the selection (`unseen` / `off`); `repaint` rebuilds what is drawn whenever the painted set changes (`goneKeyOf`). The lips never
   propose from or to it. The non-paint 3D viewer shows such faces dark grey (its colours come from `colors`). There is no browser preview
   of the closed hole: it is made by the build (one Python implementation, never a JS copy) and shows in Aligned.
3. **Build** (`tools/tripo_pipeline/README.md` "Remove paint"): `mesh_remove.py` in the post-select shadow, for the labelled LOD (what the
   layers are built from) and for the shadow's high-poly preps. Nothing in `tools/layers` changed and the layer fingerprint did not move;
   a changed `remove` paint is an edits change, so `builds.edits_problem` makes exactly that unit stale.
4. **Automatic writers:** Clean hems freezes such a face (and counts it as no garment); the label review reads it with its own label and
   `apply.py` keeps the user's `remove` (user edits win). Agents never paint `remove` on the user's behalf.
5. Tests: `test_paint_labels.py` (`test_remove_is_paintable_but_never_a_palette_role`), `test_clean_hems.py`
   (`test_faces_painted_remove_are_kept_and_never_written`), `tools/tripo_pipeline/test_mesh_remove.py`, `test_label_edits.py` (RemovePaint),
   `tools/layers/test_outfit_mirror.py` (`test_remove_paint_follows_the_kept_half`).

## S. Gloves / Boots Amounts, Slim gloves and Boot tops (user 2026-12-05)

(The Knee size slider of plate sets with knee cops, the same day, is section T.)

User: "Can we make the glove and boots amounts on the aligned modal separate? ... the gloves are huge. It'd be nice to make them smaller even. Or maybe
it should be a separate slider ... scale them down along the arm and hand bones axis only, because I don't want them to be shorter" and "sometimes when
the boots go up past the knees there'll be poke throughs of the base mesh above the knee ... an expansion slider for just the parts that are above the
join point ... a bit of a flare"; then "Turn it on for outfits too, I'll pay the rebuild."

1. **Two Amount groups for the limbs (no rebuild).** `catalog.AMOUNT_GROUPS['armour']` = `('body', 'gloves', 'boots')` (was `('body', 'limbs')`):
   `gloves` = `lower_arm.*` and the hand-fitted variants, `boots` = `lower_leg.*` and the foot-fitted variants (`SLOT_GROUP`); each has its own
   automatic value from its own slots' inside curves. A race whose gauntlet build has no boot layers (the gnome; not built yet: a body without legs)
   has no `boots` group (`catalog._has_boots`, `amount_groups`). The same split is what `GET /api/v2/layers` reports per slot (`amount`), so another
   set's gloves / boots picked in the dropdowns come with their own values.
2. **Compatibility.** A `limbs` value saved before the split counts for BOTH groups (`catalog.saved_amount` reads it for `gloves` / `boots` without a
   value of their own), so nothing moves on screen. The first save or reset of one of the two writes the old value as the OTHER group's value and
   removes `limbs` (`decisions.set_amount`): the other never jumps. `aligned_approval.amount` / `ready.json` with `limbs` keep loading the same way
   (`catalog.frozen_amount`, the client's `approvedOf`): approved gloves = boots = that value. Such a set is not "amount changed since approval"
   by the split itself: while nothing is saved for a limb group, its new automatic value (each limb's own curve; `limbs` was the larger of the
   two) is not compared with an approval that only has `limbs` (`catalog._approved_before`, the client's `approvedBefore`); a value saved since is.
   Approve writes the new form (`{body, gloves, boots, ...}` in `aligned_approval.amount` and `ready.json` `races.<race>.amount`) and drops a saved
   `limbs` for the races it approves (`decisions.approve_aligned`). `POST /api/v2/amount` and Approve no longer accept `limbs` (400). **Readers of
   `ready.json`** must take `gloves` / `boots` and fall back to `limbs` for both when a file has only that; nothing under `tools/` outside the app
   reads the amounts yet (the export is manual).
3. **Radial morph groups** (`catalog.MORPH_GROUPS`; builder: `tools/layers/limb_morphs.py`, README "Glove size" / "Boot tops"): `glove_size` (morph
   target `glove_size` on the glove slots; label **Slim gloves**; 0 = as built, 100 = as tight on the arm as the body allows; NO automatic value) and
   `boot_tops` (target `boot_top` on the armour boot slots and on an outfit's knee-join shoes; label **Boot tops**; 0 = as built, 100 = the shaft
   above the knee clear of the thigh). A race has the group only while a slot it SHOWS has the target (`shown_amount_slots`, build.json
   `metrics.glove_size[slot]` / `metrics.boot_top[slot]`): the plain or the fitted pair, whichever the Fit checkboxes show; for an outfit only its OWN
   shoes at the Knee join (the Ankle join and Barefoot have no boot top: no slider; another set's shoes keep that set's own value). A build from
   before 2026-12-05 has no such metrics: no slider until it is rebuilt.
   - **Automatic Boot tops value:** the Amount's own rule (`auto_amount.slot_auto`: the smallest weight with at most `AUTO_SHARE` above the curve's
     floor) on `metrics.boot_top[slot].inside` (the garment above the knee ring along the target's weight, at Amount 0), at depth
     `auto_amount.BOOT_TOPS_DEPTH_MM` = 2 mm (there the thigh showing at all is the fault). Glove size has none: an unsaved one is 0.
   - Neither group counts in the fit score or in a race's largest automatic Amount (`auto_amounts`).
   - **Saved / reset / frozen like Shoulders:** `pipeline_v2.json` `amount.<race>.<group>`, `POST /api/v2/amount` (`value: null` = back to auto /
     0), Approve needs exactly the groups `item.amount_groups[race]` lists and freezes them into `aligned_approval.amount` and `ready.json`
     `races.<race>.amount.glove_size` / `.boot_tops`. An approval from before the groups has no value for them: it reads as 0 (the shape as built),
     and the automatic Boot tops value alone does not make it "amount changed since approval" (`_amount_changed`); a value saved since does.
   - `GET /api/v2/layers`: a layer with the target carries `amount_glove_size` / `amount_boot_tops` (the owning set's shown value).
4. **Client** (`web/amount_groups.js`, pure and tested by `test_amount_groups.mjs`; `aligned.js`; `viewer.js`). Rows: Body, [Shoulders], Gloves,
   [Slim gloves], Boots, [Boot tops]; outfit: Outfit / Amount, [Shoulders], Shoes, [Boot tops]; built from `item.amount_groups[race]` (a server from
   before the split still lists `limbs` and gets its one "Gloves & boots" row). The viewer drives a layer's extra targets through `compose` layers'
   `morphs` (`{target: weight}`) and `setLayerMorph(key, fill, shoulders, extra)`; a target without a weight stays at 0, so Mix and every other
   view show such layers as built. Another set's gloves / boots from the dropdowns follow THIS race's Slim gloves / Boot tops slider when it has
   one, else their own set's value. Hold Space (Amount 0) leaves the two targets where they are. Completed shows the approved values.
5. **Agents never save, reset or approve these** (they are Amounts): the automatic Boot tops value is a display default like the automatic Amount.
6. **Rebuilds.** `limb_morphs.py` is in `build.CODE_DEPS`. Gauntlet and outfit builds are changed by it (stale: rebuilt); body armour and bare
   builds are not and can be re-stamped with `tools/layers/restamp.py` (README "Re-stamping after a code change") instead of rebuilt.
7. Tests: `test_phase3.py::LimbAmountTests` (the groups and their own automatic values, a race without boots, a saved `limbs` value, an approval
   with `limbs` and the new form on approve, the morph groups only with the target, the fitted pair, approve / changed, an outfit's knee shoes) and
   the updated amount tests; `test_amount_groups.mjs`; `tools/layers/test_limb_morphs.py`, `test_restamp.py`.

### S as changed later on 2026-12-05 (Boot tops reach, shin lean)

User, padded_06_tinker_quilted_coat orc_male: "the whole top part of the boot is quite far back compared to where the leg is" and the Boot tops
slider "is not controlling the ones at the front of the boot top which is where it's sticking through ... It should be controlling everything above
the knee slice point and then even some below that a little bit, maybe proportionally less." Builder only, nothing in the app changed:

- **Boot tops** (`limb_morphs.boot_top_flare`): the target now moves everything from the knee ring upwards in full and fades out over
  `BOOT_BELOW_MM` (60 mm) under the ring (it was 0 at the ring and whole 25 mm above it), with a taper to 0 at the layer's pinned seam vertices
  over `BOOT_TAPER_MM` (30 mm) along the layer. (Changed 2026-12-10, user "it needs to flare out lower": the reach is measured across the
  ring's own plane from its lowest vertex, `BOOT_BELOW_MM` is 120 mm, the first row under the full zone gets at least `BOOT_HOP` 0.75, the
  face guard covers the faces straddling the ramp and cap fan centres move with their rim; `tools/layers/README.md` "Flare lower".) Still no target (no slider) for a boot with nothing above the ring. The automatic value still
  reads the garment faces wholly above the ring (`metrics.boot_top[slot].inside`); label, group, save / freeze rules as above.
- **Shin lean** (`geodiv.centre_limb_pieces`, `CENTRE_SHIN_LEAN`; no control, no saved value): an armour boot generated leaning against the game
  shin is bent at the ankle onto it, the foot staying exactly where it was, and only where that brings the leg further inside the boot
  (`tools/layers/README.md` "Limb centring": the guards and the survey). Outfit shoes are not centred and so not leaned.
- **Rebuilds.** geodiv.py and limb_morphs.py are in `build.CODE_DEPS`: gauntlet and outfit builds are stale and rebuilt; body armour and bare
  builds were re-stamped (`restamp_baselines/2026-12-05_boot_lean.json`). A saved Boot tops value keeps its number and now moves more of the boot.
- Tests: `tools/layers/test_limb_morphs.py` (fade below the ring, seam taper), `test_build.py::RealCodeTest::test_centre_limb_pieces_shin_lean`.

### S as changed on 2026-12-06 (Boot tops: twice the range)

User: the Boot tops slider "works fine, but it needs more range ... twice as much of an effect at a hundred percent". App-side only, no layer rebuild
(`tools/layers/` untouched, so no build goes stale):

- **Gain.** Slider value `v` (0..100) drives the morph weight `v / 100 * gain`; `catalog.MORPH_GAIN` = `web/amount_groups.js` `MORPH_GAIN` =
  `{glove_size: 1, boot_tops: 2, knee_size: 1}` (`morphWeight(group, value)` is the one client conversion: `limbMorphs`, a donor shoe's
  `amount_boot_tops` and `applyAmounts` in `aligned.js`). Boot tops 100 = weight 2, 50 = the old 100. Tooltip: "0 = as built, 50 = clear of the thigh
  everywhere above the knee, 100 = twice that". Saved values are slider values and keep their number (they now do twice as much).
- **Automatic value.** The inside curve is sampled along weight 0..1: `auto_amount.slot_auto(..., gain)` / `group_auto(..., gain)` divide the weight the
  rule picks by the gain (rounded up to `ROUND_TO`; a curve that never gets there ends at 100 / gain = 50); `catalog.auto_amounts` passes
  `MORPH_GAIN` for the group. `amount_boot_tops` in `GET /api/v2/layers` is a slider value too. The fit score still ignores the morph groups.
- **ready.json.** `races.<race>.amount` keeps the SLIDER values; a race with radial morph groups also gets `races.<race>.amount_gain`
  (`{glove_size: 1, boot_tops: 2}`, the groups of its `amount`): an exporter takes the morph weight as `value / 100 * gain` (no key = gain 1, old files).
- Tests: `test_amount_groups.mjs` (the weight mapping), `test_phase3.py::AutoAmountTests::test_the_slot_rule_with_a_morph_gain`, `LimbAmountTests`
  (auto 90 -> 45, `amount_gain` in ready.json).

## T. Knee size (user 2026-12-05)

User: "for the separated armor, like the plate mail, for those ones, can we have a separate scale control for the knee bits? Because sometimes they
don't overlap the boots parts properly, like the knee bits on the body."

1. **Builder** (`tools/layers/limb_morphs.py`, README "Knee size"): the torso layer of a `body_armor` build of a plate set with knee cops has the
   morph target `knee_cop` (each cop 1.4 x its size about its knee joint at weight 1, fading in from the thigh plate it is welded to; nothing
   else moves). build.json `metrics.knee_cop.torso` = its stats: the presence of that entry is "this torso has the slider".
2. **Group** `knee_size` in `catalog.MORPH_GROUPS` (`knee_size` -> target `knee_cop`), label **Knee size**. A race has it only while its shown
   body armour build has `metrics.knee_cop.torso` (`shown_amount_slots`: `({}, ['torso'])`): a set without knee cops, the gnome, and a build from
   before 2026-12-05 have no slider. NO automatic value (0 = as built; `auto_amount[race].knee_size` is null), not part of the fit score.
3. **Saved / reset / frozen exactly like Slim gloves** (section S.3): `pipeline_v2.json` `amount.<race>.knee_size`, `POST /api/v2/amount`
   (`value: null` = back to 0), Approve needs the group where `item.amount_groups[race]` lists it and freezes it into `aligned_approval.amount`
   and `ready.json` `races.<race>.amount.knee_size`; an approval from before the group reads as 0 and is not "amount changed" by it.
   `GET /api/v2/layers`: the torso row carries `amount_knee_size`.
4. **Client:** the row sits under Body (and Shoulders): Body, [Shoulders], [Knee size], Gloves, ... (`amount_groups.js` `groupRows`,
   `NO_AUTO`); `aligned.js` composes the torso with `morphs: {knee_cop: value / 100}` when the build has the entry, and the viewer drives it like
   the other extra targets (a target without a weight stays at 0: Mix and the other views show the cops as built).
5. **Agents never save, reset or approve it.**
6. **Rebuilds.** The change is in `build.CODE_DEPS` (`limb_morphs.py`, `layers.py`, `shell_slots.py`), together with the hem split of
   `layers.select_layer` (README "Hems next to a seam"), which changes layers of every kind: every published build is stale and is rebuilt (the
   user accepted a full rebuild; no re-stamp baseline for this change).
7. Tests: `test_phase3.py::LimbAmountTests.test_knee_size_exists_only_with_the_knee_cop_target`, `test_amount_groups.mjs`,
   `tools/layers/test_limb_morphs.py::KneeCopTest`.

## W. Multi-paint (user request 2026-12-11)

The user's request: inspect and paint the same body region on six races at once. A hover button **Multi-paint** on the 3D tab's cards
opens a dialog that fills the ENTIRE window (no border, radius or margin; the dialog's head and action bar are hidden) with a 3 x 2 grid of
synchronised face painters of ONE set and ONE unit (module) at a time. Agents never paint on the user's behalf.

**Where the button is.** `cards.js` `hoverButtons` adds the client-side verb `multi_paint` (first button) when `tab === '3d'`, the card is a
character set (`card.type === 'character'`, id `set:...`) and `card.locked` is false. `card.locked` is new (`catalog.set_card`: the set has a
`lod_approval`, so its labels are view only). The verb is never in `card.actions` (the server knows nothing about it; `concept.js`
`dialogVerbs` reads `card.actions`). `main.js` routes it to `multipaint.js` `showMultiPaint(card)` before the model tabs' "a hover button
opens the dialog" fallback; it does not go through `openCard`, so there is no history entry, no hash and no previous / next.

**The dialog** (`tools/preview/web/multipaint.js`, pure helpers in `multipaint_math.js`, styles `.modal.multipaint` / `.mp-*`).
`openModal` with a no-op `onDismiss`; the class `multipaint` on `#modal` makes the dialog full-window and is removed by the teardown, which
also disposes every painter (each saves its unsaved edits first). Esc closes.

- **Pages:** page 1 = human, elf, halfling; page 2 = dwarf, orc, gnome (columns); top row `<race>_male`, bottom row `<race>_female`. There is
  no `gnome_male`: an empty cell. A race the set does not have (dropped, no LODs, no such module) is a placeholder cell with its name and the
  reason. Two small buttons in the slim top bar; Space / PageDown steps forward and Shift+Space / PageUp back through every (page, unit) pair, the units of a page first (armour: body armour p1, gauntlet/boot p1, body armour p2, gauntlet/boot p2), wrapping round at both ends (user 2026-12-11).
- **Unit toggle:** the modules of the set's units that have LODs; an armour set has `body_armor` and `right_gauntlet_boot`, and the top bar's
  toggle switches ALL panes; an outfit set has only `outfit` (no toggle).
- **Pane:** one `createPainter` per cell, `headless` (its side panel is built but not on the page), loaded with the same target as the 3D
  dialog's Paint mode: `{itemId, race, module, job, lod: unit.lod, url, locked, mirror}` (`unit.lod` = the LOD the 3D dialog shows; `mirror`
  = an outfit unit's Mirror choice). It saves through the painter's own `save()` (`POST /api/v2/label_edits`, all the server's guards), so
  the edits are the 3D dialog's. The corner label says race + LOD (+ `unsaved` / `saving...` / `view only`; the painter's notes are its
  tooltip). Left click / drag selects, right drag orbits. One pane per unit, so two painters never hold the same edits file.
  `model3d.js` `noteUnits` is called with the item, so a colour LOD rebuilt in place is fetched again (else its saves would fail `glb`).
- **Saving:** every painter is flushed on a page switch, a unit switch and on closing (Ctrl+S saves the pane under the mouse). A switch does
  not WAIT for those saves (see "Fast switches" below); closing does.
- **Approve (user request 2026-12-11):** a small button at the top right of the bar (tooltip "Approve the set at the LODs shown (no
  confirmation)"), hidden for a locked set. NO confirmation screen (the user's decision). See "The Approve button" below. Agents never
  approve on the user's behalf.
- **Keys:** the painter's keys (Backspace / Ctrl+Shift+A assign, Ctrl+Z / Ctrl+Shift+Z, M, Ctrl+S, A, L, H, K ...) act ONLY on the pane under
  the mouse (the last one hovered): `createPainter`'s `keysActive` / `setKeysActive` gate its window listeners, and the dialog gives the keys
  to the pane a pointer event last touched. There is one selection on the screen (user 2026-12-11): selecting faces in a pane deselects every other pane (facepaint.js `onSelect` / `clearSelection`), and the active role is always the same in every pane. The dialog's own keys (below) are a window capture listener that is
  registered BEFORE any painter is created and stops the event (`stopImmediatePropagation`), so they never reach a painter; it takes the
  top-row digits by `event.code` (`Digit0`..`Digit9`), so the numpad keeps nav.js's views on the hovered pane.
- **Swatches:** a column of coloured dots down the left edge, no text (the role name is the `title`), the active one has a ring. ONE active
  role for all panes: a dot calls `setActiveRole` on every painter; a role the painter itself makes active (a click on a face: the new
  `onActiveRole` callback) goes to the dots and the other panes. The dots are the union of the loaded painters' `roles()` in painter order
  (`base`, `primary`, `secondary`, ..., `remove` last). A pane whose model cannot be painted with the role keeps its own.
- **Synchronised navigation:** nav.js `fixedPivot` (new, off by default): an orbit drag does not re-pivot to the surface under the mouse,
  only a MIDDLE drag pans (user 2026-12-11; Shift is not a pan modifier; the pan is synced as an offset of the pivot from the region's centre
  in units of each pane's region distance, `shared.pan`, kept across page / unit switches and reset by every view change, i.e. a region key,
  Home or a Shift / Ctrl / Alt tap that changes the region) and the wheel / Ctrl+drag zoom about `state.target`, so the camera
  always turns and zooms about the pane's pivot. Every camera change of a pane (`onView`) is turned into a DELTA against the view recorded for
  it (yaw and pitch differences, zoom factor = new dist / old dist; `viewDelta`) and applied to every other pane about ITS OWN pivot
  (`nav.setView(..., {notify: false})`, which does not call `onChange`, plus a re-entrancy flag). The deltas since the last region jump are
  kept, so a pane that finishes loading later takes the shared region and catches up. The numpad keys of nav.js stay on the hovered pane and
  propagate the same way (numpad `.`, frame selected, is swallowed: it would move the pivot).
- **Region keys** (every pane at once; `REGION_KEYS` in `multipaint_math.js`): the pivot jumps to the region's `center` of the pane's own
  model and the direction is the region's own, given as azimuth from the front towards the model's anatomical RIGHT and elevation.
  **Framing (user 2026-12-11: "fairly zoomed in but enough to show the entire area"):** the distance comes from the region's real extent,
  not a ball: the eight corners of the region's `box` are projected on the camera's right / up axes for that direction and BOTH the pane's
  width and height are fitted with 15 % to spare (`fitBoxDistance`, perspective, the painter's 40 degree field of view); the pivot stays in
  the middle of the pane. Home fits the painter's own box the same way. (An answer without a `box` falls back to `nav.fitDistance(radius)`.)

  | key | region | pivot | view (azimuth, elevation) |
  | --- | --- | --- | --- |
  | 1 | `neck` | the neck's centre; frames the neck + the lower half of the head | front, 15 above |
  | 2 / 4 | `upper_arm_r` / `_l` | `arm_stretch` centre; with the shoulder join | 60 to that side (30 from the side towards the front), 12 above |
  | 3 / 5 | `wrist_r` / `_l` | the `hand` / `forearm_stretch` border; the hand + as much forearm | 45 to that side, 12 above |
  | 6 / 8 | `foot_r` / `_l` | `foot` (foot + ankle) centre | 45 to that side, 25 above |
  | 7 / 9 | `leg_r` / `_l` | the knee: the `knee_cop` centre, else the `leg_stretch` / `thigh_stretch` border; ankle to mid-thigh | 30 to that side, level |
  | 0 | `pelvis` | `root.x`, towards the crotch | front, 35 BELOW |
  | Home | `whole` | the painter's own bounds (what is drawn) | front, level; also the view the dialog opens with |

  A Shift TAP (pressed and released with no other key, pointer press or wheel in between; user 2026-12-11) jumps every pane to the next
  region in digit order 1 .. 9, 0, wrapping round (from the whole model: 1). Shift+click, Shift+drag and Shift+Space are unchanged.
  A Ctrl TAP (user 2026-12-11; not while the Knife is on in any pane, where Ctrl snaps knife points) tours the set: the next page / unit
  like Space, and from the last (page, unit) round to the first one together with the next region (as a Shift tap). Ctrl+Z, Ctrl+S,
  Ctrl+drag and other Ctrl combinations are no tap. An Alt TAP (user 2026-12-11; same Knife rule) is the same tour backwards: the previous
  page / unit, and from the first (page, unit) round to the last one together with the previous region (from the whole model: 0). The
  dialog prevents the default of a lone Alt (the browser would move the focus to its menu).

  A pane whose model has no such region (a gnome has no legs or feet) keeps its view (the top bar names the races). After a jump the
  rotation / zoom deltas go on syncing.
- **Front and right.** The front is the painter's existing convention: nav.js yaw 0 / pitch 0 puts the camera on +z (numpad 1, `axisView`).
  The anatomical right is NOT a fixed world axis: `regions.right` is the horizontal unit vector from the box centres of the `*.l` parts to
  those of their `*.r` twins (`[-1, 0, 0]` only when the model has no sided parts, `right_source: "default"`).

**Server: `regions`** (`paint_labels.regions`, in the `GET /api/v2/label_edits` answer the painter already loads; the fallbacks below say
where it comes from when the LOD's own body parts cannot be used, and when it is `null`):

    "regions": {"right": [x, y, z], "right_source": "parts" | "default", "up": [0, 1, 0], "height": h,
                "source": "parts" | "landmarks", "source_lod": "<lod>" | null,
                "keys": {"neck": {"center": [x, y, z], "radius": r, "box": [[lo], [hi]]}, "upper_arm_r": {...}, "wrist_r": {...},
                         "upper_arm_l": {...}, "wrist_l": {...}, "foot_r": {...}, "leg_r": {...}, "foot_l": {...}, "leg_l": {...},
                         "pelvis": {...}, "whole": {...}}}

`center` = the pivot, `box` = the extent to frame (the 1 .. 99 % vertex box of the region's parts with the pivot inside it: the neck + the
lower half of the head; the upper arm + the near part of the shoulder; the hand + the forearm as far as the hand is long; the foot; the shin,
the knee cop and the thigh as far up as the shin is long; `root.x`), `radius` = a ball about the pivot (kept for a client without box fit).

Computed on the GLB's own triangles (`label_edits.glb_triangles(body_fit.Glb(...))`: the GLB's world coordinates, which are the painter's
scene coordinates and the positions of `POST /api/v2/cut_mesh`) with the per-GLB-face parts `body_part_glb_order` / `body_part_names` of
`reduced/lod_error_<lv>_colors.npz` (matched by NAME; per GLB face, so knife cuts need no remap). Robust measures: a part's centre is the
middle of its 4 .. 96 % vertex box, a radius is the 96th percentile of the distances from the pivot, a border is the vertices two parts
share (else the tenth of one part's vertices nearest the other); every radius is at least 4 % and at most 75 % of the height. A part with
fewer than 3 faces is not there, and a region whose parts are missing is left out. Cached per (GLB, npz) file stamp.

**A LOD whose npz is not its GLB's** (about 6 % of the LODs: the glTF exporter dropped a few triangles, so `body_part_glb_order` is longer
than the GLB; which faces went cannot be told). Regions are only points in space and every LOD of a unit is the same source mesh in the same
frame (measured: the pivots of two LODs of a unit differ by under 4 % of the height), so, in this order:

1. the LOD's own parts: `source: "parts"`, `source_lod` = the LOD;
2. the first SIBLING LOD of the unit whose own parts are usable (`sibling_lods`: the standard levels by nearness of density, the denser
   first at a tie, then the colour levels the same way: 0p4 -> 0p2, 0p1, 0p4c, 0p8c, 0p2c, 0p1c): `source: "parts"`, `source_lod` = that
   level; `whole` stays the requested LOD's own box;
3. no sibling: a geometric estimate from the base's T-pose landmarks, `base_views/<race>/regions.json` (normalised frame: bbox centre X / Y,
   feet Z = 0, height 2, anatomical left = +X, front = -Y), put on the GLB's box assuming the reduction's frame (up +y, front +z, right -x):
   GLB = (cx + s X, lo.y + s Z, cz - s Y), s = height / 2. `source: "landmarks"`, `source_lod: null`, `right_source: "default"`. It is only as
   good as the garment leaves the body's box alone (within 15 % of the height of the real pivots on the units tried; the landmarks do not
   say where the legs are sideways, so the leg / foot boxes are wide). A base without legs (the gnome: `ankle_z` 0) gets no leg / foot keys.

`null` only when there is no GLB, no numpy / GLB reader, or neither parts nor landmarks.

**Fast switches (user request 2026-12-11: Space / PageUp / PageDown and the page / unit buttons must be near-instant).** A switch used to
save all six painters first and then load every new target from scratch (GET `label_edits`, the GLB, parse, build). Keeping a painter per
unit alive is not possible (22 units; a browser allows about 16 WebGL contexts), so there are still exactly six painters, one per cell, and:

- **Read-ahead.** As soon as a page is shown, `preload()` reads in the background everything the OTHER (page, unit) pairs need, three
  requests at a time (`PRELOAD_PARALLEL`), in the order Space reaches them from the shown pair: the unit's `GET /api/v2/label_edits` answer
  (the dialog's `infos` cache, key `race/module/job/lod`; the painters get it through `createPainter`'s `info` option, as in the 3D dialog),
  its GLB bytes (`viewer.js` `fetchGlb`, the shared byte cache) and, where the saved edits have knife cuts, the cut mesh
  (`POST /api/v2/cut_mesh`, kept per saved mesh sha in `cutMeshes`; the painters get it through the new `cut` option). It is started again
  after every switch (what is cached costs nothing) and stops when the dialog closes.
- **No waiting for saves.** The painters are created with `backgroundSave`: `load()` STARTS the save of the model it replaces (the edits
  are taken at that moment and also stashed in this browser until the save has worked) and builds the new model at once. The dialog keeps
  the running saves per unit (`saves`); `infoFor` never answers for a unit whose save is still running, so a unit that comes back before
  its own save has finished waits for THAT save only, and its model is built from what was saved (a finished save replaces the cached
  answer with a fresh read: `paneSaved`). A save that fails behaves as before (the edits stay stashed in the browser, the toast says why,
  the next load of that LOD restores them) and the unit is remembered in `unsaved` until it is shown again (its edits are then back in
  its painter, unsaved) or a later save of it works. Only when a save of
  the pane's model was ALREADY running at the switch (Ctrl+S just before it) does that pane wait for it. A pane that becomes a
  placeholder keeps its model and is saved in the background too.
- **No parsed-model cache.** Measured (Chrome, 1920 x 1080, an armour set's 22 units at 0.4C): with everything read ahead a switch takes
  13 - 31 ms until all six models are built and their views set, 17 - 37 ms until the frame is drawn; parsing and building six low-poly
  models is about 25 ms of that, so nothing is kept parsed. Without the read-ahead the same switch was 130 - 170 ms on a warm server (six
  `label_edits` reads; about 0.9 s each when the server has to derive them).
- The shared camera (the region and the turns / zoom since: `shared`) is applied to every pane when it has loaded, as before.
- `document.getElementById('modal').multiPaint` (while the dialog is open) is for the browser check: `lastSwitch` {page, module, ms,
  paintMs, panes}, `preload` {total, done, running}, `saving`, `panes`, `step(dir)`.

**The Approve button (user request 2026-12-11, no confirmation).** `approve()` in `multipaint.js`:

1. Nothing happens for a locked set (the button is hidden). When the set cannot be approved the reason is a toast: the 3D dialog's own
   rules (`model3d.js` `approveBlockOf`: unreadable decisions, no live unit, a live unit that is not reduced / has no LODs).
2. Every painter is flushed and the saves still running behind a page switch are awaited. Any failed save stops the approval (the
   painter's toast says why); so does a unit in `unsaved` (its paint is only in this browser: the toast names it).
3. When the set's 3D card is no longer the one the item was read with (the polled state changed: a LOD pick, a label review ... elsewhere),
   the item is read again first so the `rev` is current; if what would be approved (`shownUnitsOf`: job, LOD, saved, mirror of every live
   unit) is then no longer what the panes showed, nothing is sent: a toast, the panes are drawn from the fresh item. (Label edit saves do
   not bump the rev.)
4. `api.action(item.id, 'approve', {rev: item.rev, args: approveArgs(shownUnitsOf(item))})`: exactly the 3D dialog's request (the helpers
   are exported from `model3d.js` and used by its `doApprove` too): `units` = {"race/module": {job, lod, mirror}} for EVERY live unit of
   the set, all races and modules, not only the shown page; `lods` = the units whose LOD is not saved yet.
5. Success: `noteApproved` (the 3D dialog's toast "Approved: building layers" / "rebuilding ..." / "... kept" with Undo, and the card, see
   below), the dialog closes, the grid is refreshed. A 409 or any other error: a toast with the reason (no confirmation table), the dialog
   stays open and the item is read again. The button is disabled ("Approving...") while this runs.

**Cards leave their tab at once (user request 2026-12-11).** A state read can take 20 - 30 s; no approval waits for it any more.
`state.js`: an optimistic edit can be SETTLED (`edit.settle()`: the server accepted the action): it stays laid over the state until the
answer of a `refresh()` that STARTED after that moment is applied, so an answer asked for before the action (or a refresh that failed or was
overtaken) cannot bring the old card back; it is dropped after 2 minutes regardless. `actions.js` `runAction` settles its removal right
after the HTTP 200 and no longer waits for the refresh before the toast / moving on (the refresh runs in the background); `cardSettled(tab,
id, result, patch)` does the same for the dialogs that post their verb themselves, from the stage the answer names (`result.stage`,
`actions.py` `_finish_set`): another stage than the tab = the card is removed from the tab; the same stage = only `patch` is laid over it.
Used by: the 3D dialog's and Multi-paint's Approve (`noteApproved`: a set whose layers have to be built STAYS in 3D by the server's rule 3,
so its card is only marked `locked`, which takes its Multi-paint button away; it leaves 3D at once when the answer says the set is in
Aligned already, i.e. nothing had to be built), Aligned's Approve (through `actThenAdvance` -> `runAction`) and Back to 3D, and every card
hover button / concept dialog verb (`runAction`). Nothing else about a card is ever made up.

**Painter / nav additions (all opt-in; the 3D dialog's Paint mode is unchanged).** `createPainter` options `headless`, `keysActive`,
`fixedPivot`, `onView`, `onActiveRole`, `onDraw`, `onSelect`, and for the fast switches `backgroundSave`, `cut(target, info, ops)` and
`onSaveFailed(target)`; handle `setKeysActive`, `keysActive`, `loaded`, `target`, `roles()`, `setActiveRole(name)`, `assign()`, `notes()`,
`info`, `saving` (the SHOWN model is being saved), `outgoing` (the promise of the save `load()` last started for the model it replaced),
`readOnly`, `bounds()`. `createNavigation` option `fixedPivot`; nav `setView(view, {notify})` and `fitDistance(radius)`.

**Tests:** `tools/preview/v2/test_multipaint.py` (the regions and their boxes on a synthetic body with the right on either world side and on
real LODs, the sibling and landmark fallbacks, the endpoint, `card.locked`), `tools/preview/v2/test_multipaint.mjs` (pages, region keys,
view directions, the box fit, the delta sync, the role union) and `tools/preview/v2/test_optimistic.mjs` (settled edits, `cardSettled`).

## X. Stitch and Decimate of the limb pieces (user 2026-12-11)

User: per race in the Aligned modal, for the limb pieces only, a Stitch menu and a Decimate control; then (the same day) "just do all of
them and have them selectable quickly in the web app". **Limb pieces** (`builds.LIMB_SLOTS`): an armour set's `right_gauntlet_boot` unit
(`lower_arm.r/.l`, `lower_leg.r/.l` and the fitted pairs `lower_arm_handfit.*`, `lower_leg_footfit.*`) and an outfit unit's shoes
(`lower_leg.r/.l` at the Knee join, `foot.r/.l` at the Ankle join). Nothing else of a unit is ever touched by this section.

**Order.** layer build (normal / hand-aligned, sections G, U) -> Mirror in Aligned (V) -> Stitch (the limb slots) -> Decimate (the limb
slots). The unit's record in `item.builds` stays its LAYER build's (id, status, task: what Rebuild rebuilds); only the urls of its limb
slots change, and `builds[key].limbs` = {build_id (where the limb pieces come from), slots, stitch {method, build_id} | null, decimate
{ratio, distance_mm, skin_only, build_id, source_build_id} | null, bare_under, under, no_op, base_slots (the welded pieces)} says so. A race
with neither choice has no `limbs` and its record is byte for byte what it was (`test_limbs.test_a_set_without_a_choice_is_what_it_was`).

### The stitch pack

One extra layer build per unit with limb pieces, holding the limb pieces of all three non-weld methods (`tools/layers/README.md` "Stitch
pack"; `build.py module ... --stitch-pack`):

* variant name `builds.PACK` = `stitch`: tag `<lod>__stitch`, build id `<lod>__stitch-<fp12>`, pointer `layers/current_<lod>__stitch.json`,
  failure file `last_failure__stitch.json`, stale key `<set>/<unit>#stitch`, task arg `stitch_pack: true`. The unit's own pointer is never
  touched. **Simpler rule for the variants:** there is ONE pack per unit, built from the unit's normal arm fit (the hand-aligned arm fit
  does not change a shoe) and with the unit's 3D Mirror choice (part of the normal fingerprint); a Mirror in Aligned build keeps its own
  shoes, so the pack's pieces replace them the same way.
* fingerprint = sha256(the unit's normal fingerprint + `:stitch-pack`) (`builds.pack_fingerprint`, `build.stitch_pack_fingerprint`): a pack
  is stale exactly when the unit's normal build is, and is rebuilt with it (the stale scan, `rebuild_stale`, Rebuild).
* record: `stitch_pack: true`, `methods`, slots `<slot>__<method>` (and `<slot>__garment_under`, the limb under a garment-only piece), no
  `contract` / `required` / `optional`. The app's contract for it is `builds.pointer_problem` (only pack slots of the kind's limb pieces)
  + `builds._pack_checks` (digests, GLB parse, morph target except on an under-limb, faces); the builder's is `build.validate_pack`.
* **queued by the app itself** (`actions.variant_wanted`, `ensure_set_tasks` through `catalog.build_records`, the orchestrator's
  `_needs_work`): for every 3D-approved unit whose SHOWN layer build is published and has at least one limb slot (an outfit without shoes,
  a gnome: no pack), whatever the Stitch choices are. An ordinary `layers` task (Queue setting Layer builds, one at a time while the user
  is present), at priority `builds.PACK_PRIORITY` = 8 (12 for an away-only one) against 5 / 10 of a normal layer build and 3 of a bare
  build: `taskqueue.next_queued` orders by priority, so no pack starts while a normal layer build is queued. Built where any layer build is
  (user 2026-12-12: "can we do these on Colab?"; before: always on this PC): with Layer builds = `colab` / `auto` the orchestrator's
  `colab_argv` adds `--stitch-pack`, `layers_task.py` passes it to `build.build_module` and `layers_backend.submit`, the job's spec and
  `job.json` carry `stitch_pack: true` (its own fingerprint, so its own `lid`) and `layers_runner.build_command` adds `--stitch-pack` on the
  runtime; the client verifies and publishes it under `current_<lod>__stitch.json` as on this PC.
* **menu hint** (user 2026-12-12: "the stitch types just look the same"): most methods change nothing on many pieces (all 613 packs of
  2026-12-12: strip on about half the pieces, socket on about a quarter, garment almost never, all where the garment crosses the seam ring),
  and where they do it is a handful of faces at the seam. `item.stitch_same` = {race: {method: [pieces it changes nothing on, pieces]}}
  (catalog.stitch_same, from the slot notes; only in the item of one set) makes the menu say `(same as Current)` / `(changes 2 of 4
  pieces)` beside each method, and a shown method that changes nothing says so in the hint.
* **switch** `builds.packs_on()`: off (nothing read, queued or built; the menu only has Current) while this checkout's
  `tools/layers/build.py` has no `stitch_pack_fingerprint` or `tools/tripo_pipeline/post_select.py` no `--stitch-pack`. `builds.STITCH_PACKS`
  forces it (the tests: on in `test_limbs.py`, off elsewhere).

### Stitch

`pipeline_v2.json` `stitch` = {race: `strip` | `socket` | `garment`} (absent = Current / weld). `POST /api/v2/stitch` {id, race, method,
rev} (`actions.set_stitch`; needs the 3D approval; the same value writes nothing; not locked by the Aligned approval: a Completed set
shows the badge `stitch changed since approval`). Nothing is built for a choice; a pack that is missing or failed is queued again as an
explicit request. `item.stitch[race]` (`catalog.stitch_state`) = {unit, method, methods, available (weld + the methods the published pack
has pieces of), shown, status (of the pack), build_id, error, task, queue, slots, bare_under, under, no_op, frozen}. With a method chosen
and the pack published, `catalog._with_stitch` puts `pack.slots['<slot>__<method>']` in place of each limb slot the unit has (a method
without a piece for a slot leaves the welded one), and the under-limbs as slots `<slot>_under`.

* **garment only**: the slot JSON says `bare_under: true`; the modal (and Mix) draw the pack's `<slot>_under` piece under it when the pack
  has one (`under_url` in `/api/v2/layers`), else the race's bare limb slot (`decimate.bareSlotFor`), at morph weight 1.
* **no_op** (`notes.stitch.no_op` of the slot JSON / `metrics.stitch`): the method changed nothing for that piece; shown as the tooltip.
* Donor pieces (another set's gloves / boots / shoes tried on) are always that set's WELDED, un-decimated pieces (`base_url`).

### Decimate

`pipeline_v2.json` `decimate` = {race: {ratio (0.2 .. <1), distance_mm (0 .. 1000 | null = all), skin_only}} (absent = off).
`POST /api/v2/decimate` {id, race, ratio, distance_mm, skin_only, rev} = **Bake** (`actions.set_decimate`; ratio 1 = off).

* **Live preview** (browser only, nothing saved): `aligned.js` reads the shown limb GLBs (`item.decimate[race].source_slots`) with
  `glb_lite.js`, runs `decimate.js` with the sliders (debounced), and shows the results as Blob URLs; the ring is the cap of the race's bare
  slot. Skin only defaults OFF for armour gloves / boots and ON for an outfit's shoes.
* **Bake** (`decimate_lane.py`, like `mirror_lane.py`: one at a time in the app's own thread, NOT the layer queue): the SAME code in node
  (`decimate_bake.mjs`) on the build the limb pieces come from: the stitch pack when a method is chosen (only `<slot>__<method>`), else the
  shown build (normal, hand-aligned or the Mirror in Aligned build). Result: a build folder `<source tag>__d-<fp12>` beside its source
  (fp = source build id + fingerprint, the race's bare build id, the choice, the method, the decimate code), every other file hard-linked,
  `decimate` = {ratio, distance_mm, skin_only, method, source_build_id, source_fingerprint, bare_build_id, code, slots: stats}; validated
  (`build.validate_build`, a pack's bake by `builds.pointer_problem`) before and after the rename; the pointer
  `current_<source tag>__d.json` is informational (a bake is found by its deterministic id).
* `item.decimate[race]` (`catalog.decimate_state`) = {unit, choice, shown, status (published | queued | building | failed | none | waiting
  | no_limbs), build_id, source_build_id, stats, error, source_slots, skin_only_default, min_ratio, frozen}.
* **Rebake**: the orchestrator's reconcile step (`decimate_lane.ensure_set`) requests a wanted bake that is not there (its source was
  rebuilt or mirrored, the pack was published, another Stitch method, new decimate code); a failed bake is only retried by Bake.

### Approve, Completed, Mix

Approve args `stitch` {race: weld | strip | socket | garment}, `decimate` {race: choice | null}, `limbs` {race: the limb build id shown |
null}; each must equal what is saved AND shown (409 `changed`; sliders that differ from the bake: the modal says "not baked" and keeps
Approve disabled). Under the publish lock the pack (pointer, fully validated, bytes rehashed) and the bake (by id, rehashed) are read
again. Frozen: `aligned_approval.stitch` = {race: {method, build_id}}, `aligned_approval.decimate` = {race: {ratio, distance_mm, skin_only,
build_id}}; `ready.json` `races.<race>.stitch` {method, build_id, unit, slots, bare_under, under}, `races.<race>.decimate` {ratio,
distance_mm, skin_only, build_id, source_build_id, unit, slots}, and in the unit: `slots[<limb slot>]` = {glb, sha256, build_id} (the
frozen file; the under-limb as `<slot>_under`) + `limbs` {stitch?, decimate?, slots}. A race with neither has none of these keys.
Completed rule: + `catalog.limbs_problems` (the frozen pack is still THE published pack of its unit; the frozen bake is still a valid bake
of the frozen source; a bake frozen by an approval stays valid when the decimate code changes). Mix (`/api/v2/layers`) serves the shown
limb files with `base_url`, `bare_under`, `under_url`.

**Tests:** `tools/preview/v2/test_limbs.py` (names and fingerprints, the automatic pack at lower priority, instant switching, refusals,
an outfit's shoes + under-limb, stale / rebuild / the switch, the bake outside the layer queue, failure and retry, the bake following the
method, the freeze into `ready.json`, a set without a choice, the real node bake), `tools/preview/v2/test_decimate.mjs` (the decimation).
