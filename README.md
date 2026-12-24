# YuleLog

A Dispatcharr plugin for homemade Yule Log channels: a crackling fireplace (or any video or channel) with
your own music on top, and a now-playing card with album art.

Each YuleLog channel mixes:

| Video | Audio |
|---|---|
| A built-in **stone** or **red brick** fireplace | **Navidrome / Subsonic**: whole library, playlists, genres or starred tracks, filtered by rating and year |
| Your own videos, picked from a list, or a video URL | **Music Assistant**: playlists, genres, favorites, or any item (Spotify, Tidal, radio...) |
| Any **Dispatcharr channel** | **Another Dispatcharr channel's audio** (e.g. a SiriusXM holiday station) |
| An uploaded image, or black | **SUB/WAVE** AI radio, with the DJ's track info and album art |
| | The video's own sound, a crackling fire, or nothing |

A soft fire crackle can be mixed under any of them.

The **now-playing overlay** shows the title, artist, album, year, album art and progress, always or for a
few seconds at each track change. Each source supplies its own track info. Channel audio whose name matches a
SiriusXM station gets live track info from [StellarTunerLog](https://stellartunerlog.com) or [XMPlaylist](https://xmplaylist.com).

Requires **Dispatcharr 0.34.0 or later** (plugin manifest v2).

## Install

Click "Find Plugins" in dispatcharr's webui, search for `YuleLog`, and hit the Install button

1. Download `yulelog-<version>.zip` from Releases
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

**SiriusXM now playing.** Nothing to set up for StellarTunerLog's free community feed. *Track info source* can be
switched to XMPlaylist, also free, but its feed only refreshes every two minutes, so changes usually show later. When a channel's audio comes from a
Dispatcharr channel, YuleLog matches that channel's name to a station (`SXM | Holly`, `US: SiriusXM Holly HD`
and `Holly` all match *Holly*). Use **Test Connections** to see each match, and the per-channel *SiriusXM
station override* (name, number or id) when the name doesn't match. If your stream runs behind live, set a
*metadata delay* so the overlay changes with the music. StellarTunerLog's feed says when most songs started, and
YuleLog times the overlay from that. For songs without a start time, *Show track changes sooner* shows the title
earlier (now and then just before its song). An API key from StellarTunerLog can be entered instead
of using the free feed.

Each channel can have its own logo (upload an image or paste a URL in the channel's settings); without one it
uses the YuleLog logo. *Channel profiles* picks which Dispatcharr channel profiles show the channel (all by
default). Click **Create / Update Channels** after changing a logo or profiles. YuleLog copies logos into
Dispatcharr's logo folder (`/data/logos/yulelog/`), because Dispatcharr won't load logos from localhost URLs.

## Fireplace footage

YuleLog ships two short fireplace loops (stone and red brick). Your own videos (any size or format FFmpeg can read) go
in one place, the **video library**:

`/data/plugins/_data/yulelog/videos/`

`/data` is the volume Dispatcharr already uses, so the folder is on your host too, under whatever you mapped to `/data`.
(If yours is named differently, the exact path is shown under *Video library* in the settings.) Add videos by:

- **Copying them in.** Best for large files. Folders are fine, up to four deep.
- **The upload page**: turn on *Video upload page* under *Video library* and restart Dispatcharr. Open
  `http://<dispatcharr-host>:9394/`, sign in with a Dispatcharr admin account, and drag videos in. If Dispatcharr
  runs in Docker with port mappings (not host networking), publish port 9394 as well.
- **Download**: paste a YouTube link, or a direct link to a video file, into *Video link* under *Download a video*, set
  the options, and click **Download Video**. It downloads and optimizes in one step. Dispatcharr shows a progress bar under **Tasks**
  on the plugin's page, and **View history** there shows the amount downloaded and the time left. Only download videos you have permission to use: your own, ones whose owner said yes, or ones
  under a license that allows it, such as Creative Commons. YouTube's terms don't allow other downloads.
  *Download at most (minutes)* starts at 60; set it to 0 for the entire video.

Then click **Reload Video List** and choose the video in a channel's *Video* setting, where it's listed by name, such as
`Christmas/Stone hearth.mp4`. Reloading restarts any YuleLog channel that is playing.

> **Uninstalling:** Dispatcharr asks whether to keep or delete YuleLog's data. *Delete* removes these videos too.

**Videos on a share.** To keep them elsewhere, mount that folder inside the library, for example container path
`/data/plugins/_data/yulelog/videos/NAS`. Mount it read-only to protect your originals, and
remove the mount before uninstalling YuleLog with *Delete*.
With Docker Compose: `- /mnt/user/Media/Yule Log:/data/plugins/_data/yulelog/videos/NAS:ro`.

**Coming from 0.2.15 or earlier?** Channels that use *Video folder* or a typed file path keep working. To switch to the
library:

1. Copy your videos into the library and click **Reload Video List**.
2. Choose each video again in its channel's *Video* setting.
3. In YuleLog's settings, delete the path in the *Old video folder* box and save. This only makes YuleLog stop looking
   there; your files aren't touched.

**Random start.** Each channel's *Start the video at a random point* (on by default) begins video files a minute
or longer at a random spot each time the channel starts, so a long video doesn't always open the same way. It
then plays to the end and carries on from the beginning, so the whole video still plays in order. Short loops
(like the built-in ones) always start at the beginning.

### Download options

Downloads are turned into a smaller file that is easy to play and loops smoothly, unless you turn off *Optimize after
downloading*. Videos you add yourself are never changed.

| Option | What it does |
|---|---|
| Convert with | **CPU** takes longer but makes a smaller file at the same quality. **Hardware** is faster but the file is larger. It uses the *Video encoder* chosen for your channels, or another one that works, and falls back to the CPU. |
| Format | **H.264** converts faster. **H.265** makes a file about a third smaller but takes about three times as long. |
| File size | *Best quality*, *Balanced* or *Smallest file*. On the CPU, the result is never set to a higher bitrate than the original. |
| Resolution | 1080p, 720p or the original size. Videos are never enlarged. |
| Skip at the start / end | Cuts off an intro or outro. |
| Smooth loop | Fades the end into the beginning over two seconds. |
| Keep the video's own sound | Turn off if the channel plays music. |

It runs in the background on half of the CPU (less with a hardware encoder), one video at a time. **Stop Download** cancels it. If YouTube downloads
stop working, look for a YuleLog update: YouTube changes often, and the downloader has to keep up.

### Preparing your own video

YuleLog decodes the file and re-encodes it for every stream at the output settings you choose, so the source
doesn't need to be large. For long or combined videos, a 1920×1080, 30 fps file with no audio track (YuleLog adds
music or crackle) at about 2.5 Mbps H.264 or 1.5 Mbps H.265 looks the same on the channel as a much bigger one.
Re-encoding at a higher bitrate than the source only makes the file bigger, not better. H.265 saves about a third
of the space and is decoded on the CPU, which is a small load for one channel.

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

## Credits

Built on ideas and code from [Dispatcharr Multiview](https://github.com/swvn-dispatch/dispatcharr-multiview)
(MIT). Overlay font: Inter (SIL OFL). See [NOTICE.md](NOTICE.md). StellarTunerLog and XMPlaylist are
independent, fan-operated services not affiliated with Sirius XM Radio Inc.

## Releasing

Run **Actions → Release → Run workflow**. Leave the version blank to use the one in `src/plugin.json`, or type a new
one to have it bumped for you. After the release is published, the workflow opens a pull request in
[Dispatcharr/Plugins](https://github.com/Dispatcharr/Plugins) that bumps YuleLog there. Untick the registry option to
skip it; drafts and pre-releases always skip it.

The pull request needs a repository secret named `REGISTRY_TOKEN`: a personal access token (classic) with the
`public_repo` and `workflow` scopes, from an account listed in the registry's `plugin.json`. Without it, the release
still works and the pull request is skipped.

### Keeping yt-dlp current

The **Update yt-dlp** workflow checks every Monday for a new release and opens a pull request with it; you can also run
it by hand from the Actions tab. Try one YouTube download on a real server before releasing the update. It needs
**Settings → Actions → General → Allow GitHub Actions to create and approve pull requests**. GitHub pauses the schedule
after 60 days without activity in the repository, so check in mid-November that it's still on.
