# Asset tools

These make YuleLog's bundled media (needs numpy, scipy, pillow and ffmpeg). The crackle and logo are procedural and carry the
project's MIT license.

```bash
# fireplace loops: cross-fade the end into the start (PRE applies a filter first)
PRE="crop=1344:756" ./make_loop.sh Stone_fireplace.mp4 ../src/assets/videos/fireplace_stone.mp4 1.0 19
./make_loop.sh Red_brick_fireplace.mp4 ../src/assets/videos/fireplace_brick.mp4 1.0 19

# crackle loop (45 s)
python3 make_crackle.py crackle.wav && ffmpeg -i crackle.wav -c:a aac -b:a 128k ../src/assets/audio/crackle.m4a

# logo
python3 make_logo.py ../src/logo.png
```
