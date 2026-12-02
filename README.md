# Claude Podcast

Personal podcast episodes: Claude writes the scripts, GitHub Actions turns them into audio with Google's Gemini voices.

## How it works

1. Claude adds scripts to `episodes/<slug>.txt` and pushes. Several can be queued at once (a whole series, say).
2. The **Render episodes** workflow sends them to Gemini TTS, oldest first, and saves `audio/<slug>.mp3`.
3. It also rebuilds `feed.xml`, served by GitHub Pages at https://poketjjax11.github.io/claude-podcast/feed.xml, so new episodes show up in Podcast Addict. Slugs starting with `test-` stay out of the feed.
4. `queue.md` shows what's rendered, what's waiting, and what the last run did.

## Free-tier limits

Gemini's free tier allows about 3 requests a minute and 10 a day for the TTS model. A 12-minute episode takes 2 requests, so roughly five episodes a day.

- Requests are spaced out to stay under the per-minute limit.
- When the daily limit runs out, the run stops cleanly and the queue continues after the reset (midnight Pacific). The workflow runs on a schedule (four times a day), so nothing needs to be re-triggered.
- Finished pieces of a long episode are cached between runs, so an episode too long for one day is completed the next day instead of starting over.
- A real failure writes `audio/<slug>.error.txt` and that episode is skipped until the note is deleted.

Episodes that already have an MP3 are skipped. To re-render one, delete its MP3, or run the workflow manually from the Actions tab with the slug.

Note: GitHub pauses scheduled workflows in repositories with no activity for 60 days. If that happens, pushing anything (or re-enabling the workflow in the Actions tab) turns it back on.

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
