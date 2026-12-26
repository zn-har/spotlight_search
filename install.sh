#!/bin/sh
# Copy this working copy to where the app runs from, then stop the old instance.
# The next Super+Space starts the new version.
set -e
src=$(cd "$(dirname "$0")" && pwd)
dest="$HOME/.local/share/spotlight"
mkdir -p "$dest" "$HOME/.config/autostart"
[ -f "$dest/spotlight.py" ] && /usr/bin/python3 "$dest/spotlight.py" --quit || true
install -m 644 "$src/spotlight.py" "$dest/spotlight.py"
sed "s#^Exec=.*#Exec=/usr/bin/python3 $dest/spotlight.py --background#" \
    "$src/spotlight.desktop" > "$HOME/.config/autostart/spotlight.desktop"
echo "Installed to $dest"
