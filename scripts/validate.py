#!/usr/bin/env python3
"""Validate the repo: skill structure, SKILL.md frontmatter and markers,
eval JSON, script syntax, READMEs. Exits non-zero with a clear message on
the first problem found. Stdlib only, so CI needs no dependencies."""
import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "video-notes"


def die(msg):
    print(f"validate: FAIL — {msg}")
    sys.exit(1)


# 1. required files
required = [
    "video-notes/SKILL.md",
    "video-notes/scripts/fetch_transcript.py",
    "video-notes/scripts/make_notes.py",
    "video-notes/scripts/notes_to_docx.py",
    "video-notes/references/troubleshooting.md",
    "video-notes/evals/evals.json",
    "README.md",
    "README.bn.md",
    "LICENSE",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    ".github/workflows/ci.yml",
]
for rel in required:
    if not (ROOT / rel).is_file():
        die(f"missing required file: {rel}")

skill = (SKILL / "SKILL.md").read_text(encoding="utf-8")

# 2. frontmatter
fm = skill.split("---")[1]
if not re.search(r"^name: video-notes$", fm, re.M):
    die("frontmatter: name must be video-notes")
m = re.search(r"description: >-\n((?:  .*\n)+)", fm)
if not m:
    die("frontmatter: no folded description block")
if len(m.group(1)) > 1024:
    die(f"frontmatter: description is {len(m.group(1))} chars (> 1024)")
if "license: MIT" not in fm:
    die("frontmatter: missing license: MIT")

# 3. markers — every input route, environment and documented behavior
markers = [
    # inputs + environments
    "Inputs — accept any of these", "any site yt-dlp supports",
    "transcript-file", "Show transcript", "claude.ai web", "AGENT_PLAN",
    "z-ai", "whisper", "Where this runs",
    # MCP connector route + exact claude.ai dialog steps
    "Transcript connector (optional — full-auto on claude.ai web)",
    "transcriptfetch.com/mcp", "Settings → Connectors", "Add custom",
    "call the connector's transcript tool", "raw.txt", "no user copy-paste",
    "Request headers", "Authorization", "tf_live_", "Bearer",
    "Authentication: **No",
    "Connector note: if a transcript connector/MCP tool is connected",
]
for marker in markers:
    if marker not in skill:
        die(f"SKILL.md missing marker: {marker!r}")

# 4. evals
evals = json.loads((SKILL / "evals" / "evals.json").read_text(encoding="utf-8"))
if evals.get("skill_name") != "video-notes":
    die("evals: skill_name must be video-notes")
if len(evals.get("evals", [])) < 6:
    die("evals: expected at least 6 cases")

# 5. scripts parse and keep their entry points
entry_points = {
    "fetch_transcript.py": ["clean_transcript_file", "parse_youtube_copy",
                             "parse_any_transcript", "yt_url", "whisper_asr",
                             "resolve_asr_engine"],
    "make_notes.py": ["AGENT_PLAN"],
    "notes_to_docx.py": [],
}
for name, symbols in entry_points.items():
    code = (SKILL / "scripts" / name).read_text(encoding="utf-8")
    try:
        ast.parse(code)
    except SyntaxError as e:
        die(f"{name}: syntax error: {e}")
    for sym in symbols:
        if sym not in code:
            die(f"{name}: missing expected symbol: {sym}")

# 6. READMEs mention install + connector
for read_me in ["README.md", "README.bn.md"]:
    txt = (ROOT / read_me).read_text(encoding="utf-8")
    for needle in ["transcriptfetch.com/mcp", "Request headers",
                    "Authorization", "tf_live_"]:
        if needle not in txt:
            die(f"{read_me} missing: {needle!r}")

print("validate: OK — structure, frontmatter, markers, evals, scripts, READMEs")
