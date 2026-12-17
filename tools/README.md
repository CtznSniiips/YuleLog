# Asset tools

These regenerate YuleLog's bundled media (needs numpy, scipy, cairocffi, pillow, gcc with OpenMP and ffmpeg). Everything is procedural, so the outputs carry the
project's MIT license.

```bash
# fireplace loops (20 s, 1920x1080, 30 fps, seamless): static layers, then the animation
gcc -O3 -march=native -ffast-math -fopenmp -o render_hearth render_hearth.c -lm
for v in plain holiday; do
  python3 hearth_scene.py /tmp/scene_$v $([ $v = holiday ] && echo --holiday)
  ./render_hearth /tmp/scene_$v 1920 1080 30 20 | ffmpeg -f rawvideo -pix_fmt rgb24 -s 1920x1080 -r 30 -i - \
    -c:v libx264 -crf 21 -preset slow -g 60 -pix_fmt yuv420p -movflags +faststart \
    ../src/assets/videos/yulelog_hearth$([ $v = holiday ] && echo _holiday).mp4
done
# preview one frame: ./render_hearth /tmp/scene_holiday 1920 1080 30 20 250 | ffmpeg -f rawvideo ... -frames:v 1 x.png

# crackle loop (45 s)
python3 make_crackle.py crackle.wav && ffmpeg -i crackle.wav -c:a aac -b:a 128k ../src/assets/audio/crackle.m4a

# logo
python3 make_logo.py ../src/logo.png
```
