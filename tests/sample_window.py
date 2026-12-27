"""A small window for the Linux tests. Needs the system packages python3-gi and GTK 3."""

import sys

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk  # noqa: E402

window = Gtk.Window(title=sys.argv[1])
window.set_default_size(420, 200)
box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
entry = Gtk.Entry()
entry.get_accessible().set_name("SampleBox")
button = Gtk.Button(label="Apply")
button.connect("clicked", lambda _: button.set_label("Applied"))
box.add(entry)
box.add(button)
window.add(box)
window.connect("destroy", Gtk.main_quit)
window.show_all()
Gtk.main()
