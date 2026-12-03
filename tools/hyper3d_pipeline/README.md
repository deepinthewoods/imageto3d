# Hyper3D Rodin workflow

Copied from the items project (`../../items/hyper3d_workflow`, original untouched) and extended with
`rodin_backend.py`: an optional **image-to-3D backend for the imageto3d pipeline** (high-poly textured GLB).
Everything below the "Items-project runner" heading is the original single-image/FBX documentation; it still
works but is not used by the new backend. Sample inputs mentioned there lived in the items project.

## Hyper3D as an alternative to Tripo (high-poly, no Smart Low-poly)

Tripo stays the default. Since 2026-11-25 the convert worker that the preview app manages (`tools/convert_queue.py`, see
`AGENTS.md`) picks Hyper3D by itself: for every module when the app's `tripo` setting is `off` (`--no-tripo`), else for the
modules the readable Tripo balance does not cover (an unreadable balance holds the job; it never falls back to Hyper3D). Monster
variants convert through the app's `monster_convert` lane (`hyper3d_single.py` / `hyper3d_multiview.py`). By hand, select Hyper3D per run:

```bash
python3 tools/tripo_pipeline/convert_job.py <set>--<job-id> --backend hyper3d [--dry-run] [--allow-paid --accept-preview]
```

Seam: `convert_job.py` calls `rodin_backend.py submit|collect` (via this folder's venv, `config.json: venv_python`
or `$HYPER3D_VENV`) in place of `studio.mjs`. The backend writes the same `studio_submission.json` (extra field
`backend: "hyper3d"`, `project_id` = the Rodin model UUID, `exports.GLB.path`, status `submitted` then `exported`), so
`collect_and_reduce` copies the GLB to `source.glb` and runs `reduce_model.py` unchanged. The Tripo free-retry loop is
skipped for Hyper3D (its retries cost credits): a doubled-shell mesh is only flagged `converted_with_errors`.
`module_conversion[...]['backend']` records the backend.

Flow (resumable by the server's stage, intents flushed before every click, never repeated):

1. `submit`: validates the four views like `studio.mjs` (PNG, 8-bit RGBA, identical size; never resizes), selects
   Gen-2.5 / **Medium**, uploads all views at once through the multi-file input and sets each thumbnail's direction
   (config `directions`: front = Front, 3/4 from above = Front Left, 3/4 from below = Back Right, back = Back), and
   clicks only **Free Preview** (the Generate hover must read "Free Preview", true for Extreme-Low/Low/Medium).
   Records the model URL. Free, no flag needed. `--dry-run` fills the form and screenshots only.
2. `collect`: reopens the model URL; geometry preview -> confirm the **Best Quality** card (the raw, unreduced
   high-poly mesh, type Tri, slider 1M; never Clean Topology or Smart Low-poly) -> material Generate (De-light on) -> Confirm -> Pack: `.glb`, Base Model only,
   **PBR** only (Shaded off), 2K. The GLB is checked (one mesh object, UVs, image on base colour) and saved as
   `glb_*.glb` next to the record. Credit-capable clicks need `--allow-paid`; geometry also `--accept-preview`
   (look at `review_required.png` first); the displayed cost must equal `expected_costs.<kind>` (geometry 0.5,
   material 0) or `--expect-cost kind=N`, and the running total must stay within `budget_credits` (0.5). The wallet
   balance is recorded at every stage (`balances`). Exit code 3 = intentional stop (convert_job prints it and exits 1;
   re-run resumes).
   **Late-loading wallet (2026-10-27).** The header shows 0 credits until the account loads. Free Preview clicked in that window gets "Insufficient Balance" and creates no model; one gnome submit sat 10 minutes and was left as `submission_needs_review`.
   - `submit` now waits up to `BALANCE_WAIT_S` (60 s) for a balance above 0 before the intent and click.
   - `wait_model_url` stops at once on that popup.
   - Any error before the click (e.g. a DNS failure opening the workspace, 2026-10-27) also sets the record aside, so it is not left at status `preparing`, which `collect` refuses.
   - `workflow.navigate` reloads Firefox's network error page (`about:neterror`, e.g. dnsNotFound) up to `NETERROR_TRIES` (6) times, 30 s apart, before failing; the VPN resolver loses hyper3d.ai for a minute at a time.
   - A page whose sign-in state never settles (the app stayed a blank dark page after such a hiccup) is reloaded twice before the run stops with "Could not confirm a signed-in Hyper3D session".
   - The export download wait ignores `.part` files that were already in `downloads/` before the click; one left by an interrupted collect never completes and used to hold a finished re-download until the 900 s timeout.
   - In both cases the record is renamed to `studio_submission.not_submitted_<time>.json` (status `not_submitted`), so a re-run submits again.
   - `export_glb` also tolerates Firefox renaming a download while it is being listed; that crashed a collect on 2026-10-27.

### Site change 2026-11-26: announcement dialog and percentage wallet

Probe (read-only, signed in): `.codex_jobs/hyper3d_probe_20261126/` (screenshots, `02_modal_dialog.html`,
`02_wallet_header.html`, `05_wallet_popup_visible.txt`, the free verification runs `verify_*`). Two things broke every
submit before any click:

- **Announcement dialog.** The workspace opened under a "What's New" dialog (`div[role=dialog][aria-modal=true]
  [aria-label="What's New"]` in a `fixed inset-0 z-[1000]` overlay: a video, `View all updates`, a `Got it` button and a
  `button[aria-label=Close]` X). The upload card could not be hovered through it: `Multi-view tab not found`.
  `SeleniumRodin.dismiss_announcements()` closes such dialogs: after sign-in in `open_workspace` / `open_model` (it
  watches a fresh page for `ANNOUNCEMENT_WAIT_S` = 4 s), before the Multi-view hover (which is tried a second time when
  the tab does not show), before the Generate hover of `click_free_preview` and before `read_cost`. What counts as an
  announcement and which button is pressed is `announcement_button()`: a visible `aria-modal` dialog that has a `Got it`
  button, or whose aria-label says what's new / announcement / changelog / release notes / new feature; the button is the
  one whose whole text is `Got it`, else a text-less one with aria-label `Close`. No other button is ever chosen and no
  other dialog is touched, so nothing paid can be clicked. An announcement that stays open stops the run
  (`announcement_not_dismissed.png`); `Multi-view tab not found` / `Upload card not found` now name any dialog still
  covering the page. `Got it` is remembered by the site (the dialog did not come back after a reload).
- **Wallet.** The header no longer prints a credit number: the pill (`#rechargeSelf`, aria-label `Business · 35%`) shows the
  plan's remaining **percentage**, and the old anchor line `MCP&CLI` is now `MCP`, so `parse_balance` read `None`
  (`the wallet still showed None credits after 60 s`). The absolute numbers are in the wallet panel the pill opens on
  hover; it is in the DOM all the time (`#rechargeSelf section.unified-wallet`): `Plan remaining 35%`, `Available / total
  861.50 / 2,496.00 credits`, a `role=meter` bar (`aria-valuenow="34.515..."`), `Permanent available 10.00 credits`, and
  the note "Plan credits are used first, then permanent credits". `SeleniumRodin.read_wallet()` reads those elements
  (`WALLET_JS`, no hover and no click: the panel also holds the top-up and plan buttons) and `parse_wallet()` returns
  `credits` = plan available + permanent, with `plan_available`, `plan_total`, `permanent`, `plan_percent`, `header`.
  `read_balance()` returns `credits` (the legacy `MCP&CLI` parser is only a fallback for the old header); `submit` also
  stores the figures as `wallet_before_submit`. **Nothing is derived from the percentage.** The reading is `None`
  (= unreadable = STOP, as before) unless both credit figures are printed as numbers with the word `credits`, the plan bar
  agrees with available / total within 0.5 points, the printed percentage within 1 point, and the pill equals the
  panel's percentage (or, when it shows a number, the permanent credits). While the account loads the panel reads
  `0.00 / — credits`, permanent `0.00` and the pill `0` (about 1.4 s to 4 s after load): a certain 0, which
  `wait_balance` waits out as before. A state that was not seen (e.g. the plan used up, pill text other than a percentage
  or the permanent credits) reads `None` and stops. The balance values of older records (`balances`,
  `balance_before_submit`) are the old header number; whether that included the permanent credits is not known, so do
  not compare across 2026-11-26.
- Unchanged: the paid contract (displayed cost = expected cost, `--allow-paid`, `--accept-preview`, budget, paid gate), the
  Multi-view tab, the upload inputs, the `Free Preview` label and the geometry Confirm price (`0.5 Credits`), all re-read
  live on 2026-11-26 without any paid click. Other requests the page makes (not used): `api.hyper3d.com/api/user/get_info`,
  `/api/billing/portal/overview`, `/api/content/changelog/feed|events` (`04_network_fetch_xhr.txt`).

### Browser lock (2026-11-25; moved to the profile launch after review_v2_phase4)

The Hyper3D Firefox profile admits one browser, and several processes now use it (outfit `convert_job.py`, the monster
wrappers in `characters/monsters/aaa/tools/hyper3d_{single,twoview,multiview}.py`, the preview app's monster lane, the manual
`native_browser.py` / `workflow.py` runners). The cross-process OS lock `<imageto3d root>/.codex_jobs/_batch/browser_hyper3d.lock`
(`browser_lock.BrowserLock`, re-exported by `rodin_backend`: `msvcrt.locking` on Windows, `fcntl.flock` elsewhere, the helpers
of `tools/tripo_pipeline/claim_lock.py`) is taken in the functions that actually open the profile, through
`browser_lock.open_profile(check, launch)`: `SeleniumRodin._start` (the monster wrappers inherit it), `native_browser.run`
(login, inspect, prepare) and the hyper3d `workflow.py main`; the old debug scripts (`batch.py`, `heads_session.py`,
`interactive_session.py`, `explore.py`, `probe.py`) hold it for their whole run. It is taken BEFORE the profile check and the
launch and released after Firefox quits (and when the start fails). It is **re-entrant within one process** (a module-level
depth counter), and the process that opens the profile holds it. **A parent never holds it while it waits on a child** that
opens the profile (the preview app's monster lane starts the wrapper as a child and lets the child take it): the child would
wait for the parent. The kernel frees it if the holder dies; the file is never deleted and holds the holder's pid for the
waiter's message. A busy lock is polled for `$HYPER3D_LOCK_WAIT` seconds (default 600, 0 = fail at once), then
`Stop('Hyper3D profile busy (another conversion holds the browser)')`, exit code 3, the same as any deliberate stop. If
`submit` stops there it sets its record aside as `not_submitted` (nothing was generated), so a re-run submits again; `collect`
just stops and resumes later. `$HYPER3D_BROWSER_LOCK` points the lock at another file (tests).

### Output (paid-record) lock (2026-11-25, review_v2_phase4 finding 1)

Every command on an output folder (`submit`, `collect`, `preview`, `inspect`, `bind`, also through the monster wrappers) holds
`<out_dir>/.record.lock` (`browser_lock.output_lock`, an OS byte lock) for its whole run and reads `studio_submission.json`
only after it has the lock; the record is created exclusively (complete temp file hard-linked into place). A second command
on the same output stops at once with `STOPPED: another process is handling this output` (exit 3) without reading or writing
anything, so two collectors can never both confirm the geometry and an inspection can never write back over a newer intent.
The lock is re-entrant within one thread only (two threads of one process exclude each other). Tests: `test_browser_lock.py`
(two real collector processes against one output: exactly one paid click; a concurrent inspector; the re-read after the lock;
every profile entry point with fake selenium modules) and `test_monster_wrappers.py`.

### Phase 5 review fixes (2026-11-25)

- **Click-time paid gate** (DESIGN_PHASE4 I.8, `tools/paid_gate.py`). A caller passes its gate in `$IMAGETO3D_PAID_GATE`
  (`paid_gate.env_for(root, override_pause, cmd)`; convert_job.py always passes it to rodin_backend.py). Every credit-capable
  step of `collect` (geometry confirm, material generate, material confirm) checks it when the step starts, right before it
  writes its intent and again right before the click; an intent written a moment before a gate that then closed is withdrawn
  (event `<kind>_intent_withdrawn`, nothing was clicked). On a closed gate the record is left as it was, the CLI (and the
  monster wrappers) print `PAID GATE CLOSED: <reason>` and exit **4**; convert_job.py then waits for the gate and runs collect
  again. No variable = a manual run, where `--allow-paid` alone decides. The free submit is not gated. The legacy
  `workflow.py` checks the same gate before its paid intents.
- **Free preview resolution** (finding 1). The `free_preview` intent is resolved (`pending_action` cleared,
  `actions.free_preview` gets `done_at`, `model_id`, `resolved_by`) once its model is positively identified: the URL captured
  by `submit`, a `bind`, or on load by `collect` / `preview` / `inspect` of an existing record bound to a model (records written
  before the fix are repaired that way). A click whose model was never identified stays pending.
- **Recorded inputs** (finding 7; last-check row 14). `submit` copies the views into a fresh folder
  `<out_dir>/upload_inputs/<stamp>-<pid>-<random>/` (exclusive mkdir, one per submission, never reused), uploads those copies and
  stores `upload_dir`, the pinned folder identity `upload_dir_id: {name, dev, ino}` and `inputs: [{name, sha256, size}]` (upload
  order, the bytes uploaded) in the record. The pin (plain folders, no link / junction, same file id) is re-verified before every
  replace, before the upload and before every paid step; records from before the pin keep the flat `upload_inputs/`.
  `rodin_backend.record_inputs(record_or_dir)` returns that list, or None for an older record (unknown).
- **Linux login** (phase-4 finding 15). `native_browser.py login` waits for the sign-in window while it holds the browser lock on
  Linux too (no `exec`, which dropped the close-on-exec lock).

Config `allow_mixed_sizes` (only the monster multi-view wrapper sets it) lets `validate_views` accept images of different
pixel sizes; the plan and record then carry `input_resolutions`. Hyper3D's acceptance of mixed sizes is unverified.

### Multi-tab lane (2026-11-27, shipped inert: `hyper3d_parallel` = 1)

Design, guarantees and what is not verified live: `LANE.md`. In short: the Queue setting `hyper3d_parallel` (1 to 10, default 1)
says how many Hyper3D modules may be in flight. With 1 nothing changes (the serial path above). Above 1 the convert worker passes
`--hyper3d-lane` to `convert_job.py`, which queues each Hyper3D module for the lane and waits (exit 5, WAITING); `lane.py` runs ONE
Firefox window with one tab per module (same steps and guards as `submit` + `collect`, every tab under its own `.record.lock`), a
tab closes when its module is exported, the window stays open while there is work, and `convert_job.py` reduces each exported
module as before. One upload form at a time (`config.json` `lane_submit_slots` 1); one download at a time.

Code touched in the serial path: `SeleniumRodin.export_glb` is now `export_begin` + `export_poll` (same statements, same order).

**First run with a value above 1: supervised, with the user at the PC** (nothing here has clicked on the live site yet):

1. Deploy the code with the setting still at 1: Queue tab, services, **Restart** the convert worker (`convert`). The manager sees a
   worker older than `convert_queue.py`, so it stops it through the conversion hold + drain (its messages say so); a
   `convert_job.py` in flight finishes its module first. Let one module convert serially and check it as usual.
2. The preview app must know the setting to save it: restart the app once (see `tools/preview/v2/CUTOVER.md`), or add
   `"hyper3d_parallel": 2` to `.codex_jobs/_app/settings.json` by hand (the worker and the lane read the file themselves, every
   loop; the app keeps a key it does not know).
3. Conversions must be allowed to run while you watch: Queue mode **Run everything now** (in Auto the conversions pause while you
   are at the PC, and the lane leaves after 60 s of a closed gate).
4. Set **Hyper3D tabs at once** to **2** and save. No restart: the worker picks it up at its next loop, queues up to 4 modules and
   starts the lane.
5. Watch:
   - `python tools/hyper3d_pipeline/lane.py status` (or `.codex_jobs/_batch/hyper3d_lane/status.json`): `alive`, the tabs and
     their phases; `hyper3d_lane/events.log` (`TAB open`, `TAB closed <rid>: exported`, `WINDOW opened`); `lane.log` for a traceback.
   - The Firefox window: one window; a blank home tab plus one tab per module; the second module's tab reaches the workspace page
     only after the first has its model URL.
   - Per module (`models/<set>/<job>/<race>/<module>/`): `before_submit.png` shows THAT module's four views, `after_submit.png` /
     `geometry_preview.png` show a model of that design (two modules must never share a `model_url`), `events.jsonl` has the same
     sequence as a serial module, `before_geometry.png` + `observed_cost_geometry` read `0.5 Credits`, `glb_*.glb` and
     `downloads/` are in the module's own folder.
   - The wallet: 0.5 credits per exported module, no more.
   - `convert_events.log`: `WAITING <job>` when a job is queued, then the job is taken again and reduced (or handed to Colab CPU).
6. Stop at once (step 7) when a result says `failed` with `not on this module's tab`, `already bound to`, `needs review`, a
   cost mismatch, or when a screenshot shows another module's images. A `failed` tab never clicked anything it should not have:
   the guards stop BEFORE a click; the record and `events.jsonl` say how far it got.
7. Roll back: set **Hyper3D tabs at once** back to **1**. The worker queues nothing new from its next loop; a lane that is still
   alive finishes what is queued, one tab at a time. To stop sooner: Queue mode **Pause conversions** (no click from that moment;
   the lane closes its window within about a minute, later for a tab that waits for its model URL or a download) or
   `python tools/hyper3d_pipeline/lane.py stop` (no new tab; the open tabs run to their end). With the setting at 1 and no lane
   alive, the serial path withdraws each leftover request and continues that module itself (a submitted one with `collect`, never
   a second submit). Killing the lane process is safe for the records (they resume with collect) but may leave Firefox open:
   close that window by hand before anything else uses the Hyper3D profile.

Tests (fakes only): `test_lane.py` here (needs selenium importable for the neighbours, see "Unit tests" below: system python with
`PYTHONPATH=<hyper3d venv>/Lib/site-packages`), `tools/tripo_pipeline/test_convert_job_lane.py`, `tools/test_convert_queue_lane.py`.

### Credit costs and the 0.5-credit configuration (2026-10-22)

Gen-2.5 Generate hover, read live per effort: Extreme-Low / Low / Medium **Free Preview**, High **0.5**, Extreme-High **1**.
Gen-1.5: Free Preview (no effort control). From the web client's code: geometry Confirm **0.5** (Quad or Triangle), **2**
(Smart Low-poly); material Generate/Confirm free at High or lower, 2 at Extreme High; Fork 0.5; download free on
Business. Nothing downloadable costs less than 0.5: Pack stays locked until geometry and material are confirmed.

| Choice | Credits |
| --- | --- |
| Free preview at Medium or lower + Triangle confirm + material at High + GLB export | **0.5 total** (the configured default) |
| Same at High (generate 0.5) | 1.0 |
| Same at Extreme-High (generate 1) | 1.5 |
| Smart Low-poly confirm instead | +1.5 |

Recommended config for a high-poly, 4-view papercraft outfit at 0.5 credits (what `config.json` ships): Gen-2.5, effort Medium
(best quality in the free-preview tier), four views with directions above, the Best Quality geometry card (raw faceted
mesh, Tri, 1M faces, sharp planes), material effort High (default) with De-light on and 8K off, export
`.glb` 2K PBR only. If a preview looks poor, redo is free (x15) before paying the 0.5 confirm; only then re-try at High if
the extra 0.5 is acceptable (`--effort` is a config edit).

Other commands: `./rodin.sh inspect <out_dir>` (read-only stage check), `./rodin.sh bind <out_dir> <model-url>`.
Settings and job/run roots are in `config.json` (jobs/runs live inside this folder, gitignored; per-module
screenshots, downloads and the record live in `models/<set>/<job>/<race>/<module>/`).

### Login and probing

```bash
./native.sh login      # normal Firefox, sign in with Google, then close that window
python probe.py        # via the venv: read-only; writes probe/<timestamp>/{findings.json,*.png,*.txt}
```

`explore.py <outdir> <steps.json>` runs a JSON list of read-only steps (go, click_text, click_xy, hover_text, snap, html) in one session and refuses spending verbs. `probe.py` never uploads or presses Generate/Download/Confirm/Unlock and stops (exit 2) when the profile is locked
or signed out. The signed-out state shows a `Login` link and a `NO_CURRENT_USER` toast on `/workspace/rodin`, **not**
a login form, so `native.sh inspect` mis-reports it as `unknown_or_signed_in`.

### Verified vs not (2026-10-22, details in `probe/20261022T-signed-in/FINDINGS.md`)

Verified offline (`python -m unittest discover -s tools/hyper3d_pipeline -p 'test_*.py'`): view validation, record
schema, intent/resume guard (no repeat after a crash), cost guard and budget, auth/balance/stage helpers, dispatch from
`convert_job.py` (Tripo unchanged, free retry skipped), GLB structure check (also on the old manual
`hyper3d/human male highpoly/base_basic_pbr.glb`: 1 mesh, UVs, 1,000,000 triangles, base-colour image).

Verified live, signed in, read-only: session/auth detection and wallet balance; multi-file image input and the
direction label list; Gen-2.5 / Gen-1.5 and effort levels with their Generate prices; stage detection on a
material-preview model (`material_preview`) and on a finished model (`export_ready`, after the `derive_stage` fix);
Material Confirm shows no price; the Pack panel (`.glb` radio, Base Model / LOD / High-poly, Shaded / PBR, 2K / 4K).

Verified live on the first free run (2026-10-22): the Multi-view tab + 4-image upload, Free Preview submit, preview stage, the Confirm popover (Smart Low-poly / Triangle with a 1M slider / Quad Mesh) and the `0.5 Credits` Confirm label; the preview screenshots of the robe test are in `experiments/multicolor_markers_20261022/hyper3d_robe_white/`. `rodin_backend.py preview <out_dir>` re-reads all of that without confirming.

Verified live on the paid robe run (0.5 credits, balance 1310.5 -> 1310.0): Triangle at the 1M slider maximum, material at High with De-light, GLB 2K PBR-only export (1,000,000 triangles, single mesh, UVs, 3 images, front = -Y like Tripo).

From the client's code only: 0.5-credit geometry Confirm, Smart Low-poly 2.

**Geometry confirm popover since November 2026 (live, 2026-11-21; first found by the monster pipeline's wrapper, now this
backend's own `select_mesh_mode`).** The popover no longer offers "Triangle" / Simplify / Smart Low-poly. It has two cards:
"Clean Topology" (server-side retopology: Quad / Tri / N-gon with a face slider) and "Best Quality" (the raw mesh; type Tri,
face slider up to 1M). `select_mesh_mode` hovers the Confirm control, clicks the card named by config `mesh_mode_card`
("Best Quality") if it is not already selected, and stops with a screenshot (`mesh_mode_missing` or `mesh_mode_not_raw`)
unless that card reports `data-polygon-selected="true"` and its text reads `Tri` and `triangle_polycount_label` ("1M").
Selecting is not a purchase: the Confirm click and its cost check (`expected_costs.geometry` 0.5, `budget_credits`) are
unchanged, and the card text is saved in the record as `geometry_options_seen`. Config: `mesh_mode_card` (new),
`triangle_polycount_label`; `mesh_mode_option` ("Triangle") is **legacy**, no longer read by the backend (kept in
`config.json` and optional in `load_config`), and `mesh_simplify` is only recorded (the card has no Simplify toggle). Not
yet exercised through the outfit pipeline's own run (offline tests use a fake driver); the monster wrapper
(`monsters/aaa/tools/hyper3d_single.py`) now inherits this implementation.

**Not verified (needs a supervised run):** the Best Quality card on an outfit (multi-view) model, the 0.5 label,
the Symmetric setting (a selector in the Geometry card, default shown `Symmetric`), per-image directions (the upload-time picker never opened; the Geometry card has a Direction bar), the right direction for our 45-degree cameras, the
multi-image limit, that a multi-view Generate keeps the same price as the empty-workspace hover, whether the GLB download
is a ZIP, and that the exported GLB faces -Y like Tripo's (`reduce_model.py` applies no rotation, yaw 0).

First supervised live run (a job already in `processing/` or `multiview_ready/`; keep Firefox's Hyper3D window closed):

```bash
python3 tools/tripo_pipeline/convert_job.py <set>--<job-id> --backend hyper3d --dry-run   # form + screenshot, no click
python3 tools/tripo_pipeline/convert_job.py <set>--<job-id> --backend hyper3d             # free preview only; collect then stops
# inspect review_required.png / the model URL; before_geometry.png shows the confirm cost read from the page
./tools/hyper3d_pipeline/rodin.sh collect models/<set>/<job>/<race>/<module> --allow-paid --accept-preview \
    [--expect-cost geometry=0.5]
python3 tools/tripo_pipeline/convert_job.py <set>--<job-id> --backend hyper3d             # reduce the exported GLB
```

The official Rodin API (Business plan, API key) and the Blender MCP `generate_hyper3d_model_via_images` tool are a
possible cleaner route but were not evaluated or called.

## Items-project runner (original documentation)


## Windows 11 (2026-11-09)

Same code, same record formats; Linux behaviour is unchanged (branches on `sys.platform`, see `platform_compat.py`).

- Interpreter: `%USERPROFILE%\.cache\hyper3d-venv\Scripts\python.exe` (Python 3.10; `requirements.txt` incl. psutil).
  `config.json` `venv_python_windows` names it; `$HYPER3D_VENV` (the venv folder) overrides.
  Recreate: `python -m venv %USERPROFILE%\.cache\hyper3d-venv` then `...\Scripts\python.exe -m pip install -r requirements.txt`.
- Wrappers: `native.cmd login|inspect|prepare ...` and `rodin.cmd submit|collect|inspect|preview|bind ...` replace `native.sh` / `rodin.sh`
  (or call `<venv python> -X utf8 native_browser.py ...` / `rodin_backend.py ...`). The other `.sh` files are Linux only.
- Firefox is the Microsoft Store (MSIX) build. `native_browser.py` finds it: `$HYPER3D_FIREFOX`, `C:\Program Files\Mozilla Firefox`, the Store
  package (`Get-AppxPackage Mozilla.Firefox`; `WindowsApps` cannot be listed), then the `firefox` alias. Selenium drives the
  package binary directly (verified, Firefox 159.0.1). geckodriver comes from Selenium Manager (cached in `~/.cache/selenium`);
  `$HYPER3D_GECKODRIVER` or a `geckodriver` on PATH pins one.
- Profile: `C:\Users\<user>\.local\share\hyper3d-workflow-profile` (`$HYPER3D_PROFILE` overrides). It is deliberately outside
  `AppData` so MSIX file virtualisation cannot redirect it. "Profile in use" = Firefox holds `parent.lock` in it.
- `login` runs `firefox.exe -no-remote -profile <profile> https://hyper3d.ai/workspace/login` (no automation) and returns at once:
  the Store launcher exits after starting the browser, so close the window yourself before `inspect` / the backend.
  Automated launches add `-no-remote` so they never attach to another running Firefox.
- There is no hidden display on Windows (`tools/hidden_display.py` returns nothing): the backend's Firefox window is visible.
- Unit tests: need selenium and numpy (convert_job imports it) on one interpreter, and no active supervisor PAUSE file
  (`.codex_jobs/_batch/PAUSE` stalls the convert_job dispatch tests).

## Google sign-in: use normal Firefox

Google may reject sign-in in an automation-controlled browser. Use this workflow for an account that signs in with Google:

```bash
./native.sh login
# Sign in manually to Hyper3D using Google, then close that Firefox window.
./native.sh inspect
./native.sh prepare <image-dir> --slots 10
```

`native.sh login` launches the installed Firefox normally, without Playwright, Selenium or remote-control flags. It uses its own profile at `/home/niz/snap/firefox/common/hyper3d-workflow-profile`, separate from both your main Firefox profile and the previous Playwright profile. Once you close it, `inspect` and `prepare` use Selenium/geckodriver with that same profile. These commands only read Hyper3D page state; they do not upload images or submit conversions. Google sign-in and session reuse were confirmed in the supervised sheet-01 trial. No browser-security or automation-detection settings are disabled.

The native monitor was tested with ten tabs in a disposable profile. The launcher also detects the local X0 display if `DISPLAY` is missing. Only one process can use a profile at a time.

Code: `native_browser.py`. Requirements include Selenium and Playwright; the system Firefox and `/snap/bin/geckodriver` are used for this route.

## Original Playwright route

This is a reusable Firefox tab preparer and monitor for [Hyper3D Rodin](https://hyper3d.ai/workspace/rodin). It uses a separate Playwright profile at `/home/niz/.cache/codex-firefox-playwright/profile`. It does not read your main Firefox profile or credentials.

The current script navigates and reads page state. It does not upload an image, press Generate, call a generation API, or spend credits. The site is currently signed out in this separate profile. A later authenticated run can use the same profile after you sign in manually.

## Current commands

```bash
./run.sh inspect
./run.sh login
./run.sh prepare /path/to/individual-images --slots 10
```

`login` opens a visible Firefox window. Sign in there and close it when finished. `prepare` opens ten Rodin tabs, assigns the first ten image paths to slots, and writes a read-only snapshot every 15 seconds. The images are **queued by path only**; they are not uploaded. Press Ctrl+C to stop monitoring. Use `--offset 10` for the next ten images, or `--headless --cycles 1` for a one-pass check. The script accepts PNG, JPG, JPEG, and WebP files or a directory containing them.

If your terminal does not set `DISPLAY`, `run.sh` automatically uses `:0` when the local X0 display socket exists. You can also specify it explicitly: `DISPLAY=:0 ./run.sh login`. The window opens on this machine's desktop.

The packed practical references are in `../practical_item_sheets_packed/`. Their updated `cell_indices.csv` maps all 352 items to 21 full sheets: one 4-column by 8-row ammunition sheet and twenty 4-by-4 sheets. Individual cropped inputs are in `<image-dir>/`; for a read-only ten-tab check use `./run.sh prepare <image-dir> --slots 10`. This does not submit conversions.

Run logs live under ``tools/hyper3d_pipeline/runs/native/runs/<timestamp>/` (native route) or `/home/niz/.cache/codex-firefox-playwright/runs/<timestamp>/` (Playwright route)`. `run.json` contains the current state and assigned image paths; `history.jsonl` records each monitoring cycle. If the gallery gives you a token such as `arrows/02_crafted:R3C2`, that token identifies a source sheet and cell. Inputs can be whole packed sheets or individual crops. The approved trial used the entire first packed sheet (32 arrows and bolts).

## Reinstalling on this machine

```bash
uv venv --python /usr/bin/python3 /home/niz/.cache/codex-firefox-playwright/venv
uv pip install --python /home/niz/.cache/codex-firefox-playwright/venv/bin/python -r requirements.txt
/home/niz/.cache/codex-firefox-playwright/venv/bin/python -m playwright install firefox
```

Playwright uses its own patched Firefox build. The system Firefox and `/snap/bin/geckodriver` are also present, so Selenium is an alternate route. Hyper3D offers an [official asynchronous API](https://docs.hyper3d.ai/en) for future job submission and status polling; that route would need an API key.

## Image to FBX ZIP with recovery metadata

`workflow.sh` is the conversion runner; `native.sh prepare` and `run.sh prepare`
remain read-only monitors. The runner uses **one visible tab** and the dedicated
native Firefox profile. Close the existing workflow Firefox window before starting
another process with that profile.

```bash
# Create a job, upload, generate a free preview, and save it for visual review:
./workflow.sh run <image>.png

# Resume the job printed by the command, after reviewing its preview:
./workflow.sh resume jobs/<input-sha256>/job.json --accept-preview --allow-paid

# Read-only: reopen the saved model and record its current server stage:
./workflow.sh resume jobs/<input-sha256>/job.json --inspect
```

The conversion sequence is Gen-2.5 / Medium free preview → reviewed geometry →
Smart Low-poly / Quad / High (2 credits) → De-light material generation → material
confirmation → base FBX with shaded/PBR 2K textures → ZIP download and verification.
There is no automatic visual quality judgment: the runner saves a preview screenshot
and stops until `--accept-preview` is supplied. Free redo review is supervised, with
a maximum of three retries; automatic redo is not implemented. The geometry cost
must read `2 Credits` or the runner stops. New selectors/stages fail closed if the
site changes. The single-job runner has a ten-tab companion, `batch.sh`, described below.

Each image is identified by SHA256. `jobs/<sha256>/job.json` stores its original
path/hash, stable model UUID and URL, settings, latest observed stage, submission
intents, and output ZIP path/hash/file list. `events.jsonl` records checkpoints;
screenshots record visible stages. Completed inputs reuse their verified output.
No passwords, cookies, or expiring signed asset URLs are stored in this metadata.

The model UUID is also the Mine gallery card's `data-card-id`; its
`data-card-step` identifies the gallery stage (our finished example is
`TextureRefine`). The stable URL reopens the model modal when signed in:

- Gallery: https://hyper3d.ai/workspace/rodin/tab/mine
- Sheet 01: https://hyper3d.ai/workspace/rodin/e1690fdd-98aa-4581-a015-2a2a58a787e4
- Its export metadata: `exports/sheet_01/metadata.json`

Resume reads the **server's current stage**, so it can wait for an existing job,
continue material processing, or download without repeating paid geometry.
Submission intent is flushed to disk before each click; an uncertain or already
attempted submission is never clicked again automatically. If interrupted before
the new model URL was captured, find the matching image under Mine, open its card,
and bind that URL before resuming:

```bash
./workflow.sh bind jobs/<input-sha256>/job.json https://hyper3d.ai/workspace/rodin/<model-uuid>
./workflow.sh resume jobs/<input-sha256>/job.json --inspect
```

Binding refuses to replace a different saved UUID. An unresolved submission that
did not advance needs inspection, not an automatic restart. For a deliberately new
version of the same image, use a different `--jobs-root` to preserve the old job.
Download retries are safe and do not rerun generation. ZIPs must pass CRC checks
and contain FBX and PNG files. Per-job locking and Firefox profile locking prevent
concurrent use of the same job/profile.

Validation: the supervised original trial completed every UI stage and downloaded
an FBX ZIP. The packaged runner's read-only resume was checked against that live
model, and recovery/state/ZIP tests pass. Sheet 02 subsequently passed the full scripted sequence, including visual review,
material confirmation, and ZIP verification, before the remaining sheets entered
the ten-tab batch.

```bash
/home/niz/.cache/codex-firefox-playwright/venv/bin/python -m unittest discover -s . -p 'test_*.py' -v
```

## Ten-tab batches

```bash
./batch.sh <sheet-images>.png --slots 10 --allow-paid
```

The scheduler keeps at most ten conversion tabs active. It submits free previews,
saves model links, and waits for a supervising reviewer to inspect each job's
`review_required.png`. Accepted previews advance independently through geometry,
De-light materials, confirmation, and FBX ZIP export. Finished tabs close to make
room for queued sheets. Each ZIP is saved beside its input image with the matching basename, e.g.
`practical_item_sheets_packed/sheet_02.png` → `sheet_02.zip`. Metadata is also kept
under `exports/sheet_NN/metadata.json` and the durable job folder. Existing completed jobs are reused.

During an interactive supervised run, `Batch.approve(sheet_name, note)` records
review and `Batch.redo(sheet_name, note)` requests a free redo, capped at three.
The active scheduler also reloads `job.json` each pass so recorded review decisions
survive interruption. It never interprets elapsed time as preview acceptance.

The current supervised batch uses these same functions in the existing visible
Firefox session. The `batch.sh` launcher is for later runs, after that window closes.
Recovery information remains in each `jobs/<sha256>/job.json`; there is no dependence
on keeping a particular tab index or browser session alive.

To record a reviewed preview while `batch.sh` runs in another terminal:

```bash
./workflow.sh review jobs/<input-sha256>/job.json --accept --note "All 16 separate objects visible; no obvious broken geometry"
```

Head sheets are discovered recursively under `../heads/`. The supervised launcher
is `DISPLAY=:0 /home/niz/.cache/codex-firefox-playwright/venv/bin/python -i heads_session.py`;
it opens the session without submitting until `runner.fill()` is called. Run
`runner.tick()` to advance reviewed jobs, then `runner.fill()` to occupy freed slots.
Use full input paths for `approve` and `redo` when categories share filenames.
New batch export metadata uses `exports/<stem>/<input-hash-prefix>/metadata.json`
to avoid collisions; ZIPs retain their matching basename beside each input.
`heads/conversion_catalog.csv` records the head batch's model links and outcomes.
