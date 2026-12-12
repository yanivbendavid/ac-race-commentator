"""Speech pace tools for the Chatterbox engine (numpy only).

- tighten(): trims leading/trailing silence and shortens long pauses inside a line.
- wsola(): changes speed without changing pitch (waveform-similarity overlap-add),
  so a faster commentator still sounds like the same person, not a chipmunk.
"""
import numpy as np


def _frames_rms(x, hop):
    n = len(x) // hop
    if n == 0:
        return np.zeros(0)
    return np.sqrt(np.mean(x[:n * hop].reshape(n, hop) ** 2, axis=1) + 1e-12)


def tighten(x, sr, max_pause=0.18, edge=0.04, thresh_db=-38.0):
    """Remove silence at both ends; cap pauses inside the line at max_pause seconds."""
    if len(x) == 0:
        return x
    hop = int(sr * 0.01)
    rms = _frames_rms(x, hop)
    if len(rms) == 0:
        return x
    loud = 20 * np.log10(rms / (np.max(rms) + 1e-12)) > thresh_db
    idx = np.nonzero(loud)[0]
    if len(idx) == 0:
        return x
    start = max(0, idx[0] * hop - int(edge * sr))
    end = min(len(x), (idx[-1] + 1) * hop + int(edge * sr))
    keep = []
    run = 0
    max_run = int(max_pause / 0.01)
    first, last = start // hop, end // hop
    for f in range(first, min(last, len(loud))):
        if loud[f]:
            run = 0
            keep.append(f)
        else:
            run += 1
            if run <= max_run:
                keep.append(f)
    if not keep:
        return x[start:end]
    # stitch kept 10 ms frames with tiny crossfades at the cuts
    out = []
    fade = int(sr * 0.004)
    prev = None
    seg_start = keep[0]
    for a, b in zip(keep, keep[1:] + [None]):
        if b is None or b != a + 1:
            seg = x[seg_start * hop:(a + 1) * hop].copy()
            if prev is not None and len(seg) > 2 * fade and len(out[-1]) > 2 * fade:
                ramp = np.linspace(0, 1, fade)
                out[-1][-fade:] = out[-1][-fade:] * (1 - ramp) + seg[:fade] * ramp
                seg = seg[fade:]
            out.append(seg)
            prev = a
            if b is not None:
                seg_start = b
    return np.concatenate(out)


def wsola(x, speed, sr, frame_ms=30.0, search_ms=12.0):
    """Speed up (speed > 1) or slow down speech without changing its pitch."""
    if abs(speed - 1.0) < 0.01 or len(x) < sr * 0.1:
        return x
    x = x.astype(np.float32)
    n = int(sr * frame_ms / 1000.0) // 2 * 2
    hop_out = n // 2
    hop_in = hop_out * speed
    tol = int(sr * search_ms / 1000.0)
    win = np.hanning(n).astype(np.float32)
    pad = np.concatenate([np.zeros(tol + n, np.float32), x, np.zeros(tol + 2 * n, np.float32)])
    out_len = int(len(x) / speed) + n
    out = np.zeros(out_len + 2 * n, np.float32)
    norm = np.zeros_like(out)
    prev_end = None          # natural continuation of the last frame
    pos_out = 0
    k = 0
    while True:
        nominal = int(round(k * hop_in)) + tol + n
        if nominal + n + tol >= len(pad) or pos_out + n >= len(out):
            break
        if prev_end is None:
            best = nominal
        else:
            ref = pad[prev_end:prev_end + n]
            lo, hi = nominal - tol, nominal + tol
            seg = pad[lo:hi + n]
            # cross-correlation to find the best-matching frame near the nominal position
            corr = np.correlate(seg, ref, mode="valid")
            best = lo + int(np.argmax(corr))
        out[pos_out:pos_out + n] += pad[best:best + n] * win
        norm[pos_out:pos_out + n] += win
        prev_end = best + hop_out
        pos_out += hop_out
        k += 1
    norm[norm < 1e-3] = 1.0
    y = out / norm
    return y[:int(len(x) / speed)]
