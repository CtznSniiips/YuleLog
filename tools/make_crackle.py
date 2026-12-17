"""Synthesize YuleLog's seamlessly looping fireplace crackle (original, MIT).

    python3 make_crackle.py out.wav && ffmpeg -i out.wav -c:a aac -b:a 128k crackle.m4a
"""
import sys
import wave

import numpy as np

SR, SECS = 48000, 45
N = SR * SECS
rng = np.random.default_rng(2512)


def lowpass(x, a):
    y = np.empty_like(x)
    acc = 0.0
    # one-pole filter, vectorised in blocks would be faster; this runs once offline
    for i in range(len(x)):
        acc += a * (x[i] - acc)
        y[i] = acc
    return y


def onepole(x, a):
    from scipy.signal import lfilter  # optional fast path
    return lfilter([a], [1, a - 1], x)


try:
    lp = onepole
    lp(np.zeros(4), 0.5)
except Exception:  # scipy missing
    lp = lowpass

out = np.zeros((N, 2))
# warm rumble bed: brown-ish noise, looped seamlessly with a long crossfade
bed = lp(rng.standard_normal(N + SR * 3), 0.004)
bed = bed - lp(bed, 0.0004)              # remove DC drift
fade = np.linspace(0, 1, SR * 3)
bed[:SR * 3] = bed[:SR * 3] * fade + bed[N:] * (1 - fade)
bed = bed[:N]
bed /= np.abs(bed).max()
out[:, 0] += 0.18 * bed
out[:, 1] += 0.18 * np.roll(bed, 800)

# soft hiss of the flames
hiss = rng.standard_normal((N, 2))
hiss = hiss - np.stack([lp(hiss[:, 0], 0.25), lp(hiss[:, 1], 0.25)], axis=1)
out += 0.010 * hiss

# crackles and pops: decaying bursts of band-limited noise, wrapped around the loop
def burst(length, decay, bright):
    n = rng.standard_normal(length)
    n = n - lp(n, bright)                  # high-pass: crisper with higher `bright`
    env = np.exp(-np.arange(length) / (decay * SR))
    return n * env

t = 0.0
while t < SECS:
    t += rng.exponential(0.11)
    cluster = rng.random() < 0.12
    for k in range(rng.integers(3, 9) if cluster else 1):
        start = int((t + k * rng.uniform(0.008, 0.05)) * SR) % N
        size = rng.choice([0.002, 0.004, 0.008, 0.02], p=[0.45, 0.3, 0.18, 0.07])
        length = int(size * SR * 6)
        amp = rng.uniform(0.05, 0.6) ** 1.6 * (1.6 if size >= 0.008 else 1.0)
        b = burst(length, size, rng.uniform(0.2, 0.6)) * amp
        pan = rng.uniform(0.25, 0.75)
        idx = (start + np.arange(length)) % N
        out[idx, 0] += b * (1 - pan) * 2
        out[idx, 1] += b * pan * 2

out /= np.abs(out).max() / 0.85
with wave.open(sys.argv[1], "wb") as w:
    w.setnchannels(2)
    w.setsampwidth(2)
    w.setframerate(SR)
    w.writeframes((out * 32767).astype("<i2").tobytes())
