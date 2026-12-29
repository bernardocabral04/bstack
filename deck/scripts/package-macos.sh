#!/bin/sh
# Build a local, ad-hoc signed application. No installer or Apple account required.
set -eu
cd "$(dirname "$0")/.."
case "${1-}" in
    --debug) mode=debug; set -- ;;
    "") mode=release; set -- --release ;;
    *) echo "Usage: $0 [--debug]" >&2; exit 2 ;;
esac
cargo build --locked --target-dir target -j 2 "$@"
out=target/$mode
work=$(mktemp -d "$out/.deck-bundle.XXXXXX")
trap 'rm -rf "$work"' EXIT
contents="$work/Deck.app/Contents"
mkdir -p "$contents/MacOS" "$contents/Resources" "$work/Deck.iconset"
cp assets/providers/LICENSE "$contents/Resources/LobeIcons-LICENSE.txt"
cp "$out/deck" "$contents/MacOS/deck"
for n in 16 32 128 256 512; do
    sips -z "$n" "$n" assets/Deck.png --out "$work/Deck.iconset/icon_${n}x${n}.png" >/dev/null
    sips -z "$((2*n))" "$((2*n))" assets/Deck.png --out "$work/Deck.iconset/icon_${n}x${n}@2x.png" >/dev/null
done
iconutil -c icns "$work/Deck.iconset" -o "$contents/Resources/Deck.icns"
version=$(awk -F '"' '/^version =/ {print $2; exit}' Cargo.toml)
cat > "$contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Deck</string>
  <key>CFBundleDisplayName</key><string>Deck</string>
  <key>CFBundleIdentifier</key><string>dev.bstack.deck</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>deck</string>
  <key>CFBundleIconFile</key><string>Deck.icns</string>
  <key>CFBundleShortVersionString</key><string>$version</string>
  <key>CFBundleVersion</key><string>$version</string>
  <key>NSHighResolutionCapable</key><true/>
</dict></plist>
PLIST
plutil -lint "$contents/Info.plist"
codesign --force --sign - "$work/Deck.app"
codesign --verify --deep --strict "$work/Deck.app"
if [ -e "$out/Deck.app" ]; then
    mv "$out/Deck.app" "$work/previous.app"
fi
mv "$work/Deck.app" "$out/Deck.app"
echo "Built $out/Deck.app"
