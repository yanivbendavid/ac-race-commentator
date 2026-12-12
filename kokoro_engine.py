"""Kokoro voice engine for Race Commentator.

Runs with the portable Python in kokoro\\python. Reads one JSON object per line on
stdin: {"text": "...", "output_file": "C:/.../line1.wav", "speed": 1.1}
writes a 16-bit WAV file, then prints the file path on stdout (same protocol
as piper.exe --json-input), so speaker.ps1 can drive either engine.

It deliberately runs at below-normal priority on a small number of threads so
it doesn't take CPU time away from Assetto Corsa.
"""
import argparse
import ctypes
import json
import os
import sys
import wave

import numpy as np


def lower_priority():
    try:
        BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
        k32 = ctypes.windll.kernel32
        k32.SetPriorityClass(k32.GetCurrentProcess(), BELOW_NORMAL_PRIORITY_CLASS)
    except Exception:
        pass


def write_wav(path, audio, sample_rate):
    pcm = np.clip(audio, -1.0, 1.0)
    pcm = (pcm * 32767.0).astype("<i2")
    tmp = path + ".tmp"
    with wave.open(tmp, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm.tobytes())
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--voices", required=True)
    ap.add_argument("--voice", default="bm_george")
    ap.add_argument("--speed", type=float, default=1.1)
    ap.add_argument("--threads", type=int, default=2)
    args = ap.parse_args()

    lower_priority()
    import onnxruntime as rt
    from kokoro_onnx import Kokoro

    opts = rt.SessionOptions()
    opts.intra_op_num_threads = max(1, args.threads)
    opts.inter_op_num_threads = 1
    opts.execution_mode = rt.ExecutionMode.ORT_SEQUENTIAL
    session = rt.InferenceSession(args.model, sess_options=opts, providers=["CPUExecutionProvider"])
    kokoro = Kokoro.from_session(session, args.voices)

    voice = args.voice
    known = set(kokoro.get_voices())
    if voice not in known:
        sys.stderr.write("unknown voice %s, using bm_george\n" % voice)
        voice = "bm_george"
    lang = "en-gb" if voice.startswith("b") else "en-us"

    kokoro.create("Ready.", voice=voice, speed=args.speed, lang=lang)   # warm-up
    sys.stdout.write("READY\n")
    sys.stdout.flush()

    stdin = open(sys.stdin.fileno(), "r", encoding="utf-8-sig", errors="replace", closefd=False)
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        out = ""
        try:
            req = json.loads(line)
            text = (req.get("text") or "").strip()
            out = req.get("output_file") or ""
            speed = float(req.get("speed") or args.speed)
            v = req.get("voice") or voice
            if v not in known:
                v = voice
            if text and out:
                audio, sr = kokoro.create(text, voice=v, speed=speed,
                                          lang="en-gb" if v.startswith("b") else "en-us")
                write_wav(out, audio, sr)
        except Exception as e:
            sys.stderr.write("kokoro error: %r\n" % (e,))
            out = ""
        sys.stdout.write((out or "ERROR") + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
