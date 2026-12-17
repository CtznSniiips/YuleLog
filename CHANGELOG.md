# Changelog

## 0.2.0 - 2026-12-17

- Real fireplace footage built in and used by default: a 1080p close-up (CC BY 3.0) and a 720p fireplace
  (CC BY-SA 4.0) from Wikimedia Commons, both cut into seamless loops (`tools/make_loop.sh`).

- New built-in hearth: 1080p/30 fps, 20 s seamless loop with domain-warped flames, firelight that follows
  the flames, glowing coals and log cracks, iron grate and bloom. Plus a holiday version with a garland,
  twinkling mini lights and stockings.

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
