#!/bin/bash
# Refresh the bundled YouTube downloader (yt-dlp) and the JavaScript engine it needs (QuickJS-NG).
# Run it when YouTube downloads stop working, then commit src/vendor.
set -euo pipefail
cd "$(dirname "$0")/../src/vendor"
get() { curl -fsSL --retry 3 -o "$2.new" "$1"; }
YT=https://github.com/yt-dlp/yt-dlp/releases/latest/download
get "$YT/yt-dlp" yt-dlp
want=$(curl -fsSL "$YT/SHA2-256SUMS" | awk '$2 == "yt-dlp" { print $1 }')
echo "$want  yt-dlp.new" | sha256sum -c -
for arch in x86_64 aarch64; do
  get "https://github.com/quickjs-ng/quickjs/releases/latest/download/qjs-linux-$arch" "qjs-linux-$arch"
done
for f in yt-dlp qjs-linux-x86_64 qjs-linux-aarch64; do mv "$f.new" "$f"; chmod 755 "$f"; done
python3 yt-dlp --version
sha256sum yt-dlp qjs-linux-*
