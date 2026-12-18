# YuleLog

A Dispatcharr plugin for homemade Yule Log channels: a crackling fireplace (or any video or channel) with
your own music on top, and a now-playing card with album art.

Each YuleLog channel mixes:

| Video | Audio |
|---|---|
| A built-in **stone** or **red brick** fireplace | **Navidrome / Subsonic**: whole library, playlists, genres or starred tracks, filtered by rating and year |
| A video you downloaded into YuleLog, or any file path / URL | **Music Assistant**: playlists, genres, favorites, or any item (Spotify, Tidal, radio...) |
| Any **Dispatcharr channel** | **Another Dispatcharr channel's audio** (e.g. a SiriusXM holiday station) |
| An uploaded image, or black | **SUB/WAVE** AI radio, with the DJ's track info and album art |
| | The video's own sound, a crackling fire, or nothing |

A soft fire crackle can be mixed under any of them.

The **now-playing overlay** shows the title, artist, album, year, album art and progress, always or for a
few seconds at each track change. Each source supplies its own track info. Channel audio whose name matches a
SiriusXM station gets live track info from [StellarTunerLog](https://stellartunerlog.com).

Requires **Dispatcharr 0.34.0 or later** (plugin manifest v2).

## Install

1. Download `yulelog-<version>.zip` from Releases, or build it with `./package.sh`.
2. In Dispatcharr, open **Plugins**, click **Import**, choose the zip, then enable YuleLog and approve its
   capabilities. It runs a loopback-only stream server, so **restart Dispatcharr once** after approving.
3. Open YuleLog's settings, set things up (below), click **Save**, then **Create / Update Channels**.

With "Create Dispatcharr channels automatically" on (the default), Dispatcharr creates one channel per
YuleLog channel in the **YuleLog** group, with the guide attached. Channels take the number set in YuleLog
(0 means the next free number): YuleLog sets the group's numbering mode to *Provider* once, and a change you
make later in the group's settings is kept. Turn it off to create the channels yourself from the YuleLog
streams.

## Setting up sources

**Navidrome / Subsonic** (any Subsonic or OpenSubsonic server). Enter the server URL, username and password
under *Navidrome / Subsonic*, then run **Refresh Music Libraries** so playlists and genres show up in each
channel's settings. *Scrobble plays* reports plays back to the server.

**Music Assistant.** Enter the server URL and a long-lived token (Music Assistant: Settings > Profile), and
make sure the **Squeezelite** player provider is enabled in Music Assistant. While a YuleLog channel is being
watched it appears in Music Assistant as a player called `YuleLog · <channel name>`, so you can also skip,
queue or change music from the Music Assistant app. "When the channel starts" decides whether YuleLog resumes
that player's queue, always starts the channel's selection, or leaves it to you. YuleLog connects to Music
Assistant's SlimProto port (3483) from the Dispatcharr host. By default it plays at full level so the TV's
volume is the one you use; turn on *Follow Music Assistant's volume* to use the Music Assistant slider.

**SUB/WAVE.** Enter the address you open your [SUB/WAVE](https://github.com/perminder-klair/subwave) station
at, and the station password if it's private. Pick the stream format (MP3 always works; AAC, Opus and FLAC
must be enabled in SUB/WAVE's admin). The overlay shows the track and album art, or the DJ while they talk.
Without SUB/WAVE's bundled proxy, fill in the stream URL (`http://host:7702/stream.mp3`) and API URL
(`http://host:7701`) overrides.

**SiriusXM now playing.** Nothing to set up for the free community feed. When a channel's audio comes from a
Dispatcharr channel, YuleLog matches that channel's name to a station (`SXM | Holly`, `US: SiriusXM Holly HD`
and `Holly` all match *Holly*). Use **Test Connections** to see each match, and the per-channel *SiriusXM
station override* (name, number or id) when the name doesn't match. If your stream runs behind live, set a
*metadata delay* so the overlay changes with the music. An API key from StellarTunerLog can be entered instead
of using the free feed.

Each channel can have its own logo (upload an image or paste a URL in the channel's settings); without one it
uses the YuleLog logo. *Channel profiles* picks which Dispatcharr channel profiles show the channel (all by
default). Click **Create / Update Channels** after changing a logo or profiles. YuleLog copies logos into
Dispatcharr's logo folder (`/data/logos/yulelog/`), because Dispatcharr won't load logos from localhost URLs.

## Channel recipes

- **Classic Yule log**: Video *Stone fireplace*, Audio *Crackling fire only*.
- **Fireplace + holiday playlist**: Video *Stone fireplace*, Audio *Navidrome / Subsonic*, Music *Selected
  playlists* (pick yours), crackle *Soft*, overlay *When the track changes*.
- **Fireplace + SiriusXM Holly**: Audio *Another Dispatcharr channel* (your SXM Holly channel), SiriusXM now
  playing *On*.
- **Your favorite channel's video with different music**: Video *A Dispatcharr channel*, Audio *Music
  Assistant*.

## Fireplace footage

YuleLog ships two short fireplace loops (stone and red brick). To use your own videos (any size or format FFmpeg can read), use any of these, then click
**Reload Video List**:

- **Upload page**: turn on *Video upload page* under *Fireplace videos* and restart Dispatcharr. Open
  `http://<dispatcharr-host>:9394/`, sign in with a Dispatcharr admin account, and drag videos in. If Dispatcharr
  runs in Docker with port mappings (not host networking), publish port 9394 as well.
- **Video folder**: point YuleLog at a folder of your own (see below). Best for large files.
- **Download**: paste a direct video link into *Video URL to download* and click **Download Video**.

Videos added with the upload page or download go into YuleLog's own data directory
(`/data/plugins/_data/…/videos`) and are listed as *Uploaded:*. That folder belongs to the plugin, so keep large
or hard-to-replace videos in a video folder instead.

### Setting up a video folder

There is no video folder by default: *Video folder* under *Fireplace videos* starts empty. It must be a path
**inside the Dispatcharr container**. Two ways to get one:

- **Use Dispatcharr's existing `/data` volume (no new mount).** `/data` is already mapped to a folder on the
  host (on Unraid usually `/mnt/user/appdata/dispatcharr`). Create `yulelog-videos` there, copy your videos in,
  and set *Video folder* to `/data/yulelog-videos`.
- **Mount a share** if you'd rather keep big files elsewhere (for example on the array instead of an appdata
  cache drive). Add a path to the Dispatcharr container, such as container `/yulelog-videos` → host
  `/mnt/user/Media/Yule Log` (read-only is fine), restart the container, and set *Video folder* to
  `/yulelog-videos`. With Docker Compose that's a volume line like `- /mnt/user/Media/Yule Log:/yulelog-videos:ro`.

Then save the settings and click **Reload Video List**: the video choices are built when the plugin loads, so new
files only show up after a reload. Each channel's *Video* list shows them as *Folder: name.mp4*. Files up to two
folders deep are listed; add more any time and reload again.

### Preparing your own video

YuleLog decodes the file and re-encodes it for every stream at the output settings you choose, so the source
doesn't need to be large. For long or combined videos, a 1920×1080, 30 fps file with no audio track (YuleLog adds
music or crackle) at about 2.5 Mbps H.264 or 1.5 Mbps H.265 looks the same on the channel as a much bigger one.
Re-encoding at a higher bitrate than the source only makes the file bigger, not better. H.265 saves about a third
of the space and is decoded on the CPU, which is a small load for one channel.

To join several clips with crossfades in one pass (example for four 1080p-or-smaller clips, using an NVIDIA card;
use `-c:v libx265 -crf 26` instead of the `hevc_nvenc` options without one):

```bash
ffmpeg -i a.mp4 -i b.mp4 -i c.mp4 -i d.mp4 -filter_complex "
  [0:v]scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p,settb=AVTB[v0];
  [1:v]scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p,settb=AVTB[v1];
  [2:v]scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p,settb=AVTB[v2];
  [3:v]scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p,settb=AVTB[v3];
  [v0][v1]xfade=transition=fade:duration=2.5:offset=OFFSET1[x1];
  [x1][v2]xfade=transition=fade:duration=2.5:offset=OFFSET2[x2];
  [x2][v3]xfade=transition=fade:duration=2.5:offset=OFFSET3[vout]" \
  -map "[vout]" -an -c:v hevc_nvenc -preset p6 -rc vbr -b:v 1500k -maxrate 3M -bufsize 6M \
  -g 60 -tag:v hvc1 -movflags +faststart combined.mp4
```

Each `OFFSET` is where that fade starts: OFFSET1 = length of a − 2.5, OFFSET2 = OFFSET1 + length of b − 2.5,
OFFSET3 = OFFSET2 + length of c − 2.5 (lengths in seconds, from
`ffprobe -v error -show_entries format=duration -of csv=p=0 a.mp4`). If the clips already share the same codec,
size and frame rate and hard cuts are fine, `ffmpeg -f concat -safe 0 -i list.txt -c copy -an combined.mp4`
joins them in minutes without re-encoding (or use MKVToolNix's *Append files* / LosslessCut's *Merge*).

Good sources to download from yourself (check each file's license page first):

- **Wikimedia Commons** (`Category:Videos of fire` and its fireplace subcategories): freely licensed files
  (CC0, CC BY, CC BY-SA). These are the only ones you could also redistribute, with attribution.
- **Pixabay**, **Mixkit**, **Pexels**: free to use, but their licenses forbid redistributing the files as-is,
  so they're fine to download for your own server and can't be bundled in this repo.

## How it works

The plugin runs a small server on `127.0.0.1:9393` (Dispatcharr's leader process) and publishes an M3U with one
stream per YuleLog channel. When Dispatcharr's proxy opens a stream, YuleLog starts a worker process that runs
one FFmpeg encoder: video in, music as PCM through a pipe (decoded track by track for gapless playback and
crossfades), the crackle mixed in, and the overlay drawn with Pillow and fed as raw frames. Dispatcharr channels
used as sources are read through Dispatcharr's own live proxy, so they count in its stats and use their stream
profiles. The worker stops when nobody is watching.

Hardware encoding (NVENC, Quick Sync, VAAPI) is available under *Channels & output*; if it fails to start the
channel falls back to the CPU encoder.

## Troubleshooting

- **Channel won't start**: check Dispatcharr's log for `yulelog[N]` lines; a missing setting is named there.
- **Playlists list is empty**: fill in the server settings, Save, then **Refresh Music Libraries**.
- **Music Assistant player never appears**: enable the Squeezelite provider, check that the Dispatcharr host can
  reach port 3483 on the Music Assistant host, or set *SlimProto host* explicitly.
- **Music Assistant player appears but stays silent**: look for `Music Assistant stream from <host>:<port>` in
  the log. The Dispatcharr host must also reach Music Assistant's stream port (8097 by default).
- **Changed the number of channels**: Save, then **Create / Update Channels** (it reloads the settings page).

## Development

```bash
pip install pytest numpy pillow gevent aioslimproto
python -m pytest -q
```

The tests drive real FFmpeg workers against fake Subsonic, Music Assistant (JSON-RPC plus the real
`aioslimproto` server Music Assistant uses), StellarTunerLog and Dispatcharr channel sources. `tools/`
regenerates the bundled media and logo.

## Credits

Built on ideas and code from [Dispatcharr Multiview](https://github.com/swvn-dispatch/dispatcharr-multiview)
(MIT). Overlay font: Inter (SIL OFL). See [NOTICE.md](NOTICE.md). StellarTunerLog is an independent,
fan-operated service not affiliated with Sirius XM Radio Inc.

## Releasing

Releases are made by hand from GitHub: **Actions > Release > Run workflow**. Leave *Version* blank to release
the version in `src/plugin.json`, or enter a new one (the workflow commits the bump). It runs the tests, builds
`yulelog-<version>.zip` with `package.sh`, tags `v<version>` and publishes a release with the zip attached,
using that version's section of `CHANGELOG.md` as the notes. Options: pre-release, draft, skip tests.
