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
approval. Hands: nothing yet.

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
