#!/bin/bash
# Builds "MIDI Organ Studio.app" on a Mac. It needs Rust (https://rustup.rs) and the Xcode command line tools.
# With --universal the app runs on both Apple and Intel processors.
set -euo pipefail
cd "$(dirname "$0")"
export MACOSX_DEPLOYMENT_TARGET=11.0
version=$(sed -n 's/^version = "\(.*\)"/\1/p' Cargo.toml | head -1)
if [ "${1:-}" = --universal ]; then
  rustup target add aarch64-apple-darwin x86_64-apple-darwin
  cargo build --release --locked --target aarch64-apple-darwin --target x86_64-apple-darwin
else
  cargo build --release --locked
fi
app="target/MIDI Organ Studio.app"
rm -rf "$app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources/studio"
if [ "${1:-}" = --universal ]; then
  lipo -create -output "$app/Contents/MacOS/organ-studio" target/{aarch64,x86_64}-apple-darwin/release/organ-studio
else
  cp target/release/organ-studio "$app/Contents/MacOS/"
fi
cp ../MIDI_Organ_Studio_v052.html ../*.py ../COPYRIGHT "$app/Contents/Resources/studio/"
mkdir "$app/Contents/Resources/studio/tools"
cp ../tools/*.py "$app/Contents/Resources/studio/tools/"
cat > "$app/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleName</key><string>MIDI Organ Studio</string>
<key>CFBundleIdentifier</key><string>io.github.mbiehl66.midi-organ-studio</string>
<key>CFBundleExecutable</key><string>organ-studio</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>$version</string>
<key>CFBundleVersion</key><string>$version</string>
<key>LSMinimumSystemVersion</key><string>11.0</string>
<key>NSHighResolutionCapable</key><true/>
<key>NSMicrophoneUsageDescription</key><string>To record your organ when you calibrate its stops.</string>
<key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict></plist>
PLIST
codesign --force --sign - "$app"
echo "Built: $PWD/$app"
