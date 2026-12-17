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
- **Video folder**: mount a folder into the Dispatcharr container and enter its path; videos up to two
  folders deep are listed.
- **Download**: paste a direct video link into *Video URL to download* and click **Download Video**.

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
