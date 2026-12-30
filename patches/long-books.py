#!/usr/bin/env python3
"""Let Unabridged play books longer than about 42 hours. Run it on the Deck.

GStreamer's MP4 reader refuses a track with more than 6,553,600 audio frames
(QTDEMUX_MAX_SAMPLE_INDEX_SIZE, 200 MB), and the book then never starts. This
puts a copy of SteamOS's own plugin, with the limit raised to 16,777,215 frames
(about 108 hours), in the app's plugin folder. SteamOS's file isn't changed.
To undo it, delete the copy.
"""
import pathlib
import re
import sys

SOURCE = pathlib.Path("/usr/lib/gstreamer-1.0/libgstisomp4.so")
TARGET = pathlib.Path.home() / ".local/unabridged-remote.app/lib/gstreamer-1.0/libgstisomp4.so"
# cmp $0x63ffff, <register>; ja <too big>
LIMIT = re.compile(rb"(\x3d|\x81[\xf8-\xff])\xff\xff\x63\x00(?=\x0f\x87)")


def main():
    target = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else TARGET
    patched, count = LIMIT.subn(lambda found: found[1] + b"\xff\xff\xff\x00", SOURCE.read_bytes())
    if count != 2:
        sys.exit(f"Expected the limit in 2 places, found {count}. Nothing was changed.")
    fresh = target.with_suffix(".new")
    fresh.write_bytes(patched)
    fresh.chmod(0o755)
    fresh.replace(target)
    print(f"Wrote {target}. Restart Unabridged to use it.")


if __name__ == "__main__":
    main()
