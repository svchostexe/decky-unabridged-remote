"""Run on Linux: dbus-run-session -- python3 -m unittest discover -s tests -v"""
import asyncio
import json
import os
import subprocess
import sys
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
        self.assertEqual(await plugin.get_state(), {"available": False, "timer": 0})
        self.assertFalse(await plugin.control("toggle"))
        self.assertFalse(await plugin.skip(30))

    async def test_only_the_book_volume_changes(self):
        game = {"index": 4, "properties": {"application.process.binary": "game"}, "volume": {}}
        book = {"index": 9, "properties": {"application.process.binary": "unabridged"},
                "volume": {"front-left": {"value_percent": "65%"}, "front-right": {"value_percent": "65%"}}}
        calls = []

        async def fake(*command):
            calls.append(command)
            return json.dumps([game, book])

        with mock.patch.object(main, "run", fake):
            self.assertEqual(await main.find_stream(), (9, 65))
            self.assertTrue(await main.Plugin().set_volume(140))
        self.assertEqual(calls[-1], ("pactl", "set-sink-input-volume", "9", "100%"))


if __name__ == "__main__":
    unittest.main()
