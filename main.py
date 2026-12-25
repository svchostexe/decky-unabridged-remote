"""Decky backend: drives Unabridged over MPRIS, and its volume through pactl."""
import asyncio
import json
import os
import time

try:
    import decky
    log = decky.logger
except ImportError:  # tests
    import logging
    log = logging.getLogger("unabridged-remote")

BASE_NAME = "org.mpris.MediaPlayer2.unabridged"
PATH = "/org/mpris/MediaPlayer2"
PLAYER = "org.mpris.MediaPlayer2.Player"
ACTIONS = {"play": "Play", "pause": "Pause", "toggle": "PlayPause"}
MAX_TIMER_MINUTES = 180


def child_env():
    env = os.environ.copy()
    # Decky is a frozen Python build; its library path breaks system binaries.
    original = env.pop("LD_LIBRARY_PATH_ORIG", None)
    env.pop("LD_LIBRARY_PATH", None)
    if original:
        env["LD_LIBRARY_PATH"] = original
    runtime = env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={runtime}/bus")
    env["LC_ALL"] = "C"
    return env


async def run(*command):
    """Run a command; return its stdout, or None if it failed or hung."""
    try:
        process = await asyncio.create_subprocess_exec(
            *command, env=child_env(),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except OSError as error:
        log.warning("%s: %s", command[0], error)
        return None
    try:
        out, err = await asyncio.wait_for(process.communicate(), 4)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        return None
    if process.returncode:
        log.warning("%s failed: %s", command[0], err.decode("utf-8", "replace").strip()[:200])
        return None
    return out.decode("utf-8", "replace")


async def bus(*args):
    # "--" keeps busctl from reading a negative seek offset as an option.
    out = await run("busctl", "--user", "--json=short", "--timeout=3s", "--auto-start=no", "--", *args)
    if out is None:
        return None
    try:
        return json.loads(out) if out.strip() else {}
    except ValueError:
        return None


def unwrap(value):
    """Strip busctl's {"type", "data"} wrappers."""
    if isinstance(value, dict) and set(value) == {"type", "data"}:
        return unwrap(value["data"])
    if isinstance(value, dict):
        return {key: unwrap(item) for key, item in value.items()}
    return value


def first(value):
    return (value[0] if value else "") if isinstance(value, list) else (value or "")


async def find_player():
    """Unabridged only owns a name while a book is loaded."""
    rows = await bus("list")
    names = [row.get("name", "") for row in rows or [] if isinstance(row, dict)]
    if BASE_NAME in names:
        return BASE_NAME
    return next((n for n in names if n.startswith(BASE_NAME + ".instance")), None)


async def find_stream():
    """(index, percent) of Unabridged's audio stream, which exists only while it plays."""
    out = await run("pactl", "--format=json", "list", "sink-inputs")
    try:
        streams = json.loads(out) if out else []
    except ValueError:
        return None
    for stream in streams:
        props = stream.get("properties", {})
        ids = (props.get("application.process.binary", ""), props.get("application.name", ""))
        if any(os.path.basename(i).lower() == "unabridged" for i in ids):
            levels = [int(c["value_percent"].rstrip("%")) for c in stream.get("volume", {}).values()]
            return stream["index"], max(levels, default=100)
    return None


class Plugin:
    timer = None
    timer_ends = 0.0

    async def _unload(self):
        self._cancel_timer()

    async def get_state(self):
        missing = {"available": False, "timer": self._timer_left()}
        name = await find_player()
        if not name:
            return missing
        props, position, stream = await asyncio.gather(
            bus("call", name, PATH, "org.freedesktop.DBus.Properties", "GetAll", "s", PLAYER),
            bus("get-property", name, PATH, PLAYER, "Position"),
            find_stream())
        data = unwrap(props)
        if not data:
            return missing
        data = unwrap(data[0]) if isinstance(data, list) else data
        meta = data.get("Metadata") or {}
        return {
            "available": True,
            "playing": data.get("PlaybackStatus") == "Playing",
            "chapter": meta.get("xesam:title", ""),
            "book": meta.get("xesam:album", ""),
            "author": first(meta.get("xesam:albumArtist")),
            "length": int(meta.get("mpris:length", 0)) / 1e6,
            "position": int(unwrap(position) or 0) / 1e6,
            "track": meta.get("mpris:trackid", ""),
            "volume": stream[1] if stream else None,
            "timer": self._timer_left(),
        }

    async def control(self, action):
        if action not in ACTIONS:
            return False
        return await self._call(ACTIONS[action])

    async def skip(self, seconds):
        seconds = max(-600, min(600, int(seconds)))
        return await self._call("Seek", "x", str(seconds * 1_000_000))

    async def seek_to(self, track, seconds):
        return await self._call("SetPosition", "ox", str(track), str(max(0, int(float(seconds) * 1e6))))

    async def set_volume(self, percent):
        stream = await find_stream()
        if not stream:
            return False
        level = max(0, min(100, int(percent)))
        return await run("pactl", "set-sink-input-volume", str(stream[0]), f"{level}%") is not None

    async def set_timer(self, minutes):
        self._cancel_timer()
        minutes = max(0, min(MAX_TIMER_MINUTES, float(minutes)))
        if minutes:
            self.timer_ends = time.time() + minutes * 60
            self.timer = asyncio.create_task(self._sleep_then_pause())
        return self._timer_left()

    async def _call(self, method, *args):
        name = await find_player()
        if not name:
            return False
        return await bus("call", name, PATH, PLAYER, method, *args) is not None

    async def _sleep_then_pause(self):
        # Wall clock, so time the Deck spends suspended counts.
        while (left := self.timer_ends - time.time()) > 0:
            await asyncio.sleep(min(left, 5))
        self.timer_ends = 0.0
        if not await self._call("Pause"):
            log.warning("Sleep timer ended but Unabridged could not be paused")

    def _cancel_timer(self):
        if self.timer:
            self.timer.cancel()
        self.timer = None
        self.timer_ends = 0.0

    def _timer_left(self):
        return max(0, round(self.timer_ends - time.time())) if self.timer_ends else 0
