"""Finder layout used by dmgbuild."""
import os

app = os.path.abspath("Move & Copy.app")
files = [app]
symlinks = {"Applications": "/Applications"}
format = "UDZO"
icon_locations = {"Move & Copy.app": (146, 138), "Applications": (462, 138)}
window_rect = ((200, 200), (608, 290))
icon_size = 108
text_size = 14
background = "#f1f5ff"
show_toolbar = False
show_sidebar = False
