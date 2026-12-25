# Unabridged Remote

Decky plugin: Quick Access controls for the [Unabridged](https://github.com/hk-vk/unabridged)
audiobook app while a game is running. Play/pause, 30-second skips, chapter seeking, separate book
and game volumes, and a sleep timer.

When a game starts it asks whether to play a book, listing unfinished ones by least time left,
then unstarted ones, with the last one played on top. A book picked there pauses when the game closes.
You can turn the question off for one game. Each game remembers its own book and game volumes, and
resuming after a break goes back 10 seconds, or 30 after an hour. Starting a chosen book needs Unabridged built with
`patches/unabridged-open-book.patch` (against commit b2aa3a0, built by `patches/build.sh`); the rest works with the stock app.

It holds no Audible login. Its only network use is showing public cover images from Amazon that
Unabridged has not saved yet. It talks to Unabridged over MPRIS
(`busctl`) and sets its volume with `pactl`. The volume slider shows only while a book plays.

    npm install && npm run typecheck && npm run build
    python package.py                                     # release/unabridged-remote.zip
    dbus-run-session -- python3 -m unittest discover -s tests -v   # Linux, needs python3-dbus, python3-gi

Install: Decky > Settings > Developer > Install Plugin from ZIP.

SteamOS has no AAC decoder, which Unabridged needs. `patches/unabridged-run` looks for one
(`libgstlibav.so`, from Arch's gst-libav matching SteamOS's GStreamer) in the app's `lib/gstreamer-1.0`.

Not affiliated with Audible or Unabridged. Written mostly by Claude (Anthropic's AI), directed and
tested by a human. Decky's plugin store doesn't accept AI-written plugins, so this one isn't there.
MIT licensed; `patches/*.patch` changes Unabridged, which is MIT or Apache-2.0.
