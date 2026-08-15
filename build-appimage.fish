#!/usr/bin/env fish
#
# Build a self-contained AppImage (Type 2) with GitHub autoupdate wired in.
#
# Fish, because this only ever runs on the author's machine. The AppRun inside
# the image is bash — that one runs on the user's.
#
# Needs: pyinstaller, appimagetool, zsyncmake.
# Output: PoipikuDownload-x86_64.AppImage (+ .zsync, next to this script)

set -l here (dirname (status --current-filename))
cd $here; or exit 1

set -l APP     PoipikuDownload
set -l VERSION (python3 -c "import poipiku; print(poipiku.VERSION)")
set -l ARCH    x86_64
set -l GH_USER Tamalero
set -l GH_REPO PoipikuDownload

# gh-releases-zsync makes the built image check this repo's *latest* release on
# every update, so 1.0.0 already knows how to find 1.0.1. The filename here must
# match the asset name uploaded to the release, or the check 404s.
set -l UPDATE_INFO "gh-releases-zsync|$GH_USER|$GH_REPO|latest|$APP-$ARCH.AppImage.zsync"

echo "── Building $APP $VERSION ($ARCH)"

for tool in pyinstaller appimagetool zsyncmake
    if not command -q $tool
        echo "  missing: $tool" >&2
        exit 1
    end
end

rm -rf build dist $APP.AppDir
mkdir -p $APP.AppDir/usr/bin

echo "── PyInstaller"
# QtWebEngine is deliberately excluded: it alone is ~194 MB, more than triple
# everything else here. Without it gui.py's webengine_installed() returns False
# and the app points the user at File → Import cookies.txt…, which is a
# supported path, not a broken one.
pyinstaller \
    --noconfirm --clean --log-level WARN \
    --name poipikudownload \
    --windowed \
    --paths . \
    --hidden-import poipiku \
    --hidden-import gui \
    --exclude-module PyQt6.QtWebEngineWidgets \
    --exclude-module PyQt6.QtWebEngineCore \
    --exclude-module PyQt6.QtWebEngineQuick \
    --exclude-module tkinter \
    --exclude-module PIL \
    packaging/entry.py; or exit 1

echo "── AppDir"
cp -a dist/poipikudownload/. $APP.AppDir/usr/bin/
cp packaging/AppRun $APP.AppDir/AppRun
chmod +x $APP.AppDir/AppRun
cp packaging/poipikudownload.desktop $APP.AppDir/
cp packaging/poipikudownload.png $APP.AppDir/
cp packaging/poipikudownload.png $APP.AppDir/.DirIcon

# appimagetool wants the icon discoverable the freedesktop way as well, at
# every size shipped — desktops pick whichever fits the slot they are filling.
mkdir -p $APP.AppDir/usr/share/icons/hicolor/512x512/apps
cp packaging/poipikudownload.png $APP.AppDir/usr/share/icons/hicolor/512x512/apps/
mkdir -p $APP.AppDir/usr/share/icons/hicolor/256x256/apps
cp packaging/poipikudownload-256.png \
   $APP.AppDir/usr/share/icons/hicolor/256x256/apps/poipikudownload.png
mkdir -p $APP.AppDir/usr/share/applications
cp packaging/poipikudownload.desktop $APP.AppDir/usr/share/applications/

echo "── appimagetool (update info: $UPDATE_INFO)"
rm -f $APP-$ARCH.AppImage $APP-$ARCH.AppImage.zsync
set -x ARCH $ARCH
set -x VERSION $VERSION
appimagetool --no-appstream -u "$UPDATE_INFO" $APP.AppDir $APP-$ARCH.AppImage; or exit 1

if not test -f $APP-$ARCH.AppImage.zsync
    echo "  .zsync was not produced — autoupdate would not work" >&2
    exit 1
end

echo
echo "── Done"
ls -lh $APP-$ARCH.AppImage $APP-$ARCH.AppImage.zsync
