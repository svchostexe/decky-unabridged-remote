"""Decky backend: drives Unabridged over MPRIS, and its volume through pactl."""
import asyncio
import base64
import hashlib
import json
import os
import pathlib
import re
import subprocess
import tempfile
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
CODECS = APP.parent.parent / "lib/gstreamer-1.0"  # unabridged-run adds it to GStreamer's
DECODER = "libgstlibav.so"
MP4 = pathlib.Path("/usr/lib/gstreamer-1.0/libgstisomp4.so")
# GStreamer's MP4 reader refuses a track of more than 6,553,600 audio frames, about
# 42 hours: cmp $0x63ffff, <register>; ja <too big>
FRAME_LIMIT = re.compile(rb"(\x3d|\x81[\xf8-\xff])\xff\xff\x63\x00(?=\x0f\x87)")
DATA = HOME / ".local/share/Better Audible"  # Unabridged's own folder name
COVERS = HOME / ".cache/Better Audible/Covers"
SETTINGS = pathlib.Path(decky.DECKY_PLUGIN_SETTINGS_DIR if decky else "/tmp/unabridged-remote") / "settings.json"
START_SECONDS = 20
MIX_SECONDS = 5
SIDE_SECONDS = 5
SIDES = ("both", "left", "right")


def rewind_for(away):
    """Seconds to go back after `away` seconds without the book."""
    return 0 if away < 10 else 10 if away < 3600 else 30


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


async def run(*command, timeout=4, **extra):
    """Run a command; return its stdout, or None if it failed or hung."""
    try:
        process = await asyncio.create_subprocess_exec(
            *command, env=child_env() | extra,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except OSError as error:
        log.warning("%s: %s", command[0], error)
        return None
    try:
        out, err = await asyncio.wait_for(process.communicate(), timeout)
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


async def list_audio(what):
    out = await run("pactl", "--format=json", "list", what)
    try:
        return json.loads(out) if out else []
    except ValueError:
        return []


def kind_of(stream):
    props = stream.get("properties", {})
    names = {os.path.basename(props.get(key, "")).lower()
             for key in ("application.process.binary", "application.name")}
    return "book" if "unabridged" in names else None if names & NOT_GAMES else "game"


def levels_of(stream):
    return {side: int(c["value_percent"].rstrip("%")) for side, c in stream.get("volume", {}).items()}


async def find_streams():
    """Streams playing now, as {"book": [(index, percent)], "game": [...]}."""
    found = {"book": [], "game": []}
    for stream in await list_audio("sink-inputs"):
        kind = kind_of(stream)
        if kind:
            found[kind].append((stream["index"], max(levels_of(stream).values(), default=100)))
    return found


def split(level, side=None):
    """(left, right) volume for a book kept to one side, or on both."""
    return (0 if side == "right" else level, 0 if side == "left" else level)


async def listen(changed):
    """Set `changed` whenever a stream starts, moves or changes volume."""
    try:
        process = await asyncio.create_subprocess_exec(
            "pactl", "subscribe", env=child_env(), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    except OSError as error:
        log.warning("pactl: %s", error)
        return
    try:
        while line := await process.stdout.readline():
            if b"on sink-input " in line and b"'remove'" not in line:
                changed.set()
    finally:
        if process.returncode is None:
            process.kill()


async def speaker_sinks():
    """Outputs that are built-in speakers, not headphones, Bluetooth or a TV."""
    return {sink["index"] for sink in await list_audio("sinks") if "speaker" in str(sink.get("active_port")).lower()}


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


def put(target, data):
    """Write a plugin file whole, so the app never loads half of one."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fresh = target.with_suffix(".new")
    fresh.write_bytes(data)
    fresh.chmod(0o755)
    fresh.replace(target)


def allow_long_books(source=None, folder=None):
    """Give the app a copy of SteamOS's MP4 plugin that takes books up to about 108 hours."""
    target = (folder or CODECS) / MP4.name
    try:
        original = (source or MP4).read_bytes()
    except OSError:
        return False
    raised, places = FRAME_LIMIT.subn(lambda found: found[1] + b"\xff\xff\xff\x00", original)
    if places != 2:
        # A GStreamer we don't know: better its own plugin than an old copy.
        target.unlink(missing_ok=True)
        log.warning("Books over 42 hours may not play: found the frame limit in %d places, not 2", places)
        return False
    if not target.exists() or target.read_bytes() != raised:
        put(target, raised)
        log.info("Raised the book length limit")
    return True


async def has_decoder(folder):
    """Whether this GStreamer can decode a book, with the plugins in `folder`."""
    with tempfile.TemporaryDirectory() as scratch:
        return await run("gst-inspect-1.0", "avdec_aac", timeout=30,
                         GST_PLUGIN_PATH_1_0=str(folder), GST_REGISTRY=f"{scratch}/registry") is not None


async def fetch_decoder():
    """Install the AAC decoder that matches SteamOS's GStreamer. Returns "" or what went wrong."""
    listed = await run("pacman", "-Sp", "--print-format", "%r %n-%v %l", "gst-libav", timeout=15)
    rows = [line.split(" ") for line in (listed or "").splitlines()]
    row = next((r for r in rows if len(r) == 3 and r[1].startswith("gst-libav-") and r[2].startswith("https://")), None)
    if not row:
        return "SteamOS doesn't list the audio decoder books need."
    repo, package, url = row
    # The checksum comes with SteamOS, not with the download.
    where = (await run("pacman-conf", "DBPath") or "").strip()
    about = await run("bsdtar", "-xOf", f"{where}/sync/{repo}.db", f"{package}/desc", timeout=15)
    checksum = re.search(r"%SHA256SUM%\n([0-9a-f]{64})\n", about or "")
    if not checksum:
        return "The audio decoder's checksum is missing, so it wasn't installed."
    with tempfile.TemporaryDirectory() as scratch:
        scratch = pathlib.Path(scratch)
        archive = scratch / "package"
        if await run("curl", "-fsSL", "--proto", "=https", "--max-time", "60", "-o", str(archive), url, timeout=65) is None:
            return "The audio decoder books need couldn't be downloaded."
        if hashlib.sha256(archive.read_bytes()).hexdigest() != checksum[1]:
            return "The audio decoder's checksum is wrong, so it wasn't installed."
        inside = f"usr/lib/gstreamer-1.0/{DECODER}"
        await run("bsdtar", "-xf", str(archive), "-C", str(scratch), inside, timeout=15)
        found = scratch / inside
        if not found.is_file() or not await has_decoder(found.parent):
            return "The audio decoder doesn't work with this version of SteamOS."
        put(CODECS / DECODER, found.read_bytes())
    log.info("Installed the AAC decoder from %s", package)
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


def settings():
    saved = read_json(SETTINGS)
    return saved if isinstance(saved, dict) else {}


def save_settings(**changes):
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    fresh = SETTINGS.with_suffix(".new")
    fresh.write_text(json.dumps(settings() | changes))
    fresh.replace(SETTINGS)


def game_settings(game):
    return (settings().get("games") or {}).get(game) or {}


def save_game(game, **changes):
    games = settings().get("games") or {}
    games[game] = (games.get(game) or {}) | changes
    save_settings(games=games)


class Plugin:
    app = None
    heard = None  # (asin, when it was last seen playing)
    rewinder = None
    game = ""
    mixer = None
    with_book = False  # a book has played during this game
    mixed = frozenset()  # streams whose saved volume has been set
    timer = None
    timer_ends = 0.0
    sider = None
    fixer = None
    problem = ""  # why books can't play
    one_sided = {}  # book streams with one side off: index -> the side that plays

    def __init__(self):
        self.levels = asyncio.Lock()
        self.fixing = asyncio.Lock()

    async def _main(self):
        self._watch_side()
        self.fixer = asyncio.create_task(self.set_up())

    async def set_up(self):
        """Put right what SteamOS lacks, or what its last update broke."""
        async with self.fixing:
            if not APP.exists():
                return True
            try:
                await asyncio.to_thread(allow_long_books)
                self.problem = "" if await has_decoder(CODECS) else await fetch_decoder()
            except Exception:
                log.exception("Could not set up the audio plugins")
                self.problem = "The audio decoder couldn't be set up."
            if self.problem:
                log.warning("%s", self.problem)
            return not self.problem

    async def _uninstall(self):
        # SteamOS remembers the book's levels, so don't leave it on one side.
        await self._apply_side("both")

    async def _unload(self):
        self._cancel_timer()
        self._note_stopped()
        for task in (self.mixer, self.rewinder, self.sider, self.fixer):
            if task:
                task.cancel()

    async def get_state(self):
        state = await self._read_state()
        playing = state.get("asin") if state.get("playing") else None
        if self.heard and self.heard[0] != playing:
            self._note_stopped()
        if playing:
            self.heard = (playing, time.time())
            self.with_book = True
        return state

    def _note_stopped(self):
        if self.heard:
            asin, at = self.heard
            self.heard = None
            save_settings(last={"asin": asin, "at": at})

    async def _read_state(self):
        if self.app:
            self.app.poll()  # reap it once closed
        name, streams = await asyncio.gather(find_player(), find_streams())
        volume = {kind: max((level for _, level in found), default=None) for kind, found in streams.items()}
        missing = {"available": False, "timer": self._timer_left(), "gameVolume": volume["game"],
                   "side": self._side(), "problem": self.problem}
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
            "side": self._side(),
            "problem": self.problem,
            "timer": self._timer_left(),
        }

    async def get_prompt(self):
        """What the launch prompt needs. Not ready means let the game start."""
        books = await asyncio.to_thread(unfinished_books)
        state = await self.get_state()
        saved = settings()
        enabled = saved.get("ask_on_launch", True)
        last = (saved.get("last") or {}).get("asin")
        return {
            "enabled": enabled,
            "ready": bool(enabled and books and APP.exists() and not state.get("playing")),
            "books": books,
            "last": last if any(book["asin"] == last for book in books) else "",
            "quiet": [game for game, own in (saved.get("games") or {}).items() if own.get("ask") is False],
        }

    async def set_ask_on_launch(self, enabled):
        save_settings(ask_on_launch=bool(enabled))
        return True

    async def set_ask_for_game(self, game, ask):
        save_game(str(game), ask=bool(ask))
        return True

    async def set_game(self, game):
        """The app id of the game being played, or "" for none."""
        game = str(game or "")
        if game != self.game:
            self.game, self.with_book, self.mixed = game, False, frozenset()
        if self.game and (self.mixer is None or self.mixer.done()):
            self.mixer = asyncio.create_task(self._keep_mix())
        return True

    async def _keep_mix(self):
        """Give each new stream of the game, and the book, its saved volume."""
        while self.game:
            try:
                await self._apply_mix()
            except Exception:
                log.exception("Could not set the saved volumes")
            await asyncio.sleep(MIX_SECONDS)

    async def _apply_mix(self):
        game = self.game
        mix = game_settings(game).get("mix")
        if not mix:
            return
        if not self.with_book:
            await self.get_state()
        # SteamOS remembers a game's volume, so without a book it goes back up.
        want = {kind: mix.get(kind) for kind in ("book", "game")} if self.with_book else {
            "game": mix.get("solo", 100) if "game" in mix else None}
        for kind, streams in (await find_streams()).items():
            for index, _ in streams:
                key = (self.with_book, index)
                if want.get(kind) is None or key in self.mixed or game != self.game:
                    continue
                if await self._set_level(index, want[kind]):
                    self.mixed |= {key}

    async def play_book(self, asin):
        """Start a book, opening Unabridged first if needed. Returns "" or what went wrong."""
        if not str(asin).isalnum():
            return "That book can't be opened."
        state = await self.get_state()
        if state.get("asin") == asin:
            return "" if state["playing"] or await self.control("play") else "Unabridged didn't respond."
        last = settings().get("last") or {}
        back = rewind_for(time.time() - last.get("at", 0)) if last.get("asin") == asin else 0
        before = {index for index, _ in (await find_streams())["book"]}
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
        if self.rewinder:
            self.rewinder.cancel()
        self.rewinder = asyncio.create_task(self._rewind_once_playing(asin, back, before)) if back else None
        return ""

    async def _rewind_once_playing(self, asin, back, before):
        # A seek is lost until the book has a sound stream of its own.
        ends = time.monotonic() + 60
        while time.monotonic() < ends:
            state = await self.get_state()
            streams = {index for index, _ in (await find_streams())["book"]}
            if state.get("asin") == asin and state.get("playing") and streams - before:
                await self.skip(-back)
                return
            await asyncio.sleep(0.5)

    async def control(self, action):
        if action not in ACTIONS:
            return False
        state = await self.get_state()
        if action == "toggle":
            action = "pause" if state.get("playing") else "play"
        if action == "play" and state["available"] and not state["playing"]:
            last = settings().get("last") or {}
            back = rewind_for(time.time() - last.get("at", 0)) if last.get("asin") == state["asin"] else 0
            if back:
                await self.skip(-back)
        done = await self._call(ACTIONS[action])
        if done and action == "pause":
            self._note_stopped()
        return done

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
        done = [await self._set_level(index, level) for index, _ in streams]
        if self.game and all(done):
            # The game's volume is kept apart for playing with and without a book.
            key = "solo" if kind == "game" and not self.with_book else kind
            save_game(self.game, mix=(game_settings(self.game).get("mix") or {}) | {key: level})
        return all(done)

    async def _set_level(self, index, level):
        async with self.levels:
            side = self.one_sided.get(index)
            sides = [f"{one}%" for one in split(level, side)] if side else [f"{level}%"]
            return await run("pactl", "set-sink-input-volume", str(index), *sides) is not None

    def _side(self):
        saved = settings()
        side = saved.get("side", "left" if saved.get("left_only") else "both")  # left_only: v0.6.0
        return side if side in SIDES else "both"

    def _uneven(self):
        saved = settings()
        return bool(saved.get("uneven", "left_only" in saved))

    async def set_side(self, side):
        """Which built-in speaker plays the book: "both", "left" or "right"."""
        if side not in SIDES:
            return False
        # SteamOS starts the next book at the last one's levels, so going back to
        # both sides isn't done until a book has been put right.
        save_settings(side=side, uneven=side != "both" or self._uneven())
        self._watch_side()
        return await self._apply_side(side)

    def _watch_side(self):
        if (self._side() != "both" or self._uneven()) and (self.sider is None or self.sider.done()):
            self.sider = asyncio.create_task(self._keep_side())

    async def _keep_side(self):
        """Follow new book streams, and headphones coming and going."""
        changed = asyncio.Event()
        listener = None
        try:
            while (side := self._side()) != "both" or self._uneven():
                if listener is None or listener.done():
                    listener = asyncio.create_task(listen(changed))
                changed.clear()
                try:
                    await self._apply_side(side)
                except Exception:
                    log.exception("Could not set the book's side")
                try:
                    # Checked now and then too, in case an event was missed.
                    await asyncio.wait_for(changed.wait(), SIDE_SECONDS)
                except asyncio.TimeoutError:
                    pass
        finally:
            if listener:
                listener.cancel()

    async def _apply_side(self, side):
        """Keep the book to one side on the speakers, and on both elsewhere."""
        async with self.levels:
            books = {stream["index"]: stream for stream in await list_audio("sink-inputs")
                     if kind_of(stream) == "book" and list(levels_of(stream)) == ["front-left", "front-right"]}
            speakers = await speaker_sinks() if books and side != "both" else set()
            self.one_sided = {index: side for index, stream in books.items() if stream.get("sink") in speakers}
            done = True
            for index, stream in books.items():
                left, right = levels_of(stream).values()
                want = split(max(left, right), self.one_sided.get(index))
                if (left, right) != want:
                    sides = [f"{side}%" for side in want]
                    done = await run("pactl", "set-sink-input-volume", str(index), *sides) is not None and done
            if books and done and side == "both" and self._uneven():
                save_settings(uneven=False)
            return done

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
        if not await self.control("pause"):
            log.warning("Sleep timer ended but Unabridged could not be paused")

    def _cancel_timer(self):
        if self.timer:
            self.timer.cancel()
        self.timer = None
        self.timer_ends = 0.0

    def _timer_left(self):
        return max(0, round(self.timer_ends - time.time())) if self.timer_ends else 0
