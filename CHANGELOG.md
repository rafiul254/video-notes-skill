# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[semantic versioning](https://semver.org/).

## [1.0.0] — 2026-11-30

Initial public release.

### Added

- Four input types: a video URL (any site yt-dlp supports), a YouTube video
  id, a local video/audio file, and a raw transcript (VTT / SRT / TTML /
  a YouTube "Show transcript" copy / plain text — all auto-detected and
  cleaned).
- Three environments: z.ai (everything automatic), Claude Code / any agent
  with a shell (agent-mode notes via `AGENT_PLAN.md`), and claude.ai web
  (inline cleaning + direct note writing, no scripts needed).
- Optional 100% automation on the claude.ai free plan via a free
  TranscriptFetch MCP connector, with exact setup steps documented.
- Captions-first fetching with ASR fallback (28-second chunks in
  parallel), a Piped fallback route, and a cookies.txt route for
  bot-blocked machines.
- Chunked notes generation (a 5-hour lecture becomes ~15–20 parts, nothing
  overflows a context window), three note styles (study / detailed /
  summary), any notes language.
- Word conversion with real headings/bullets/hyperlinks, Markdown-leak
  self-checks, and automatic Bengali-capable fonts.
- Eval suite with 6 prompts, plus repo validation and packaging scripts
  (`scripts/validate.py`, `scripts/package.py`) wired into CI.
