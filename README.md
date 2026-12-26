# Spotlight for GNOME/X11

Super+Space opens a search box for apps, files and folders (by name), math and web search.
Close with Esc, Super+Space, or a click outside.

## Setup

Develop in this folder; the app runs from the copy in `~/.local/share/spotlight`.

1. Run `./install.sh`. Run it again after every code change.
2. Free Super+Space:
   `gsettings set org.gnome.desktop.wm.keybindings switch-input-source "['XF86Keyboard']"`
3. In Settings > Keyboard > Custom Shortcuts, bind Super+Space to
   `/usr/bin/python3 /home/<you>/.local/share/spotlight/spotlight.py`

## Stop

    /usr/bin/python3 ~/.local/share/spotlight/spotlight.py --quit
