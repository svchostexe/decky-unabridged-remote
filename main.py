"""Decky backend: drives Unabridged over MPRIS, and its volume through pactl."""
import asyncio
import base64
import json
import os
import pathlib
import subprocess
import time

try:
    import decky
    log = decky.logger
except ImportError:  # tests
    import logging
    decky = None
    log = logging.getLogger("unabridged-remote")

BASE_NAME = "org.mpris.MediaPlayer2.unabridged"
PATH = "/org/mpris/MediaPlayer2"
PLAYER = "org.mpris.MediaPlayer2.Player"
ACTIONS = {"play": "Play", "pause": "Pause", "toggle": "PlayPause"}
MAX_TIMER_MINUTES = 180
# Everything else that plays sound beside a book counts as the game.
NOT_GAMES = {"steam", "steamwebhelper", "gamescope", "sd_dummy", "speech-dispatcher-dummy", "speech-dispatcher"}
SCHEME = "unabridged"  # OpenUri support comes from patches/unabridged-open-book.patch
HOME = pathlib.Path(getattr(decky, "DECKY_USER_HOME", "") or pathlib.Path.home()) if decky else pathlib.Path.home()
APP = HOME / ".local/unabridged-remote.app/bin/unabridged-run"  # our patched build
DATA = HOME / ".local/share/Better Audible"  # Unabridged's own folder name
COVERS = HOME / ".cache/Better Audible/Covers"
SETTINGS = pathlib.Path(decky.DECKY_PLUGIN_SETTINGS_DIR if decky else "/tmp/unabridged-remote") / "settings.json"
START_SECONDS = 20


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


async def find_streams():
    """Streams playing now, as {"book": [(index, percent)], "game": [...]}."""
    found = {"book": [], "game": []}
    out = await run("pactl", "--format=json", "list", "sink-inputs")
    try:
        streams = json.loads(out) if out else []
    except ValueError:
        return found
    for stream in streams:
        props = stream.get("properties", {})
        names = {os.path.basename(props.get(key, "")).lower()
                 for key in ("application.process.binary", "application.name")}
        levels = [int(c["value_percent"].rstrip("%")) for c in stream.get("volume", {}).values()]
        kind = "book" if "unabridged" in names else None if names & NOT_GAMES else "game"
        if kind:
            found[kind].append((stream["index"], max(levels, default=100)))
    return found


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def unfinished_books(data=None):
    """Books to offer: started ones by least time left, then unstarted by length.

    Read from Unabridged's saved library, using its rules for finished books
    and for when a place saved here beats Audible's figure.
    """
    accounts = (data or DATA) / "Accounts"
    try:
        account = accounts / (accounts / "last-account").read_text().strip()
    except OSError:
        return []
    library = read_json(account / "library.json") or {}
    pending = read_json(account / "finished-pending.json") or {}
    books = []
    for item in library.get("items", []):
        status = item.get("listening_status") or {}
        asin, minutes = item.get("asin"), item.get("runtime_length_min")
        finished = item.get("is_finished") or status.get("is_finished")
        if isinstance(pending, dict) and isinstance(pending.get(asin), bool):
            finished = pending[asin]
        if not asin or not minutes or finished:
            continue
        percent = item.get("percent_complete")
        if percent is None:
            percent = status.get("percent_complete") or 0
        saved = read_json(account / "Positions" / f"{asin}.json")
        if saved:
            local = min(100, saved.get("millis", 0) / (minutes * 600))
            if saved.get("pending") or local > percent:
                percent = local
        percent = max(0, min(100, percent))
        books.append({
            "asin": asin,
            "title": item.get("title") or "Untitled",
            "author": ", ".join(a.get("name", "") for a in item.get("authors") or []),
            "percent": round(percent),
            "minutesLeft": round(minutes * (1 - percent / 100)),
            "started": percent > 0,
        })
    return sorted(books, key=lambda b: (not b["started"], b["minutesLeft"], b["title"]))


def cover(asin, data=None, covers=None):
    """A book's cover: Unabridged's saved copy, else Audible's public image."""
    if not str(asin).isalnum():
        return ""
    try:
        image = ((covers or COVERS) / f"{asin}.image").read_bytes()
        kind = "png" if image.startswith(b"\x89PNG") else "webp" if image[8:12] == b"WEBP" else "jpeg"
        return f"data:image/{kind};base64,{base64.b64encode(image).decode()}"
    except OSError:
        pass
    accounts = (data or DATA) / "Accounts"
    try:
        library = read_json(accounts / (accounts / "last-account").read_text().strip() / "library.json") or {}
    except OSError:
        return ""
    for item in library.get("items", []):
        if item.get("asin") == asin:
            url = (item.get("product_images") or {}).get("500", "")
            return url if url.startswith("https://m.media-amazon.com/") else ""
    return ""


def display_env():
    """The display Steam uses; Decky's own service has none."""
    wanted = ("DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
    for proc in pathlib.Path("/proc").iterdir():
        try:
            if not proc.name.isdigit() or (proc / "comm").read_text().strip() != "steam":
                continue
            pairs = (proc / "environ").read_bytes().decode("utf-8", "replace").split("\0")
        except OSError:
            continue
        env = dict(pair.split("=", 1) for pair in pairs if "=" in pair)
        if env.get("DISPLAY"):
            return {key: env[key] for key in wanted if key in env}
    return {}


class Plugin:
    app = None
    timer = None
    timer_ends = 0.0

    async def _unload(self):
        self._cancel_timer()

    async def get_state(self):
        if self.app:
            self.app.poll()  # reap it once closed
        name, streams = await asyncio.gather(find_player(), find_streams())
        volume = {kind: max((level for _, level in found), default=None) for kind, found in streams.items()}
        missing = {"available": False, "timer": self._timer_left(), "gameVolume": volume["game"]}
        if not name:
            return missing
        props, position = await asyncio.gather(
            bus("call", name, PATH, "org.freedesktop.DBus.Properties", "GetAll", "s", PLAYER),
            bus("get-property", name, PATH, PLAYER, "Position"))
        data = unwrap(props)
        if not data:
            return missing
        data = unwrap(data[0]) if isinstance(data, list) else data
        # The patched app is on the bus before any book is loaded.
        if data.get("PlaybackStatus") == "Stopped":
            return missing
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
            "asin": (str(meta.get("mpris:trackid", "")).split("/book/") + [""])[1].split("/")[0],
            "volume": volume["book"],
            "gameVolume": volume["game"],
            "timer": self._timer_left(),
        }

    async def get_prompt(self):
        """What the launch prompt needs. Not ready means let the game start."""
        books = await asyncio.to_thread(unfinished_books)
        enabled = (read_json(SETTINGS) or {}).get("ask_on_launch", True)
        state = await self.get_state()
        return {
            "enabled": enabled,
            "ready": bool(enabled and books and APP.exists() and not state.get("playing")),
            "books": books,
        }

    async def set_ask_on_launch(self, enabled):
        SETTINGS.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS.write_text(json.dumps({"ask_on_launch": bool(enabled)}))
        return True

    async def play_book(self, asin):
        """Start a book, opening Unabridged first if needed. Returns "" or what went wrong."""
        if not str(asin).isalnum():
            return "That book can't be opened."
        name = await find_player()
        if not name:
            env = child_env() | display_env()
            env.pop("WAYLAND_DISPLAY", None)
            try:
                # Not asyncio's version, which kills the app when its event loop closes.
                self.app = subprocess.Popen(
                    [str(APP)], env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError as error:
                log.warning("Unabridged: %s", error)
                return "Unabridged couldn't start."
            ends = time.monotonic() + START_SECONDS
            while not name and time.monotonic() < ends:
                await asyncio.sleep(0.5)
                name = await find_player()
            if not name:
                return "Unabridged didn't start in time."
        schemes = unwrap(await bus("get-property", name, PATH, "org.mpris.MediaPlayer2", "SupportedUriSchemes"))
        if SCHEME not in (schemes or []):
            return "This version of Unabridged can't open a chosen book."
        if await bus("call", name, PATH, PLAYER, "OpenUri", "s", f"{SCHEME}:{asin}") is None:
            return "Unabridged didn't respond."
        return ""

    async def control(self, action):
        if action not in ACTIONS:
            return False
        return await self._call(ACTIONS[action])

    async def skip(self, seconds):
        seconds = max(-600, min(600, int(seconds)))
        return await self._call("Seek", "x", str(seconds * 1_000_000))

    async def chapter(self, which):
        """Back to the start of this chapter, or on to the next one."""
        state = await self.get_state()
        if not state.get("length"):
            return False
        seconds = state["length"] - state["position"] + 0.5 if which == "next" else -state["position"]
        return await self._call("Seek", "x", str(int(seconds * 1e6)))

    async def get_cover(self, asin):
        return await asyncio.to_thread(cover, asin)

    async def seek_to(self, track, seconds):
        return await self._call("SetPosition", "ox", str(track), str(max(0, int(float(seconds) * 1e6))))

    async def set_volume(self, percent, kind="book"):
        streams = (await find_streams()).get(kind)
        if not streams:
            return False
        level = max(0, min(100, int(percent)))
        done = [await run("pactl", "set-sink-input-volume", str(index), f"{level}%") for index, _ in streams]
        return None not in done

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
