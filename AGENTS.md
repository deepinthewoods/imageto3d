# Image-to-3D pipeline instructions

Read `PIPELINE_GUIDE.md` for the detailed pipeline contract and `tools/tripo_pipeline/README.md` for its folder and conversion workflow. For concepts or views also read `PROMPTING_GUIDE.md`; use `CLIENT_RECIPES.md` only for the relevant native client launch. Job-specific scope limits still apply.

- Before requesting views, read the Queue setting `image_backend`. `codex` and `gemini` use only the selected backend; if it is unavailable, report the blocker rather than switching. `both` is an explicit opt-in that balances jobs across both backends and fails over on rate limits. The runner reads it at each launch; do not override the setting to bypass it. See `tools/view_batch.py` and `CLIENT_RECIPES.md`.
- Concepts are one-shot: do not inspect or run framing or colour checks on concept art. Only retry once for wrong pixel dimensions or missing alpha. Follow the detailed guide for provenance.
- The normal approval path is Provisional, then Approve; direct Approve from Concepts is also supported. Only the user decides approval, rejection, unapproval, release or view exclusions. Approval requests processing; views-only approval does not request conversion.
- Generate all four views fresh from their corresponding bases, using the approved concept only as design reference. Preserve the view framing checks and visual review, dimensions and alpha checks, and `workflow.py check` where applicable before readying a job. Retain previous versions of view retries.
- Do not start or stop pipeline daemons by hand while the app manages them; do not initiate paid conversions without authorization. Never move work to `completed/` without the required conversion and reduction artifacts for the whole set.
- Keep assets, frozen inputs and historical records intact. Do not alter active experiments unless explicitly requested. Follow the detailed guide's module, race, palette and review safeguards.
