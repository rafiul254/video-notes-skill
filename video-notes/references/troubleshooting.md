# Troubleshooting — video-notes

## Route 0 first: the user already has the transcript

When the user pastes a transcript (or uploads `.txt`/`.srt`/`.vtt`/`.ttml`),
no fetching is needed at all — `fetch_transcript.py <file> --title "..."`
detects the format (VTT, SRT, TTML, a YouTube "Show transcript" copy, or
plain text) and cleans it into the standard `[MM:SS]` work-dir outputs.
On claude.ai web the agent cleans it inline instead (no scripts there —
see SKILL.md). A raw transcript beats every fetch route: instant, no
network, no bot checks.

## Transcript connector (MCP) — full auto where scripts can't run

On claude.ai web the sandbox has no network, but a **custom connector**
(claude.ai Settings → Connectors → Add custom connector) can fetch
transcripts for the agent. Recommended: TranscriptFetch —
`https://transcriptfetch.com/mcp` (API key; free tier ~50 credits/month:
caption fetch ≈ 1 credit per video, AI transcription ≈ 1 credit per
started 5 minutes, failed fetches are free — prefer captioned videos).
Exact dialog steps: Name (any) → URL `https://transcriptfetch.com/mcp` →
Continue → Authentication: **No sign in** → **Request headers**: name
`Authorization`, value `Bearer tf_live_YOUR_KEY` (their API key) → Add.
The free plan allows one custom connector and no edits — remove and
re-add to change anything. Symptom — the connector card shows **"Sign-in:
Required"** and **"Not connected"**, and **Connect** fails with *"Couldn't
reach TranscriptFetch"*: the Request headers entry was skipped, so the
connector ended up in OAuth sign-in mode. Fix: remove it, re-add with
Authentication **No sign in** + the `Authorization: Bearer tf_live_...`
header above — then no Connect/sign-in step is needed at all. OAuth
sign-in also works if offered. After
adding, toggle the connector on in the chat: **+** (lower left) →
Connectors. Claude Code can use the same service through its MCP config
(`claude mcp add`). The connector returns transcript text — the agent
cleans it like route 0 (timestamps → `[MM:SS]` blocks, dedupe rolling
repeats). Third-party service: the video URL passes through their
servers; if the connector is missing or fails, fall back to the paste /
upload flow.

## The big one: "Sign in to confirm you're not a bot"

YouTube bot-blocks anonymous API access from many cloud/datacenter IPs (and
sometimes residential ones). When it happens, every anonymous route fails:

- `yt-dlp` (any `--extractor-args youtube:player_client=...` variant) → `LOGIN_REQUIRED`
- Piped instances → `SignInConfirmNotBotException` for most videos
  (a few heavily-cached videos still work — that's why the route is kept)

### Fix A — cookies.txt from the user (keeps everything automatic)

1. Ask the user to install a cookie-export extension in the browser where
   they are logged in to YouTube, e.g. **"Get cookies.txt LOCALLY"**
   (Chrome/Edge/Firefox).
2. Open youtube.com in that browser, click the extension, **Export** →
   saves `cookies.txt`.
3. User uploads `cookies.txt` to the chat.
4. Run: `fetch_transcript.py <url> --cookies <path-to-cookies.txt>`

Works for captions AND audio download (ASR route) — it's the only route that
reliably downloads audio streams of large videos.

Privacy note to give the user: the cookies.txt file grants access to their
YouTube session. It is used locally by yt-dlp only, and they can log out /
invalidate it afterwards from their Google account security page.

### Fix B — user downloads the video, you transcribe locally

The user downloads the video themselves (browser, JDownloader, their own
yt-dlp on their PC — `yt-dlp -f bestaudio URL`) and uploads the file
(.mp4 / .m4a / .mp3 / .wav). Then:

```bash
python3 scripts/fetch_transcript.py "/path/to/uploaded_file.mp4" --out WORK
```

Audio-only files are much smaller (a 5-hour lecture ≈ 150-250 MB as mp4
audio; if upload size is a problem, `.m4a`/`.opus` at 64 kbps ≈ 140 MB).
This route needs no YouTube access at all.

### Fix C — no fix needed

When this skill runs on a machine whose IP YouTube trusts (the user's own
laptop with Claude Code, etc.), route 2 (anonymous yt-dlp) just works.

## Non-YouTube URLs (Vimeo, Facebook, ...)

Any URL is passed to yt-dlp, which supports 1000+ sites — captions land in
route 2, audio in the ASR route. Two caveats: the Piped fallback
(route 4) is YouTube-only (skipped automatically), and some sites need
`--cookies` just like YouTube. If the site is not supported at all, yt-dlp
fails fast — then ask the user for the downloaded file or a pasted
transcript (route 0).

## Piped instance flakiness

The instance list rotates over time. If `piped_fetch` fails on all instances,
check `https://<instance>/streams/<id>` in a browser; if the instance is
dead, swap the URL in `PIPED_INSTANCES` at the top of `fetch_transcript.py`.
Instance API health changes weekly — treat this route as best-effort.

## ASR specifics

Two ASR backends exist; `fetch_transcript.py --asr auto` picks the z-ai CLI
when present (z.ai environment), else local whisper when installed.

### Backend 1: z-ai API (`--asr zai`)

- **Format**: WAV or WebM only (mp3/m4a are rejected). The chunker emits
  16 kHz mono PCM WAV.
- **Duration**: at most ~30 s per file. Chunks are 28 s by default.
  A 5-hour lecture = ~640 chunks.
- **Languages**: English (and Chinese) transcribe well. Bengali/Hindi and
  most other languages come back as gibberish transliteration — pass
  `--script bn` (etc.) so the first chunk is checked and the run fails fast
  with guidance. Non-English lectures must use the captions route
  (cookies.txt); YouTube auto-captions cover most languages.
- **Rate limits**: bursts of calls return HTTP 429. The chunker runs 4
  parallel workers and retries with backoff; if the log shows constant
  "rate-limited" waits, rerun with `--asr-workers 2`.
- Wall-clock: ~45-120 min for a 5-hour video, ~15-30 min for a 1-2 hour
  uploaded recording. Captions (cookies route) are always preferable when
  the video has them.

### Backend 2: local whisper (`--asr whisper`; `pip install -U openai-whisper`)

- Offline, no rate limits, exact per-segment timestamps (no 28 s chunking).
- ~100 languages including Bengali — use `--asr-model medium` (or `large`)
  for better non-English accuracy; `small` is the default.
- CPU transcription is slow: a 5-hour lecture can take hours. Prefer the
  captions route for long videos even on the user's machine.
- This is the backend Claude Code / other agents use automatically when the
  z-ai CLI is absent and whisper is installed.

Common to both: empty ASR results on music/silence chunks are normal and
skipped; if ASR returns the wrong language text, still check `--lang` on
the notes step — notes language is independent of transcript language.

## Caption quirks

- Auto-generated English captions of accented/non-native speech can be
  rough; `--style summary` hides it better than `study`.
- Videos with burned-in captions but no caption track have no caption
  route — use ASR.
- Some music/entertainment videos have "captions" that are just lyrics or
  `[Music]` markers — fetch shows near-zero words; don't try to force
  notes out of that, tell the user instead.

## Notes quality

- For dense math/code lectures prefer `--style detailed` and suggest the
  user open the video at the `[MM:SS]` markers for formulas.
- If a part's notes come back truncated or empty, rerun just that part:
  the LLM call for part N is `WORK/chunk_notes/part_NN.json` → edit/rerun,
  then re-assemble by rerunning `make_notes.py` (chunking is deterministic
  for the same transcript).
- The docx self-check (`notes_to_docx.py`) exits non-zero on Markdown
  residue — if that fires, inspect `WORK/notes.md` around the reported
  lines for unusual constructs (e.g. `**` inside code spans) and simplify.
