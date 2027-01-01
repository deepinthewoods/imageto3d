# Client-specific image job recipes

These recipes supplement `AGENTS.md` and `PIPELINE_GUIDE.md`; they do not change approval or backend selection.

## Native Codex image job recipe

Write the prompt to the scratchpad, then run in the background (Bash
`run_in_background: true`; you are notified when it exits):

```bash
tools/codex_imagegen.sh <job-name> /abs/path/prompt.md base_views/human_male/front.png [other refs...]
```

Use this recipe only when Codex is the selected backend. If the selected backend is unavailable, report the blocker rather than switching. For Gemini, the view runner uses `tools/agy_imagegen_helper.py`; see `tools/view_batch.py`.

The script runs `codex exec` with this folder as workdir (so Codex loads
`AGENTS.md` and its imagegen skill), attaches the reference images, and writes
`.codex_jobs/<job-name>/{prompt.md,log.txt,result.md,exit_code,.done}`. Job names
must be new. Set `CODEX_TIMEOUT` (seconds, default 3600) for long batches.

Each prompt must be self-contained and state:

- The task (front concepts of a batch, saved per concept as `<module>_front.png` + `<module>_prompts.json` in `concepts/<set_id>/<race_gender>/`, or remaining views for a claimed job) and the
  exact output paths. Codex must copy the chosen output from
  `~/.codex/generated_images/...` into those paths and must not overwrite existing
  images (concepts: do not keep rejected attempts, record only the attempt count in the prompts JSON; view retries use versioned names).
- The design brief, module(s), race_gender and the base view used as edit target
  (Image 1), plus the approved front as Image 2 for remaining views, and the
  established `back.png` as a reference for `back_three_quarter.png`. For three-quarter
  views, describe the camera: front-left from 45° above / back-right from 45° below, 45° around
  (see `PROMPTING_GUIDE.md`); without this imagegen drifts back to a level view.
- To open with the framing-lock sentence from `python3 tools/framing_lock.py <base view>` (before the design brief).
- To follow `AGENTS.md` and `PROMPTING_GUIDE.md`: native base dimensions, RGBA
  alpha, marker colors and swatches, anatomical side, bare anchors, module
  boundaries.
- To verify the saved PNG's real pixel size and alpha itself and regenerate on
  mismatch, then record exact prompts, references, dimensions/hashes and swatches
  in the concept json (or `prompts.json` and the design record for views).
- Scope limits: no `workflow.py` state changes, no folder moves between pipeline
  stages, no Tripo calls, no git commits, no edits outside the named output paths.
- To end with a short report: files written, dimensions, any rejected attempts and
  known issues. Concepts are one-shot (user rule 2026-10-28): no `check_framing.py` /
  `check_concept_colours.py` on concept art; the report says the checks were skipped.

Independent modules (e.g. `body_armor` and `right_gauntlet_boot`, or separate sets)
can run as parallel jobs. Keep the three remaining views of one module in one job,
since `back_three_quarter` depends on `back`.

## After a job

1. Check `exit_code` and `result.md`; if the log tail shows a usage/rate limit,
   tell the user rather than retrying in a loop. A killed job cannot be resumed: jobs run with `--ephemeral`, so start it again under a new job name.
2. For views (never concept art, which is one-shot and unchecked): run `python3 tools/check_framing.py <base.png> <images...>` first; any `FRAMING`/`POSE` flag means regenerate (see `PROMPTING_GUIDE.md`). Then inspect every image yourself (Read the PNGs; verify size/mode with
   `python3 -c "from PIL import Image; ..."` or `identify`) against the review list
   in `PIPELINE_GUIDE.md`. Run `workflow.py check` where it applies.
3. For a failed view, launch a new Codex job naming the specific failure and
   repeating the invariants (as `PROMPTING_GUIDE.md` describes). Keep prior
   versions outside the ready set.
4. Only after the checks pass may an authorized operator run `workflow.py ready`. The app's convert worker then converts the staged job (Tripo / Hyper3D,
   reduction); Claude runs `convert_job.py` by hand only when the user asks for it.
