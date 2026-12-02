"""Render queued podcast scripts in episodes/ to MP3s in audio/ using Gemini TTS.

Script format (episodes/<slug>.txt):
    # title: Fact Check: Does Mars Have Water Underground?
    # description: One or two sentences for the podcast app (optional)
    # host: Veda          (optional, Gemini voice for Host)
    # guest: Rami         (optional, Gemini voice for Guest)
    Host [curious, building suspense]: Okay. Which brings us to <short pause> the famous lake.
    Guest [warm, storytelling]: The famous lake. ... |Mm-hmm.| ...

Queue behaviour:
- Every episode without audio/<slug>.mp3 (and without an error note) is queued,
  oldest first by the time its script was added to the repo.
- Free-tier limits are respected: requests are spaced out (RPM), and when the
  daily quota (RPD) runs out the run stops cleanly and the queue resumes on the
  next scheduled run. Finished chunks are cached (.render-cache/, kept between
  runs by actions/cache) so a long episode can be completed across days.
- Real failures write audio/<slug>.error.txt; that episode is skipped until the
  note is deleted (or the slug is passed as an argument to force a re-render).
- queue.md is rewritten after each run with what's rendered, waiting, and why.
"""
import io, os, re, sys, json, time, wave, hashlib, subprocess, tempfile, datetime, traceback
from pathlib import Path

MODEL = os.environ.get("TTS_MODEL", "gemini-3.8-flash-tts")
DEFAULT_VOICES = {"Host": "Veda", "Guest": "Rami"}
CHUNK_WORDS = int(os.environ.get("CHUNK_WORDS", "1300"))   # ~8 min of audio per request, under the ~11 min output cap
MIN_GAP = float(os.environ.get("MIN_GAP_SECONDS", "21"))   # free tier allows 3 requests per minute
ROOT = Path(__file__).parent
EPISODES, AUDIO, CACHE = ROOT / "episodes", ROOT / "audio", ROOT / ".render-cache"
API = "https://generativelanguage.googleapis.com/v1beta"
TURN = re.compile(r"^(Host|Guest)\s*(?:\[([^\]]*)\])?\s*:\s*(.+)$", re.I)
_last_request = [0.0]
STATS = {"requests": 0, "cached_chunks": 0}


class QuotaPause(Exception):
    """The API's quota is used up for now; stop and resume on a later run."""


def parse(path):
    meta, turns = {}, []
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            if ":" in line:
                k, v = line[1:].split(":", 1)
                meta[k.strip().lower()] = v.strip()
            continue
        m = TURN.match(line)
        if not m:
            raise ValueError(f"line {n} is not 'Host [style]: text' or 'Guest [style]: text': {line[:80]}")
        turns.append((m.group(1).capitalize(), (m.group(2) or "").strip(), m.group(3).strip()))
    if not turns:
        raise ValueError("no Host/Guest lines found")
    return meta, turns


def chunks(turns):
    out, cur, words = [], [], 0
    for t in turns:
        w = len(t[2].split())
        if cur and words + w > CHUNK_WORDS:
            out.append(cur); cur, words = [], 0
        cur.append(t); words += w
    if cur:
        out.append(cur)
    return out


def to_wav_bytes(data, mime):
    if data[:4] == b"RIFF":
        return data
    rate = int(re.search(r"rate=(\d+)", mime or "").group(1)) if "rate=" in (mime or "") else 24000
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(data)
    return buf.getvalue()


def list_voices(key):
    try:
        import requests
        r = requests.get(f"{API}/voices", params={"key": key}, timeout=30)
        return r.text[:4000]
    except Exception as e:
        return f"(could not list voices: {e})"


def resolve_voices(key, wanted):
    """Map display names like 'Veda' to Gemini voice ids using the voice list."""
    import requests
    found, token = {}, None
    for _ in range(30):
        params = {"key": key, "pageSize": 500}
        if token:
            params["pageToken"] = token
        r = requests.get(f"{API}/voices", params=params, timeout=60)
        r.raise_for_status()
        j = r.json()
        for v in j.get("voices", []):
            for k in (v.get("id", ""), v.get("display_name", ""), v.get("displayName", "")):
                if k:
                    found.setdefault(k.lower(), v.get("id"))
        token = j.get("next_page_token") or j.get("nextPageToken")
        if not token:
            break
    out = {}
    for spk, name in wanted.items():
        vid = found.get(name.lower())
        if not vid:
            raise ValueError(f"voice '{name}' not found in Gemini voice list ({len(found)} names checked)")
        out[spk] = vid
    return out


def find_audio(obj):
    """Return the base64 data of the last audio block in an interactions response."""
    hits = []
    def walk(o):
        if isinstance(o, dict):
            if o.get("type") == "audio" and isinstance(o.get("data"), str):
                hits.append(o["data"])
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(obj)
    return hits[-1] if hits else None


def is_daily_quota(text):
    t = text.lower().replace("_", "").replace(" ", "")
    return any(s in t for s in ("perday", "requestsperday", "rpd", "freetierrequests"))


def synth(key, chunk, voice_ids):
    import base64, requests
    body = {
        "model": MODEL,
        "input": [{"type": "user_input", "content": [
            {"type": "text", "text": text,
             "annotations": [dict({"type": "speech_metadata", "speaker": spk}, **({"style": style} if style else {}))]}
            for spk, style, text in chunk]}],
        "response_format": {"type": "audio"},
        "generation_config": {"speech_config": {"speakers": [
            {"speaker": s, "voice": v} for s, v in voice_ids.items()]}},
    }
    delay, rate_limited = 20, 0
    for attempt in range(6):
        wait = MIN_GAP - (time.time() - _last_request[0])
        if wait > 0:
            time.sleep(wait)
        _last_request[0] = time.time()
        STATS["requests"] += 1
        r = requests.post(f"{API}/interactions", json=body, timeout=600,
                          headers={"x-goog-api-key": key, "Content-Type": "application/json"})
        if r.status_code == 200:
            data = find_audio(r.json())
            if data:
                return to_wav_bytes(base64.b64decode(data), "audio/wav")
            err = f"no audio in response: {r.text[:1500]}"
        elif r.status_code == 429:
            if is_daily_quota(r.text):
                raise QuotaPause(f"daily quota reached: {r.text[:400]}")
            rate_limited += 1
            if rate_limited >= 4:
                raise QuotaPause(f"still rate limited after retries: {r.text[:400]}")
            print("  per-minute limit hit, waiting 65s", flush=True)
            time.sleep(65)
            continue
        else:
            err = f"HTTP {r.status_code}: {r.text[:3000]}"
        transient = r.status_code in (500, 502, 503, 504) or r.status_code == 200
        if not transient or attempt == 5:
            raise RuntimeError(err)
        print(f"  transient error, retrying in {delay}s: {err[:200]}", flush=True)
        time.sleep(delay); delay = min(delay * 2, 120)
    raise RuntimeError("gave up after repeated errors")


def chunk_key(chunk, voice_ids):
    return hashlib.sha256(json.dumps([MODEL, voice_ids, chunk]).encode()).hexdigest()[:24]


def render(path, key):
    slug = path.stem
    meta, turns = parse(path)
    voices = {"Host": meta.get("host", DEFAULT_VOICES["Host"]), "Guest": meta.get("guest", DEFAULT_VOICES["Guest"])}
    groups = chunks(turns)
    print(f"{slug}: {len(turns)} turns, {sum(len(t[2].split()) for t in turns)} words, {len(groups)} request(s), voices {voices}", flush=True)
    voice_ids = resolve_voices(key, voices)
    CACHE.mkdir(exist_ok=True)
    parts = []
    for i, g in enumerate(groups, 1):
        cached = CACHE / f"{chunk_key(g, voice_ids)}.wav"
        if cached.exists():
            STATS["cached_chunks"] += 1
            print(f"  part {i}/{len(groups)} from cache", flush=True)
        else:
            cached.write_bytes(synth(key, g, voice_ids))
            print(f"  part {i}/{len(groups)} done", flush=True)
        parts.append(cached)
    with tempfile.TemporaryDirectory() as td:
        lst = Path(td) / "list.txt"
        lst.write_text("".join(f"file '{p.resolve()}'\n" for p in parts))
        out = AUDIO / f"{slug}.mp3"
        title = meta.get("title", slug.replace("-", " ").title())
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                        "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-ar", "44100", "-ac", "1", "-b:a", "96k",
                        "-metadata", f"title={title}", "-metadata", "artist=Claude Podcast",
                        "-metadata", "album=Claude Podcast", "-metadata", f"date={datetime.date.today().isoformat()}",
                        str(out)], check=True)
    dur = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(out)],
                         capture_output=True, text=True).stdout.strip()
    print(f"  wrote {out.name} ({float(dur)/60:.1f} min)", flush=True)
    (AUDIO / f"{slug}.json").write_text(json.dumps({
        "rendered": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "seconds": round(float(dur), 1)}, indent=2))
    for p in parts:
        p.unlink(missing_ok=True)
    (AUDIO / f"{slug}.error.txt").unlink(missing_ok=True)


def queued_at(path):
    """When the script was first added to the repo (falls back to file time)."""
    try:
        out = subprocess.run(["git", "log", "--diff-filter=A", "--format=%ct", "--", str(path.relative_to(ROOT))],
                             cwd=ROOT, capture_output=True, text=True, timeout=30).stdout.split()
        if out:
            return int(out[-1])
    except Exception:
        pass
    return int(path.stat().st_mtime)


def write_status(note):
    eps = sorted(EPISODES.glob("*.txt"), key=queued_at)
    done = [p for p in eps if (AUDIO / f"{p.stem}.mp3").exists()]
    errs = [p for p in eps if (AUDIO / f"{p.stem}.error.txt").exists()]
    waiting = [p for p in eps if p not in done and p not in errs]
    def title(p):
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.lower().startswith("# title:"):
                return line.split(":", 1)[1].strip()
        return p.stem
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = ["# Render queue", "", f"Last run: {now}. {note}", "",
             f"## Waiting ({len(waiting)})", *([f"- {title(p)} (`{p.stem}`)" for p in waiting] or ["- nothing queued"]), ""]
    if errs:
        lines += [f"## Needs a fix ({len(errs)})", *[f"- {title(p)} (`{p.stem}`), see audio/{p.stem}.error.txt" for p in errs], ""]
    lines += [f"## Rendered ({len(done)})", *[f"- {title(p)} (`{p.stem}`)" for p in reversed(done)], ""]
    (ROOT / "queue.md").write_text("\n".join(lines), encoding="utf-8")


def main():
    key = os.environ.get("GEMINI_API_KEY")
    AUDIO.mkdir(exist_ok=True)
    if "--status-only" in sys.argv:
        note_file = ROOT / ".run-note"
        write_status(note_file.read_text(encoding="utf-8") if note_file.exists() else "Nothing was waiting.")
        return
    forced = {a.strip() for a in sys.argv[1:] if a.strip() and not a.startswith("--")}
    todo = sorted((p for p in EPISODES.glob("*.txt")
                   if p.stem in forced or (not (AUDIO / f"{p.stem}.mp3").exists()
                                           and not (AUDIO / f"{p.stem}.error.txt").exists())),
                  key=lambda p: (p.stem not in forced, queued_at(p)))
    if not todo:
        print("nothing to render")
        if "--status-if-idle" in sys.argv:
            write_status("Nothing was waiting.")
        return
    if not key:
        write_status("Paused: the GEMINI_API_KEY secret is missing (Settings > Secrets and variables > Actions).")
        sys.exit(1)
    failed, rendered, note = False, [], ""
    for p in todo:
        try:
            render(p, key)
            rendered.append(p.stem)
        except QuotaPause as e:
            print(f"Pausing: {e}", flush=True)
            note = ("Paused for Gemini's daily limit; the rest resumes after the quota resets "
                    "(midnight Pacific) on the next scheduled run.")
            break
        except Exception:
            failed = True
            tb = traceback.format_exc()
            print(tb, flush=True)
            msg = tb[-6000:]
            if "voice" in tb.lower() and "not found" in tb.lower():
                msg += "\n\nAvailable voices (first part of list):\n" + list_voices(key)
            (AUDIO / f"{p.stem}.error.txt").write_text(msg)
    summary = (f"Rendered {len(rendered)} episode(s) using {STATS['requests']} request(s)"
               + (f" and {STATS['cached_chunks']} cached part(s)" if STATS["cached_chunks"] else "") + ".")
    full = f"{summary} {note}".strip()
    (ROOT / ".run-note").write_text(full, encoding="utf-8")
    write_status(full)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
