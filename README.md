# Unabridged Remote

Decky plugin: Quick Access controls for the [Unabridged](https://github.com/hk-vk/unabridged)
audiobook app while a game is running. Play/pause, 30-second skips, chapter seeking, separate book
and game volumes, and a sleep timer. It can also keep the book on the left or
right speaker, for a Deck with a bad one; headphones still get both sides.
Before uninstalling, set it back to both while a book is open, or SteamOS may keep the old setting.

When a game starts it asks whether to play a book, listing unfinished ones by least time left,
then unstarted ones, with the last one played on top. A book picked there pauses when the game closes.
You can turn the question off for one game. Each game remembers its own book and game volumes, and
resuming after a break goes back 10 seconds, or 30 after an hour. Starting a chosen book needs Unabridged built with
`patches/unabridged-open-book.patch` (against commit b2aa3a0, built by `patches/build.sh`); the rest works with the stock app.

It holds no Audible login. Its only network uses are public cover images from Amazon that
Unabridged has not saved yet, and the audio decoder from Valve (see Setup). It talks to Unabridged over MPRIS
(`busctl`) and sets its volume with `pactl`. The volume slider shows only while a book plays.

## Setup

It takes a Linux machine (or WSL) with Rust to build the patched app, and Decky Loader on the Deck.
Tested on one Steam Deck, SteamOS 3.10.3.

1. **Build the patched Unabridged** on the Linux machine, with
   [Unabridged's own build requirements](https://github.com/hk-vk/unabridged) installed (no Vulkan needed).
   Start in this repo's folder:

       git clone https://github.com/hk-vk/unabridged ../unabridged
       git -C ../unabridged checkout b2aa3a0e48ac4fc35f4cb2b6f279b9f6ae498e06
       git -C ../unabridged apply "$PWD/patches/unabridged-open-book.patch"
       sh patches/build.sh ../unabridged "$PWD/unabridged-remote-app.tar.gz"

2. **Unpack it on the Deck**, after copying it to Downloads:

       tar -xzf ~/Downloads/unabridged-remote-app.tar.gz -C ~/.local

3. **Sign in.** In Desktop Mode, add `~/.local/unabridged-remote.app/bin/unabridged-run` to Steam as a
   non-Steam game named "Unabridged", open it and sign in to Audible. Keep "Unabridged" in the name, so
   the plugin knows not to ask about a book when you open it.
4. **Install the plugin:** Decky > Settings > Developer > Install Plugin from ZIP, with
   `unabridged-remote.zip` from this repo's releases.

The plugin sets up the rest each time it starts, without root and only inside the app's own folder, so
it also recovers after a SteamOS update:

- **AAC decoder.** SteamOS has none. The plugin downloads `gst-libav` from Valve's package repo and
  checks it against the checksum that comes with SteamOS. If that fails, the panel says so and offers a retry.
- **Books over about 42 hours.** SteamOS's GStreamer refuses them. The plugin gives the app a copy of
  its MP4 plugin with the limit raised to about 108 hours.

If a game won't launch, turn off "Ask when a game starts" in the plugin's panel.

## Development

    npm install && npm run typecheck && npm run build
    python package.py                                     # release/unabridged-remote.zip
    dbus-run-session -- python3 -m unittest discover -s tests -v   # Linux, needs python3-dbus, python3-gi

Not affiliated with Audible or Unabridged. Written mostly by Claude (Anthropic's AI), directed and
tested by a human. Decky's plugin store doesn't accept AI-written plugins, so this one isn't there.
MIT licensed; `patches/*.patch` changes Unabridged, which is MIT or Apache-2.0.
