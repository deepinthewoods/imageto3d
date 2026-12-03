"""AI label review stage (user request 2026-11-27): find suspect label patches on a LOD, render them, score decisions.

suspects.py  per-face cues + logistic suspicion score -> ranked patches (suspects.json)
render.py    contact sheets / overview of the patches (Blender, render_blender.py)
evaluate.py  recall of the patches against the user's hand corrections; scoring of an agent's decisions.json
"""
