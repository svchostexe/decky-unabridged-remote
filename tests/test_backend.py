"""Run on Linux: dbus-run-session -- python3 -m unittest discover -s tests -v"""
import asyncio
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import main


class WithPlayer(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.process = subprocess.Popen([sys.executable, os.path.join(HERE, "mock_player.py")])
        self.plugin = main.Plugin()
        for _ in range(50):
            if await main.find_player():
                return
            await asyncio.sleep(0.1)
        self.fail("mock player never appeared")

    async def asyncTearDown(self):
        await self.plugin._unload()
        self.process.kill()
        self.process.wait()

    async def test_state(self):
        state = await self.plugin.get_state()
        self.assertEqual(
            (state["available"], state["playing"], state["chapter"], state["book"], state["author"],
             state["length"], state["position"]),
            (True, True, "Chapter 3: Größe", "The Goal", "Eliyahu Goldratt", 1800, 100))

    async def test_controls(self):
        self.assertTrue(await self.plugin.control("toggle"))
        self.assertFalse((await self.plugin.get_state())["playing"])
        self.assertFalse(await self.plugin.control("Quit"))
        self.assertTrue(await self.plugin.skip(-30))
        self.assertEqual((await self.plugin.get_state())["position"], 70)
        self.assertTrue(await self.plugin.skip(30))
        state = await self.plugin.get_state()
        self.assertTrue(await self.plugin.seek_to(state["track"], 600))
        self.assertEqual((await self.plugin.get_state())["position"], 600)

    async def test_plays_a_chosen_book(self):
        self.assertEqual(await self.plugin.play_book("B00ABC"), "")
        self.assertEqual((await self.plugin.get_state())["chapter"], "unabridged:B00ABC")
        self.assertNotEqual(await self.plugin.play_book("B00 --x"), "")

    async def test_chapters(self):
        self.assertTrue(await self.plugin.chapter("next"))
        self.assertEqual((await self.plugin.get_state())["position"], 1800.5)
        self.assertTrue(await self.plugin.chapter("restart"))
        self.assertEqual((await self.plugin.get_state())["position"], 0)
        self.assertEqual((await self.plugin.get_state())["asin"], "1")

    async def test_no_book_loaded(self):
        await self.plugin.play_book("none")
        self.assertFalse((await self.plugin.get_state())["available"])

    async def test_sleep_timer_pauses(self):
        await self.plugin.set_timer(0.02)
        await asyncio.sleep(2.5)
        state = await self.plugin.get_state()
        self.assertEqual((state["playing"], state["timer"]), (False, 0))

    async def test_sleep_timer_cancels(self):
        await self.plugin.set_timer(0.02)
        self.assertEqual(await self.plugin.set_timer(0), 0)
        await asyncio.sleep(2)
        self.assertTrue((await self.plugin.get_state())["playing"])


class WithoutPlayer(unittest.IsolatedAsyncioTestCase):
    async def test_absent(self):
        plugin = main.Plugin()
        self.assertEqual(await plugin.get_state(), {"available": False, "timer": 0, "gameVolume": None})
        self.assertFalse(await plugin.control("toggle"))
        self.assertFalse(await plugin.skip(30))

    async def test_book_and_game_volumes_are_separate(self):
        def stream(index, binary, percent):
            return {"index": index, "properties": {"application.process.binary": binary},
                    "volume": {"front-left": {"value_percent": f"{percent}%"}}}

        streams = [stream(4, "wine64-preloader", 100), stream(5, "wine64-preloader", 80),
                   stream(7, "steamwebhelper", 100), stream(8, "sd_dummy", 100), stream(9, "unabridged", 65)]
        calls = []

        async def fake(*command):
            calls.append(command)
            return json.dumps(streams)

        with mock.patch.object(main, "run", fake):
            self.assertEqual(await main.find_streams(), {"book": [(9, 65)], "game": [(4, 100), (5, 80)]})
            self.assertTrue(await main.Plugin().set_volume(140))
            self.assertTrue(await main.Plugin().set_volume(40, "game"))
        sets = [c[2:] for c in calls if c[1] == "set-sink-input-volume"]
        self.assertEqual(sets, [("9", "100%"), ("4", "40%"), ("5", "40%")])


class Books(unittest.TestCase):
    def test_closest_to_finished_first(self):
        def item(asin, minutes, percent=None, **more):
            return {"asin": asin, "title": asin, "authors": [{"name": "A"}],
                    "runtime_length_min": minutes, "percent_complete": percent, **more}

        with tempfile.TemporaryDirectory() as folder:
            data = pathlib.Path(folder)
            account = data / "Accounts" / "k"
            (account / "Positions").mkdir(parents=True)
            (data / "Accounts" / "last-account").write_text("k\n")
            (account / "library.json").write_text(json.dumps({"items": [
                item("NEW", 30), item("LONG90", 1000, 90), item("SHORT50", 100, 50),
                item("DONE", 100, 100, is_finished=True),
                item("DONE2", 100, 99, listening_status={"is_finished": True}),
                item("LOCAL", 100, 10), item("NOLENGTH", None, 5)]}))
            # 95 of 100 minutes heard here, which Audible doesn't know yet.
            (account / "Positions" / "LOCAL.json").write_text('{"millis": 5700000, "pending": true}')
            books = main.unfinished_books(data)
        self.assertEqual([(b["asin"], b["minutesLeft"]) for b in books],
                         [("LOCAL", 5), ("SHORT50", 50), ("LONG90", 100), ("NEW", 30)])

    def test_covers(self):
        with tempfile.TemporaryDirectory() as folder:
            data = pathlib.Path(folder)
            (data / "Accounts" / "k").mkdir(parents=True)
            (data / "Accounts" / "last-account").write_text("k")
            url = "https://m.media-amazon.com/images/I/a.jpg"
            (data / "Accounts" / "k" / "library.json").write_text(json.dumps({"items": [
                {"asin": "A1", "product_images": {"500": url}},
                {"asin": "A2", "product_images": {"500": "http://elsewhere/x.jpg"}}]}))
            self.assertEqual([main.cover(a, data, data) for a in ("A1", "A2", "A3", "../A1")], [url, "", "", ""])
            (data / "A1.image").write_bytes(b"\x89PNG123")
            self.assertTrue(main.cover("A1", data, data).startswith("data:image/png;base64,"))

    def test_no_library(self):
        self.assertEqual(main.unfinished_books(pathlib.Path("/nonexistent")), [])


if __name__ == "__main__":
    unittest.main()
