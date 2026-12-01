#!/usr/bin/env python3
"""Package video-notes/ into dist/video-notes-skill.zip — the exact zip
that claude.ai's Upload skill expects (the skill folder at the zip root).
Stdlib only."""
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
DIST.mkdir(exist_ok=True)
out = DIST / "video-notes-skill.zip"

SKILL_DIR = "video-notes"
files = [p for p in sorted((ROOT / SKILL_DIR).rglob("*"))
         if p.is_file() and "__pycache__" not in p.parts]
if not files:
    raise SystemExit("package: FAIL — no files found under video-notes/")

with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for p in files:
        z.write(p, p.relative_to(ROOT))

print(f"package: OK — {out.name} ({out.stat().st_size} bytes, "
      f"{len(files)} files)")
