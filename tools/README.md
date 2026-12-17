# Asset tools

These regenerate YuleLog's bundled media. Everything is procedural, so the outputs carry the
project's MIT license.

```bash
# fireplace loop (16 s, 1280x720, 24 fps, seamless)
gcc -O3 -march=native -ffast-math -o render_hearth render_hearth.c -lm
./render_hearth 1280 720 24 16 | ffmpeg -f rawvideo -pix_fmt rgb24 -s 1280x720 -r 24 -i - \
  -c:v libx264 -crf 23 -preset slow -g 48 -pix_fmt yuv420p -movflags +faststart \
  ../src/assets/videos/yulelog_hearth.mp4

# crackle loop (45 s)
python3 make_crackle.py crackle.wav && ffmpeg -i crackle.wav -c:a aac -b:a 128k ../src/assets/audio/crackle.m4a

# logo
python3 make_logo.py ../src/logo.png
```
