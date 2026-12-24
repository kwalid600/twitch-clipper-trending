# Twitch Clipper Pro — trending streamers and games

Several times a day (asked every hour; GitHub really starts it 3 to 5 times a day), the **Collect** job (`.github/workflows/collect.yml`) asks Twitch which streams are live in English, French, Arabic, Spanish, German, Portuguese and Italian, and keeps running totals for the day. Each day is saved as `day-YYYY-MM-DD.json` (15 days kept).

The app reads one file:

    https://github.com/kwalid600/twitch-clipper-trending/releases/download/data/trending.json

For each listed streamer: language, niche (from the Twitch category), average viewers while live over the last 7 days, peak, hours live, growth compared with the 7 days before (after 8 days of history), and whether they are live now.

For games, per language: the most watched games of the week (60) and the fastest growing (30), with average viewers, channels, growth and cover pictures. A game is listed from 50 average viewers.

**Status (24 Dec 2026):** the job runs but has no data yet, because the Twitch keys are not set. The app's Trending page shows "Coming soon" until then.

## Keys

- Repository variable `TWITCH_CLIENT_ID`
- Repository secret `TWITCH_CLIENT_SECRET`

Until both are set, the job only prints a warning.

## Tests

    python -m unittest test_collect
