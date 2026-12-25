"""Stands in for Unabridged on the session bus (behaviour from its media/linux.rs)."""
import dbus
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

PLAYER = "org.mpris.MediaPlayer2.Player"
TRACK = "/app/unabridged/book/1"


class Player(dbus.service.Object):
    playing, position, title = True, 100_000_000, "Chapter 3: Größe"

    def properties(self):
        return dbus.Dictionary({
            "PlaybackStatus": "Stopped" if not self.title else "Playing" if self.playing else "Paused",
            "Position": dbus.Int64(self.position),
            "SupportedUriSchemes": dbus.Array(["unabridged"], signature="s"),
            "Metadata": dbus.Dictionary({
                "mpris:trackid": dbus.ObjectPath(TRACK),
                "mpris:length": dbus.Int64(1_800_000_000),
                "xesam:title": self.title,
                "xesam:album": "The Goal",
                "xesam:albumArtist": dbus.Array(["Eliyahu Goldratt"], signature="s"),
            }, signature="sv"),
        }, signature="sv")

    @dbus.service.method("org.freedesktop.DBus.Properties", in_signature="s", out_signature="a{sv}")
    def GetAll(self, _):
        return self.properties()

    @dbus.service.method("org.freedesktop.DBus.Properties", in_signature="ss", out_signature="v")
    def Get(self, _, name):
        return self.properties()[name]

    @dbus.service.method(PLAYER)
    def Play(self):
        self.playing = True

    @dbus.service.method(PLAYER)
    def Pause(self):
        self.playing = False

    @dbus.service.method(PLAYER)
    def PlayPause(self):
        self.playing = not self.playing

    @dbus.service.method(PLAYER, in_signature="x")
    def Seek(self, offset):
        self.position = max(0, self.position + int(offset))

    @dbus.service.method(PLAYER, in_signature="s")
    def OpenUri(self, uri):
        self.title, self.playing = str(uri).removeprefix("unabridged:none"), True

    @dbus.service.method(PLAYER, in_signature="ox")
    def SetPosition(self, track, position):
        if track == TRACK:
            self.position = int(position)


dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
name = dbus.service.BusName("org.mpris.MediaPlayer2.unabridged", dbus.SessionBus())
player = Player(name, "/org/mpris/MediaPlayer2")
GLib.MainLoop().run()
