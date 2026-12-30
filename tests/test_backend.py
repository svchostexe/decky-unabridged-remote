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


class Isolated(unittest.IsolatedAsyncioTestCase):
    """Keeps settings in a throwaway folder."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patch = mock.patch.object(main, "SETTINGS", pathlib.Path(folder.name) / "s" / "settings.json")
        patch.start()
        self.addCleanup(patch.stop)


class WithPlayer(Isolated):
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


    async def test_rewinds_after_a_break(self):
        await self.plugin.get_state()
        await self.plugin.control("pause")
        self.assertEqual(main.settings()["last"]["asin"], "1")
        await self.plugin.control("play")  # straight back: no rewind
        self.assertEqual((await self.plugin.get_state())["position"], 100)
        for away, expected in ((60, 90), (7200, 60)):
            await self.plugin.control("pause")
            main.save_settings(last={"asin": "1", "at": main.time.time() - away})
            await self.plugin.control("toggle")
            state = await self.plugin.get_state()
            self.assertEqual((state["playing"], state["position"]), (True, expected))

    async def test_no_rewind_for_another_book(self):
        await self.plugin.get_state()
        await self.plugin.control("pause")
        main.save_settings(last={"asin": "2", "at": 0})
        await self.plugin.control("play")
        self.assertEqual((await self.plugin.get_state())["position"], 100)

    async def test_picking_the_loaded_book_resumes_it(self):
        await self.plugin.get_state()
        await self.plugin.control("pause")
        self.assertEqual(await self.plugin.play_book("1"), "")
        state = await self.plugin.get_state()
        self.assertEqual((state["playing"], state["chapter"]), (True, "Chapter 3: Größe"))

    async def test_a_fresh_book_rewinds_once_it_has_sound(self):
        sound = {"book": [(1, 100)], "game": []}

        async def streams():
            return sound

        with mock.patch.object(main, "find_streams", streams):
            task = asyncio.create_task(self.plugin._rewind_once_playing("1", 30, {1}))
            await asyncio.sleep(1.2)
            self.assertEqual((await self.plugin.get_state())["position"], 100)
            sound["book"] = [(2, 100)]
            await asyncio.wait_for(task, 5)
        self.assertEqual((await self.plugin.get_state())["position"], 70)


class WithoutPlayer(Isolated):
    async def test_settings_are_kept_together(self):
        plugin = main.Plugin()
        await plugin.set_ask_for_game("620", False)
        await plugin.set_ask_for_game("400", False)
        await plugin.set_ask_for_game("400", True)
        await plugin.set_ask_on_launch(False)
        prompt = await plugin.get_prompt()
        self.assertEqual((prompt["quiet"], prompt["enabled"], prompt["last"]), (["620"], False, ""))

    async def test_volume_mix_per_game(self):
        plugin, sets = main.Plugin(), []
        sound = {"book": [(9, 100)], "game": [(4, 100)]}

        async def streams():
            return sound

        async def fake(*command):
            sets.append(command[2:])
            return ""

        with mock.patch.object(main, "find_streams", streams), mock.patch.object(main, "run", fake), \
                mock.patch.object(plugin, "_keep_mix", mock.AsyncMock()), \
                mock.patch.object(plugin, "get_state", mock.AsyncMock()):
            await plugin.set_game("620")
            plugin.with_book = True
            await plugin._apply_mix()
            self.assertEqual(sets, [])  # nothing saved yet
            await plugin.set_volume(40, "game")
            await plugin.set_volume(90)
            await plugin.set_game("")
            await plugin.set_game("620")
            plugin.with_book = True
            sets.clear()
            await plugin._apply_mix()
            await plugin._apply_mix()  # each stream once, so sliders win
            self.assertEqual(sorted(sets), [("4", "40%"), ("9", "90%")])
            await plugin.set_game("")
            await plugin.set_game("620")
            sets.clear()
            await plugin._apply_mix()  # no book: the game goes back up
            self.assertEqual(sets, [("4", "100%")])
            await plugin.set_volume(70, "game")
            self.assertEqual(main.game_settings("620")["mix"], {"game": 40, "book": 90, "solo": 70})
            await plugin.set_game("400")
            sets.clear()
            await plugin._apply_mix()
            self.assertEqual(sets, [])

    async def test_absent(self):
        plugin = main.Plugin()
        self.assertEqual(await plugin.get_state(), {"available": False, "timer": 0, "gameVolume": None, "side": "both", "problem": ""})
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

    async def test_one_speaker_only(self):
        def stream(index, binary, sink):
            return {"index": index, "sink": sink, "properties": {"application.process.binary": binary},
                    "volume": {side: {"value_percent": "65%"} for side in ("front-left", "front-right")}}

        streams = [stream(4, "wine64-preloader", 1), stream(9, "unabridged", 1)]
        sinks = [{"index": 1, "active_port": "[Out] Speaker"}, {"index": 2, "active_port": "[Out] Headphones"}]

        async def fake(*command):
            if command[1] == "set-sink-input-volume":
                target = next(s for s in streams if str(s["index"]) == command[2])
                for side, level in zip(target["volume"].values(), command[3:] * 2):
                    side["value_percent"] = level
                return ""
            return json.dumps(sinks if command[-1] == "sinks" else streams)

        def levels(index):
            return list(main.levels_of(next(s for s in streams if s["index"] == index)).values())

        plugin = main.Plugin()
        with mock.patch.object(main, "run", fake), mock.patch.object(plugin, "_watch_side"):
            self.assertTrue(await plugin.set_side("left"))
            self.assertEqual((levels(9), levels(4)), ([65, 0], [65, 65]))
            await plugin.set_volume(80)
            self.assertEqual(levels(9), [80, 0])
            streams[1]["sink"] = 2  # headphones plugged in
            await plugin._apply_side("left")
            self.assertEqual(levels(9), [80, 80])
            streams[1]["sink"] = 1
            await plugin._apply_side("left")
            self.assertEqual(levels(9), [80, 0])
            await plugin.set_side("both")
            self.assertEqual(levels(9), [80, 80])
            await plugin.set_volume(50)
            self.assertEqual(levels(9), [50, 50])
            await plugin.set_side("right")
            self.assertEqual((levels(9), levels(4)), ([0, 50], [65, 65]))
            await plugin.set_volume(70)
            self.assertEqual(levels(9), [0, 70])
            await plugin.set_side("left")  # straight across
            self.assertEqual(levels(9), [70, 0])
            self.assertFalse(await plugin.set_side("up"))

    async def test_back_to_both_waits_for_a_book(self):
        plugin, streams = main.Plugin(), []

        async def fake(*command):
            if command[1] == "set-sink-input-volume":
                for side, level in zip(streams[0]["volume"].values(), command[3:]):
                    side["value_percent"] = level
                return ""
            return json.dumps(streams if command[-1] == "sink-inputs" else [])

        with mock.patch.object(main, "run", fake), mock.patch.object(main, "listen", mock.AsyncMock()), \
                mock.patch.object(main, "SIDE_SECONDS", 0.02):
            await plugin.set_side("right")
            await plugin.set_side("both")  # no book open
            await asyncio.sleep(0.05)
            self.assertTrue(plugin._uneven())
            streams.append({"index": 9, "sink": 1, "properties": {"application.name": "unabridged"},
                            "volume": {"front-left": {"value_percent": "0%"}, "front-right": {"value_percent": "60%"}}})
            await asyncio.wait_for(plugin.sider, 2)
        self.assertEqual(list(main.levels_of(streams[0]).values()), [60, 60])
        self.assertFalse(plugin._uneven())

    async def test_side_carries_over_from_the_old_toggle(self):
        plugin = main.Plugin()
        self.assertEqual(plugin._side(), "both")
        main.save_settings(left_only=True)
        self.assertEqual(plugin._side(), "left")
        main.save_settings(side="both")
        self.assertEqual(plugin._side(), "both")


class SetUp(Isolated):
    LIMIT = b"..\x3d\xff\xff\x63\x00\x0f\x87..\x81\xfe\xff\xff\x63\x00\x0f\x87.."

    def test_long_books(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = pathlib.Path(folder)
            source, target = folder / "system.so", folder / "app" / main.MP4.name
            source.write_bytes(self.LIMIT)
            self.assertTrue(main.allow_long_books(source, target.parent))
            self.assertEqual(target.read_bytes(), self.LIMIT.replace(b"\xff\xff\x63", b"\xff\xff\xff"))
            before = target.stat().st_mtime_ns
            self.assertTrue(main.allow_long_books(source, target.parent))
            self.assertEqual(target.stat().st_mtime_ns, before)  # already right
            source.write_bytes(b"new" + self.LIMIT)  # a SteamOS update
            self.assertTrue(main.allow_long_books(source, target.parent))
            self.assertTrue(target.read_bytes().startswith(b"new"))
            source.write_bytes(b"unknown")
            self.assertFalse(main.allow_long_books(source, target.parent))
            self.assertFalse(target.exists())

    async def fetch(self, folder, checksum):
        async def fake(*command, **_):
            if command[0] == "pacman":
                return "extra gst-libav-1-1 https://valve/gst-libav.pkg\n"
            if command[0] == "pacman-conf":
                return "/db/\n"
            if command[0] == "curl":
                pathlib.Path(command[command.index("-o") + 1]).write_bytes(b"package")
            if command[:2] == ("bsdtar", "-xOf"):
                return f"%SHA256SUM%\n{checksum}\n\n"
            if command[:2] == ("bsdtar", "-xf"):
                found = pathlib.Path(command[4]) / command[5]
                found.parent.mkdir(parents=True)
                found.write_bytes(b"decoder")
            return ""

        with mock.patch.object(main, "run", fake), mock.patch.object(main, "CODECS", folder):
            return await main.fetch_decoder()

    async def test_decoder_needs_the_right_checksum(self):
        with tempfile.TemporaryDirectory() as folder:
            target = pathlib.Path(folder) / main.DECODER
            self.assertIn("checksum is wrong", await self.fetch(target.parent, "0" * 64))
            self.assertIn("checksum is missing", await self.fetch(target.parent, ""))
            self.assertFalse(target.exists())
            self.assertEqual(await self.fetch(target.parent, main.hashlib.sha256(b"package").hexdigest()), "")
            self.assertEqual(target.read_bytes(), b"decoder")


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
