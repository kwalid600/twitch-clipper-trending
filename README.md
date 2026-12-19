# Twitch Clipper Pro — trending streamers

Every hour, the **Collect** job (`.github/workflows/collect.yml`) asks Twitch which streams are live in English, French, Spanish, German, Portuguese and Italian, and keeps running totals for the day. Each day is saved as `day-YYYY-MM-DD.json` (15 days kept).

The app reads one file:

    https://github.com/kwalid600/twitch-clipper-trending/releases/download/data/trending.json

For each listed streamer: language, niche (from the Twitch category), average viewers while live over the last 7 days, peak, hours live, growth compared with the 7 days before (after 8 days of history), and whether they are live now.

## Keys

- Repository variable `TWITCH_CLIENT_ID`
- Repository secret `TWITCH_CLIENT_SECRET`

Until both are set, the job only prints a warning.

## Tests

    python -m unittest test_collect
