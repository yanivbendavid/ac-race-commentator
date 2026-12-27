"""Qwen3-TTS voice engine for Race Commentator (most natural voice, runs on the GPU).

Runs with the portable Python in qwen\\python. One JSON object per line on stdin:
  {"text": "...", "play": 1, "gain": 0.88, "who": "lead", "mood": 0-3, "tone": "..."}
    plays the line itself while it is still being made (the first words are
    heard about a second later) and prints "PLAYED <secs to make> <secs of
    speech> <secs until it could start>" once it is heard, or ERROR.
  {"text": "...", "output_file": "C:/.../line1.wav", ...}
    the same protocol as the other engines: writes a 16-bit WAV and prints its
    path (or ERROR). With "piece": 1 the file is a trimmed .ogg or .wav recording for the
    ready-made library, and the answer is "path|seconds".
  {"text": "...", "play": 1, "parts": "library/x.ogg:0.03|names/y.ogg:0.2", ...}
    plays ready-made recordings joined together (file:silence after it). The
    graphics card does nothing for these; the text is only spoken live if a
    recording can't be read.
    "bridge": "parts;parts;..." are short ready-made lines, played one after
    another only while this line isn't ready and nothing else is heard. They
    also work with "output_file", so recording a name leaves no silence.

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


# ---------------------------------------------------------------- ready-made recordings

def level(a, sr=24000):
    """The same loudness for every recording, judged on its louder parts."""
    import numpy as np
    f = int(sr * 0.02)
    n = max(1, len(a) // f)
    e = np.sqrt((a[:n * f].reshape(-1, f) ** 2).mean(1)) if len(a) >= f else np.array([1.0])
    loud = e[e > e.max() * 0.2]
    return a * (0.1 / max(1e-4, float(np.sqrt((loud ** 2).mean())))) if len(loud) else a


def make_piece(a, sr=24000):
    """Silence cut off at both ends, loudness set, edges softened: ready to be joined."""
    import numpy as np
    f = int(sr * 0.01)
    n = len(a) // f
    e = np.sqrt((a[:n * f].reshape(n, f) ** 2).mean(1))
    on = np.where(e > max(e.max() * 0.04, 0.003))[0]
    a = level(a[max(0, (on[0] - 2) * f):min(len(a), (on[-1] + 4) * f)].copy(), sr)
    k = min(int(sr * 0.005), len(a) // 4)
    a[:k] *= np.linspace(0, 1, k)
    a[-k:] *= np.linspace(1, 0, k)
    return a


def write_piece(path, a, sr):
    import numpy as np
    import soundfile
    a = np.asarray(a, np.float32)
    top = float(np.abs(a).max())
    if top > 0.97:
        a = a * (0.97 / top)
    if path.endswith(".wav"):                        # during a race: nothing but plain Python
        write_wav(path, a, sr)
        return
    tmp = path + ".tmp"
    soundfile.write(tmp, a, sr, format="OGG", subtype="VORBIS")
    os.replace(tmp, path)


def load_bridges(here, req, gain):
    out = []
    for b in (req.get("bridge") or "").split(";"):
        if b:
            try:
                out.append(join_parts(here, b, gain))
            except Exception as e:
                sys.stderr.write("bridge line not usable: %r\n" % (e,))
    return out


def join_parts(here, parts, gain, radio_seed=None):
    """The recordings of a line as 16-bit samples, at the wanted peak level."""
    import numpy as np
    import soundfile
    out = []
    for p in parts.split("|"):
        name, gap = p.rsplit(":", 1)
        a, sr = soundfile.read(os.path.join(here, *name.split("/")), dtype="float32")
        out += [level(a, sr), np.zeros(int(sr * float(gap)), np.float32)]
    a = np.concatenate(out[:-1])
    if radio_seed is not None:                       # one radio message, however many recordings it has
        a = radio(a, 24000, radio_seed)
    return to_pcm(a, gain / max(0.05, float(np.abs(a).max())))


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
        self.pause = 0.0                  # breath before it, when it follows another line
        self.ear = "both"                 # left | right | both
        self.cut = False                  # don't wait for the line being heard
        self.keep = who == "engineer"     # is not cut off by a big moment
        self.dropped = False              # a big moment came: not to be heard any more
        self.bridge = []                  # ready-made lines against silence until this one is ready
        self.bridged = 0                  # how many of them were needed


class Player:
    """Plays lines one after another through the Windows wave-out device while
    they are being made. Team radio can cut in over the commentator."""

    DUCKED = 0.4                          # how loud the commentator is while the engineer talks over him

    def __init__(self, sr, under=None):
        """under: the player that gets quieter while this one is heard (team radio on top)."""
        import threading
        from collections import deque
        from ctypes import wintypes as wt
        self.sr = sr
        self.under = under
        self.over = False                 # this one is being heard on top of the other
        self.gain = 1.0
        self.base = 0                     # samples played before the output was last restarted
        self.tape = deque()               # (sample position, samples at full volume, ear) not yet heard
        self.mm = ctypes.WinDLL("winmm")       # its own: there can be two players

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
        fmt = WAVEFORMATEX(1, 2, sr, sr * 4, 4, 16, 0)       # stereo: a line can be in one ear only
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
        if dump and under is not None:
            dump += ".radio"
        self.dump = open(dump, "wb") if dump else None
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def add(self, line):
        with self.cv:
            self.queue.append(line)
            self.cv.notify()

    def instant(self, line, cut):
        """A big moment (line.keep: not cut off by the next one): heard now (cut 1; 2 = whatever is being said), or right after the
        line being heard (cut 0). Calm lines that wait or are still being made are dropped."""
        with self.cv:
            for old in [q for q in self.queue if q.who != "engineer"]:
                self.queue.remove(old)
                old.dropped = True
                old.started.set()
            cur = self.cur
            playing = cur is not None and (cur.end_at is None or self.position() < cur.end_at)
            if playing and cut and (cut > 1 or not cur.keep):
                cur.dropped = True
                self.cut()
                self.cur = None
            line.done = line.ready = True
            self.queue.appendleft(line)
            try:
                import numpy as np
                self.step(np)
            except Exception as e:
                sys.stderr.write("player error: %r\n" % (e,))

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
            v //= 4
        return min(self.base + v, self.written)

    def volume(self, gain):
        """Changes the volume at once, also of what Windows already has: that is taken back and
        handed over again, from the sample that is being heard."""
        with self.cv:
            if not self.alive or gain == self.gain:
                return
            import numpy as np
            pos = self.position()
            rest = [(a[max(0, pos - at):], ear) for at, a, ear in self.tape if at + len(a) > pos]
            old, self.gain = self.gain, gain
            if not rest:
                return
            if self.dump:                                  # that part is written again
                self.dump.seek(-4 * (self.written - pos), 2)
                self.dump.truncate()
            self.mm.waveOutReset(self.h)
            self.release()
            self.tape.clear()
            self.base = self.written = pos
            n = min(len(rest[0][0]), int(self.sr * 0.05))   # a short slope instead of a step
            self.write(rest[0][0][:n], rest[0][1], np.linspace(old, gain, n))
            self.write(rest[0][0][n:], rest[0][1])
            for a, ear in rest[1:]:
                self.write(a, ear)

    def write(self, pcm, ear="both", slope=None):
        import numpy as np
        if not len(pcm):
            return
        pcm = np.asarray(pcm)
        self.tape.append((self.written, pcm, ear))
        while self.tape and self.tape[0][0] + len(self.tape[0][1]) < self.position() - self.sr:
            self.tape.popleft()
        if slope is not None or self.gain != 1.0:
            pcm = (pcm * (self.gain if slope is None else slope)).astype("<i2")
        both = np.zeros((len(pcm), 2), "<i2")
        if ear != "right":
            both[:, 0] = pcm
        if ear != "left":
            both[:, 1] = pcm
        pcm = both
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
        self.tape.clear()
        self.written = self.base = 0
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
                self.write(cur.chunks.popleft(), cur.ear)
            if done and cur.end_at is None:
                cur.end_at = self.written
        if self.over and not self.queue and cur is not None and cur.end_at is not None and pos >= cur.end_at:
            self.over = False
            self.under.volume(1.0)
        if not self.queue:
            return
        if not self.queue[0].ready:
            wait = self.queue[0]
            if wait.bridge and (cur is None or cur.end_at is not None) and self.written - pos < self.sr * 0.05:
                b = Line("lead")                           # silence ahead: say something ready-made
                self.write(np.zeros(int(self.sr * 0.25), "<i2"))
                b.start_at = self.written
                self.write(wait.bridge.pop(0))
                b.end_at, b.done, b.ready = self.written, True, True
                wait.bridged += 1
                self.cur = b
            return
        if cur is not None and cur.end_at is None:
            return                                         # still being made
        nxt = self.queue.popleft()
        playing = cur is not None and pos < cur.end_at
        if (playing and (nxt.cut or nxt.who == "engineer" and cur.who != "engineer" and not cur.keep)
                and (cur.end_at - pos) / float(self.sr) > (0.3 if nxt.cut else 1.2)):
            self.cut()                                     # team radio cuts in, like on TV
            playing = False
        if playing and cur.who != nxt.who:
            self.write(np.zeros(int(self.sr * 0.18), "<i2"))   # natural hand-over between voices
        elif playing and nxt.pause:
            self.write(np.zeros(int(self.sr * nxt.pause), "<i2"))
        nxt.start_at = self.written
        if self.under is not None and not self.over:
            self.over = True
            self.under.volume(self.DUCKED)
        if self.dump:                                      # testing: when each line starts
            import time
            with open(self.dump.name + ".txt", "a") as f:
                f.write("%.3f %s keep=%d ahead=%.2f\n" % (time.time(), nxt.who, nxt.keep, max(0, self.written - pos) / float(self.sr) if playing else 0))
        self.cur = nxt
        self.waiting_start.append(nxt)
        while nxt.chunks:
            self.write(nxt.chunks.popleft(), nxt.ear)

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


class Dropped(Exception):
    """A big moment took the place of this line."""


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
    ap.add_argument("--no-model", action="store_true", help="only play recordings: the graphics card is not used")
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
    radio_player = [None]                         # the engineer's own, for talking over the commentator
    player_lock = threading.Lock()
    now_file = os.path.splitext(args.stop_file)[0] + ".now" if args.stop_file else ""

    def get_player():
        with player_lock:
            if player[0] is None:
                player[0] = Player(24000)
        return player[0]

    def get_radio():
        under = get_player()
        with player_lock:
            if radio_player[0] is None:
                radio_player[0] = Player(24000, under)
        return radio_player[0]

    def instant():
        """The app puts big moments in this file, so they don't wait for the line being made."""
        try:
            with open(now_file, encoding="utf-8") as f:
                req = json.load(f)
            os.remove(now_file)
        except (OSError, ValueError):
            return                                # still being written: next time
        try:
            line = Line("lead")
            line.keep = bool(req.get("keep"))
            line.chunks.append(join_parts(here, req["parts"], float(req.get("gain", 0.9))))
            get_player().instant(line, int(req.get("cut", 0)))
        except Exception as e:
            sys.stderr.write("instant line not usable: %r\n" % (e,))

    def watch():
        while not os.path.exists(args.stop_file):
            if os.path.exists(now_file):
                instant()
            time.sleep(0.02)
        stop.set()
        for p in (radio_player[0], player[0]):
            if p is not None:
                p.hush()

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
    model = None
    if not args.no_model:
        import torch
        torch.set_num_threads(2)
        from faster_qwen3_tts import FasterQwen3TTS
    if stop.is_set():
        return

    def release():
        """Let the graphics card finish what it was given, then hand the memory back."""
        nonlocal model
        if model is None:
            return
        import gc
        torch.cuda.synchronize()
        model = None
        gc.collect()
        torch.cuda.empty_cache()
        torch.cuda.synchronize()

    if not args.no_model:
        model = FasterQwen3TTS.from_pretrained(find_model(here, args.model), device="cuda")
    # Voices: the commentator, and the race engineer if his clip is there.
    voices = {}
    for who in ("commentator", "engineer", "analyst"):         # the analyst: only when recording lines
        wav = os.path.join(args.voices, who + ".wav")
        txt = os.path.join(args.voices, who + ".txt")
        if os.path.isfile(wav) and os.path.isfile(txt):
            with open(txt, encoding="utf-8") as f:
                voices[who] = (wav, f.read().strip())
    counter = [0]

    def speak(text, mood, tone="", who="lead", piece=False):
        mood = max(0, min(3, mood))
        role = who if who in ("engineer", "analyst") and who in voices else "commentator"
        ref_audio, ref_text = voices[role]
        wavs, sr = model.generate_voice_clone(
            text=text, language="English", ref_audio=ref_audio, ref_text=ref_text,
            instruct=style_for(tone, mood, "engineer" if role == "engineer" else "lead"),
            xvec_only=(args.clone == "xvec"))
        audio = np.asarray(wavs[0], dtype=np.float32).reshape(-1)
        audio = pace.tighten(audio, sr)
        if abs(args.pace - 1.0) > 0.01 and role != "engineer":
            audio = pace.wsola(audio, max(0.7, min(1.4, args.pace)), sr)
        if piece:
            audio = make_piece(audio, sr)
        elif role == "engineer":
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

    def stream(text, mood, tone="", who="lead", gain=0.9, line=None, first=False, out=None):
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
            if line is not None and line.dropped:
                pieces.close()
                raise Dropped()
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
                    (out or player[0]).poke()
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
            (out or player[0]).poke()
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
        if model is not None:
            stream("Ready to go, lights out and away we go.", 1, first=True)
        if model is not None and "engineer" in voices:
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
                get_player()
                line = Line(who if who in ("engineer", "analyst") else "lead")
                gain = float(req.get("gain", 0.9))
                line.cut = bool(req.get("cut"))
                line.ear = req.get("ear") or "both"
                mine, carrier = player[0], None
                if req.get("over"):                       # heard together with the commentator
                    mine = get_radio()
                    if req.get("bridge"):
                        carrier = Line("lead")            # nothing to hear itself, but keeps the talk going
                        carrier.bridge = load_bridges(here, req, gain)
                        player[0].add(carrier)
                else:
                    line.bridge = load_bridges(here, req, gain)
                mine.add(line)
                pcm = None
                if req.get("parts"):
                    try:
                        pcm = join_parts(here, req["parts"], gain, int(time.time()) if who == "engineer" else None)
                    except Exception as e:
                        sys.stderr.write("recording not usable, speaking it: %r\n" % (e,))
                try:
                    if pcm is not None:
                        line.chunks.append(pcm)
                        line.pause = 0.2
                        made_s, audio_s, ready_s = 0.0, len(pcm) / 24000.0, 0.0
                    elif model is None:
                        made_s, audio_s, ready_s = 0.01, 0.0, 0.0     # nothing here can say it
                    else:
                        made_s, audio_s, ready_s = stream(text, mood, tone, who, gain, line, out=mine)
                finally:
                    line.done = line.ready = True
                    mine.poke()
                    if carrier is not None:
                        carrier.done = carrier.ready = True
                        player[0].poke()
                t_end = time.time() + 30.0        # reply once it is heard, as before
                while mine is player[0] and not line.started.wait(0.1) and not stop.is_set() and time.time() < t_end:
                    pass
                reply = "PLAYED %.2f %.2f %.2f %.2f %d" % (made_s, audio_s, ready_s, line.dry, line.bridged)
            elif text and out:
                line = None
                if req.get("bridge"):
                    get_player()
                    line = Line("lead")                    # nothing to hear itself, but keeps the talk going
                    line.bridge = load_bridges(here, req, float(req.get("gain", 0.9)))
                    player[0].add(line)
                try:
                    audio, sr = speak(text, mood, tone, who, bool(req.get("piece")))
                finally:
                    if line is not None:
                        line.done = line.ready = True
                        player[0].poke()
                if req.get("piece"):
                    write_piece(out, audio, sr)
                    reply = "%s|%.2f" % (out, len(audio) / float(sr))
                else:
                    write_wav(out, audio, sr)
                    reply = out
        except Stopped:
            break
        except Dropped:
            reply = "PLAYED 0.01 0.00 0.00 0.00 0"
        except Exception as e:
            sys.stderr.write("qwen error: %r\n" % (e,))
        proto.write(reply + "\n")
        proto.flush()
    for p in (radio_player[0], player[0]):
        if p is not None and not stop.is_set():
            p.close()                             # let the last line be heard
    release()


if __name__ == "__main__":
    main()
