# Hyper3D multi-tab lane (design, 2026-11-27)

User request 2026-11-27: "we can theoretically do ten at the same time with Hyper3D; are we only doing one at a time?" and, after the
measurement below, "we should run multiple tabs and just keep the window open until they've all been [done], or close the tabs once
they've done but keep the window open."

**Status: shipped inert.** The Queue setting `hyper3d_parallel` defaults to 1; with 1 nothing in this document runs and the conversion
is the serial path of `README.md` (one module: submit, collect, reduce, next module). The lane has only run against fakes
(`test_lane.py`, `tools/tripo_pipeline/test_convert_job_lane.py`, `tools/test_convert_queue_lane.py`). Its first run with a value
above 1 is a supervised live run (last section).

## Why a lane and not "submit ahead"

Medians of the 40 Hyper3D modules converted 2026-11-25..27 (each module's `events.jsonl`):

| Step | Time | Server-side wait |
| --- | --- | --- |
| Browser start + upload, up to the Free Preview click | ~40 s | no |
| Free Preview click to model URL | 78 s (63 to 126) | yes, but the page must stay open: the URL is the model's only identity |
| Browser restart for collect | 24 s | no |
| Geometry confirm to `material_ready` | 27 s | yes |
| Material generate to `material_preview` | 144 s (124 to 191) | yes |
| Material confirm to `export_ready` | 6 s | yes |
| Export download | 29 s (p90 141) | yes (Firefox downloads in the background) |

About 280 of the ~370 s per module are waits on the server, but they are spread over four stages and each needs its page. With one
model per browser session only the material wait can be released (about 1.3 times faster, never more than 2 models in flight). With
one browser window and one TAB per module the waits overlap.

Expected gain (an estimate, not measured): with the default of one upload form at a time (below) a module takes the submit slot for
about 100 s and then about 210 s of mostly waiting in its own tab, so 3 to 4 tabs are in use and about one module finishes per
100 to 120 s instead of one per ~370 s. Values of `hyper3d_parallel` above 4 add nothing until `lane_submit_slots` is raised.

## Parts

| File | Role |
| --- | --- |
| `lane_client.py` | stdlib only. The file protocol (requests, results, the lane's instance lock, the stop file, the setting) for `convert_job.py`, `convert_queue.py` and the lane itself. |
| `lane.py` | The lane process: one Firefox window (`LaneBrowser`), up to N tabs (`TabSession`), a single-threaded scheduler (`Lane`) that advances one tab at a time. Runs in the Hyper3D venv. `lane.py status` prints the state (read-only). |
| `lane_diag.py` | stdlib only. Exit diagnostics of the lane process and its witness (section "When a lane dies"). |
| `rodin_backend.py` | Unchanged flow. `SeleniumRodin.export_glb` is split into `export_begin` + `export_poll` (same code, same order) so the lane can wait for a download without blocking the other tabs. |
| `config.json` | `lane_submit_slots` (1): how many tabs may be between their upload and their model URL at once. Read by the lane only. |
| `tools/tripo_pipeline/convert_job.py` | `--hyper3d-lane`: a Hyper3D module is queued for the lane instead of driven here; the module WAITS (exit 5) until the lane exported it, then this process reduces it as before. |
| `tools/convert_queue.py` | Reads the setting every loop, passes `--hyper3d-lane`, starts the lane when requests are queued, treats a module in the lane as neither free nor busy, stays up while the lane works. |
| `tools/preview/v2/settings.py`, `tools/preview/web/queue_sections.js` | The setting `hyper3d_parallel` (1 to 10, default 1) and its field in the Queue tab's settings. |

Files under `.codex_jobs/_batch/hyper3d_lane/`: `requests/<set>__<job>__<race>__<module>.json` (one per module that is queued or in a
tab), `lane.lock` (OS byte lock held by the one lane process; its pid is written into it), `stop` (a drain request naming one lane
process), `status.json` (heartbeat: slots, gate, tabs with their phase, the last results), `events.log`, `lane.log` (stdout /
stderr), `downloads/` (Firefox's download folder for this window). Per module: `<out>/hyper3d_lane.json` (the lane's last result for
the module: `exported`, or `failed` + error).

## How it fits the worker and the job loop (the WAITING mechanism)

Same shape as the `pixal3d_colab` backend: submit only queues, a module that is not ready yet is waiting, nothing blocks.

1. The convert worker reads `hyper3d_parallel` every loop (no restart for a change of the value). Above 1 it calls
   `convert_job.py <job> --backend hyper3d --allow-paid --accept-preview --hyper3d-lane` where it called it without the last flag.
   The Tripo logic before that call is untouched: the lane is only reached where the serial Hyper3D call was reached (a verified
   Tripo shortfall, or `tripo` = `off`). An unreadable Tripo balance still holds the job and never switches backend.
2. `convert_job.py --hyper3d-lane`, per Hyper3D module (a module with another backend's submission is collected by that backend as
   before):
   - exported record (`status` exported + `exports.GLB`): reduce here, exactly as today;
   - a request exists: WAITING;
   - the lane's result says `failed`: the result is cleared and the run stops with the lane's message (exit 1, counted in
     `<job>.fails` like a failed collect today; the next run queues the module again, at most MAX_TRIES runs);
   - otherwise (no record: after the usual `wait_for_gate`; or a record that is submitted but not exported, e.g. left by the serial
     path or a crash): a request is written and the module is WAITING. The module lock is released, the job ends with exit 5.
3. The worker reports `WAITING <job>`, never counts it as a failure and moves on. `free_modules` skips a module whose request exists
   (neither free nor busy), so the job is not picked again until the lane wrote its result. While requests exist the worker stays up
   and looks every 15 s instead of every `--poll` seconds. It keeps at most 2 x N requests outstanding (N in tabs, N behind them), so
   it never queues the whole convert list.
4. The worker starts the lane (`lane.py run`, detached, own log) when requests are queued, no lane holds `lane.lock` and the
   conversion gate is open, at most once per 120 s. The lane leaves by itself when it has nothing it may do (below), and the worker
   starts it again when there is work. On its own graceful stop the worker writes the lane's `stop` file: the lane opens no new
   tab, finishes the tabs it has and exits. The worker writes its lane lines to its own log only, not to `convert_events.log` (the
   preview app reads that log to tell whether a worker sleeps).
5. Without the flag (`hyper3d_parallel` back to 1) `convert_job.py` treats a module whose request is still there as WAITING while a
   lane is alive, and otherwise withdraws the request (under `lane.lock`, so no lane can start in between) and converts serially.
   A job half-done under either mode therefore continues under the other.

`convert_job.py` stays the only owner of the job record, the module locks, the reduction and the Colab hand-over; the lane only
produces what `rodin_backend.py submit` + `collect` produce (`studio_submission.json`, `events.jsonl`, screenshots, `glb_*.glb`).

## The lane process

Single thread. One loop pass: read the stop file and the gate, open tabs for queued requests while a slot is free, give every tab
that is due one step (the tab is focused with `switch_to.window` first), park or leave when it must, write `status.json`, sleep.

A tab runs the SAME sequence as the serial path, written as a generator that yields where the serial code sleeps
(`Lane.submit_flow` mirrors `rodin_backend._submit_held`, `Lane.collect_flow` mirrors `_collect_locked`; a change to one must be made
to the other, and `test_lane.py` compares the event sequence of a lane run with the serial run). Every guard is the serial path's
own function, called from the tab: `snapshot_inputs`, `verify_upload_inputs`, `Record.create`, `Record.intent`, `_step`, `_click`,
`Record.observed`, `_record_export`, `_finish`, `not_submitted`, `set_aside_pre_click`.

Per-tab guarantees:

- **Receipt before every click.** `Record.intent` (free preview) and `_step` (paid: cost check, budget, intent) run before the click,
  from the tab's own record; an action that has an intent is never clicked again (`Record.intent` refuses it).
- **`.record.lock`.** Taken when the tab is created, released when the tab closes (done, failed, parked). Only that module's lock;
  a module whose lock is held elsewhere stays queued and is tried again later.
- **The module lock.** The tab also holds `convert_job.py`'s module lock (`models/<set>/<job>/.module_locks/<race>__<module>.lock`,
  the lane's pid) for the same time, so `convert_job.claim_module`, `convert_queue.free_modules` and the preview app's set actions
  (Trash, Unapprove: "is being converted") see a module in a tab as busy without knowing the lane. A module that is only QUEUED
  holds nothing: when its job folder is moved away meanwhile (its views folder is gone), the lane drops the request (`DROPPED`)
  without opening a tab or creating a folder.
- **Gates.** The lane always has a gate (`$IMAGETO3D_PAID_GATE` from the worker; set from its own root when started by hand).
  `_step` / `_click` check it at click time under the transition lock exactly as in the serial path. On top of that the scheduler
  opens no new tab and starts no stage action while the gate is closed (CONVERT_HOLD, CONVERT_DRAIN, PAUSE, the supervisor's pause,
  a pause mode), and a submit tab checks it once more right before its Free Preview intent: closed there = the record is set aside
  (`not_submitted`, nothing was clicked) and the request stays queued.
- **Balance.** Each submit tab waits up to 60 s for a wallet above 0 before its click and sets its record aside otherwise; each
  stage records the wallet, as today. Nothing in the lane chooses a backend.
- **Crash.** Requests and records are files. A new lane opens a tab per request and continues from the record: no record = submit;
  a record that proves nothing was clicked = set aside, submit; anything else = collect by server stage. A pending paid intent is
  confirmed only by a stage past the one it was clicked in; the same stage again = `needs review`, never a second click
  (`Record.observed`, unchanged). A free click whose model URL was never bound stays `submission_attempted` and needs `bind`, as on
  the serial path.
- **A click is never cut off.** After the Free Preview click the tab cannot be parked until its model URL is bound; after a paid
  click not until the page left the stage it was clicked in (or 90 s); during a download not until the file is placed.
- **The right tab.** Every step focuses its tab first, and `TabSession` verifies that the driver is on its own tab before it reads
  the model URL, a stage or a price and before every click; otherwise it stops (nothing read, nothing clicked).
- **One model, one module.** One upload form at a time (`lane_submit_slots` 1): from the workspace page to the bound model URL a
  tab has the submit slot alone, so no second tab has a filled form or waits for a model when this one's model appears. A model id
  the lane already saw bound to another module stops the tab for review (`submission_needs_review`) instead of binding it twice.

Tab lifecycle: a tab opens for a request, closes when its module is exported (result `exported`, request removed) or failed (result
`failed` + message, request removed). The first window tab is kept as the home tab, so the window stays open while tabs come and
go.

Downloads: one Firefox has one download folder, so the window downloads into `hyper3d_lane/downloads/` and exports are serialised
(one tab at a time holds the download slot from its Download click until the file is complete; the other tabs go on with their
stages). The finished file is moved to the module's own `downloads/` (a file of that name left by an interrupted collect is set
aside as `<name>.previous_<n>`, never deleted) and placed with `place_glb` as in the serial path.

When the lane leaves (it never idles with the window open):

- no request left: after `IDLE_EXIT_S` (20 s) it closes the window and exits;
- the gate stays closed for `PARK_AFTER_S` (60 s): tabs that may be parked are closed (their requests stay queued, locks released),
  the others finish their must-finish step first, then the window closes and the lane exits. The worker starts it again when the
  gate is open. So no Hyper3D window sits on the desktop while conversions are paused;
- its `stop` file: no new tabs, the open ones run to their end;
- the browser died: every tab's request goes back to the queue (3 such interruptions fail a request), the window is opened again
  after 30 s; a window that cannot be opened 3 times in a row ends the lane (requests stay queued).

The browser lock `browser_hyper3d.lock` is held while the window is open, so the monster lane and manual runners wait for it as they
wait for a serial conversion today (up to `$HYPER3D_LOCK_WAIT`). The lane holds it for as long as it has work.

## When a lane dies (exit diagnostics, 2026-11-28)

On 2026-11-28 the lane process ended twice without a word (00:29:32 and 00:44:12, ten tabs): no traceback, no `WINDOW lost`, no
`LANE leaving`, nothing in the Windows event logs, and Firefox ended in the same second. A Python exception cannot do that (the
loop's `finally` always prints), so the process was ended from outside or by a native fault; the cause was not found. Since then
`lane.py run` installs `lane_diag.py` before it serves anything. None of it touches a record, a request, a lock or the browser.

| File in `hyper3d_lane/` | What it holds |
| --- | --- |
| `lane_exit.log` | One line per event of every lane process: `START` (hooks installed, parent pid), `HEART` every 5 min (working set, commit, handles, threads, tabs), `SIGNAL` (SIGINT / SIGTERM / SIGBREAK with the stack it interrupted), `CONSOLE` (Windows console events: close, logoff, shutdown), `EXCEPTION` with the traceback, `STDOUT lost`, `EXIT` (the lane's own last word) and the `WITNESS` block. Written through its own handle, never through stdout. |
| `lane_fault.log` | `faulthandler`: the Python stack of every thread at a native crash. |
| `lane_last.txt` | One line, overwritten before every step: the tab and phase the lane was working on. |
| `status.json` `proc` | The same counts in the heartbeat, plus the pids of geckodriver and Firefox and of the witness. |

The witness (Windows) is a tiny process of its own (`lane_diag.py witness`, started through a helper that exits, so it is not in
the lane's process tree, console, process group or job). It waits for the lane process and writes what a killed process cannot:
the time to the millisecond, the **exit code** and its meaning, whether the venv launcher ended first, whether geckodriver and
Firefox were still running at that moment and 5 s later, the lane's last step and last counts.

Reading a death: `its own last word: NONE` = it did not end by itself. Exit code 1 = killed with code 1 (taskkill, a job object,
Task Manager); 15 = psutil / `os.kill`; `0xC000013A` = Ctrl+Break or a closed console; `0xC0000005` / `0xC00000FD` / 3 = a native
crash (stack in `lane_fault.log`); the launcher `BEFORE the lane` = the launcher was killed and its job took the lane along
(the lane's children survive that). Browser `running` at the death and gone 5 s later = something went through the whole tree.

Also since then: a signal ends the lane through its normal shutdown instead of at once; `emit` survives an unwritable stdout (the
event still goes to `events.log`); a pipe as stdout / stderr is replaced by `lane.log` (the worker's `spawn` already gives a file).

## Not verified live (needs the supervised run)

- `switch_to.new_window('tab')` / `switch_to.window` with this site: that a tab brought to the front shows its current stage and
  takes the hover that reveals a price (the legacy `batch.py` drove ten tabs of the old workflow this way).
- That Hyper3D runs several generations of one account at once, and how many (the user's "ten").
- That a download started in one tab completes while other tabs are brought to the front.
- That a tab kept in the background does not lose its session or stall its page (Firefox throttles background tabs).
- `lane_submit_slots` above 1: two filled upload forms / two pending previews in one window.

## Supervised first run

Steps, what to watch and the roll-back are in `README.md`, "Multi-tab lane".
