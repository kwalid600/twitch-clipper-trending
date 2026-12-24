"""Trending streamers and games for Twitch Clipper Pro.

Runs every hour on GitHub Actions (see .github/workflows/collect.yml):
  1. asks Twitch which streams are live in each language (the biggest first),
  2. adds them to today's running totals (state/acc.json, kept between runs as a release asset),
  3. when the UTC day changes, turns yesterday's totals into day-YYYY-MM-DD.json (a release asset too),
  4. writes trending.json for the app (published as a release asset at a fixed address).

Only the Python standard library is used. Exit code 3 means the Twitch keys are not set yet.
"""
import argparse
import datetime as dt
import glob
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

LANGS = ["en", "fr", "ar", "es", "de", "pt", "it"]
PAGES = 10            # 100 streams a page: the 1000 biggest live streams of each language
PAGES_FOR = {"en": 30}  # English is so big that its 1000th stream still has 60 viewers
KEEP_DAYS = 15        # history kept in the repo: this week and the week before
TOP_BY_VIEWERS = 200  # per language, the most watched of the week
TOP_BY_GROWTH = 200   # per language, the fastest growing of the week
MIN_AVG = 10          # average viewers needed to be listed
MIN_HOURS = 3         # hours live in the last 7 days needed to be listed
IMG_PREFIX = "https://static-cdn.jtvnw.net/jtv_user_pictures/"
GAME_IMG_PREFIX = "https://static-cdn.jtvnw.net/ttv-boxart/"
PER_GAME = 5          # per language, the biggest streamers of every game are always listed (so a search finds them)
GAMES_TOP = 400        # per language, the most watched games of the week
GAMES_GROWTH = 30     # per language, the fastest growing games of the week
GAME_MIN = 10         # average viewers (all its streams together) needed to be listed
FOLLOW_ASKS = 2500    # follower counts asked per run (one question each); the biggest streamers first
FOLLOW_DAYS = 3       # a count is asked again after this many days
PERIODS = [3, 7, 30, 60, 90, 365]  # "most watched games" of the last ... days
YEAR_DAYS = 366       # days kept in the games history
YEAR_GAMES = 200      # games kept per language and day in it
PERIOD_GAMES = 100    # games listed per language and period
UA = "TwitchClipperPro-trending/1.0"

# Twitch category -> niche shown in the app. Unknown categories keep their own name.
NICHES = [
    ("Just Chatting", r"^just chatting$"),
    ("IRL", r"^(irl|travel & outdoors|pools, hot tubs, and beaches|asmr|fitness & health|talk shows & podcasts)$"),
    ("FPS", r"valorant|counter-strike|call of duty|apex legends|overwatch|rainbow six|escape from tarkov|pubg|battlefield|"
            r"delta force|arc raiders|marvel rivals|the finals|halo|destiny|deadlock|splitgate|xdefiant"),
    ("GTA RP", r"^grand theft auto"),
    ("MOBA", r"league of legends|dota 2|smite|mobile legends|honor of kings|teamfight tactics"),
    ("Sports", r"^sports$|ea sports fc|^fifa|nba 2k|madden|rocket league|^f1 |mlb the show|nhl \d|wwe"),
    ("Music", r"^music$|^dj|guitar|piano"),
    ("Cooking", r"^food & drink$|cooking"),
    ("Chess", r"^chess$"),
    ("Fortnite", r"^fortnite"),
    ("Minecraft", r"^minecraft"),
    ("Horror", r"horror|phasmophobia|dead by daylight|lethal company|r\.e\.p\.o|five nights"),
    ("Slots & casino", r"slots|casino|poker|virtual casino"),
    ("Art", r"^art$|makers & crafting|software and game development"),
]
# What Twitch lists beside the games: shown apart in the app ("categories").
CATEGORY_RX = re.compile(
    r"^(just chatting|irl|talk shows & podcasts|music|djs|asmr|art|sports|food & drink|special events|travel & outdoors|"
    r"pools, hot tubs, and beaches|fitness & health|makers & crafting|software and game development|science & technology|"
    r"politics|animals.*|beauty & body art|always on|i'm only sleeping|co-working.*|games \+ demos|crypto|slots|virtual casino|"
    r"poker|watch parties|writing & reading|gaming news|chatting|miniatures & models|lego & brickbuilding)$", re.I)
SEARCH_MAX = 40000    # streamers in the search file (everyone seen live in the last 7 days, the most watched first)
SEARCH_MIN = 3        # average viewers needed to be in it
IMG_ASKS = 15000      # profile pictures asked per run (100 per question)
_NICHE_RX = [(n, re.compile(p, re.I)) for n, p in NICHES]


def niche_of(category: str) -> str:
    c = (category or "").strip()
    for name, rx in _NICHE_RX:
        if rx.search(c):
            return name
    return c or "Other"


# ---------------------------------------------------------------- Twitch
def _http_json(url, headers=None, data=None, tries=4):
    last = None
    for attempt in range(tries):
        req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                remaining = r.headers.get("Ratelimit-Remaining")
                body = json.loads(r.read().decode("utf-8"))
                if remaining is not None and remaining.isdigit() and int(remaining) < 20:
                    reset = r.headers.get("Ratelimit-Reset")
                    wait = max(1, int(reset) - int(time.time())) if reset and reset.isdigit() else 5
                    time.sleep(min(wait, 60))
                return body
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (400, 401, 403):
                raise
            time.sleep(2 * (attempt + 1))
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            last = e
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"Twitch did not answer: {last}")


def app_token(client_id, secret):
    data = urllib.parse.urlencode({"client_id": client_id, "client_secret": secret, "grant_type": "client_credentials"}).encode()
    return _http_json("https://id.twitch.tv/oauth2/token", data=data)["access_token"]


def fetch_streams(client_id, token, lang, pages=None):
    """The biggest live streams of one language, as small dicts."""
    headers = {"Client-Id": client_id, "Authorization": f"Bearer {token}"}
    out, cursor = [], None
    for _ in range(pages or PAGES_FOR.get(lang, PAGES)):
        q = {"language": lang, "first": "100", "type": "live"}
        if cursor:
            q["after"] = cursor
        page = _http_json("https://api.twitch.tv/helix/streams?" + urllib.parse.urlencode(q), headers=headers)
        for s in page.get("data", []):
            out.append({"login": s.get("user_login", ""), "name": s.get("user_name", ""), "id": s.get("user_id", ""),
                        "lang": s.get("language", lang), "category": s.get("game_name", ""), "gid": s.get("game_id", ""),
                        "viewers": int(s.get("viewer_count") or 0), "started": s.get("started_at", "")})
        cursor = (page.get("pagination") or {}).get("cursor")
        if not cursor or not page.get("data"):
            break
    return out


def fetch_images(client_id, token, ids):
    headers = {"Client-Id": client_id, "Authorization": f"Bearer {token}"}
    found = {}
    ids = [i for i in ids if i]
    for k in range(0, len(ids), 100):
        q = urllib.parse.urlencode([("id", i) for i in ids[k:k + 100]])
        for u in _http_json("https://api.twitch.tv/helix/users?" + q, headers=headers).get("data", []):
            url = u.get("profile_image_url") or ""
            found[u.get("id", "")] = url[len(IMG_PREFIX):] if url.startswith(IMG_PREFIX) else url
    return found


def fetch_box_art(client_id, token, ids):
    """Game cover pictures (144x192), without the common address start."""
    headers = {"Client-Id": client_id, "Authorization": f"Bearer {token}"}
    found = {}
    ids = [i for i in ids if i]
    for k in range(0, len(ids), 100):
        q = urllib.parse.urlencode([("id", i) for i in ids[k:k + 100]])
        for g in _http_json("https://api.twitch.tv/helix/games?" + q, headers=headers).get("data", []):
            url = (g.get("box_art_url") or "").replace("{width}", "144").replace("{height}", "192")
            found[g.get("id", "")] = url[len(GAME_IMG_PREFIX):] if url.startswith(GAME_IMG_PREFIX) else url
    return found


def fetch_followers(client_id, token, uid):
    """How many people follow this streamer (only the number: no names are asked)."""
    headers = {"Client-Id": client_id, "Authorization": f"Bearer {token}"}
    q = urllib.parse.urlencode({"broadcaster_id": uid, "first": "1"})
    return int(_http_json("https://api.twitch.tv/helix/channels/followers?" + q, headers=headers)["total"])


def update_followers(acc, rows, today, ask, limit=FOLLOW_ASKS):
    """Fills acc["fol"] {id: [count, day asked]} for new streamers and old counts, the most watched first."""
    fol = acc.setdefault("fol", {})
    limit_day = (today - dt.timedelta(days=FOLLOW_DAYS)).isoformat()
    todo = [r["id"] for r in sorted(rows, key=lambda r: -r["avg"]) if r["id"] and (r["id"] not in fol or fol[r["id"]][1] <= limit_day)]
    todo.sort(key=lambda i: i in fol)  # those without any number first
    done = failed = 0
    for uid in todo[:limit]:
        try:
            fol[uid] = [ask(uid), today.isoformat()]
            done += 1
        except Exception as e:
            failed += 1
            if failed == 1:
                print(f"Follower count refused: {e}", file=sys.stderr)
            if failed >= 5 and not done:
                break  # Twitch does not give them to this key: no point in asking 700 times
    print(f"Followers: {done} asked, {failed} failed, {max(0, len(todo) - limit)} left for the next runs.")
    for r in rows:
        r["followers"] = fol.get(r["id"], [None])[0]


# ---------------------------------------------------------------- totals
def new_acc(day, img=None, gimg=None, fol=None):
    return {"date": day, "samples": 0, "last": "", "s": {}, "live": {}, "img": img or {},
            "g": {}, "glive": {}, "gimg": gimg or {}, "fol": fol or {}}


def add_sample(acc, streams, now_iso):
    """Adds one hourly look at the live streams to today's totals."""
    acc["samples"] += 1
    acc["last"] = now_iso
    live, glive = {}, {}
    for s in streams:
        login = s["login"].lower()
        if not login or login in live:
            continue
        e = acc["s"].setdefault(login, {"n": s["name"], "l": s["lang"], "id": s["id"], "c": {}, "v": 0, "k": 0, "p": 0})
        e["n"], e["l"], e["id"] = s["name"] or e["n"], s["lang"] or e["l"], s["id"] or e["id"]
        e["c"][s["category"]] = e["c"].get(s["category"], 0) + 1
        e["v"] += s["viewers"]
        e["k"] += 1
        e["p"] = max(e["p"], s["viewers"])
        live[login] = [s["viewers"], s["category"]]
        if s["category"]:
            g = glive.setdefault(s["lang"] or "", {}).setdefault(s["category"], [0, 0, s.get("gid", "")])
            g[0] += s["viewers"]
            g[1] += 1
    acc["live"] = live
    games = acc.setdefault("g", {})
    for lang, cats in glive.items():
        for cat, (viewers, channels, gid) in cats.items():
            e = games.setdefault(lang, {}).setdefault(cat, [0, 0, 0, ""])  # viewers, channels, peak, game id
            e[0] += viewers
            e[1] += channels
            e[2] = max(e[2], viewers)
            e[3] = gid or e[3]
    acc["glive"] = {lang: {cat: v[:2] for cat, v in cats.items()} for lang, cats in glive.items()}
    return acc


def finalize_day(acc, whole_day=True):
    """Yesterday's totals -> one history day: average viewers while live, hours live, peak, main category.
    A whole day with missed hourly runs is scaled to 24 h; today (not over yet) counts one hour per look."""
    per_hour = 24.0 / acc["samples"] if whole_day and acc["samples"] else 1.0
    streamers = {}
    for login, e in acc["s"].items():
        if not e["k"] or e["v"] / e["k"] < MIN_AVG / 2:  # too small to ever be listed
            continue
        streamers[login] = {"name": e["n"], "lang": e["l"], "id": e["id"], "category": max(e["c"], key=e["c"].get) if e["c"] else "",
                            "avg": round(e["v"] / e["k"]), "hours": round(min(24.0, e["k"] * per_hour), 1), "peak": e["p"]}
    games = {}
    n = acc["samples"] or 1
    for lang, cats in acc.get("g", {}).items():
        for cat, (viewers, channels, peak, gid) in cats.items():
            if viewers / n >= GAME_MIN / 5:  # too small to ever be listed
                games.setdefault(lang, {})[cat] = {"v": round(viewers / n), "c": round(channels / n, 1), "p": peak, "id": gid}
    return {"date": acc["date"], "samples": acc["samples"], "streamers": streamers, "games": games}


def _weighted(entries):
    hours = sum(h for _, h in entries)
    return (sum(a * h for a, h in entries) / hours if hours else 0.0), hours


def build_trending(days, acc, now):
    """days: finished history days (any order). acc: today's totals. Returns the file the app reads."""
    today = dt.date.fromisoformat(acc["date"])
    recent, before, info = {}, {}, {}
    today_day = finalize_day(acc, whole_day=False) if acc["samples"] else {"streamers": {}}
    for day in list(days) + [dict(today_day, date=acc["date"])]:
        age = (today - dt.date.fromisoformat(day["date"])).days
        bucket = recent if 0 <= age <= 6 else before if 7 <= age <= 13 else None
        if bucket is None:
            continue
        for login, s in day["streamers"].items():
            bucket.setdefault(login, []).append((s["avg"], s["hours"] or 1.0))
            if age <= 6:
                old = info.get(login)
                if not old or old["date"] <= day["date"]:
                    info[login] = dict(s, date=day["date"], peak=max(s["peak"], old["peak"]) if old else s["peak"])
    # GitHub really starts the job 3 to 5 times a day: on the very first day one look is enough to be listed.
    min_hours = MIN_HOURS if days else 1
    rows = []
    for login, entries in recent.items():
        avg, hours = _weighted(entries)
        prev, prev_hours = _weighted(before.get(login, []))
        if avg < MIN_AVG or hours < min_hours:
            continue
        growth = round((avg - prev) / prev * 100) if prev >= 10 and prev_hours >= 2 else None
        s, live = info[login], acc["live"].get(login)
        rows.append({"login": login, "name": s["name"], "lang": s["lang"], "category": s["category"], "niche": niche_of(s["category"]),
                     "avg": round(avg), "peak": s["peak"], "hours": round(hours, 1), "growth": growth,
                     "live": bool(live), "viewers": live[0] if live else 0, "id": s["id"],
                     "img": acc["img"].get(s["id"], "")})
    keep = set()
    for lang in {r["lang"] for r in rows}:
        mine = [r for r in rows if r["lang"] == lang]
        keep.update(r["login"] for r in sorted(mine, key=lambda r: -r["avg"])[:TOP_BY_VIEWERS])
        keep.update(r["login"] for r in sorted((r for r in mine if r["growth"] is not None), key=lambda r: -r["growth"])[:TOP_BY_GROWTH])
        per_game = {}
        for r in sorted(mine, key=lambda r: -r["avg"]):
            per_game.setdefault(r["category"], []).append(r["login"])
        for logins in per_game.values():
            keep.update(logins[:PER_GAME])
    rows = sorted((r for r in rows if r["login"] in keep), key=lambda r: (r["lang"], -r["avg"]))
    history_days = len({d["date"] for d in days})
    return {"version": 1, "generated": now, "history_days": history_days, "growth_ready": history_days >= 8,
            "img_prefix": IMG_PREFIX, "languages": sorted({r["lang"] for r in rows}),
            "niches": [n for n, _ in sorted(_count(r["niche"] for r in rows).items(), key=lambda kv: -kv[1])],
            "streamers": rows, "game_img_prefix": GAME_IMG_PREFIX,
            "games": build_games(list(days) + [dict(today_day, date=acc["date"])], acc, today)}


def build_search(days, acc, now, today):
    """Everyone seen live in the last 7 days, small: {"cats": [...], "rows": [[login, name, language, category number,
    average viewers, viewers now (0 = not live), followers or null, picture, user id], ...]}. The app's engine searches in it."""
    seen = {}
    for day in days:
        if 0 <= (today - dt.date.fromisoformat(day["date"])).days <= 6:
            for login, s in day["streamers"].items():
                e = seen.setdefault(login, [0.0, 0.0, None, ""])
                h = s["hours"] or 1.0
                e[0] += s["avg"] * h
                e[1] += h
                if day["date"] >= e[3]:
                    e[2], e[3] = (s["name"], s["lang"], s["category"], s["id"]), day["date"]
    for login, s in acc["s"].items():
        e = seen.setdefault(login, [0.0, 0.0, None, ""])
        e[0] += s["v"]
        e[1] += s["k"]
        e[2] = (s["n"], s["l"], max(s["c"], key=s["c"].get) if s["c"] else "", s["id"])
    cats, rows, fol = {}, [], acc.get("fol", {})
    for login, (total, hours, info, _) in seen.items():
        avg = round(total / hours) if hours else 0
        if avg < SEARCH_MIN:
            continue
        name, lang, cat, uid = info
        live = acc["live"].get(login)
        rows.append([login, name, lang, cats.setdefault(cat, len(cats)), avg, live[0] if live else 0,
                     fol.get(uid, [None])[0], acc["img"].get(uid, ""), uid])
    rows.sort(key=lambda r: -r[4])
    return {"version": 1, "generated": now, "img_prefix": IMG_PREFIX, "cats": list(cats), "rows": rows[:SEARCH_MAX]}


def update_games_year(year, days, today):
    """Adds finished days to the long games history {"2026-12-24": {"n": looks, "g": {language: {game: [viewers, streams, id]}}}}.
    The normal day files only live 15 days."""
    for day in days:
        if day["date"] in year or not day.get("samples"):
            continue
        year[day["date"]] = {"n": day["samples"], "g": {
            lang: {cat: [g["v"], g["c"], g.get("id", "")] for cat, g in sorted(cats.items(), key=lambda kv: -kv[1]["v"])[:YEAR_GAMES]}
            for lang, cats in (day.get("games") or {}).items()}}
    for date in [d for d in year if (today - dt.date.fromisoformat(d)).days >= YEAR_DAYS]:
        del year[date]
    return year


def build_periods(year, acc, today):
    """Average viewers per game over the last 3, 7, 30... days (today counts as one). A period is ready once the
    history goes back that far; before, only the date it will be ready is given. A day without the game counts as 0."""
    days = dict(year)
    if acc["samples"]:
        t = finalize_day(acc, whole_day=False)
        days[acc["date"]] = {"n": acc["samples"], "g": {l: {c: [g["v"], g["c"], g["id"]] for c, g in cats.items()} for l, cats in t["games"].items()}}
    if not days:
        return {}
    first = min(dt.date.fromisoformat(d) for d in days)
    out = {}
    for n in PERIODS:
        ready_on = first + dt.timedelta(days=n - 1)
        if ready_on > today:
            out[str(n)] = {"ready": False, "from": ready_on.isoformat()}
            continue
        used = [d for date, d in days.items() if 0 <= (today - dt.date.fromisoformat(date)).days < n]
        sums, ids = {}, {}
        for d in used:
            for lang, cats in d["g"].items():
                for cat, (v, c, gid) in cats.items():
                    for key in (lang, "all"):
                        e = sums.setdefault(key, {}).setdefault(cat, [0.0, 0.0])
                        e[0] += v
                        e[1] += c
                    ids[cat] = gid or ids.get(cat, "")
        rows = {}
        for lang, cats in sums.items():
            best = sorted(cats.items(), key=lambda kv: -kv[1][0])
            for kind in (False, True):  # games, then categories: neither pushes the other out
                mine = [(cat, e) for cat, e in best if bool(CATEGORY_RX.match(cat)) == kind][:PERIOD_GAMES]
                rows.setdefault(lang, []).extend(
                    [cat, round(e[0] / len(used)), round(e[1] / len(used), 1), acc.get("gimg", {}).get(ids.get(cat, ""), ""), int(kind)]
                    for cat, e in mine if e[0] / len(used) >= 1)
        out[str(n)] = {"ready": True, "days": len(used), "rows": rows}
    return out


def build_games(days, acc, today):
    """Most watched and fastest growing games of the last 7 days, per language and for all of them ("all").
    viewers = average viewers of all its streams together; a day without the game counts as 0."""
    weight = {"recent": 0, "before": 0}
    sums = {"recent": {}, "before": {}}
    ids = {}
    for day in days:
        age = (today - dt.date.fromisoformat(day["date"])).days
        bucket = "recent" if 0 <= age <= 6 else "before" if 7 <= age <= 13 else None
        if bucket is None or not day.get("samples"):
            continue
        w = day["samples"]
        weight[bucket] += w
        for lang, cats in (day.get("games") or {}).items():
            for cat, g in cats.items():
                for key in ((lang, cat), ("all", cat)):
                    e = sums[bucket].setdefault(key, [0.0, 0.0])
                    e[0] += g["v"] * w
                    e[1] += g["c"] * w
                if g.get("id"):
                    ids[cat] = g["id"]
    if not weight["recent"]:
        return []
    live = {}
    for lang, cats in acc.get("glive", {}).items():
        for cat, (viewers, channels) in cats.items():
            for key in ((lang, cat), ("all", cat)):
                e = live.setdefault(key, [0, 0])
                e[0] += viewers
                e[1] += channels
    rows = []
    for (lang, cat), (v, c) in sums["recent"].items():
        viewers = v / weight["recent"]
        if viewers < GAME_MIN:
            continue
        prev = sums["before"].get((lang, cat), [0.0, 0.0])[0] / weight["before"] if weight["before"] else 0.0
        now_v, now_c = live.get((lang, cat), [0, 0])
        rows.append({"name": cat, "id": ids.get(cat, ""), "lang": lang, "niche": niche_of(cat), "category": bool(CATEGORY_RX.match(cat)),
                     "viewers": round(viewers), "channels": round(c / weight["recent"], 1),
                     "growth": round((viewers - prev) / prev * 100) if prev >= GAME_MIN / 2 else None,
                     "live_viewers": now_v, "live_channels": now_c,
                     "img": acc.get("gimg", {}).get(ids.get(cat, ""), "")})
    keep = set()
    for lang in {r["lang"] for r in rows}:
        mine = [r for r in rows if r["lang"] == lang]
        keep.update((lang, r["name"]) for r in sorted(mine, key=lambda r: -r["viewers"])[:GAMES_TOP if lang != "all" else None])  # "all" has every game listed in a language
        keep.update((lang, r["name"]) for r in sorted((r for r in mine if r["growth"] is not None),
                                                       key=lambda r: -r["growth"])[:GAMES_GROWTH])
    return sorted((r for r in rows if (r["lang"], r["name"]) in keep), key=lambda r: (r["lang"], -r["viewers"]))


def _count(items):
    out = {}
    for i in items:
        out[i] = out.get(i, 0) + 1
    return out


# ---------------------------------------------------------------- files
def _load(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _save(path, data):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def load_history(folder, today):
    days = []
    for p in sorted(glob.glob(os.path.join(folder, "day-????-??-??.json"))):
        day = _load(p)
        if not day or "date" not in day:
            continue
        if (today - dt.date.fromisoformat(day["date"])).days > KEEP_DAYS:
            os.remove(p)
            continue
        days.append(day)
    return days


def run(state_path, history_dir, out_path, now=None, fixture=None, client_id=None, secret=None):
    now = now or dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    today = now.date().isoformat()
    acc = _load(state_path) or new_acc(today)
    if acc.get("date") != today:
        if acc.get("samples"):
            _save(os.path.join(history_dir, "day-" + acc["date"] + ".json"), finalize_day(acc))
        acc = new_acc(today, acc.get("img"), acc.get("gimg"), acc.get("fol"))
    token = None
    if fixture is not None:
        streams = fixture
    else:
        token = app_token(client_id, secret)
        streams, failed = [], []
        for lang in LANGS:
            try:
                streams += fetch_streams(client_id, token, lang)
            except Exception as e:  # one language failing must not lose the others
                failed.append(f"{lang}: {e}")
        if failed:
            print("Some languages failed: " + "; ".join(failed), file=sys.stderr)
        if not streams:
            raise RuntimeError("No live streams came back from Twitch.")
    add_sample(acc, streams, now.isoformat())
    days = load_history(history_dir, now.date())
    trending = build_trending(days, acc, now.isoformat())
    if token:
        missing = [r["id"] for r in trending["streamers"] if r["id"] and r["id"] not in acc["img"]]
        if missing:
            try:
                acc["img"].update(fetch_images(client_id, token, missing))
                for r in trending["streamers"]:
                    r["img"] = acc["img"].get(r["id"], "")
            except Exception as e:
                print(f"Pictures not updated: {e}", file=sys.stderr)
        update_followers(acc, trending["streamers"], now.date(), lambda uid: fetch_followers(client_id, token, uid))
        gimg = acc.setdefault("gimg", {})
        missing = sorted({r["id"] for r in trending["games"] if r["id"] and r["id"] not in gimg})
        if missing:
            try:
                gimg.update(fetch_box_art(client_id, token, missing))
                for r in trending["games"]:
                    r["img"] = gimg.get(r["id"], "")
            except Exception as e:
                print(f"Game pictures not updated: {e}", file=sys.stderr)
    folder = os.path.dirname(os.path.abspath(state_path))
    year = _load(os.path.join(folder, "games-year.json")) or _load(os.path.join(folder, "games-year-before.json")) or {}
    known = len(year)
    update_games_year(year, days, now.date())
    if len(year) != known:
        _save(os.path.join(folder, "games-year.json"), year)
        with open(os.path.join(folder, "new-year-file"), "w") as f:  # tells the job to publish it
            f.write("1")
    trending["periods"] = build_periods(year, acc, now.date())
    search = build_search(days, acc, now.isoformat(), now.date())
    if token:
        missing = [r[8] for r in search["rows"] if r[8] and not r[7] and r[8] not in acc["img"]][:IMG_ASKS]
        try:
            acc["img"].update(fetch_images(client_id, token, missing))
            for r in search["rows"]:
                r[7] = r[7] or acc["img"].get(r[8], "")
        except Exception as e:
            print(f"Search pictures not updated: {e}", file=sys.stderr)
    for r in search["rows"]:
        del r[8]  # the user id is only for this job
    _save(os.path.join(os.path.dirname(os.path.abspath(out_path)), "search.json"), search)
    _save(out_path, trending)
    _save(state_path, acc)
    print(f"{now.isoformat()}: {len(streams)} live streams seen, {acc['samples']} looks today, "
          f"{len(trending['streamers'])} streamers and {len(trending['games'])} game rows listed, {len(search['rows'])} in the search, "
          f"{trending['history_days']} days of history.")
    return trending


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--state", default="state/acc.json")
    ap.add_argument("--history", default="state")
    ap.add_argument("--out", default="out/trending.json")
    a = ap.parse_args(argv)
    cid, secret = os.environ.get("TWITCH_CLIENT_ID", "").strip(), os.environ.get("TWITCH_CLIENT_SECRET", "").strip()
    if not cid or not secret:
        print("The Twitch keys are not set yet (TWITCH_CLIENT_ID variable and TWITCH_CLIENT_SECRET secret).", file=sys.stderr)
        return 3
    run(a.state, a.history, a.out, client_id=cid, secret=secret)
    return 0


if __name__ == "__main__":
    sys.exit(main())
