#!/usr/bin/env python3
"""
fetch_transcript.py — Get a timestamped transcript from ANY source:
a video URL (YouTube, Vimeo, Facebook, ... anything yt-dlp supports),
a YouTube video id, a local audio/video file, or an existing transcript
file (.txt/.srt/.vtt/.ttml — including a copy-paste from YouTube's
"Show transcript" panel, or plain text).

Routes (tried in order):
  0. Transcript file (.txt/.srt/.vtt/.ttml) -> detected + cleaned in place
  1. Local media file                      -> ffmpeg chunked audio -> ASR
  2. yt-dlp (direct)                       -> captions; if none, best audio -> ASR
  3. yt-dlp --cookies FILE                 -> same as 2 (use when YouTube bot-blocks anonymous access)
  4. Piped public instances (YouTube only) -> captions; if none, audio stream -> ASR

Outputs (written into --out DIR):
  meta.json                title, channel, duration, chapters, source route, ...
  transcript_segments.json [{start, end, text}] — the machine-readable transcript
  transcript.txt          human-readable "[MM:SS] text" blocks (grouped ~40 s)
  transcript.vtt          raw caption file (captions routes only)

ASR backend: z-ai CLI (default in the z.ai environment) or local whisper
(--asr whisper; pip install -U openai-whisper, ~100 languages incl. Bengali).
"""
import argparse
import html
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

PIPED_INSTANCES = [
    "https://api.piped.private.coffee",
    "https://pipedapi.kavin.rocks",
    "https://pipedapi.adminforge.de",
    "https://api.piped.projectsegfau.lt",
]
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
VIDEO_RE = re.compile(
    r"(?:youtube\.com/(?:watch\?[^ ]*v=|shorts/|embed/|live/)|youtu\.be/|youtube-nocookie\.com/embed/)"
    r"([A-Za-z0-9_-]{11})"
)


def log(msg):
    print(f"[fetch] {msg}", flush=True)


def die(msg):
    print(f"[fetch] ERROR: {msg}", file=sys.stderr, flush=True)
    sys.exit(1)


# ---------------------------------------------------------------- utilities
def extract_video_id(s):
    """Return an 11-char YouTube video id from a URL, or None."""
    s = s.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", s):
        return s
    m = VIDEO_RE.search(s)
    return m.group(1) if m else None


def fmt_ts(sec):
    sec = int(round(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def run(cmd, timeout=None):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def http_get(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def media_duration(path):
    r = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path])
    if r.returncode != 0:
        die(f"ffprobe failed on {path}: {r.stderr[:300]}")
    try:
        return float(r.stdout.strip())
    except ValueError:
        die(f"could not read duration of {path}")


# ---------------------------------------------------------------- captions
def parse_vtt(text):
    """WebVTT -> [{start, end, text}]; drops YouTube auto-caption duplicate lines."""
    blocks = re.split(r"\n\s*\n", text)
    segs = []
    ts = r"(\d{1,2}:)?\d{1,2}:\d{2}(?:[.,]\d+)?"
    cue_re = re.compile(
        rf"^\s*({ts}?)\s*-->|^Timestamp:|^Kind:|^Language:|^\[.*\]$")
    ts_re = re.compile(
        r"((?:\d{1,2}:)?\d{1,2}:\d{2}(?:[.,]\d+)?)\s*-->\s*((?:\d{1,2}:)?\d{1,2}:\d{2}(?:[.,]\d+)?)")
    prev = ""
    for b in blocks:
        lines = [l.rstrip() for l in b.splitlines() if l.strip()]
        if not lines or lines[0].strip().startswith("WEBVTT"):
            lines = lines[1:] if lines and lines[0].strip().startswith("WEBVTT") else lines
        if not lines:
            continue
        m = None
        for l in lines:
            m = ts_re.search(l)
            if m:
                break
        if not m:
            continue
        body = [l for l in lines if not ts_re.search(l) and not cue_re.match(l)]
        if body and body[0].strip().isdigit():
            body = body[1:]  # SRT cue number line
        txt = " ".join(body).strip()
        txt = re.sub(r"<[^>]+>", "", txt)          # strip <c> / styling tags
        txt = html.unescape(txt)
        txt = re.sub(r"\s+", " ", txt).strip()
        if not txt or txt == prev:                  # auto-caption repeats
            continue
        prev = txt

        def t2s(t):
            parts = [p for p in t.replace(",", ".").split(":") if p]
            parts = [float(p) for p in parts]
            while len(parts) < 3:
                parts.insert(0, 0.0)
            return parts[0] * 3600 + parts[1] * 60 + parts[2]

        segs.append({"start": t2s(m.group(1)), "end": t2s(m.group(2)), "text": txt})
    return segs


def parse_ttml(text):
    """TTML (YouTube export format) -> [{start, end, text}]."""
    segs = []
    for m in re.finditer(r"<p\b([^>]*)>(.*?)</p>", text, re.S):
        attrs, inner = m.group(1), m.group(2)
        b = re.search(r'begin="([^"]+)"', attrs)
        e = re.search(r'end="([^"]+)"', attrs)
        if not b:
            continue

        def t2s(t):
            t = t.replace("t", "")
            try:
                return float(t) / 10_000_000  # ticks
            except ValueError:
                try:
                    p = [float(x) for x in t.split(":")]
                    return p[0] * 3600 + (p[1] * 60 if len(p) > 1 else 0) + (p[2] if len(p) > 2 else 0)
                except ValueError:
                    return None
        s0, e0 = t2s(b.group(1)), t2s(e.group(1)) if e else None
        if s0 is None:
            continue
        txt = html.unescape(re.sub(r"<[^>]+>", "", inner))
        txt = re.sub(r"\s+", " ", txt).strip()
        if txt:
            segs.append({"start": s0, "end": e0 if e0 else s0 + 3, "text": txt})
    return segs


# ---------------------------------------------------------------- ASR route
# ASR reliably supports English (and Chinese); other languages can come back
# as gibberish transliteration, so callers can ask for a script sanity check.
SCRIPT_RANGES = {
    "latin": [(0x41, 0x5A), (0x61, 0x7A)],
    "bn": [(0x0980, 0x09FF)],
    "devanagari": [(0x0900, 0x097F)],
    "arabic": [(0x0600, 0x06FF)],
    "cjk": [(0x4E00, 0x9FFF)],
    "korean": [(0xAC00, 0xD7AF)],
    "cyrillic": [(0x0400, 0x04FF)],
}


# ------------------------------------------------- raw transcript files
def ts_to_seconds(t):
    """'1:02:03', '02:03', '02:03.400' -> seconds (VTT / YouTube-panel style)."""
    parts = [p for p in t.replace(",", ".").split(":") if p]
    parts = [float(p) for p in parts]
    while len(parts) < 3:
        parts.insert(0, 0.0)
    return parts[0] * 3600 + parts[1] * 60 + parts[2]


def parse_youtube_copy(text):
    """YouTube 'Show transcript' panel copy -> segments.
    Accepts '0:15 text' on one line, or '0:15' with the text on the next line."""
    stamp_re = re.compile(r"^\s*((?:\d{1,2}:)?\d{1,2}:\d{2})(?:\s+(.*))?$")
    segs, pending = [], None
    for line in text.splitlines():
        if not line.strip():
            continue
        m = stamp_re.match(line)
        if m:
            pending = ts_to_seconds(m.group(1))
            if m.group(2) and m.group(2).strip():
                segs.append({"start": pending, "end": pending,
                             "text": re.sub(r"\s+", " ", m.group(2)).strip()})
                pending = None
        elif pending is not None:
            segs.append({"start": pending, "end": pending,
                         "text": re.sub(r"\s+", " ", line).strip()})
            pending = None
        elif segs:
            segs[-1]["text"] += " " + line.strip()
    out = []
    for s in segs:  # auto-caption rolling-window repeats
        if out and out[-1]["text"].lower() == s["text"].lower():
            continue
        out.append(s)
    return out if len(out) >= 2 else []


def parse_any_transcript(text):
    """Detect VTT / SRT / TTML / YouTube-panel copy / plain text -> segments."""
    if re.search(r"<p\b[^>]*\bbegin=", text):
        return parse_ttml(text)
    if " --> " in text:
        return parse_vtt(text)
    segs = parse_youtube_copy(text)
    if segs:
        return segs
    paras = [re.sub(r"\s+", " ", p).strip() for p in re.split(r"\n\s*\n", text)]
    return [{"start": 0.0, "end": 0.0, "text": p} for p in paras if p]  # plain text


MEDIA_EXTS = {".mp4", ".m4a", ".mp3", ".wav", ".webm", ".mkv", ".opus",
              ".aac", ".flac", ".mov", ".ogg", ".avi", ".wma", ".m4v"}


def clean_transcript_file(path, outdir, title=None):
    """Raw transcript file (.txt/.srt/.vtt/.ttml copy) -> work-dir outputs (route 0)."""
    raw = open(path, encoding="utf-8", errors="replace").read()
    segs = parse_any_transcript(raw)
    if not segs:
        die(f"could not find any transcript content in: {path}")
    meta = {"video_id": None,
            "title": title or os.path.splitext(os.path.basename(path))[0],
            "channel": "", "duration": int(segs[-1]["end"] or 0),
            "upload_date": "", "description": "", "chapters": []}
    write_outputs(outdir, meta, segs, None, "transcript-file", caption_lang="cleaned")


def yt_url(src):
    """YouTube id -> watch URL; any other site URL passes through unchanged."""
    if src.startswith(("http://", "https://")):
        return src
    return f"https://www.youtube.com/watch?v={src}"


def script_ok(text, script):
    ranges = SCRIPT_RANGES.get((script or "").lower())
    if not ranges:
        return True  # unknown script name — don't block
    n = sum(1 for ch in text if any(lo <= ord(ch) <= hi for lo, hi in ranges))
    return n >= 20 if script.lower() == "latin" else n >= 3


def zai_asr(audio_path, out_json):
    """Call `z-ai asr` on one short audio file; return text or raise.
    ASR API constraints: WAV or WebM only, and at most ~30 s per file."""
    for attempt in range(1, 7):
        r = run(["z-ai", "asr", "-f", audio_path, "-o", out_json], timeout=300)
        err = (r.stderr or "") + (r.stdout or "")
        if r.returncode == 0 and os.path.exists(out_json):
            try:
                d = json.load(open(out_json, encoding="utf-8"))
            except json.JSONDecodeError:
                d = None
            txt = None
            if isinstance(d, dict):
                txt = d.get("text") or d.get("transcript") or (
                    d.get("choices", [{}])[0].get("message", {}).get("content") if d.get("choices") else None)
            if txt and txt.strip():
                return txt.strip()
        if "429" in err or "Too many requests" in err.lower():
            wait = min(25 * attempt, 180)
            log(f"  ASR rate-limited; waiting {wait}s ...")
            time.sleep(wait)
            continue
        time.sleep(4)
    raise RuntimeError(f"ASR failed for {audio_path}")


def asr_media(media_path, outdir, chunk_sec=28, workers=4, expect_script=None):
    """ffmpeg -> 16 kHz mono WAV chunks (<=30 s, an ASR API limit) -> parallel
    ASR -> [{start, end, text}] blocks with chunk-level timestamps."""
    from concurrent.futures import ThreadPoolExecutor
    chunks_dir = os.path.join(outdir, "audio_chunks")
    os.makedirs(chunks_dir, exist_ok=True)
    dur = media_duration(media_path)
    r = run(["ffmpeg", "-y", "-i", media_path, "-vn", "-ac", "1", "-ar", "16000",
             "-c:a", "pcm_s16le", "-f", "segment", "-segment_time", str(chunk_sec),
             os.path.join(chunks_dir, "chunk_%04d.wav")], timeout=3600)
    if r.returncode != 0:
        die(f"ffmpeg audio extraction failed: {r.stderr[-400:]}")
    files = sorted(f for f in os.listdir(chunks_dir) if f.endswith(".wav"))
    if not files:
        die("ffmpeg produced no audio chunks")
    total = len(files)
    log(f"ASR: {total} chunk(s) x {chunk_sec}s (audio {fmt_ts(dur)}, "
        f"{workers} parallel workers) — this can take a while")
    t0, done = time.time(), 0

    def job(idx_file):
        nonlocal done
        i, f = idx_file
        txt = zai_asr(os.path.join(chunks_dir, f), os.path.join(chunks_dir, f + ".json"))
        done += 1
        rate = done / (time.time() - t0)
        log(f"  ASR chunk {done}/{total} done (eta ~{fmt_ts((total - done) / max(rate, 0.01))})")
        return i, txt

    texts = {}
    # transcribe the FIRST chunk alone and sanity-check it, so a wrong-language
    # or garbage ASR fails in one minute instead of after hours of calls
    first = zai_asr(os.path.join(chunks_dir, files[0]), os.path.join(chunks_dir, files[0] + ".json"))
    if expect_script and not script_ok(first, expect_script):
        die("ASR output does not look like the expected script "
            f"({expect_script}); first chunk returned: {first[:160]!r}\n"
            "The ASR backend reliably supports English (and Chinese) — other languages often "
            "come back as gibberish. If the video is in another language, use the CAPTIONS "
            "route instead: upload cookies.txt (fetch_transcript.py --cookies) so YouTube's "
            "own captions for that language can be downloaded.")
    texts[0] = first
    done = 1
    if total > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for i, txt in pool.map(job, list(enumerate(files))[1:]):
                texts[i] = txt
    segs = []
    for i in range(total):
        txt = texts.get(i)
        if txt:
            segs.append({"start": i * chunk_sec, "end": min((i + 1) * chunk_sec, dur), "text": txt})
    if not segs:
        die("ASR returned no text for any chunk")
    return segs


# ---------------------------------------------------------------- ASR engines
def resolve_asr_engine(preferred):
    """auto: z-ai CLI if present (z.ai environment), else local openai-whisper
    (Claude Code / other agents, if the user installed it)."""
    import shutil
    if preferred != "auto":
        return preferred
    if shutil.which("z-ai"):
        return "zai"
    if shutil.which("whisper"):
        return "whisper"
    return None


def whisper_asr(media_path, outdir, model="small", language=None):
    """Local openai-whisper CLI (`pip install -U openai-whisper`): offline,
    ~100 languages including Bengali; exact segment timestamps; slow on CPU."""
    import shutil
    if not shutil.which("whisper"):
        die("whisper CLI not found — install it for the ASR route:\n"
            "    pip install -U openai-whisper\n"
            "(first run downloads the model automatically; small ≈ 460 MB)")
    out_dir = os.path.join(outdir, "whisper_out")
    os.makedirs(out_dir, exist_ok=True)
    cmd = ["whisper", os.path.abspath(media_path), "--model", model,
           "--output_format", "json", "--output_dir", out_dir, "--task", "transcribe"]
    if language and language.split(",")[0].strip().lower() not in ("", "auto"):
        cmd += ["--language", language.split(",")[0].strip()]
    log(f"transcribing with local whisper ({model} model) — CPU runs can take "
        "a long time for multi-hour recordings")
    r = run(cmd, timeout=24 * 3600)
    if r.returncode != 0:
        die(f"whisper failed: {r.stderr[-400:]}")
    js = [f for f in os.listdir(out_dir) if f.endswith(".json")]
    if not js:
        die("whisper produced no json output")
    d = json.load(open(os.path.join(out_dir, js[0]), encoding="utf-8"))
    segs = [{"start": float(s.get("start", 0)), "end": float(s.get("end", 0)),
             "text": re.sub(r"\s+", " ", s.get("text", "")).strip()}
            for s in d.get("segments", [])]
    segs = [s for s in segs if s["text"]]
    if not segs:
        die("whisper returned no text segments")
    log(f"whisper transcript ready: {len(segs)} segments")
    return segs


def transcribe(media_path, outdir, args):
    """Dispatch to the selected ASR backend (z-ai API chunks or local whisper)."""
    engine = resolve_asr_engine(args.asr)
    if engine is None:
        die("No ASR backend found. Either:\n"
            "  - the z-ai CLI should be available in this environment (it is missing), or\n"
            "  - install local whisper:  pip install -U openai-whisper\n"
            "then re-run. (Without ASR only the captions route works.)")
    if engine == "whisper":
        return whisper_asr(media_path, outdir, model=args.asr_model, language=args.lang)
    return asr_media(media_path, outdir, args.chunk_sec, args.asr_workers, args.script)


# ---------------------------------------------------------------- yt-dlp route
def ytdlp_common_args(cookies):
    a = ["yt-dlp", "--no-playlist", "--no-warnings", "--ignore-config", "--retries", "3"]
    if cookies:
        a += ["--cookies", cookies]
    return a


def ytdlp_subtitles(src, outdir, cookies, langs):
    """Try to download caption files; return parsed segments or []."""
    sub_dir = os.path.join(outdir, "subs")
    os.makedirs(sub_dir, exist_ok=True)
    cmd = ytdlp_common_args(cookies) + [
        "--skip-download", "--write-subs", "--write-auto-subs",
        "--sub-langs", f"{langs},en,-live_chat", "--sub-format", "vtt/best",
        "-o", os.path.join(sub_dir, "%(id)s.%(ext)s"),
        yt_url(src)]
    r = run(cmd, timeout=300)
    if r.returncode != 0:
        log(f"yt-dlp subtitles step failed: {(r.stderr or r.stdout).strip()[:200]}")
        return []
    for f in sorted(os.listdir(sub_dir)):
        if f.endswith((".vtt", ".srt")):
            text = open(os.path.join(sub_dir, f), encoding="utf-8", errors="replace").read()
            segs = parse_vtt(text) if f.endswith(".vtt") else parse_vtt(text.replace(",", "."))
            if segs:
                return segs
    return []


def ytdlp_metadata(src, cookies):
    r = run(ytdlp_common_args(cookies) + ["--dump-single-json", "--no-download",
                                          yt_url(src)], timeout=120)
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout)
    except json.JSONDecodeError:
        return None


def ytdlp_audio(src, outdir, cookies):
    dest = os.path.join(outdir, "audio")
    os.makedirs(dest, exist_ok=True)
    out = os.path.join(dest, "%(id)s.%(ext)s")
    cmd = ytdlp_common_args(cookies) + ["-f", "bestaudio/best", "-x", "--audio-format", "mp3",
                                         "--audio-quality", "5", "-o", out,
                                         yt_url(src)]
    r = run(cmd, timeout=1800)
    if r.returncode != 0:
        log(f"yt-dlp audio download failed: {(r.stderr or r.stdout).strip()[:200]}")
        return None
    for f in os.listdir(dest):
        if f.endswith((".mp3", ".m4a", ".opus", ".webm")):
            return os.path.join(dest, f)
    return None


def meta_from_ytdlp(info, src):
    chapters = [{"title": c.get("title", "").strip() or f"Chapter {i+1}",
                 "start": int(c.get("start_time", 0))}
                for i, c in enumerate((info.get("chapters") or []))]
    return {
        "title": info.get("title") or src,
        "channel": info.get("uploader") or info.get("channel") or "",
        "duration": int(info.get("duration") or 0),
        "upload_date": (info.get("upload_date") or "")[:8],
        "description": (info.get("description") or "")[:2000],
        "chapters": chapters,
    }


# ---------------------------------------------------------------- Piped route
def piped_fetch(vid, outdir, langs):
    """Try Piped instances; return (meta, segments, vtt_raw). Raise on total failure."""
    last = ""
    for base in PIPED_INSTANCES:
        try:
            log(f"trying Piped instance {base} ...")
            d = json.loads(http_get(f"{base}/streams/{vid}", timeout=45))
        except Exception as e:  # noqa: BLE001 — many failure modes, keep trying
            last = str(e)[:150]
            continue
        if not isinstance(d, dict) or d.get("error") or not d.get("title"):
            last = (d.get("error") or "empty response")[:150] if isinstance(d, dict) else "bad response"
            continue
        meta = {
            "title": d.get("title") or vid,
            "channel": d.get("uploader") or "",
            "duration": int(d.get("duration") or 0),
            "upload_date": (d.get("uploadDate") or "")[:10],
            "description": re.sub(r"<[^>]+>", " ", d.get("description") or "")[:2000],
            "chapters": [{"title": c.get("title", "").strip() or f"Chapter {i+1}",
                          "start": int(c.get("start", 0))}
                         for i, c in enumerate(d.get("chapters") or [])],
        }
        subs = d.get("subtitles") or []
        if subs:
            langs_wanted = [x.strip().lower() for x in langs.split(",") if x.strip()]
            manual = [s for s in subs if not s.get("autoGenerated")]
            auto = [s for s in subs if s.get("autoGenerated")]
            chosen = None
            for pool in (manual, auto):
                for want in langs_wanted:
                    for s in pool:
                        if s.get("code", "").lower() == want:
                            chosen = s
                            break
                    if chosen:
                        break
                if chosen:
                    break
            if not chosen:
                chosen = (manual or auto)[0]
            for fmt in ("vtt", "ttml"):
                try:
                    url = chosen["url"].replace("fmt=ttml", f"fmt={fmt}")
                    raw = http_get(url, timeout=60).decode("utf-8", "replace")
                    segs = parse_vtt(raw) if fmt == "vtt" else parse_ttml(raw)
                    if segs:
                        log(f"captions OK via Piped ({chosen.get('code')}, "
                            f"{'auto' if chosen.get('autoGenerated') else 'manual'}, {len(segs)} cues)")
                        return meta, segs, raw
                except Exception as e:  # noqa: BLE001
                    last = f"caption download ({fmt}) failed: {str(e)[:120]}"
        # no usable captions — try an audio stream
        audio = [a for a in (d.get("audioStreams") or [])
                 if "audio" in (a.get("mimeType") or "")]
        if audio:
            audio.sort(key=lambda a: int(a.get("bitrate") or 10**9))
            best = audio[0]
            try:
                ext = "m4a" if "mp4" in best["mimeType"] else "webm"
                dest = os.path.join(outdir, f"piped_audio.{ext}")
                with open(dest, "wb") as fh:
                    fh.write(http_get(best["url"], timeout=300))
                return meta, None, dest  # caller runs ASR on it
            except Exception as e:  # noqa: BLE001
                last = f"audio stream download failed: {str(e)[:120]}"
        else:
            last = "no captions and no audio streams exposed by this instance"
    raise RuntimeError(f"All Piped instances failed for this video. Last error: {last}")


def oembed_meta(vid):
    try:
        d = json.loads(http_get(
            f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={vid}&format=json",
            timeout=20))
        return {"title": d.get("title", vid), "channel": d.get("author_name", "")}
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- output
def write_outputs(outdir, meta, segs, vtt_raw, route, caption_lang=None):
    os.makedirs(outdir, exist_ok=True)
    meta.update({
        "video_url": f"https://www.youtube.com/watch?v={meta['video_id']}" if meta.get("video_id") else None,
        "source_route": route,
        "caption_lang": caption_lang,
        "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    })
    with open(os.path.join(outdir, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    with open(os.path.join(outdir, "transcript_segments.json"), "w", encoding="utf-8") as f:
        json.dump(segs, f, ensure_ascii=False, indent=1)
    if vtt_raw:
        with open(os.path.join(outdir, "transcript.vtt"), "w", encoding="utf-8") as f:
            f.write(vtt_raw)
    # human-readable [MM:SS] blocks (~40 s per block)
    lines = []
    block_t, buf, window = None, [], 40
    for s in segs:
        t = s["start"]
        if block_t is None or t - block_t >= window:
            if buf:
                lines.append("")
            block_t = t
            lines.append(f"[{fmt_ts(t)}] " + s["text"])
        else:
            lines.append(s["text"])
        buf.append(s["text"])
    with open(os.path.join(outdir, "transcript.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines).strip() + "\n")
    words = sum(len(s["text"].split()) for s in segs)
    log(f"transcript ready: {len(segs)} segments, ~{words} words, "
        f"covers {fmt_ts(segs[-1]['end']) if segs else '0:00'}")
    log(f"outputs written to: {outdir}")


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", help="video URL (any site yt-dlp supports) / YouTube URL or id / "
                    "local audio-video file / raw transcript file (.txt .srt .vtt .ttml)")
    ap.add_argument("--out", default="work/video", help="output directory (default: work/video)")
    ap.add_argument("--lang", default="en", help="preferred caption language codes, comma separated (default: en)")
    ap.add_argument("--title", help="video/lecture title for the notes header "
                    "(transcript-file route; default: the file name)")
    ap.add_argument("--cookies", help="cookies.txt for yt-dlp (needed when YouTube bot-blocks anonymous access)")
    ap.add_argument("--chunk-sec", type=int, default=28,
                    help="ASR chunk length in seconds (ASR API limit is 30; default 28)")
    ap.add_argument("--asr-workers", type=int, default=4,
                    help="parallel ASR calls (default 4; lower it if rate-limited)")
    ap.add_argument("--asr", default="auto", choices=["auto", "zai", "whisper"],
                    help="ASR backend: auto (default: z-ai CLI if present, else local "
                         "whisper if installed) | zai | whisper")
    ap.add_argument("--asr-model", default="small",
                    help="whisper model for --asr whisper: tiny/base/small/medium/large "
                         "(default small; medium/large are better for Bengali)")
    ap.add_argument("--script", help="fail fast if the ASR transcript does not look like this "
                    "script: one of bn, latin, devanagari, arabic, cjk, korean, cyrillic "
                    "(use when the lecture language is known, e.g. --script bn)")
    args = ap.parse_args()

    source = args.source.strip().strip("'\"")
    outdir = os.path.abspath(args.out)
    os.makedirs(outdir, exist_ok=True)

    # ---- route 0: existing transcript file (VTT / SRT / TTML / YouTube copy / plain)
    if os.path.isfile(source) and os.path.splitext(source)[1].lower() not in MEDIA_EXTS:
        log(f"transcript file detected: {source}")
        clean_transcript_file(source, outdir, args.title)
        return

    # ---- route 1: local media file
    if os.path.isfile(source):
        log(f"local media file detected: {source}")
        dur = media_duration(source)
        meta = {"video_id": None, "title": os.path.splitext(os.path.basename(source))[0],
                "channel": "", "duration": int(dur), "upload_date": "",
                "description": "", "chapters": []}
        segs = transcribe(source, outdir, args)
        write_outputs(outdir, meta, segs, None, "local-asr")
        return

    vid = extract_video_id(source)
    src = vid or source  # YouTube id, or the URL as-is (any site yt-dlp supports)
    if not vid and not source.startswith(("http://", "https://")):
        die(f"could not use input: {source!r}\n"
            "Pass a video URL (any site yt-dlp supports), a YouTube URL / 11-char id,\n"
            "a local media file, or a raw transcript file (.txt .srt .vtt .ttml).")
    log(f"source: {src}")

    # ---- routes 2+3: yt-dlp (with cookies if available, then anonymous)
    ytdlp_routes = []
    if args.cookies:
        if not os.path.isfile(args.cookies):
            die(f"cookies file not found: {args.cookies}")
        ytdlp_routes.append(("ytdlp-captions-cookies", args.cookies))
    ytdlp_routes.append(("ytdlp-captions", None))
    last_err = ""
    for route, cookies in ytdlp_routes:
        info = ytdlp_metadata(src, cookies)
        if info is None:
            last_err = "yt-dlp could not fetch video metadata (usually the anonymous-access bot check)"
            log(last_err)
            continue
        meta = meta_from_ytdlp(info, src)
        meta["video_id"] = vid
        segs = ytdlp_subtitles(src, outdir, cookies, args.lang)
        if segs:
            lang = "auto/manual"
            write_outputs(outdir, meta, segs, None, route, caption_lang=lang)
            return
        log("no captions available via yt-dlp — trying audio download + ASR ...")
        audio = ytdlp_audio(src, outdir, cookies)
        if audio:
            segs = transcribe(audio, outdir, args)
            write_outputs(outdir, meta, segs, None, route + "-asr")
            return
        last_err = "yt-dlp got neither captions nor audio for this video"
        log(last_err)

    # ---- route 4: Piped public instances (YouTube only)
    if not vid:
        die("yt-dlp could not get this video from any route.\n"
            "Piped fallback works for YouTube only. Try: --cookies cookies.txt,\n"
            "the local media file, or copy the video's transcript into a .txt file\n"
            "and pass that file as SOURCE.")
    try:
        meta, segs, extra = piped_fetch(vid, outdir, args.lang)
        meta["video_id"] = vid
        if segs is not None:
            write_outputs(outdir, meta, segs, extra, "piped-captions")
            return
        log("Piped returned no captions — transcribing its audio stream with ASR ...")
        segs = transcribe(extra, outdir, args)
        write_outputs(outdir, meta, segs, None, "piped-asr")
        return
    except RuntimeError as e:
        last_err = str(e)
        log(last_err)

    # ---- nothing worked — best-effort metadata + clear guidance
    em = oembed_meta(vid) or {}
    die(
        "Could not get a transcript for this video from any route.\n"
        f"  title (via oEmbed): {em.get('title', 'unknown')}\n"
        "How to fix — any ONE of these:\n"
        "  1. Export cookies.txt from a logged-in YouTube browser session (e.g. the\n"
        "     'Get cookies.txt LOCALLY' extension) and re-run with --cookies cookies.txt\n"
        "  2. Download the video/audio yourself and pass the local file path as SOURCE\n"
        "     (the script transcribes local files with ASR — see references/troubleshooting.md)\n"
        "  3. Copy the video's transcript (description / '...' menu → Show transcript)\n"
        "     into a .txt file and pass that file as SOURCE — it gets cleaned automatically\n"
        f"Last technical error: {last_err}"
    )


if __name__ == "__main__":
    main()
