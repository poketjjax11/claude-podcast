# Claude Podcast

Personal podcast episodes: Claude writes the scripts, GitHub Actions turns them into audio with Google's Gemini voices.

## How it works

1. Claude adds a script to `episodes/<slug>.txt` and pushes.
2. The **Render episodes** workflow sends it to Gemini TTS and saves `audio/<slug>.mp3`.
3. If something fails, the workflow saves `audio/<slug>.error.txt` with the reason instead.

The workflow also rebuilds `feed.xml`, served by GitHub Pages at https://poketjjax11.github.io/claude-podcast/feed.xml (episodes whose slug starts with `test-` are left out).

Episodes that already have an MP3 are skipped. To re-render one, delete its MP3, or run the workflow manually from the Actions tab with the slug.

## Setup (one time)

Add a repository secret named `GEMINI_API_KEY` (Settings → Secrets and variables → Actions → New repository secret) containing a free API key from Google AI Studio.

## Script format

```
# title: Episode title
# host: Veda
# guest: Rami
Host [curious]: A line for the host. <short pause> Tags like <laugh> stay inline.
Guest [dry, deadpan]: A line for the guest. |Mm-hmm.| marks a quick reaction from the other speaker.
```

The bracketed style is a delivery direction and is never spoken.
