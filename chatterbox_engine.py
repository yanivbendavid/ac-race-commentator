"""Chatterbox voice engine for Race Commentator (expressive, runs on the GPU).

Runs with the portable Python in chatterbox\\python. Same protocol as
kokoro_engine.py: one JSON object per line on stdin
  {"text": "...", "output_file": "C:/.../line1.wav", "who": "lead"|"colour", "mood": 0-3}
writes a 16-bit WAV, prints the file path (or ERROR) on stdout.

Excitement ("mood") maps to Chatterbox's emotion exaggeration: calm lines are
read evenly, big moments are shouted out. The two commentators' voices come
from short reference clips in chatterbox\\voices (lead.wav, colour.wav).
"""
import argparse
import ctypes
import json
import os
import sys
import wave

# (exaggeration, cfg_weight) per mood: 0 calm, 1 normal, 2 excited, 3 huge.
# Lower cfg_weight gives faster, more energetic delivery with high exaggeration.
MOODS = [(0.35, 0.5), (0.5, 0.5), (0.8, 0.4), (1.1, 0.3)]
# Turbo has no exaggeration control; for the biggest moments it gets a cue tag.
TURBO_HUGE = ["[surprised] ", "[dramatic] ", "[surprised] "]
# Speaking tempo per mood (pitch unchanged), on top of trimming dead air.
# Race commentators talk fast, faster still when something happens.
TEMPO = [1.08, 1.18, 1.24, 1.30]


def lower_priority():
    try:
        k32 = ctypes.windll.kernel32
        k32.SetPriorityClass(k32.GetCurrentProcess(), 0x00004000)  # BELOW_NORMAL
    except Exception:
        pass


def write_wav(path, audio, sample_rate):
    import numpy as np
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
    ap.add_argument("--voices", required=True, help="folder with lead.wav and colour.wav")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--model", default="turbo", choices=["turbo", "standard"])
    ap.add_argument("--pace", type=float, default=1.0, help="extra speed factor on top of TEMPO")
    args = ap.parse_args()
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # for pace.py (-I skips it)
    import pace

    lower_priority()
    # The libraries print to stdout; keep stdout for our protocol only.
    proto = sys.stdout
    sys.stdout = sys.stderr
    here = os.path.dirname(os.path.abspath(__file__))
    os.environ.setdefault("HF_HOME", os.path.join(here, "hf"))
    os.environ["HF_HUB_OFFLINE"] = "1"            # model is already in the app folder
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    import warnings
    warnings.filterwarnings("ignore")
    import torch
    torch.set_num_threads(2)
    import random

    device = args.device if (args.device != "cuda" or torch.cuda.is_available()) else "cpu"
    turbo = args.model == "turbo"
    if turbo:
        # Turbo: about twice as fast; keeps up while the game uses the GPU.
        from chatterbox.tts_turbo import ChatterboxTurboTTS
        model = ChatterboxTurboTTS.from_pretrained(device=device)
    else:
        from chatterbox.tts import ChatterboxTTS
        model = ChatterboxTTS.from_pretrained(device=device)

    # Prepare each commentator's voice once and keep it. Without a lead.wav the
    # lead uses Chatterbox's own built-in voice (from a real human recording).
    builtin = model.conds
    conds = {}
    for who in ("lead", "colour"):
        ref = os.path.join(args.voices, who + ".wav")
        if os.path.isfile(ref):
            model.prepare_conditionals(ref, exaggeration=0.5)
            conds[who] = model.conds
    default = conds.get("lead") or builtin

    def speak(text, who, mood):
        model.conds = conds.get(who, default)
        mood = max(0, min(3, mood))
        with torch.inference_mode():
            if turbo:
                # No emotion dial on Turbo: steer the delivery with its cue tags instead.
                if mood >= 3:
                    text = random.choice(TURBO_HUGE) + text
                wav = model.generate(text)
            else:
                ex, cfg = MOODS[mood]
                wav = model.generate(text, exaggeration=ex, cfg_weight=cfg)
        audio = wav.squeeze(0).cpu().numpy()
        audio = pace.tighten(audio, model.sr)
        speed = max(0.7, min(1.6, TEMPO[mood] * args.pace))
        return pace.wsola(audio, speed, model.sr), model.sr

    speak("Ready.", "lead", 1)                     # warm-up
    proto.write("READY\n")
    proto.flush()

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
            if text and out:
                audio, sr = speak(text, req.get("who") or "lead", int(req.get("mood", 1)))
                write_wav(out, audio, sr)
        except Exception as e:
            sys.stderr.write("chatterbox error: %r\n" % (e,))
            out = ""
        proto.write((out or "ERROR") + "\n")
        proto.flush()


if __name__ == "__main__":
    main()
