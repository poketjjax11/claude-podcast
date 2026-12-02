"""Build feed.xml (podcast RSS) from episodes/*.txt and audio/*.mp3.

Served by GitHub Pages at https://poketjjax11.github.io/claude-podcast/feed.xml.
Episode metadata comes from the script header (# title:, # description:) and
from audio/<slug>.json, which render.py writes when it renders an episode.
Slugs starting with "test-" are left out of the feed.
"""
import json, subprocess, datetime, email.utils
from pathlib import Path
from xml.sax.saxutils import escape

BASE = "https://poketjjax11.github.io/claude-podcast"
ROOT = Path(__file__).parent
SHOW = {
    "title": "Claude Podcast",
    "author": "Claude for Jackson",
    "description": "Personal episodes on science, history, and claims worth checking, researched and written by Claude, voiced by Gemini.",
}


def header(path):
    meta = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("#") and ":" in line:
            k, v = line[1:].split(":", 1)
            meta[k.strip().lower()] = v.strip()
    return meta


def probe_seconds(mp3):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(mp3)],
                         capture_output=True, text=True).stdout.strip()
    return float(out or 0)


def main():
    items = []
    for mp3 in (ROOT / "audio").glob("*.mp3"):
        slug = mp3.stem
        if slug.startswith("test-"):
            continue
        script = ROOT / "episodes" / f"{slug}.txt"
        meta = header(script) if script.exists() else {}
        info_path = ROOT / "audio" / f"{slug}.json"
        info = json.loads(info_path.read_text()) if info_path.exists() else {}
        if not info:
            info = {"rendered": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                    "seconds": probe_seconds(mp3)}
            info_path.write_text(json.dumps(info, indent=2))
        when = datetime.datetime.fromisoformat(info["rendered"])
        secs = int(round(info.get("seconds") or probe_seconds(mp3)))
        items.append((when, slug, meta, secs, mp3.stat().st_size))
    items.sort(reverse=True)

    def tag(name, value):
        return f"<{name}>{escape(str(value))}</{name}>"

    rows = []
    for when, slug, meta, secs, size in items:
        title = meta.get("title", slug.replace("-", " ").title())
        desc = meta.get("description", title)
        rows.append("\n".join([
            "    <item>",
            "      " + tag("title", title),
            "      " + tag("description", desc),
            "      " + tag("itunes:summary", desc),
            f'      <enclosure url="{BASE}/audio/{slug}.mp3" length="{size}" type="audio/mpeg"/>',
            f'      <guid isPermaLink="false">claude-podcast-{escape(slug)}</guid>',
            "      " + tag("pubDate", email.utils.format_datetime(when)),
            "      " + tag("itunes:duration", f"{secs // 3600:d}:{secs % 3600 // 60:02d}:{secs % 60:02d}"),
            "      <itunes:explicit>false</itunes:explicit>",
            "    </item>"]))

    now = email.utils.format_datetime(datetime.datetime.now(datetime.timezone.utc))
    feed = "\n".join([
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" xmlns:atom="http://www.w3.org/2005/Atom">',
        "  <channel>",
        "    " + tag("title", SHOW["title"]),
        "    " + tag("link", BASE + "/"),
        f'    <atom:link href="{BASE}/feed.xml" rel="self" type="application/rss+xml"/>',
        "    " + tag("description", SHOW["description"]),
        "    " + tag("itunes:summary", SHOW["description"]),
        "    " + tag("itunes:author", SHOW["author"]),
        "    <language>en-us</language>",
        f'    <itunes:image href="{BASE}/cover.png"/>',
        f"    <image><url>{BASE}/cover.png</url>{tag('title', SHOW['title'])}<link>{BASE}/</link></image>",
        '    <itunes:category text="Science"/>',
        "    <itunes:explicit>false</itunes:explicit>",
        "    <itunes:block>Yes</itunes:block>",
        "    " + tag("lastBuildDate", now),
        *rows,
        "  </channel>",
        "</rss>",
        ""])
    (ROOT / "feed.xml").write_text(feed, encoding="utf-8")
    print(f"feed.xml: {len(rows)} episode(s)")


if __name__ == "__main__":
    main()
