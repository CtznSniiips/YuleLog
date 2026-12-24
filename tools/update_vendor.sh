#!/bin/bash
# Refresh the bundled YouTube downloader (yt-dlp) and the JavaScript engine it needs (QuickJS-NG).
# The "Update yt-dlp" workflow runs this weekly. It changes nothing if yt-dlp is already the latest.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
YT="${YTDLP_BASE:-https://github.com/yt-dlp/yt-dlp/releases/latest/download}"
QJS="${QJS_BASE:-https://github.com/quickjs-ng/quickjs/releases/latest/download}"
new=$(mktemp -d)
trap 'rm -rf "$new"' EXIT
get() { curl -fsSL --retry 3 -o "$new/$2" "$1/$2"; }

get "$YT" SHA2-256SUMS
want=$(awk '$2 == "yt-dlp" { print $1 }' "$new/SHA2-256SUMS")
[ -n "$want" ] || { echo "yt-dlp's checksum list has no entry for yt-dlp" >&2; exit 1; }
if [ "$want" = "$(sha256sum "$root/src/vendor/yt-dlp" | cut -d' ' -f1)" ]; then
  echo "yt-dlp $(python3 "$root/src/vendor/yt-dlp" --version) is the latest"
  exit 0
fi

get "$YT" yt-dlp
echo "$want  $new/yt-dlp" | sha256sum -c --quiet -
for arch in x86_64 aarch64; do get "$QJS" "qjs-linux-$arch"; done
chmod 755 "$new"/yt-dlp "$new"/qjs-linux-*
ytdlp=$(python3 "$new/yt-dlp" --version)
quickjs=$("$new/qjs-linux-$(uname -m)" --version 2>/dev/null | grep -oE "[0-9]+\.[0-9]+\.[0-9]+" | head -1 || true)
mv "$new"/yt-dlp "$new"/qjs-linux-* "$root/src/vendor/"

# keep the version numbers in the notices right
sed -i -E "s/^(- \*\*yt-dlp\*\* )[0-9.]+/\1$ytdlp/" "$root/NOTICE.md"
sed -i -E "s/^(yt-dlp )[0-9.]+/\1$ytdlp/" "$root/src/vendor/LICENSES.txt"
if [ -n "$quickjs" ]; then
  sed -i -E "s/^(- \*\*QuickJS-NG\*\* )[0-9.]+/\1$quickjs/" "$root/NOTICE.md"
  sed -i -E "s/(QuickJS-NG )[0-9]+\.[0-9]+\.[0-9]+/\1$quickjs/" "$root/src/vendor/LICENSES.txt"
fi
echo "Updated to yt-dlp $ytdlp and QuickJS-NG ${quickjs:-(unknown version)}"
