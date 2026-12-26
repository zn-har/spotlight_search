# Spotlight for GNOME/X11

Super+Space opens a search box for apps, files and folders (by name), math and web search.
Close with Esc, Super+Space, or a click outside.

## Setup

1. Put this folder at `~/work/tools/spotlight_search`.
2. Copy `spotlight.desktop` to `~/.config/autostart/` (fix the path inside if your home differs).
3. Free Super+Space:
   `gsettings set org.gnome.desktop.wm.keybindings switch-input-source "['XF86Keyboard']"`
4. In Settings > Keyboard > Custom Shortcuts, bind Super+Space to
   `/usr/bin/python3 /home/<you>/work/tools/spotlight_search/spotlight.py`

## Stop

    /usr/bin/python3 ~/work/tools/spotlight_search/spotlight.py --quit

Run this after editing the code, so the next Super+Space loads the new version.
