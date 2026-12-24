"""Add a yt-dlp update to CHANGELOG.md, bumping the version if the current one is
already released. Usage: note_ytdlp_update.py YTDLP_VERSION   (prints YuleLog's version)"""

import datetime
import json
import re
import subprocess
import sys

ytdlp = sys.argv[1]
text = open("src/plugin.json", encoding="utf-8").read()
version = json.loads(text)["version"]
log = open("CHANGELOG.md", encoding="utf-8").read()
line = f"- Updated the bundled YouTube downloader (yt-dlp) to {ytdlp}.\n"
released = subprocess.run(["git", "rev-parse", "-q", "--verify", f"refs/tags/v{version}"],
                          stdout=subprocess.DEVNULL).returncode == 0
section = re.search(rf"^## {re.escape(version)}\b.*\n(?:(?!## ).*\n?)*", log, re.M)
if released or not section:
    if released:
        major, minor, patch = version.split("-")[0].split(".")
        new = f"{major}.{minor}.{int(patch) + 1}"
        text = text.replace(f'"version": "{version}"', f'"version": "{new}"', 1)
        assert json.loads(text)["version"] == new
        open("src/plugin.json", "w", encoding="utf-8").write(text)
        version = new
    first = re.search(r"^## ", log, re.M)
    at = first.start() if first else len(log)
    log = f"{log[:at]}## {version} - {datetime.date.today()}\n\n{line}\n{log[at:]}"
else:                                               # not released yet: join its notes
    body = section.group(0).rstrip("\n")
    log = log[:section.start()] + f"{body}\n{line}\n" + log[section.end():]
open("CHANGELOG.md", "w", encoding="utf-8").write(log)
print(version)
