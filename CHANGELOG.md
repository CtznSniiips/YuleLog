# Changelog

## 0.2.21 - 2026-12-24

- Downloads can be optimized with a hardware encoder (NVIDIA NVENC, Intel Quick Sync or VAAPI): choose *Convert with*
  under *Download a video*. The CPU stays the default: it takes longer but makes a smaller file.
- Clearer instructions for moving from the old video folder to the video library.

## 0.2.20 - 2026-12-24

Includes everything since 0.2.15; 0.2.16 to 0.2.19 were test versions.

- **One place for local videos**: `/data/plugins/_data/yulelog/videos/`. Folders inside it are allowed, and every video
  is listed by name in each channel's Video setting. Uploads and downloads already went there.
- *Video folder* is gone for new setups, and *Video file path or URL* is now *Video URL*. Channels already using a
  video folder or a file path keep working.
- **YouTube links**: paste one under *Download a video* and click *Download Video*. Only download videos you have
  permission to use.
- **Downloads are optimized in the same step** into a smaller file that loops smoothly, with a choice of time limit (or
  the entire video), H.264 or H.265, file size, resolution, trimming and sound. Videos you add yourself are never
  changed. Progress shows under *Tasks* on the plugin's page,
  and *Stop Download* cancels.
- Finished downloads no longer reload the plugin, which cut off playing channels; click *Reload Video List* when it
  suits you.
- If a channel's video file has been moved or deleted, the built-in fireplace plays instead, and the log names the
  missing file.
- The upload page lists videos in folders, keeps accented letters in file names, and can delete files that were
  copied in with characters such as apostrophes in their names.

## 0.2.15 - 2026-12-23

- **Test Connections** now tells you whether other players can use the channels YuleLog reads at the same time, and
  if not, why (for example, Network Access blocks 127.0.0.1).

## 0.2.14 - 2026-12-23

- Other players can now use a channel while YuleLog is using it for audio or video. YuleLog reads it from
  Dispatcharr's normal stream address, like any player; before, anyone else opening it was dropped within seconds.
  If that address can't be used (for example, Network Access blocks 127.0.0.1), YuleLog logs why and opens the
  channel the old way.

## 0.2.13 - 2026-12-23

- SiriusXM track info now comes from StellarTunerLog's new feed, which updates every 5-6 seconds. YuleLog checks it
  about every 10 seconds, once for all its channels, and only downloads it when it changed. If the feed stops
  answering, YuleLog backs off, then uses the 30-second feed until it is back.
- Song titles are timed from SiriusXM's own start times when the feed has them, so they line up with the buffered
  audio. **Show track changes sooner** now only affects songs without a start time.
- Album and artwork that arrive after the title fill in quietly, without showing the overlay again.
- Fixed silent audio from another Dispatcharr channel after updating YuleLog without restarting Dispatcharr. YuleLog
  now notices when Dispatcharr is holding a dead copy of that channel and starts it again.
- The log says when each SiriusXM song started and when YuleLog shows it.

## 0.2.10 - 2026-12-22

- The guide description names the channel the audio comes from ("audio from Radio: Jolly Christmas") instead of
  saying "another channel". Press **Create / Update Channels** to refresh the guide.

## 0.2.9 - 2026-12-22

- **XMPlaylist** can be chosen as the SiriusXM track info source (SiriusXM now playing section). StellarTunerLog is
  still the default. XMPlaylist's feed refreshes every two minutes, so its track changes usually show later.
- When an Audio channel is picked but Audio is set to something else, YuleLog now says so in the log and in
  **Test Connections**, instead of quietly ignoring it.

## 0.2.8 - 2026-12-22

- New setting **Show track changes sooner** (SiriusXM now playing section, off by default). YuleLog holds track
  changes back while it buffers the audio, even though StellarTunerLog already reports them late. With this on, it
  subtracts an estimate of that lateness from the wait.

## 0.2.7 - 2026-12-22

- Fewer dropouts when another channel is the audio source and its provider sends nothing for several seconds, then
  catches up. YuleLog now holds 5 seconds of audio back before it starts playing (was 1), and adds 3 seconds or
  more if it still runs out (was 1.5). The video starts as before; the music comes in about 4 seconds later.

## 0.2.6 - 2026-12-22

- Fix silent audio when another channel is the audio source and the viewer reconnects quickly. YuleLog could join
  the audio channel while Dispatcharr was still shutting it down, and it removed itself from the channel twice,
  which made Dispatcharr refuse new viewers of that channel for up to a minute. It now waits for the shutdown to
  finish, leaves once, and rejoins if the channel stops before sending anything.
- If YuleLog's stream server stalls for more than 5 seconds, the log now says so and shows where it is stuck.

## 0.2.5 - 2026-12-21

- Fix every channel failing to start on Dispatcharr 0.35.0. Its FFmpeg 9.1 only accepts `-thread_queue_size` as an
  output option, and YuleLog passed it on its inputs, so ffmpeg rejected the whole command ("cannot be applied to
  input url"). The option has had no effect on inputs since FFmpeg 7, so it is simply removed. Tested against
  FFmpeg 9.1.

## 0.2.4 - 2026-12-19

- Smooth now-playing fades. The overlay was drawn at 5 frames per second with opacity in 10 steps, so a 0.8 s fade
  was about four visible jumps and looked like blinking. It now runs at the channel's frame rate (capped at 30)
  with exact, eased opacity on every frame. Costs about 3% of one CPU core at 1080p30.

## 0.2.3 - 2026-12-19

- New per-channel option *Start the video at a random point* (on by default). Video files a minute or longer start
  at a random keyframe each time the channel starts, then play to the end and continue from the beginning, so the
  whole file still plays in order. Done with a one-lap ffconcat playlist (random point → end, start → random
  point) looped with `-stream_loop`; plain `-ss` would restart every loop at the same point and never show the
  part before it. Sources with B-frames can show a ~0.1 s hiccup where the lap joins, once per full lap.

## 0.2.2 - 2026-12-18

- Channel logos use Dispatcharr's plugin directory helpers instead of a hard-coded `/data/logos`:
  `context["dispatcharr"]["ensure_directory"]("logos")` to find the watched logo directory and `remove_directory`
  to delete logo versions no longer in use. Each version now lives in its own folder
  (`/data/logos/yulelog/<channel>-<hash>/`); the loose files earlier versions left there are cleared once.
- The cached hardware-encoder test results moved from the system temp folder into the plugin's data directory.

## 0.2.1 - 2026-12-18

- Plugin sandbox: TCP connections (Music Assistant's SlimProto port and the connection test) go through
  `socket.socket` so Dispatcharr's `outbound_network` check applies, instead of `socket.create_connection`,
  which bypassed it (flagged by the plugin registry's CodeQL scan).
- Declares the `filesystem_write` capability, needed to copy channel logos into `/data/logos/yulelog/`, and
  copies them with `open()` so Dispatcharr's write check applies.

## 0.2.0 - 2026-12-17

- New audio source: SUB/WAVE radio. Plays the station's Icecast stream (MP3, AAC, Opus or FLAC; private
  stations via the station password) with the DJ's now playing and album art in the overlay.
- Hardware encoders are tested once (cached) before use; VAAPI falls back to constant-quality mode on drivers
  that only support CQP (e.g. Intel i965), and to libx264 if nothing works, instead of failing each start.
- Live channel audio is decoded separately, so a channel starts at once (silence until the live audio arrives)
  instead of missing Dispatcharr's 8 s startup timeout.
- Faster shutdown when Dispatcharr reconnects to a channel.
- The now-playing overlay defaults to the top left.
- Live channel audio goes through a jitter buffer that holds Dispatcharr's large data blocks (often 10 s+ of
  audio each) instead of dropping most of each one, which caused constant skipping. StellarTunerLog track
  changes are delayed by the buffered amount so the overlay stays in step.
  The first title after tuning in shows straight away.
- Create / Update Channels no longer reloads the plugin, which was cutting off every playing YuleLog channel.
- Faster, cleaner shutdown on plugin updates; the restarted server waits for its port instead of failing.
- Channel profiles: choose which Dispatcharr channel profiles show each YuleLog channel (default: all).
  Applied by Create / Update Channels; auto-sync no longer resets them.
- Channel logos: upload one per channel or paste a logo URL; channels without one use the YuleLog logo.
  Logos are copied into `/data/logos/yulelog/` (Dispatcharr refuses loopback logo URLs).
- New built-in videos: a stone fireplace (the default) and a red brick fireplace, cut into seamless loops
  with `tools/make_loop.sh`. Channels set to a retired built-in video switch to the stone fireplace.
- Video upload page (optional, port 9394, Dispatcharr admin login) for videos of any size or format, plus a
  *Video folder* setting that lists videos from a mounted folder, and a **Reload Video List** action.
- Auto-created channels now use the channel number set in YuleLog (the group switches to provider numbering once).
- Music Assistant: shuffle and repeat are set with their own commands, so playback also starts on servers whose
  play command has no shuffle option; the log now names the player and the stream address.
- Tested against a real Music Assistant server (filesystem library, playlist, Squeezelite provider).

## 0.1.0 - 2026-12-17

First release.

- YuleLog channels: a looping video (the built-in procedural hearth, a downloaded or local video, an
  uploaded image, or any Dispatcharr channel) with audio from Navidrome/Subsonic, Music Assistant,
  another Dispatcharr channel, the video's own sound, or a crackling fire.
- Subsonic: random library, playlists, genres or starred tracks; minimum rating and year filters;
  shuffle, gapless playback, optional crossfade and scrobbling.
- Music Assistant: each channel joins Music Assistant as a Squeezelite player; YuleLog can resume its
  queue or start the channel's playlists, genres, favorites or any item URIs.
- Now-playing overlay with album art, progress and source label; shown always or on each track change.
- SiriusXM now playing from StellarTunerLog (free feed or API key) for channel audio whose name matches
  a SiriusXM station, with a per-channel station override and metadata delay.
- Optional fire crackle mixed under any audio.
- Publishes an M3U account and XMLTV guide and can create the Dispatcharr channels automatically.
