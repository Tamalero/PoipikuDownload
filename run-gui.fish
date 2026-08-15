#!/usr/bin/env fish
# Launch the Poipiku Downloader GUI from this project folder.

set -l here (dirname (status --current-filename))
cd $here

if not python3 -c "import PyQt6" 2>/dev/null
    echo "PyQt6 is missing. Install it with:"
    echo "    sudo pacman -S python-pyqt6 python-requests python-cryptography"
    exit 1
end

if not python3 -c "import PyQt6.QtWebEngineWidgets" 2>/dev/null
    echo "Note: QtWebEngine is missing, so the built-in login window is disabled."
    echo "      Install it with: sudo pacman -S python-pyqt6-webengine"
    echo "      Or use File -> Import cookies.txt... instead."
    echo
end

exec python3 gui.py $argv
