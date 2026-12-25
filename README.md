# Unabridged Remote

Decky plugin: Quick Access controls for the [Unabridged](https://github.com/hk-vk/unabridged)
audiobook app while a game is running. Play/pause, 30-second skips, chapter seeking, a book
volume separate from the game's, and a sleep timer.

When a game starts it asks whether to play a book, listing unfinished ones by least time left,
then unstarted ones. Starting a chosen book needs Unabridged built with
`patches/unabridged-open-book.patch` (against commit b2aa3a0, built by `patches/build.sh`); the rest works with the stock app.

It holds no Audible login. Its only network use is showing public cover images from Amazon that
Unabridged has not saved yet. It talks to Unabridged over MPRIS
(`busctl`) and sets its volume with `pactl`. The volume slider shows only while a book plays.

    npm install && npm run typecheck && npm run build
    python package.py                                     # release/unabridged-remote.zip
    dbus-run-session -- python3 -m unittest discover -s tests -v   # Linux, needs python3-dbus, python3-gi

Install: Decky > Settings > Developer > Install Plugin from ZIP.
