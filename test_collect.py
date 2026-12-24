"""Collector tests with made-up streams (no network)."""
import datetime as dt
import json
import os
import tempfile
import unittest

import collect


def stream(login, viewers, lang="fr", category="Just Chatting", uid=None):
    return {"login": login, "name": login.capitalize(), "id": uid or f"id_{login}", "lang": lang,
            "category": category, "viewers": viewers, "started": "2026-12-01T10:00:00Z"}


def at(day, hour=12):
    return dt.datetime.fromisoformat(f"{day}T{hour:02d}:07:00+00:00")


class NicheTests(unittest.TestCase):
    def test_categories_become_niches(self):
        self.assertEqual(collect.niche_of("VALORANT"), "FPS")
        self.assertEqual(collect.niche_of("Counter-Strike"), "FPS")
        self.assertEqual(collect.niche_of("Just Chatting"), "Just Chatting")
        self.assertEqual(collect.niche_of("Grand Theft Auto V"), "GTA RP")
        self.assertEqual(collect.niche_of("League of Legends"), "MOBA")
        self.assertEqual(collect.niche_of("EA Sports FC 26"), "Sports")
        self.assertEqual(collect.niche_of("Some New Game"), "Some New Game")
        self.assertEqual(collect.niche_of(""), "Other")


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.td.name, "state", "acc.json")
        self.hist = os.path.join(self.td.name, "history")
        self.out = os.path.join(self.td.name, "out", "trending.json")

    def tearDown(self):
        self.td.cleanup()

    def look(self, when, streams):
        return collect.run(self.state, self.hist, self.out, now=when, fixture=streams)

    def test_first_hour_lists_big_streams_without_growth(self):
        t = self.look(at("2026-12-20", 10), [stream("big", 900), stream("small", 5), stream("mid", 120, "en", "VALORANT")])
        logins = {r["login"] for r in t["streamers"]}
        self.assertEqual(logins, {"big", "mid"})  # very first day: one look is enough
        for h in (11, 12):
            t = self.look(at("2026-12-20", h), [stream("big", 900), stream("small", 5), stream("mid", 120, "en", "VALORANT")])
        rows = {r["login"]: r for r in t["streamers"]}
        self.assertEqual(set(rows), {"big", "mid"})  # "small" is under 20 viewers
        self.assertTrue(rows["big"]["live"])
        self.assertEqual(rows["big"]["viewers"], 900)
        self.assertIsNone(rows["big"]["growth"])
        self.assertEqual(rows["mid"]["niche"], "FPS")
        self.assertFalse(t["growth_ready"])
        with open(self.out, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["streamers"], t["streamers"])

    def test_new_day_writes_history_and_growth_after_two_weeks(self):
        # Week 1: "riser" has 100 viewers, "steady" 500. Week 2: riser 300, steady 500.
        start = dt.date(2026, 12, 1)
        for d in range(15):
            day = (start + dt.timedelta(days=d)).isoformat()
            riser = 100 if d < 8 else 300
            for h in (10, 14, 18, 22):
                t = self.look(at(day, h), [stream("riser", riser), stream("steady", 500), stream("gone", 80)] if d < 8 else
                              [stream("riser", riser), stream("steady", 500)])
        self.assertTrue(os.path.exists(os.path.join(self.hist, "day-2026-12-14.json")))
        rows = {r["login"]: r for r in t["streamers"]}
        self.assertEqual(rows["riser"]["growth"], 200)
        self.assertEqual(rows["steady"]["growth"], 0)
        self.assertNotIn("gone", rows)  # not live in the last 7 days
        self.assertTrue(t["growth_ready"])
        self.assertEqual(t["languages"], ["fr"])
        self.assertEqual(t["niches"], ["Just Chatting"])

    def test_old_history_is_removed(self):
        os.makedirs(self.hist)
        old = {"date": "2026-11-01", "samples": 24, "streamers": {}}
        with open(os.path.join(self.hist, "day-2026-11-01.json"), "w", encoding="utf-8") as f:
            json.dump(old, f)
        self.look(at("2026-12-20"), [stream("a", 50)])
        self.assertFalse(os.path.exists(os.path.join(self.hist, "day-2026-11-01.json")))

    def test_missed_hours_are_scaled_to_a_full_day(self):
        acc = collect.new_acc("2026-12-20")
        for _ in range(6):
            collect.add_sample(acc, [stream("a", 100)], "x")
        day = collect.finalize_day(acc)
        self.assertEqual(day["streamers"]["a"]["hours"], 24.0)
        self.assertEqual(collect.finalize_day(acc, whole_day=False)["streamers"]["a"]["hours"], 6.0)

    def test_after_the_first_day_a_short_stream_is_not_listed(self):
        for h in range(24):
            self.look(at("2026-12-10", h), [stream("a", 500)])
        t = self.look(at("2026-12-11", 0), [stream("a", 500), stream("new", 900)])
        self.assertEqual({r["login"] for r in t["streamers"]}, {"a"})

    def test_a_small_game_is_found_even_behind_many_bigger_streams(self):
        big = [stream(f"big{i}", 1000 + i) for i in range(300)]
        t = self.look(at("2026-12-10"), big + [stream("royale", 13, category="Clash Royale"), stream("tiny", 4, category="Tiny Game")])
        self.assertIn("royale", {r["login"] for r in t["streamers"]})
        games = {g["name"] for g in t["games"] if g["lang"] == "fr"}
        self.assertIn("Clash Royale", games)
        self.assertNotIn("Tiny Game", games)

    def test_followers_biggest_first_kept_and_asked_again_later(self):
        rows = [{"id": "s", "avg": 10}, {"id": "b", "avg": 900}, {"id": "m", "avg": 50}]
        acc, asked = collect.new_acc("2026-12-24"), []
        ask = lambda uid: asked.append(uid) or 1000
        collect.update_followers(acc, rows, dt.date(2026, 12, 24), ask, limit=2)
        self.assertEqual(asked, ["b", "m"])
        self.assertEqual([r["followers"] for r in rows], [None, 1000, 1000])
        collect.update_followers(acc, rows, dt.date(2026, 12, 25), ask)
        self.assertEqual(asked[2:], ["s"])
        collect.update_followers(acc, rows, dt.date(2026, 12, 28), ask)
        self.assertEqual(sorted(asked[3:]), ["b", "m", "s"])

    def test_followers_refused_stops_early(self):
        calls = []
        def no(uid):
            calls.append(uid)
            raise RuntimeError("401")
        rows = [{"id": str(i), "avg": i} for i in range(50)]
        collect.update_followers(collect.new_acc("2026-12-24"), rows, dt.date(2026, 12, 24), no)
        self.assertEqual(len(calls), 5)
        self.assertIsNone(rows[0]["followers"])

    def test_search_file_has_everyone_seen_this_week(self):
        for h in range(24):
            self.look(at("2026-12-10", h), [stream("gone", 40, "fr", "Clash Royale")])
        self.look(at("2026-12-11"), [stream("here", 15), stream("nobody", 1)])
        with open(os.path.join(os.path.dirname(self.out), "search.json"), encoding="utf-8") as f:
            s = json.load(f)
        rows = {r[0]: r for r in s["rows"]}
        self.assertEqual(set(rows), {"gone", "here"})
        self.assertEqual((rows["gone"][4], rows["gone"][5], s["cats"][rows["gone"][3]]), (40, 0, "Clash Royale"))
        self.assertEqual((rows["here"][5], len(rows["here"])), (15, 8))

    def test_categories_are_not_games(self):
        t = self.look(at("2026-12-10"), [stream("a", 50), stream("b", 50, category="Clash Royale")])
        kind = {g["name"]: g["category"] for g in t["games"]}
        self.assertEqual(kind, {"Just Chatting": True, "Clash Royale": False})

    def test_game_periods_open_as_the_history_grows(self):
        day0 = dt.date(2026, 12, 1)
        for i in range(8):
            day = (day0 + dt.timedelta(days=i)).isoformat()
            who = [stream("a", 700 if i < 5 else 0, category="Old Hit"), stream("b", 300, category="New Hit"), stream("c", 50)]
            t = self.look(at(day), who)
            if i == 1:
                self.assertEqual(t["periods"]["3"], {"ready": False, "from": "2026-12-03"})
        p = t["periods"]
        self.assertEqual([k for k in p if p[k]["ready"]], ["3", "7"])
        self.assertEqual(p["30"]["from"], "2026-12-30")
        three = {r[0]: r for r in p["3"]["rows"]["fr"]}
        self.assertEqual(three["New Hit"][1], 300)
        self.assertNotIn("Old Hit", three)
        seven = {r[0]: r for r in p["7"]["rows"]["all"]}
        self.assertEqual(seven["Old Hit"][1], round(700 * 4 / 7))
        self.assertEqual((seven["Just Chatting"][4], seven["Old Hit"][4]), (1, 0))

    def test_games_history_outlives_the_day_files(self):
        for i in range(40):
            t = self.look(at((dt.date(2026, 11, 1) + dt.timedelta(days=i)).isoformat()), [stream("a", 100, category="G")])
        self.assertTrue(t["periods"]["30"]["ready"])
        self.assertEqual(t["periods"]["30"]["days"], 30)

    def test_arabic_is_collected(self):
        self.assertIn("ar", collect.LANGS)

    def test_duplicate_logins_in_one_look_count_once(self):
        acc = collect.new_acc("2026-12-20")
        collect.add_sample(acc, [stream("a", 100), stream("A", 100)], "x")
        self.assertEqual(acc["s"]["a"]["k"], 1)

    def test_games_per_language_and_all(self):
        look = [stream("a", 300, "fr", "VALORANT"), stream("b", 200, "fr", "VALORANT"), stream("c", 100, "en", "VALORANT"),
                stream("d", 400, "en", "Just Chatting"), stream("e", 30, "fr", "Chess")]
        self.look(at("2026-12-20", 10), look)
        t = self.look(at("2026-12-20", 11), look[:3])  # Just Chatting and Chess gone this hour
        games = {(g["lang"], g["name"]): g for g in t["games"]}
        self.assertEqual(games[("fr", "VALORANT")]["viewers"], 500)
        self.assertEqual(games[("fr", "VALORANT")]["channels"], 2)
        self.assertEqual(games[("all", "VALORANT")]["viewers"], 600)
        self.assertEqual(games[("all", "VALORANT")]["live_viewers"], 600)
        self.assertEqual(games[("all", "VALORANT")]["niche"], "FPS")
        self.assertEqual(games[("en", "Just Chatting")]["viewers"], 200)  # 400 then 0: average 200
        self.assertEqual(games[("en", "Just Chatting")]["live_viewers"], 0)
        self.assertEqual(games[("fr", "Chess")]["viewers"], 15)  # small games are listed too, from 10 viewers
        self.assertIsNone(games[("fr", "VALORANT")]["growth"])

    def test_game_growth_after_two_weeks(self):
        start = dt.date(2026, 12, 1)
        for d in range(15):
            day = (start + dt.timedelta(days=d)).isoformat()
            rising = 100 if d < 8 else 300
            t = self.look(at(day, 12), [stream("a", rising, "fr", "Minecraft"), stream("b", 200, "fr", "Fortnite")])
        games = {(g["lang"], g["name"]): g for g in t["games"]}
        self.assertEqual(games[("fr", "Minecraft")]["growth"], 200)
        self.assertEqual(games[("fr", "Fortnite")]["growth"], 0)

    def test_missing_keys_exit_code(self):
        old = {k: os.environ.pop(k, None) for k in ("TWITCH_CLIENT_ID", "TWITCH_CLIENT_SECRET")}
        try:
            self.assertEqual(collect.main(["--state", self.state, "--history", self.hist, "--out", self.out]), 3)
        finally:
            for k, v in old.items():
                if v is not None:
                    os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
