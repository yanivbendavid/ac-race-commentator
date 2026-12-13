"""Qwen3-TTS voice engine for Race Commentator (most natural voice, runs on the GPU).

Runs with the portable Python in qwen\\python. Same protocol as the other
engines: one JSON object per line on stdin
  {"text": "...", "output_file": "C:/.../line1.wav", "who": "lead", "mood": 0-3}
writes a 16-bit WAV, prints the file path (or ERROR) on stdout.

The commentator's voice comes from qwen\\voices\\commentator.wav and the words
spoken in it (commentator.txt). That clip was made once with Qwen's VoiceDesign
model from a written description of the voice. Every line is then spoken in
that voice by the small, fast Base model, with a style instruction per
excitement level ("mood").
"""
import argparse
import ctypes
import json
import os
import sys
import wave

# How each excitement level should be delivered: 0 calm .. 3 huge.
STYLE = [
    "Calm, relaxed live TV commentary, conversational.",
    "Lively, engaged live TV race commentary.",
    "Excited, quick and energetic live race commentary.",
    "Huge excitement, loud and fast, a dramatic moment on live TV!",
]


def lower_priority():
    try:
        k32 = ctypes.windll.kernel32
        k32.SetPriorityClass(k32.GetCurrentProcess(), 0x00004000)  # BELOW_NORMAL
    except Exception:
        pass


def write_wav(path, audio, sample_rate):
    import numpy as np
    peak = float(np.abs(audio).max()) if len(audio) else 0.0
    if peak > 0.99:
        audio = audio * (0.99 / peak)
    pcm = (np.clip(audio, -1.0, 1.0) * 32767.0).astype("<i2")
    tmp = path + ".tmp"
    with wave.open(tmp, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm.tobytes())
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--voices", required=True, help="folder with commentator.wav and commentator.txt")
    ap.add_argument("--model", default="Qwen/Qwen3-TTS-12Hz-0.6B-Base")
    ap.add_argument("--pace", type=float, default=1.0, help="speaking speed (1.0 = natural)")
    ap.add_argument("--clone", default="icl", choices=["icl", "xvec"],
                    help="icl: closest copy of the voice; xvec: lighter and faster")
    args = ap.parse_args()
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, here)                      # for pace.py (-I skips it)
    import pace

    lower_priority()
    # The libraries print to stdout; keep stdout for our protocol only.
    proto = sys.stdout
    sys.stdout = sys.stderr
    os.environ.setdefault("HF_HOME", os.path.join(here, "hf"))
    os.environ["HF_HUB_OFFLINE"] = "1"            # models are already in the app folder
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    import warnings
    warnings.filterwarnings("ignore")
    import logging
    logging.disable(logging.WARNING)
    import numpy as np
    import torch
    torch.set_num_threads(2)
    from faster_qwen3_tts import FasterQwen3TTS

    model = FasterQwen3TTS.from_pretrained(args.model, device="cuda")
    ref_audio = os.path.join(args.voices, "commentator.wav")
    with open(os.path.join(args.voices, "commentator.txt"), encoding="utf-8") as f:
        ref_text = f.read().strip()

    def speak(text, mood):
        mood = max(0, min(3, mood))
        wavs, sr = model.generate_voice_clone(
            text=text, language="English", ref_audio=ref_audio, ref_text=ref_text,
            instruct=STYLE[mood], xvec_only=(args.clone == "xvec"))
        audio = np.asarray(wavs[0], dtype=np.float32).reshape(-1)
        audio = pace.tighten(audio, sr)
        if abs(args.pace - 1.0) > 0.01:
            audio = pace.wsola(audio, max(0.7, min(1.4, args.pace)), sr)
        return audio, sr

    speak("Ready to go.", 1)                      # warm-up (prepares the voice)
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
                audio, sr = speak(text, int(req.get("mood", 1)))
                write_wav(out, audio, sr)
        except Exception as e:
            sys.stderr.write("qwen error: %r\n" % (e,))
            out = ""
        proto.write((out or "ERROR") + "\n")
        proto.flush()


if __name__ == "__main__":
    main()
