"""Qwen3-TTS voice engine for Race Commentator (most natural voice, runs on the GPU).

Runs with the portable Python in qwen\\python. One JSON object per line on stdin:
  {"text": "...", "play": 1, "gain": 0.88, "who": "lead", "mood": 0-3, "tone": "..."}
    plays the line itself while it is still being made (the first words are
    heard about a second later) and prints "PLAYED <secs to make> <secs of
    speech> <secs until it could start>" once it is heard, or ERROR.
  {"text": "...", "output_file": "C:/.../line1.wav", ...}
    the same protocol as the other engines: writes a 16-bit WAV and prints its
    path (or ERROR).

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


# ---------------------------------------------------------------- streaming playback
# Lines are played while they are still being made: the first words are heard
# about a second after the request instead of after the whole line is ready.

class Tightener:
    """pace.tighten as the audio arrives: drops silence at the start and the
    end of a line and shortens long pauses inside it."""

    def __init__(self, sr, ref_rms, max_pause=0.18, edge=0.04, thresh_db=-38.0):
        import numpy as np
        self.np = np
        self.hop = int(sr * 0.01)
        self.rest = np.zeros(0, np.float32)
        self.ref = ref_rms                # loudness of earlier lines, to judge the start
        self.k = 10 ** (thresh_db / 20.0)
        self.max_run = int(round(max_pause / 0.01))
        self.edge = int(round(edge / 0.01))
        self.started = False
        self.held = []                    # quiet frames: kept only if speech follows
        self.line_max = 0.0

    def feed(self, x):
        np = self.np
        x = np.concatenate([self.rest, np.asarray(x, np.float32).reshape(-1)])
        n = len(x) // self.hop
        self.rest = x[n * self.hop:]
        out = []
        for i in range(n):
            f = x[i * self.hop:(i + 1) * self.hop]
            rms = float(np.sqrt(np.mean(f * f)))
            self.line_max = max(self.line_max, rms)
            if rms > self.k * max(self.line_max, 0.5 * self.ref):
                out.extend(self.held if self.started else self.held[-self.edge:])
                self.started = True
                self.held = []
                out.append(f)
            else:
                self.held.append(f)
                if self.started:
                    del self.held[self.max_run:]
                else:
                    del self.held[:-self.edge]
        return np.concatenate(out) if out else np.zeros(0, np.float32)

    def flush(self):
        np = self.np
        tail = self.held[:self.edge] if self.started else []
        self.held = []
        return np.concatenate(tail) if tail else np.zeros(0, np.float32)


class RadioFx:
    """The team radio sound of radio(), for audio that arrives in pieces."""

    def __init__(self, sr, ref_peak, seed=0):
        import numpy as np
        from scipy import signal
        self.np, self.signal, self.sr = np, signal, sr
        self.rng = np.random.default_rng(seed)
        # telephone band 300 Hz - 3.4 kHz with a presence lift around 1.8 kHz
        A, w0, q = 10 ** (4.0 / 40.0), 2 * np.pi * 1800.0 / sr, 1.3
        al, c = np.sin(w0) / (2 * q), np.cos(w0)
        peak = np.array([1 + al * A, -2 * c, 1 - al * A, 1 + al / A, -2 * c, 1 - al / A])
        self.sos = np.vstack([signal.butter(4, 300, "highpass", fs=sr, output="sos"),
                              signal.butter(6, 3400, "lowpass", fs=sr, output="sos"),
                              peak / peak[3]])
        self.zi = np.zeros((self.sos.shape[0], 2))
        self.hsos = np.vstack([signal.butter(2, 300, "highpass", fs=sr, output="sos"),
                               signal.butter(4, 3400, "lowpass", fs=sr, output="sos")])
        self.hzi = np.zeros((self.hsos.shape[0], 2))
        test = signal.sosfilt(self.hsos, self.rng.standard_normal(sr))
        self.hstd = float(np.std(test[sr // 4:])) or 1.0
        self.norm = 1.0 / max(1e-4, ref_peak)
        self.peak = 0.0                   # filtered peak of this line (to learn from)

    def noise(self, n, level):
        np = self.np
        h, self.hzi = self.signal.sosfilt(self.hsos, self.rng.standard_normal(int(n)), zi=self.hzi)
        return (h * (level / 4.0 / self.hstd)).astype(np.float32)

    def click(self, level):
        k = int(self.sr * 0.035)
        return self.noise(k, level) * self.np.linspace(1.0, 0.0, k, dtype=self.np.float32)

    def start(self):
        return self.np.concatenate([self.click(0.5), self.noise(self.sr * 0.10, 0.05)])

    def process(self, x):
        np = self.np
        if not len(x):
            return np.zeros(0, np.float32)
        y, self.zi = self.signal.sosfilt(self.sos, x, zi=self.zi)
        self.peak = max(self.peak, float(np.abs(y).max()))
        y = np.tanh(y * self.norm * 2.2) / np.tanh(2.2)     # light compression and grit
        return (y * 0.85 + self.noise(len(y), 0.025)).astype(np.float32)

    def end(self):
        return self.np.concatenate([self.noise(self.sr * 0.12, 0.05), self.click(0.45)])


def to_pcm(audio, gain):
    """Volume, a soft limiter instead of clipping, 16-bit samples."""
    import numpy as np
    y = np.asarray(audio, np.float32) * gain
    a = np.abs(y)
    over = a > 0.9
    if over.any():
        y[over] = np.sign(y[over]) * (0.9 + 0.1 * np.tanh((a[over] - 0.9) / 0.1))
    return (y * 32767.0).astype("<i2")


class Line:
    """One line on its way to the speakers."""

    def __init__(self, who):
        import threading
        from collections import deque
        self.who = who
        self.chunks = deque()             # 16-bit pieces waiting to be played
        self.ready = False                # enough is made to start without running dry
        self.done = False                 # all of it is made
        self.started = threading.Event()  # first sound has left the speakers
        self.start_at = None              # sample position where it starts
        self.end_at = None
        self.dry = 0.0                    # seconds it ran out of audio mid-line


class Player:
    """Plays lines one after another through the Windows wave-out device while
    they are being made. Team radio can cut in over the commentator."""

    def __init__(self, sr):
        import threading
        from collections import deque
        from ctypes import wintypes as wt
        self.sr = sr
        self.mm = ctypes.windll.winmm

        class WAVEFORMATEX(ctypes.Structure):
            _fields_ = [("wFormatTag", wt.WORD), ("nChannels", wt.WORD), ("nSamplesPerSec", wt.DWORD),
                        ("nAvgBytesPerSec", wt.DWORD), ("nBlockAlign", wt.WORD),
                        ("wBitsPerSample", wt.WORD), ("cbSize", wt.WORD)]

        class WAVEHDR(ctypes.Structure):
            _fields_ = [("lpData", ctypes.c_void_p), ("dwBufferLength", wt.DWORD),
                        ("dwBytesRecorded", wt.DWORD), ("dwUser", ctypes.c_size_t),
                        ("dwFlags", wt.DWORD), ("dwLoops", wt.DWORD),
                        ("lpNext", ctypes.c_void_p), ("reserved", ctypes.c_size_t)]

        class MMTIME(ctypes.Structure):
            _fields_ = [("wType", wt.UINT), ("u", ctypes.c_ubyte * 8)]

        self.WAVEHDR, self.MMTIME = WAVEHDR, MMTIME
        fmt = WAVEFORMATEX(1, 1, sr, sr * 2, 2, 16, 0)
        self.h = ctypes.c_void_p()
        mm = self.mm
        mm.waveOutOpen.argtypes = [ctypes.POINTER(ctypes.c_void_p), wt.UINT, ctypes.POINTER(WAVEFORMATEX),
                                   ctypes.c_size_t, ctypes.c_size_t, wt.DWORD]
        for name in ("waveOutPrepareHeader", "waveOutUnprepareHeader", "waveOutWrite"):
            getattr(mm, name).argtypes = [ctypes.c_void_p, ctypes.POINTER(WAVEHDR), wt.UINT]
        mm.waveOutGetPosition.argtypes = [ctypes.c_void_p, ctypes.POINTER(MMTIME), wt.UINT]
        mm.waveOutReset.argtypes = [ctypes.c_void_p]
        mm.waveOutClose.argtypes = [ctypes.c_void_p]
        r = mm.waveOutOpen(ctypes.byref(self.h), 0xFFFFFFFF, ctypes.byref(fmt), 0, 0, 0)
        if r != 0:
            raise RuntimeError("could not open the sound output (error %d)" % r)
        self.cv = threading.Condition()
        self.queue = deque()              # lines waiting their turn
        self.cur = None                   # line being played (or written)
        self.waiting_start = []           # lines written but not heard yet
        self.inflight = deque()           # (header, buffer) handed to Windows
        self.written = 0                  # samples handed over since the last reset
        self.alive = True
        dump = os.environ.get("RC_PLAY_DUMP")    # testing: keep a copy of what is played
        self.dump = open(dump, "wb") if dump else None
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def add(self, line):
        with self.cv:
            self.queue.append(line)
            self.cv.notify()

    def poke(self):
        with self.cv:
            self.cv.notify()

    def position(self):
        t = self.MMTIME()
        t.wType = 2                                        # TIME_SAMPLES
        if self.mm.waveOutGetPosition(self.h, ctypes.byref(t), ctypes.sizeof(t)) != 0:
            return self.written
        v = int.from_bytes(bytes(t.u[:4]), "little")
        if t.wType == 4:                                   # TIME_BYTES
            v //= 2
        return min(v, self.written)

    def write(self, pcm):
        step = self.sr // 10                               # 0.1 s pieces: a cut-in is quick
        for i in range(0, len(pcm), step):
            buf = ctypes.create_string_buffer(pcm[i:i + step].tobytes())
            hdr = self.WAVEHDR()
            hdr.lpData = ctypes.cast(buf, ctypes.c_void_p)
            hdr.dwBufferLength = len(buf.raw) - 1          # create_string_buffer adds a NUL
            self.mm.waveOutPrepareHeader(self.h, ctypes.byref(hdr), ctypes.sizeof(hdr))
            self.mm.waveOutWrite(self.h, ctypes.byref(hdr), ctypes.sizeof(hdr))
            self.inflight.append((hdr, buf))
            if self.dump:
                self.dump.write(pcm[i:i + step].tobytes())
            self.written += min(step, len(pcm) - i)

    def release(self):
        while self.inflight and self.inflight[0][0].dwFlags & 1:      # WHDR_DONE
            hdr, _ = self.inflight.popleft()
            self.mm.waveOutUnprepareHeader(self.h, ctypes.byref(hdr), ctypes.sizeof(hdr))

    def cut(self):
        self.mm.waveOutReset(self.h)
        self.release()
        self.written = 0
        for line in self.waiting_start:
            line.started.set()
        self.waiting_start = []

    def run(self):
        import numpy as np
        while self.alive:
            with self.cv:
                self.cv.wait(0.01)
                try:
                    self.step(np)
                except Exception as e:
                    sys.stderr.write("player error: %r\n" % (e,))

    def step(self, np):
        self.release()
        pos = self.position()
        for line in list(self.waiting_start):
            if pos >= line.start_at:
                line.started.set()
                self.waiting_start.remove(line)
        cur = self.cur
        if (cur is not None and cur.end_at is None and cur.start_at is not None
                and cur.start_at <= pos >= self.written):
            cur.dry += 0.01                                # waiting for the next piece
        if cur is not None:
            done = cur.done                                # read first: chunks may still arrive
            while cur.chunks:
                self.write(cur.chunks.popleft())
            if done and cur.end_at is None:
                cur.end_at = self.written
        if not self.queue or not self.queue[0].ready:
            return
        if cur is not None and cur.end_at is None:
            return                                         # still being made
        nxt = self.queue.popleft()
        playing = cur is not None and pos < cur.end_at
        if (playing and nxt.who == "engineer" and cur.who != "engineer"
                and (cur.end_at - pos) / float(self.sr) > 1.2):
            self.cut()                                     # team radio cuts in, like on TV
            playing = False
        if playing and cur.who != nxt.who:
            self.write(np.zeros(int(self.sr * 0.18), "<i2"))   # natural hand-over between voices
        nxt.start_at = self.written
        self.cur = nxt
        self.waiting_start.append(nxt)
        while nxt.chunks:
            self.write(nxt.chunks.popleft())

    def hush(self):
        """Silence at once and stay silent (the voice is being switched off)."""
        with self.cv:
            self.queue.clear()
            self.cur = None
            self.alive = False
            self.cut()

    def busy(self):
        with self.cv:
            return bool(self.queue) or (self.cur is not None and
                                        (self.cur.end_at is None or self.position() < self.cur.end_at))

    def close(self, wait=10.0):
        import time
        t = time.time() + wait
        while self.busy() and time.time() < t:
            time.sleep(0.05)
        self.alive = False
        self.thread.join(1.0)
        self.mm.waveOutReset(self.h)
        self.release()
        self.mm.waveOutClose(self.h)


class Stopped(Exception):
    """The voice is being switched off: leave the line where it is."""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--voices", required=True, help="folder with commentator.wav and commentator.txt")
    ap.add_argument("--model", default="",
                    help="model folder or Hugging Face id (default: the folder qwen/models/" + MODEL_NAME + ")")
    ap.add_argument("--pace", type=float, default=1.0, help="speaking speed (1.0 = natural)")
    ap.add_argument("--clone", default="icl", choices=["icl", "xvec"],
                    help="icl: closest copy of the voice; xvec: lighter and faster")
    ap.add_argument("--stop-file", default="", help="when this file appears: go silent, finish the work "
                    "already on the graphics card, free it and exit")
    args = ap.parse_args()
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, here)                      # for pace.py (-I skips it)
    import pace

    lower_priority()
    # Killing this process in the middle of its work on the graphics card can upset the
    # driver, so the helper asks for a stop with a file and we end between two pieces.
    import threading
    import time
    stop = threading.Event()
    player = [None]

    def watch():
        while not os.path.exists(args.stop_file):
            time.sleep(0.05)
        stop.set()
        if player[0] is not None:
            player[0].hush()

    if args.stop_file:
        threading.Thread(target=watch, daemon=True).start()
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
    if stop.is_set():
        return

    def release():
        """Let the graphics card finish what it was given, then hand the memory back."""
        nonlocal model
        import gc
        torch.cuda.synchronize()
        model = None
        gc.collect()
        torch.cuda.empty_cache()
        torch.cuda.synchronize()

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

    # What earlier lines sounded like, per voice: the streaming path needs it
    # before a line is complete (silence threshold, loudness, radio level).
    learned = {"commentator": {"rms": 0.05, "peak": 0.6, "radio": 0.6, "word": 0.34},
               "engineer": {"rms": 0.05, "peak": 0.6, "radio": 0.6, "word": 0.34}}
    rate = [2.0]                  # seconds of speech made per second, after the first piece

    def learn(d, key, value, first=False):
        if value > 0:
            d[key] = value if first else 0.7 * d[key] + 0.3 * value

    def stream(text, mood, tone="", who="lead", gain=0.9, line=None, first=False):
        """Make a line in pieces. With `line`, the pieces go to the player, which
        starts once playing can no longer run dry. Returns (seconds to make it,
        seconds of speech, seconds until it could start)."""
        t0 = time.perf_counter()
        mood = max(0, min(3, mood))
        role = "engineer" if who == "engineer" and "engineer" in voices else "commentator"
        ref_audio, ref_text = voices[role]
        d = learned[role]
        sr = 24000
        tight = Tightener(sr, d["rms"])
        fx = None
        made = [0]                                # samples produced so far
        ready_after = None
        words = max(1, len(text.split()))
        est = words * d["word"] * 1.1 + 0.2       # expected length of the line in seconds
        peak = 0.0
        if role == "engineer":
            counter[0] += 1
            fx = RadioFx(sr, d["radio"], counter[0])
            g = min(4.0, gain / 0.9)
        else:
            g = min(4.0, gain / max(0.05, d["peak"]))

        def push(audio):
            if line is not None and len(audio):
                line.chunks.append(to_pcm(audio, g))
            made[0] += len(audio)

        if fx is not None:
            push(fx.start())
        chunks = 0
        first_at = first_made = None
        slow = float(os.environ.get("RC_TEST_SLOW", "0"))   # testing: act like a busy graphics card
        pieces = model.generate_voice_clone_streaming(
            text=text, language="English", ref_audio=ref_audio, ref_text=ref_text,
            instruct=style_for(tone, mood, "engineer" if role == "engineer" else "lead"),
            xvec_only=(args.clone == "xvec"), chunk_size=8)
        for chunk, _sr, _t in pieces:
            if stop.is_set():
                pieces.close()
                raise Stopped()
            chunks += 1
            if slow:
                time.sleep(slow)
            a = tight.feed(chunk)
            if len(a):
                peak = max(peak, float(np.abs(a).max()))
            push(fx.process(a) if fx is not None else a)
            now = time.perf_counter() - t0
            if first_at is None:
                first_at, first_made = now, made[0]
            elif now - first_at > 0.05:
                steady = (made[0] - first_made) / float(sr) / (now - first_at)
            if line is not None and not line.ready:
                # Start once what is made covers what playing will need before
                # the rest arrives: est * (1 - speed) seconds, plus a margin.
                r = rate[0] if chunks < 2 else (steady if chunks >= 3 else min(rate[0], steady))
                have = made[0] / float(sr)
                if have >= max(0.3, est * max(0.0, 1.0 - r) + 0.25) and (chunks >= 2 or r > 1.3):
                    line.ready = True
                    ready_after = now
                    player[0].poke()
        a = tight.flush()
        push(fx.process(a) if fx is not None else a)
        if fx is not None:
            push(fx.end())
        total = time.perf_counter() - t0
        if line is not None:
            line.done = True
            if not line.ready:
                line.ready = True
                ready_after = total
            player[0].poke()
        learn(d, "rms", tight.line_max, first)
        learn(d, "peak", peak, first)
        if fx is not None:
            learn(d, "radio", fx.peak, first)
        if chunks >= 3:
            rate[0] = steady if first else 0.6 * rate[0] + 0.4 * steady
        speech = (made[0] - (int(sr * 0.48) if fx is not None else 0)) / float(sr)   # less the radio clicks
        if speech > 0.5:
            learn(d, "word", speech / words, first)
        return total, made[0] / float(sr), ready_after if ready_after is not None else total

    # warm-up: prepares both ways of speaking and learns how loud the voices are
    try:
        if stop.is_set():
            raise Stopped()
        stream("Ready to go, lights out and away we go.", 1, first=True)
        if "engineer" in voices:
            stream("Radio check, loud and clear.", 1, who="engineer", first=True)
    except Stopped:
        release()
        return
    proto.write("READY\n")
    proto.flush()

    stdin = open(sys.stdin.fileno(), "r", encoding="utf-8-sig", errors="replace", closefd=False)
    for raw in stdin:
        raw = raw.strip()
        if stop.is_set():
            break
        if not raw:
            continue
        reply = "ERROR"
        try:
            req = json.loads(raw)
            text = (req.get("text") or "").strip()
            out = req.get("output_file") or ""
            mood, tone, who = int(req.get("mood", 1)), req.get("tone") or "", req.get("who") or "lead"
            if text and req.get("play"):
                # played here while it is being made
                if player[0] is None:
                    player[0] = Player(24000)
                line = Line("engineer" if who == "engineer" else "lead")
                player[0].add(line)
                try:
                    made_s, audio_s, ready_s = stream(text, mood, tone, who,
                                                      float(req.get("gain", 0.9)), line)
                finally:
                    line.done = line.ready = True
                    player[0].poke()
                t_end = time.time() + 30.0        # reply once it is heard, as before
                while not line.started.wait(0.1) and not stop.is_set() and time.time() < t_end:
                    pass
                reply = "PLAYED %.2f %.2f %.2f %.2f" % (made_s, audio_s, ready_s, line.dry)
            elif text and out:
                audio, sr = speak(text, mood, tone, who)
                write_wav(out, audio, sr)
                reply = out
        except Stopped:
            break
        except Exception as e:
            sys.stderr.write("qwen error: %r\n" % (e,))
        proto.write(reply + "\n")
        proto.flush()
    if player[0] is not None and not stop.is_set():
        player[0].close()                         # let the last line be heard
    release()


if __name__ == "__main__":
    main()
