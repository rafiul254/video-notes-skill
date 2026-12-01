#!/usr/bin/env python3
"""
make_notes.py — Turn a fetched transcript (from fetch_transcript.py) into
well-structured study notes, using chunked LLM calls so that even a 5-hour
lecture fits comfortably (the transcript is never loaded whole into one call).

Input  : a work directory produced by fetch_transcript.py
         (meta.json + transcript_segments.json)
Output : notes.md in the same directory (plus chunk_notes/*.md intermediates)

Usage:
  python make_notes.py --dir work/youtube [--lang English] [--style study]
  python make_notes.py --dir work/youtube --dry-run   # only show the chunk plan

The notes language is whatever you pass as --lang (e.g. "Bengali", "English",
"Hindi"); the LLM translates while summarising, so a Bengali lecture can give
English notes and vice versa.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time

TARGET_CHARS = 14000   # preferred chunk size (≈ 3.5k tokens of transcript)
HARD_CAP_CHARS = 18000
MIN_CHARS = 2500       # merge tiny chunks
MARKER_EVERY_SEC = 45  # insert [MM:SS] markers at most this often


def log(m):
    print(f"[notes] {m}", flush=True)


def die(m):
    print(f"[notes] ERROR: {m}", file=sys.stderr, flush=True)
    sys.exit(1)


def fmt_hms(sec):
    sec = int(round(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{s:02d}"


# ---------------------------------------------------------------- z-ai chat
def zai_chat(prompt, system, out_json, timeout=900):
    for attempt in range(1, 4):
        r = subprocess.run(["z-ai", "chat", "-p", prompt, "-s", system, "-o", out_json],
                           capture_output=True, text=True, timeout=timeout)
        if r.returncode == 0 and os.path.exists(out_json):
            try:
                d = json.load(open(out_json, encoding="utf-8"))
                txt = d["choices"][0]["message"]["content"]
                if txt and txt.strip():
                    return txt.strip()
            except (json.JSONDecodeError, KeyError, IndexError):
                pass
        log(f"  LLM attempt {attempt} failed ({(r.stderr or r.stdout).strip()[:120]}); retrying...")
        time.sleep(5 * attempt)
    die(f"LLM call failed after 3 attempts (see {out_json})")


# ---------------------------------------------------------------- chunking
def build_chunks(segs, chapters):
    """Group transcript segments into chunks, preferring chapter boundaries."""
    chaps = sorted((c["start"], (c.get("title") or "").strip() or "Chapter")
                   for c in chapters)

    def chapters_between(t0, t1):
        """Chapters a chunk belongs to: the one in effect at its start (a
        transition may land mid-segment) plus any that start inside it."""
        started = [title for st, title in chaps if t0 < st <= t1]
        active = [title for st, title in chaps if st <= t0]
        label = ([active[-1]] if active and active[-1] not in started else [])
        return label + started

    def begins_chapter(prev_seg, seg):
        return any(prev_seg["start"] < st <= seg["start"] for st, _ in chaps)

    chunks, cur, cur_len = [], [], 0

    def close():
        if cur:
            chunks.append({"segs": cur,
                           "chapters": chapters_between(cur[0]["start"], cur[-1]["end"])})

    for s in segs:
        n = len(s["text"]) + 1
        at_chapter = bool(cur) and begins_chapter(cur[-1], s)
        if (cur_len + n > HARD_CAP_CHARS) or (at_chapter and cur_len >= TARGET_CHARS * 0.4):
            close()
            cur, cur_len = [], 0
        cur.append(s)
        cur_len += n
    close()

    # merge tiny chunks into their neighbour (and refresh their chapter list)
    merged = []
    for ch in chunks:
        if merged and sum(len(s["text"]) for s in ch["segs"]) < MIN_CHARS:
            prev = merged[-1]
            prev["segs"] += ch["segs"]
            prev["chapters"] = chapters_between(prev["segs"][0]["start"], prev["segs"][-1]["end"])
        else:
            merged.append(ch)
    return merged


def marked_text(chunk):
    """Transcript text for one chunk with periodic [MM:SS] markers."""
    out, last_marker = [], -10**9
    for s in chunk["segs"]:
        if s["start"] - last_marker >= MARKER_EVERY_SEC:
            mm, ss = divmod(int(s["start"]), 60)
            out.append(f"\n[{mm:02d}:{ss:02d}] ")
            last_marker = s["start"]
        out.append(s["text"] + " ")
    return re.sub(r" +", " ", "".join(out)).strip()


# ---------------------------------------------------------------- LLM guards
def looks_loopy(md, repeat=4):
    """True if any identical line repeats `repeat` times in a row — a common
    LLM repetition-loop failure that ruins notes."""
    last, n = None, 0
    for ln in md.splitlines():
        s = ln.strip()
        if s and s == last:
            n += 1
            if n >= repeat:
                return True
        else:
            last, n = s, 1
    return False


def collapse_repeats(md, max_repeat=2):
    """Keep at most `max_repeat` consecutive identical lines."""
    out = []
    for ln in md.splitlines():
        s = ln.strip()
        if s and sum(1 for o in reversed(out[-max_repeat:]) if o.strip() == s) >= max_repeat:
            continue
        out.append(ln)
    return "\n".join(out)


def gen_part(base_prompt, out_json, system):
    """Generate one part with repetition-loop retry; returns cleaned markdown."""
    prompt = base_prompt
    note = ""
    for _ in range(3):
        note = zai_chat(prompt, system, out_json)
        if not looks_loopy(note):
            return collapse_repeats(note)
        log("  repetition loop detected in LLM output — regenerating this part ...")
        prompt = base_prompt + ("\nIMPORTANT: do NOT repeat the same line or bullet multiple "
                                "times. Every bullet must add new information from the "
                                "transcript. Vary the wording.")
    log("  repetition loop persisted; collapsing duplicate lines instead")
    return collapse_repeats(note, max_repeat=1)


# ---------------------------------------------------------------- prompts
STYLE_SPEC = {
    "study": "comprehensive study notes (~55 words of notes per minute of lecture): keep EVERY concept, "
             "definition, example and number, organised under clear subheadings",
    "detailed": "near-complete lecture notes (~75 words per minute of lecture): additionally preserve "
                "worked examples, demo steps, code that was discussed, and side remarks",
    "summary": "a concise summary (~25 words per minute of lecture): only the main points and takeaways",
}


def chunk_prompt(meta, chunk, style, lang, minutes):
    t0, t1 = chunk["segs"][0]["start"], chunk["segs"][-1]["end"]
    chap = " / ".join(chunk["chapters"]) if chunk["chapters"] else ""
    head = f"## [{fmt_hms(t0)} – {fmt_hms(t1)}] {chap}".rstrip()
    ctx = json.dumps({
        "video_title": meta.get("title"),
        "channel": meta.get("channel"),
        "time_range": f"{fmt_hms(t0)} – {fmt_hms(t1)}",
        "chapters_in_this_part": chunk["chapters"],
        "part_length_minutes": round(minutes),
    }, ensure_ascii=False)
    return (
        f"TRANSCRIPT PART — video metadata: {ctx}\n\n"
        f"TRANSCRIPT (markers like [12:34] show the position in the video):\n\n"
        f"{marked_text(chunk)}\n\n"
        "Take these {style} notes for this part of the lecture.\n"
        "Rules:\n"
        "1. Start your answer with EXACTLY this line (keep the timestamps):\n"
        f"   {head}\n"
        "2. Then organise the content with ### subheadings, short paragraphs and bullet points; "
        "bold the key terms (**term**).\n"
        "3. Keep useful [MM:SS] timestamps inline next to the points they belong to, so the reader "
        "can jump back in the video. Do NOT invent timestamps that are not in the transcript.\n"
        "4. Cover the whole part in order — do not skip content, do not add facts that are not in "
        "the transcript.\n"
        "5. If the lecturer mentions examples, numbers, code or resources, include them.\n"
        f"6. Write the notes in {lang}. Keep proper nouns, technical terms and code in their "
        "original language.\n"
        "7. Output pure Markdown only — no preamble, no closing remarks."
    ).replace("{style}", STYLE_SPEC[style])


def merge_prompt(meta, chunk_notes_list, lang, style):
    joined = "\n\n".join(chunk_notes_list)
    return (
        f"You are finishing a set of study notes for the video "
        f"\"{meta.get('title')}\" by {meta.get('channel') or 'unknown channel'} "
        f"({fmt_hms(meta.get('duration') or 0)} long).\n"
        "Below are the notes for each part of the lecture, with their time ranges.\n\n"
        f"{joined}\n\n"
        "Now write the OVERVIEW sections for the whole video, in the same language as these notes "
        f"({lang}). Produce exactly these three sections, each starting with its heading:\n\n"
        "## Overview\n"
        "A 2-3 sentence abstract of what this lecture covers and for whom, followed by a bullet "
        "list of the main topics IN ORDER, each bullet giving the time range where the topic starts "
        "(use the timestamps from the part headings, e.g. `[0:14:05]`).\n\n"
        "## Key Takeaways\n"
        "5-10 of the most important points of the whole lecture as bullets, each self-contained.\n\n"
        + (
            "## Review Questions\n"
            "10 study questions a learner should be able to answer after watching (no answers).\n\n"
            "## Glossary\n"
            "10-20 key terms from the lecture, one per line, as `**term** — one-line definition`.\n"
            if style in ("study", "detailed") else
            "Omit any review questions and glossary sections.\n"
        ) +
        "Output pure Markdown only."
    )


SYSTEM = ("You are an expert academic note-taker. You write precise, well-structured study notes "
          "from lecture transcripts: no filler, no opinions, no invented facts, "
          "no praise of the lecturer.")


# ---------------------------------------------------------------- engines
def detect_engine(preferred):
    """z-ai CLI available -> LLM calls run themselves; otherwise (Claude Code,
    other agents) the AGENT writes the notes following AGENT_PLAN.md."""
    import shutil
    if preferred != "auto":
        return preferred
    return "zai" if shutil.which("z-ai") else "agent"


def write_agent_chunks(wdir, chunks, style, lang):
    """Engine=agent: split the transcript into part files and write the plan
    the agent itself must follow to produce the notes."""
    notes_dir = os.path.join(wdir, "chunk_notes")
    os.makedirs(notes_dir, exist_ok=True)
    plan = []
    for i, ch in enumerate(chunks):
        t0, t1 = ch["segs"][0]["start"], ch["segs"][-1]["end"]
        tf = f"transcript_part_{i+1:02d}.md"
        plan.append({"part": i + 1, "start": t0, "end": t1,
                     "chapters": ch["chapters"], "transcript_file": tf})
        head = " / ".join(ch["chapters"]) if ch["chapters"] else ""
        with open(os.path.join(notes_dir, tf), "w", encoding="utf-8") as f:
            f.write(f"<!-- transcript part {i+1} of {len(chunks)}: {fmt_hms(t0)} – {fmt_hms(t1)}"
                    + (f" — chapters: {head}" if head else "") + " -->\n\n"
                    + marked_text(ch) + "\n")
    with open(os.path.join(notes_dir, "plan.json"), "w", encoding="utf-8") as f:
        json.dump({"parts": plan, "style": style, "lang": lang}, f, ensure_ascii=False, indent=1)

    steps = "\n".join(
        f"  {p['part']}. Read `{p['transcript_file']}` -> write your notes to "
        f"`part_{p['part']:02d}.md`" for p in plan)
    rq_note = ("## Review Questions — 10 study questions, no answers\n"
               "## Glossary — 10-20 lines of `**term** — one-line definition`\n"
               if style in ("study", "detailed") else
               "(skip Review Questions and Glossary for --style summary)\n")
    plan_md = (
        "# AGENT PLAN — write the notes yourself ("
        + str(len(plan)) + (" parts" if len(plan) > 1 else "part") + ")\n\n"
        "This skill is running with engine=agent (no `z-ai` CLI here), so the agent "
        "writes the notes. Work through the parts strictly ONE AT A TIME — each part "
        "file keeps your context small and the notes detailed:\n\n"
        + steps + "\n\n"
        "For every part file:\n"
        "1. First line of your notes file: `## [HH:MM:SS – HH:MM:SS] chapter names` "
        "(copy the time range from the part's comment header).\n"
        "2. Then ### subheadings, short paragraphs, bullet points, **bold key "
        "terms**, inline [MM:SS] timestamps taken from the transcript markers.\n"
        "3. Coverage: " + STYLE_SPEC[style] + ". Do not invent facts; include "
        "examples, numbers and resources the lecturer mentions.\n"
        "4. Write the notes in " + lang + "; keep technical terms and code in "
        "their original language.\n\n"
        "After all parts, write `overview.md` in the same directory, with exactly "
        "these sections (same language):\n"
        "## Overview — 2-3 sentence abstract + bullet list of the main topics in "
        "order with their [MM:SS] start times\n"
        "## Key Takeaways — 5-10 self-contained bullets\n"
        + rq_note +
        "Do NOT write notes.md yourself. When all files exist, run:\n"
        f"  python3 {os.path.abspath(__file__)} --dir {os.path.abspath(wdir)} --assemble\n"
    )
    with open(os.path.join(notes_dir, "AGENT_PLAN.md"), "w", encoding="utf-8") as f:
        f.write(plan_md)
    log(f"engine=agent: {len(plan)} transcript part file(s) written to {notes_dir}")
    log(f"NEXT STEP -> follow {os.path.join(notes_dir, 'AGENT_PLAN.md')} "
        "(write part_NN.md + overview.md), then run --assemble")


def load_agent_notes(wdir):
    """--assemble: read the part_NN.md + overview.md the agent wrote."""
    notes_dir = os.path.join(wdir, "chunk_notes")
    if not os.path.isdir(notes_dir):
        die(f"{notes_dir} not found — run `make_notes.py --dir {wdir} --engine agent` first "
            "(it writes the transcript part files + AGENT_PLAN.md)")
    plan = {}
    pj = os.path.join(notes_dir, "plan.json")
    if os.path.isfile(pj):
        for p in json.load(open(pj, encoding="utf-8")).get("parts", []):
            plan[int(p.get("part", 0))] = p
    found = []
    for f in os.listdir(notes_dir):
        m = re.fullmatch(r"part_(\d+)\.md", f)
        if m:
            found.append((int(m.group(1)), os.path.join(notes_dir, f)))
    parts = []
    for idx, path in sorted(found):
        text = open(path, encoding="utf-8").read().strip()
        p = plan.get(idx)
        if p and not text.startswith("## "):  # agent forgot the time-range heading
            head = " / ".join(p["chapters"]) if p["chapters"] else ""
            text = (f"## [{fmt_hms(p['start'])} – {fmt_hms(p['end'])}] {head}").rstrip() \
                + "\n\n" + text
        parts.append(collapse_repeats(text))
    if not parts:
        die(f"no part_NN.md files in {notes_dir} — write them first (see AGENT_PLAN.md)")
    ov_path = os.path.join(notes_dir, "overview.md")
    if not os.path.isfile(ov_path):
        die(f"{ov_path} not found — write it (see AGENT_PLAN.md), then rerun --assemble")
    overview = collapse_repeats(open(ov_path, encoding="utf-8").read())
    return overview, parts


def assemble_notes(meta, segs, overview, parts, wdir):
    """Build the final notes.md from overview text + per-part notes."""
    def section(md, name):
        m = re.search(rf"^##\s+{name}\s*$([\s\S]*?)(?=^##\s|\Z)", md, re.M)
        return m.group(1).strip() if m else ""

    dur = meta.get("duration") or int(segs[-1]["end"])
    url = meta.get("video_url") or ""
    date = (meta.get("upload_date") or "").strip()
    date = f"{date[:4]}-{date[4:6]}-{date[6:8]}" if len(date) == 8 else (date or "n/a")
    header = (
        f"# {meta.get('title', 'Video')} — Study Notes\n\n"
        f"*{meta.get('channel') or 'unknown channel'} • duration {fmt_hms(dur)} • {date}"
        + (f" • {url}*" if url else "*") + "\n"
    )
    # order: overview + takeaways first, detailed parts, appendix last
    ov = section(overview, "Overview")
    kt = section(overview, "Key Takeaways")
    rq = section(overview, "Review Questions")
    gl = section(overview, "Glossary")
    body = header + "\n"
    if ov:
        body += f"## Overview\n\n{ov}\n\n"
    if kt:
        body += f"## Key Takeaways\n\n{kt}\n\n---\n\n"
    body += "\n\n---\n\n".join(parts)
    if rq:
        body += f"\n\n---\n\n## Review Questions\n\n{rq}\n"
    if gl:
        body += f"\n\n## Glossary\n\n{gl}\n"
    with open(os.path.join(wdir, "notes.md"), "w", encoding="utf-8") as f:
        f.write(body.rstrip() + "\n")
    words = len(re.findall(r"\S+", body))
    log(f"done: notes.md written ({words} words, {len(parts)} parts). "
        f"Next: notes_to_docx.py --dir {wdir}")


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dir", required=True, help="work directory from fetch_transcript.py")
    ap.add_argument("--lang", default="English", help="output language of the notes (default: English)")
    ap.add_argument("--style", default="study", choices=list(STYLE_SPEC),
                    help="study (default) | detailed | summary")
    ap.add_argument("--engine", default="auto", choices=["auto", "zai", "agent"],
                    help="auto (default: z-ai CLI if present, else agent) | zai | agent")
    ap.add_argument("--assemble", action="store_true",
                    help="build notes.md from chunk_notes/part_NN.md + overview.md "
                         "(used after the agent wrote them with --engine agent)")
    ap.add_argument("--dry-run", action="store_true", help="only print the chunk plan")
    args = ap.parse_args()

    wdir = args.dir
    try:
        meta = json.load(open(os.path.join(wdir, "meta.json"), encoding="utf-8"))
        segs = json.load(open(os.path.join(wdir, "transcript_segments.json"), encoding="utf-8"))
    except FileNotFoundError as e:
        die(f"{e} — run fetch_transcript.py first (it must write meta.json and "
            "transcript_segments.json into this directory)")
    if not segs:
        die("transcript_segments.json is empty")

    if args.assemble:
        overview, parts = load_agent_notes(wdir)
        assemble_notes(meta, segs, overview, parts, wdir)
        return

    chapters = meta.get("chapters") or []
    chunks = build_chunks(segs, chapters)
    total_chars = sum(len(s["text"]) for s in segs)
    plan = [f"  part {i+1}: [{fmt_hms(c['segs'][0]['start'])} – {fmt_hms(c['segs'][-1]['end'])}] "
            f"~{sum(len(s['text']) for s in c['segs'])//1000}k chars"
            + (f"  chapters: {' / '.join(c['chapters'])}" if c['chapters'] else "")
            for i, c in enumerate(chunks)]
    log(f"transcript: {len(segs)} segments, {total_chars//1000}k chars, "
        f"{len(chunks)} part(s), video {fmt_hms(meta.get('duration') or 0)}")
    print("\n".join(plan))
    if args.dry_run:
        return

    engine = detect_engine(args.engine)
    notes_dir = os.path.join(wdir, "chunk_notes")
    os.makedirs(notes_dir, exist_ok=True)

    if engine == "agent":
        write_agent_chunks(wdir, chunks, args.style, args.lang)
        return

    parts = []
    for i, ch in enumerate(chunks):
        minutes = max((ch["segs"][-1]["end"] - ch["segs"][0]["start"]) / 60, 1)
        log(f"writing notes for part {i+1}/{len(chunks)} "
            f"[{fmt_hms(ch['segs'][0]['start'])} – {fmt_hms(ch['segs'][-1]['end'])}] ...")
        prompt = chunk_prompt(meta, ch, args.style, args.lang, minutes)
        if len(prompt) > 90000:
            die(f"internal error: chunk {i+1} prompt too long ({len(prompt)} chars)")
        note = gen_part(prompt, os.path.join(notes_dir, f"part_{i+1:02d}.json"), SYSTEM)
        with open(os.path.join(notes_dir, f"part_{i+1:02d}.md"), "w", encoding="utf-8") as f:
            f.write(note + "\n")
        parts.append(note)

    log("writing overview, key takeaways and appendix ...")
    merge_input = parts
    if sum(len(p) for p in parts) > 80000:  # very long video: trim each part for the merge call
        merge_input = [re.sub(r"\s+", " ", p)[:1500].rsplit(" ", 1)[0] + " …" for p in parts]
    overview = zai_chat(merge_prompt(meta, merge_input, args.lang, args.style), SYSTEM,
                        os.path.join(notes_dir, "overview.json"))
    overview = collapse_repeats(overview)
    with open(os.path.join(notes_dir, "overview.md"), "w", encoding="utf-8") as f:
        f.write(overview + "\n")

    assemble_notes(meta, segs, overview, parts, wdir)


if __name__ == "__main__":
    main()
