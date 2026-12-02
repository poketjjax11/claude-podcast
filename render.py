"""Render podcast scripts in episodes/ to MP3s in audio/ using Gemini TTS.

Script format (episodes/<slug>.txt):
    # title: Fact Check: Does Mars Have Water Underground?
    # host: Veda          (optional, Gemini voice for Host)
    # guest: Rami         (optional, Gemini voice for Guest)
    Host [curious, building suspense]: Okay. Which brings us to <short pause> the famous lake.
    Guest [warm, storytelling]: The famous lake. ... |Mm-hmm.| ...

- Speaker is Host or Guest. The [style] is optional and is sent as the turn's
  delivery direction, never spoken. Inline <laugh>, <sigh>, <short pause> and
  |interjections| stay in the text.
- Renders every episode that has no audio/<slug>.mp3 yet, plus any slugs passed
  as arguments (forced re-render).
- On failure, writes audio/<slug>.error.txt so the error is visible in the repo.
"""
import io, os, re, sys, time, wave, subprocess, tempfile, datetime, traceback
from pathlib import Path

MODEL = os.environ.get("TTS_MODEL", "gemini-3.8-flash-tts")
DEFAULT_VOICES = {"Host": "Veda", "Guest": "Rami"}
CHUNK_WORDS = 650          # ~4-5 min of audio per request; well under the output limit
ROOT = Path(__file__).parent
EPISODES, AUDIO = ROOT / "episodes", ROOT / "audio"
TURN = re.compile(r"^(Host|Guest)\s*(?:\[([^\]]*)\])?\s*:\s*(.+)$", re.I)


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


def speech_config(types, voices, mode):
    def vc(name):
        if mode == "prebuilt":
            return types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=name))
        return types.VoiceConfig(voice=name)
    return types.SpeechConfig(multi_speaker_voice_config=types.MultiSpeakerVoiceConfig(
        speaker_voice_configs=[types.SpeakerVoiceConfig(speaker=s, voice_config=vc(v)) for s, v in voices.items()]))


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
        r = requests.get("https://generativelanguage.googleapis.com/v1beta/voices", params={"key": key}, timeout=30)
        return r.text[:4000]
    except Exception as e:
        return f"(could not list voices: {e})"


def synth(client, types, chunk, voices, mode):
    parts = [types.Part(text=text, speech_metadata=types.SpeechMetadata(speaker=spk, style=style or None))
             for spk, style, text in chunk]
    cfg = types.GenerateContentConfig(response_modalities=["AUDIO"], speech_config=speech_config(types, voices, mode))
    delay = 20
    for attempt in range(6):
        try:
            resp = client.models.generate_content(model=MODEL, contents=[types.Content(role="user", parts=parts)], config=cfg)
            audio = [p.inline_data for c in (resp.candidates or []) for p in (c.content.parts if c.content else [])
                     if getattr(p, "inline_data", None) and p.inline_data.data]
            if not audio:
                raise RuntimeError(f"no audio in response: {str(resp)[:800]}")
            return [to_wav_bytes(a.data, a.mime_type) for a in audio]
        except Exception as e:
            msg = str(e)
            transient = any(s in msg for s in ("429", "RESOURCE_EXHAUSTED", "500", "503", "UNAVAILABLE", "DEADLINE"))
            if not transient or attempt == 5:
                raise
            print(f"  transient error, retrying in {delay}s: {msg[:200]}", flush=True)
            time.sleep(delay); delay = min(delay * 2, 120)


def render(path, client, types, key):
    slug = path.stem
    meta, turns = parse(path)
    voices = {"Host": meta.get("host", DEFAULT_VOICES["Host"]), "Guest": meta.get("guest", DEFAULT_VOICES["Guest"])}
    groups = chunks(turns)
    print(f"{slug}: {len(turns)} turns, {sum(len(t[2].split()) for t in turns)} words, {len(groups)} request(s), voices {voices}", flush=True)
    wavs, mode = [], "prebuilt"
    for i, g in enumerate(groups, 1):
        try:
            wavs += synth(client, types, g, voices, mode)
        except Exception as e:
            if i == 1 and mode == "prebuilt" and "voice" in str(e).lower():
                print("  retrying with voice IDs instead of prebuilt names", flush=True)
                mode = "voice"
                wavs += synth(client, types, g, voices, mode)
            else:
                raise
        print(f"  part {i}/{len(groups)} done", flush=True)
    with tempfile.TemporaryDirectory() as td:
        lst = Path(td) / "list.txt"
        files = []
        for i, w in enumerate(wavs):
            f = Path(td) / f"p{i:03d}.wav"; f.write_bytes(w); files.append(f)
        lst.write_text("".join(f"file '{f}'\n" for f in files))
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
    err = AUDIO / f"{slug}.error.txt"
    if err.exists():
        err.unlink()


def main():
    key = os.environ.get("GEMINI_API_KEY")
    AUDIO.mkdir(exist_ok=True)
    forced = {a.strip() for a in sys.argv[1:] if a.strip()}
    todo = [p for p in sorted(EPISODES.glob("*.txt"))
            if p.stem in forced or not (AUDIO / f"{p.stem}.mp3").exists()]
    if not todo:
        print("nothing to render"); return
    if not key:
        for p in todo:
            (AUDIO / f"{p.stem}.error.txt").write_text("GEMINI_API_KEY secret is missing. Add it under Settings > Secrets and variables > Actions.\n")
        sys.exit(1)
    from google import genai
    from google.genai import types
    client = genai.Client(api_key=key)
    failed = False
    for p in todo:
        try:
            render(p, client, types, key)
        except Exception:
            failed = True
            tb = traceback.format_exc()
            print(tb, flush=True)
            note = tb[-6000:]
            if "voice" in tb.lower():
                note += "\n\nAvailable voices (first part of list):\n" + list_voices(key)
            (AUDIO / f"{p.stem}.error.txt").write_text(note)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
