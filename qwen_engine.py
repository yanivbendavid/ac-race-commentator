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
# Delivery per kind of event (sent by the app as "tone"); the biggest moments
# (excitement 3) get the bigger version.
TONE = {
    "welcome": ["Warm and upbeat, welcoming viewers to the race, building anticipation.",
                "Warm, upbeat and full of anticipation, welcoming viewers to a big race!"],
    "final": ["Rising tension, the race is nearly over.",
              "Electric excitement and tension, this is the final lap!"],
    "start": ["Building anticipation, eager and energetic, the race is about to explode into life.",
              "Explosive excitement, loud and thrilling, the race has just started!"],
    "overtake": ["Animated and quick, describing an overtake as it happens.",
                 "Thrilled, fast and rising, voice lifting as a car makes a brilliant pass!"],
    "battle": ["Tense and gripping, building suspense, speaking quickly.",
               "Breathless and urgent, on the edge of the seat, a fierce fight for position!"],
    "drama": ["Concerned and urgent, alarmed by trouble on track.",
              "Shocked and loud, gasping in disbelief at a crash or spin, voice full of alarm!"],
    "lead": ["Excited and admiring, something special is happening at the front.",
             "Elated and loud, a huge moment for the lead of the race!"],
    "win": ["Warm, proud and celebratory, praising a great result.",
            "Jubilant and triumphant, shouting with joy as the chequered flag falls!"],
    "react": ["Spontaneous, warm and amused, a natural off-the-cuff reaction.",
              "Spontaneous and astonished, an off-the-cuff gasp of excitement!"],
    "info": ["Brisk, clear and engaged, sharing race information.",
             "Brisk, clear and engaged, sharing race information."],
    "calm": ["Calm, relaxed and conversational, chatting during a quiet moment.",
             "Calm, relaxed and conversational, chatting during a quiet moment."],
}


# The race engineer on team radio: calm and concise, more urgent when it matters.
ENGINEER_STYLE = [
    "Calm, clear and concise, a race engineer talking to his driver over team radio.",
    "Clear, focused and encouraging, a race engineer giving his driver information over team radio.",
    "Urgent and focused, a quick, important team radio call to the driver.",
    "Urgent and firm, a raised voice on team radio, this is important!",
]
ENGINEER_TONE = {
    "win": ["Proud and happy, congratulating the driver over team radio.",
            "Elated, cheering and shouting with joy over team radio, they won!"],
    "final": ["Focused and encouraging, this is the last lap, bring it home.",
              "Intense and encouraging, last lap, everything on the line!"],
}


def style_for(tone, mood, who="lead"):
    if who == "engineer":
        pair = ENGINEER_TONE.get(tone)
        if pair:
            return pair[1] if mood >= 3 else pair[0]
        return ENGINEER_STYLE[max(0, min(3, mood))]
    pair = TONE.get(tone)
    if pair:
        return pair[1] if mood >= 3 else pair[0]
    return STYLE[max(0, min(3, mood))]


MODEL_NAME = "Qwen3-TTS-12Hz-0.6B-Base"


def find_model(here, wanted):
    """The model folder in qwen/models (installer or manual download), else the
    Hugging Face cache in qwen/hf."""
    if wanted:
        return wanted
    local = os.path.join(here, "models", MODEL_NAME)
    if os.path.isfile(os.path.join(local, "config.json")):
        return local
    return "Qwen/" + MODEL_NAME


def lower_priority():
    try:
        k32 = ctypes.windll.kernel32
        k32.SetPriorityClass(k32.GetCurrentProcess(), 0x00004000)  # BELOW_NORMAL
    except Exception:
        pass


def radio(audio, sr, seed=0):
    """Team radio sound: telephone band, a little grit, hiss and squelch clicks."""
    import numpy as np
    rng = np.random.default_rng(seed)
    n = len(audio)
    spec = np.fft.rfft(audio)
    f = np.fft.rfftfreq(n, 1.0 / sr)
    # smooth band-pass 300 Hz - 3.4 kHz with a presence lift around 1.8 kHz
    band = 1.0 / (1.0 + (300.0 / np.maximum(f, 1.0)) ** 4) / (1.0 + (f / 3400.0) ** 8)
    band *= 1.0 + 0.6 * np.exp(-((f - 1800.0) / 700.0) ** 2)
    a = np.fft.irfft(spec * band, n).astype(np.float32)
    a /= max(1e-6, float(np.abs(a).max()))
    a = np.tanh(a * 2.2) / np.tanh(2.2)              # light compression and grit

    def hiss(count, level):
        h = rng.standard_normal(int(count)).astype(np.float32)
        hs = np.fft.rfft(h)
        hf = np.fft.rfftfreq(len(h), 1.0 / sr)
        h = np.fft.irfft(hs / (1.0 + (300.0 / np.maximum(hf, 1.0)) ** 2) / (1.0 + (hf / 3400.0) ** 4), len(h))
        return (h / max(1e-6, float(np.abs(h).max())) * level).astype(np.float32)

    def click(level):
        k = int(sr * 0.035)
        return hiss(k, level) * np.linspace(1.0, 0.0, k, dtype=np.float32)

    a = a * 0.85 + hiss(len(a), 0.025)
    pre = np.concatenate([click(0.5), hiss(int(sr * 0.10), 0.05)])
    post = np.concatenate([hiss(int(sr * 0.12), 0.05), click(0.45)])
    return np.concatenate([pre, a, post]).astype(np.float32)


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
    ap.add_argument("--model", default="",
                    help="model folder or Hugging Face id (default: the folder qwen/models/" + MODEL_NAME + ")")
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

    model = FasterQwen3TTS.from_pretrained(find_model(here, args.model), device="cuda")
    # Voices: the commentator, and the race engineer if his clip is there.
    voices = {}
    for who in ("commentator", "engineer"):
        wav = os.path.join(args.voices, who + ".wav")
        txt = os.path.join(args.voices, who + ".txt")
        if os.path.isfile(wav) and os.path.isfile(txt):
            with open(txt, encoding="utf-8") as f:
                voices[who] = (wav, f.read().strip())
    counter = [0]

    def speak(text, mood, tone="", who="lead"):
        mood = max(0, min(3, mood))
        role = "engineer" if who == "engineer" and "engineer" in voices else "commentator"
        ref_audio, ref_text = voices[role]
        wavs, sr = model.generate_voice_clone(
            text=text, language="English", ref_audio=ref_audio, ref_text=ref_text,
            instruct=style_for(tone, mood, "engineer" if role == "engineer" else "lead"),
            xvec_only=(args.clone == "xvec"))
        audio = np.asarray(wavs[0], dtype=np.float32).reshape(-1)
        audio = pace.tighten(audio, sr)
        if abs(args.pace - 1.0) > 0.01 and role != "engineer":
            audio = pace.wsola(audio, max(0.7, min(1.4, args.pace)), sr)
        if role == "engineer":
            counter[0] += 1
            audio = radio(audio, sr, counter[0])
        return audio, sr

    speak("Ready to go.", 1)                      # warm-up (prepares the voices)
    if "engineer" in voices:
        speak("Radio check.", 1, who="engineer")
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
                audio, sr = speak(text, int(req.get("mood", 1)), req.get("tone") or "",
                                  req.get("who") or "lead")
                write_wav(out, audio, sr)
        except Exception as e:
            sys.stderr.write("qwen error: %r\n" % (e,))
            out = ""
        proto.write((out or "ERROR") + "\n")
        proto.flush()


if __name__ == "__main__":
    main()
