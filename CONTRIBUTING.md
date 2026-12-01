# Contributing to Video Notes

Thanks for helping — this is a small, focused skill, so a few rules keep it
that way.

## Getting started

```bash
git clone https://github.com/<your-username>/video-notes-skill.git
cd video-notes-skill
python scripts/validate.py     # structure, SKILL.md markers, evals, syntax
python scripts/package.py      # builds dist/video-notes-skill.zip
```

CI runs both on every push and pull request; a PR is mergeable only if both
pass.

## What good changes look like

- **Keep `video-notes/SKILL.md` compact.** It is an agent's working
  instructions, not user documentation — human-facing explanations belong
  in the READMEs or `video-notes/references/`. Claude reads the whole file
  on every trigger, so every line costs context.
- **New behavior needs an eval.** Add a prompt + expected-output case to
  `video-notes/evals/evals.json` that would fail without your change.
- **No new dependencies** without a strong reason — the scripts currently
  need only `yt-dlp`, `ffmpeg` and `python-docx` (plus optional
  `openai-whisper` for non-English ASR).
- **Test the claude.ai web path in your head.** The web sandbox has no
  internet and no shell: anything that relies on them needs a documented
  inline fallback.
- Update `CHANGELOG.md` under an `Unreleased` heading.

## Reporting problems

Open an issue with: the environment (claude.ai / Claude Code / z.ai), the
input type you gave, what you expected, and what happened. For transcript
fetching failures, include the exact error line `fetch_transcript.py`
prints — it names the route that failed.
