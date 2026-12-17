#!/bin/bash
# Turn a fire clip into a seamless loop: the last X seconds are cross-faded
# into the first X seconds, so the end flows into the start. Audio is dropped.
# Usage: make_loop.sh INPUT OUTPUT [CROSSFADE_SECONDS] [CRF]
# Set PRE to an ffmpeg filter (e.g. PRE="crop=1344:756") to apply it first.
set -e
IN="$1"; OUT="$2"; X="${3:-1.5}"; CRF="${4:-21}"
D=$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$IN")
ffmpeg -hide_banner -loglevel error -i "$IN" -filter_complex "
  [0:v]${PRE:+$PRE,}split=3[a][b][c];
  [a]trim=0:$X,setpts=PTS-STARTPTS[head];
  [b]trim=$(echo "$D - $X" | bc):$D,setpts=PTS-STARTPTS[tail];
  [tail][head]xfade=transition=fade:duration=$X:offset=0[blend];
  [c]trim=$X:$(echo "$D - $X" | bc),setpts=PTS-STARTPTS[body];
  [blend][body]concat=n=2:v=1:a=0,format=yuv420p[v]" \
  -map "[v]" -an -c:v libx264 -preset slow -crf "$CRF" -g 60 -movflags +faststart -y "$OUT"
