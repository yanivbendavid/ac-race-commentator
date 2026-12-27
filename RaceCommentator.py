# Race Commentator - live English commentary for Assetto Corsa
# Python app (AC embedded Python 3.3: no f-strings!)
#
# Reads telemetry of every car (positions, track progress, speed, laps,
# pit lane, lap times), detects race events (start, overtakes, battles,
# fastest laps, pit stops, slow cars, final lap, finish) and turns them into
# spoken commentary through a hidden Windows text-to-speech helper.

import os
import sys
import time
import wave
import random
import struct
import json
import threading
import re

try:
    import ac
    import acsys
except ImportError:  # allows offline testing with a mock
    ac = None
    acsys = None

APP_NAME = "Race Commentator"
APP_DIR = os.path.dirname(os.path.abspath(__file__))
AC_ROOT = os.path.abspath(os.path.join(APP_DIR, "..", "..", ".."))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)
import championship  # noqa: E402  (the season kept by the Lap Matcher app)
import field     # noqa: E402  (what is true about each driver right now)
import library   # noqa: E402  (lines recorded beforehand)
import ready     # noqa: E402  (the lines written for it)
import phrases   # noqa: E402  (more ways to say things)
import trackmap  # noqa: E402  (lives next to this file)
LOG_FILE = os.path.join(APP_DIR, "commentary_log.txt")
SPEAKER_PS1 = os.path.join(APP_DIR, "speaker.ps1")
RUN_FILE = os.path.join(APP_DIR, "speaker_run_{0}.{1}")     # one pair (state, stop) per started voice
CLIPS_DIR = os.path.join(APP_DIR, "qwen", "clips")
CONFIG_FILE = os.path.join(APP_DIR, "config.ini")
AI_LOG_FILE = os.path.join(APP_DIR, "ai_log.txt")
VOICE_LOG_FILE = os.path.join(APP_DIR, "voice_log.txt")

SESSION_PRACTICE, SESSION_QUALIFY, SESSION_RACE = 0, 1, 2
STATUS_LIVE = 2

NUMWORDS = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight",
            9: "nine", 10: "ten", 11: "eleven", 12: "twelve"}
ROW_WORDS = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight",
             9: "nine", 10: "ten", 11: "eleven", 12: "twelve", 13: "thirteen", 14: "fourteen",
             15: "fifteen", 16: "sixteen", 17: "seventeen", 18: "eighteen"}

ORDINALS = ["first", "second", "third", "fourth", "fifth", "sixth", "seventh",
            "eighth", "ninth", "tenth", "eleventh", "twelfth", "thirteenth",
            "fourteenth", "fifteenth", "sixteenth", "seventeenth", "eighteenth",
            "nineteenth", "twentieth"]


def ordinal(pos0):
    """0-based position -> 'third' / 'P24'."""
    if 0 <= pos0 < len(ORDINALS):
        return ORDINALS[pos0]
    return "P{0}".format(pos0 + 1)


TENTHS = ["", "a tenth", "two tenths", "three tenths", "four tenths", "five tenths",
          "six tenths", "seven tenths", "eight tenths", "nine tenths"]
HUNDREDTHS = ["", "one hundredth", "two hundredths", "three hundredths", "four hundredths",
              "five hundredths", "six hundredths", "seven hundredths", "eight hundredths",
              "nine hundredths"]


def fmt_gap(sec, fine=False):
    """Gap in words, the way a commentator says it."""
    if fine and sec < 0.1:
        h = min(9, int(round(sec * 100)))
        return "just {0}".format(HUNDREDTHS[h]) if h >= 1 else "less than a hundredth"
    if sec < 0.1:
        return "less than a tenth"
    if sec < 0.95:
        return TENTHS[int(round(sec * 10))]
    if sec < 1.05:
        return "a second"
    return "{0:.1f} seconds".format(sec)


def join_names(names):
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


# Tone of voice per kind of event, worked out from what is being said. The voice
# engine turns it into a delivery (Qwen: a spoken-style instruction). First match wins.
PLACES = r"(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|\d+(st|nd|rd|th)|the lead)"
TONE_RULES = [
    ("welcome", r"\b(welcome|hello and welcome)\b"),
    ("start", r"\b(lights out|away we go|green flag|we're racing|race is on)\b"),
    ("win", r"\b(chequered flag|victory|wins it|wins the|winner|takes the win|completes the podium|"
            r"on the podium|crosses the line|what a drive|what a performance|look easy|deserved)\b"),
    ("final", r"\b(final lap|last lap)\b"),
    ("drama", r"\b(contact|come together|coming together|crash|spins?|spun|carnage|chaos|"
              r"into the wall|barriers?|off the track|goes off|runs? wide|ran wide|big moment|"
              r"wrong way|stopped|stranded|lost it|incident|yellow|in trouble|out of shape|"
              r"half spin|grass|gravel|damage|moment for|slide|sideways|locks up|lock-up|twitch|ragged)\b"),
    ("lead", r"\b(takes the lead|into the lead|new leader|leads the race|pole position|"
             r"provisional pole|on pole|new fastest|fastest lap|purple|straight to the top)\b"),
    ("battle", r"\b(looking for a way|trying to find a way|nose to tail)\b"),
    ("overtake", r"\b(past|passes|pass|overtakes?|goes by|goes through|gets by|makes the move|"
                 r"move stick|moves? up|up into|down the inside|around the outside|up the inside|"
                 r"change of places|thank you very much|can't hold on|grabs " + PLACES +
                 r"|takes " + PLACES + r"|into " + PLACES + r")\b"),
    ("battle", r"\b(pressure|gearbox|scrap|defending|closing|mirrors|probing|side by side|"
               r"wheel to wheel|nose to tail|battle|fight|attack|dive|lunge|reeling in)\b"),
]


def event_tone(text, key, mood, who):
    """calm | info | welcome | start | win | final | drama | lead | overtake | battle | react"""
    if who == "engineer":
        return {"eng_win": "win", "eng_final": "final"}.get(key, "")
    if who == "colour" or key == "react":
        return "react"
    low = text.lower()
    for tone, pat in TONE_RULES:
        if re.search(pat, low):
            return tone
    return "calm" if mood <= 0 else "info"


def fix_caps(text):
    """Capitalise the first letter of every sentence."""
    return re.sub(r"(^|[.!?]\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), text)


NAME_TAGS = re.compile(r"\s*[\(\[{<][^\)\]}>]*[\)\]}>]")
NAME_EXTRAS = set("ttv ttvbtw twitch yt youtube tv pro jr sr ii iii iv".split())       # never the name itself
NAME_NUMBERED = set("player driver guest user racer pilot".split())                 # "Player 123" needs its number


def name_letters(s):
    return sum(1 for ch in s if ch.isalpha())


def clean_name(name):
    """'Christophe Pirart - Jeremy Rockwell (95%)' -> 'Christophe Pirart', and the part one
    can say of an online nickname: '[SRS] xX_DriftKing99_Xx' -> 'DriftKing'."""
    n = NAME_TAGS.sub(" ", name or "")
    if name_letters(n) < 2:
        n = name or ""                                  # the whole name was in brackets
    n = max(re.split(r"[|\u2022\u00b7/\\]", n), key=lambda p: (name_letters(p) if " / " not in n else 0)) \
        if " / " not in n else n
    for sep in (" - ", " / ", " & ", ", "):
        if sep in n:
            parts = [p for p in n.split(sep) if name_letters(p) >= 2]
            n = parts[0] if parts else n
    n = re.sub(r"(?<=[^\W\d_]{2})\.(?=[^\W\d_]{2})", " ", n)      # john.smith
    n = re.sub(r"[^\w\s'\u2019.-]|_", " ", n)
    n = re.sub(r"^\s*[xX]{2}([A-Z0-9].*?)[xX]{2}\s*$", r"\1", n)      # xXDriftKingXx, but not Lexx
    words = n.split()
    kept = [w for w in words if not re.match(r"^([xX]{1,3}|[^\w]+)$", w) and w.lower().strip(".") not in NAME_EXTRAS]
    words = kept or words
    if len(words) > 1 and words[0].lower() not in NAME_NUMBERED:
        words = [w for w in words if name_letters(w)] or words
    out = []
    for w in words:
        bare = re.sub(r"^\d+|\d+$", "", w)               # max99, 420blaze
        w = bare if name_letters(bare) >= 3 and w.lower().rstrip("0123456789") not in NAME_NUMBERED else w
        out.append(w.capitalize() if w.isupper() and len(w) > 3 and re.search("[AEIOUY]", w) and "-" not in w else w)
    n = " ".join(out)
    if n and n == n.lower():
        n = " ".join(w[:1].upper() + w[1:] for w in n.split())   # "racerx" -> "Racerx"
    return n or (name or "").strip()


def short_name(clean):
    """What a driver is called most of the time: the surname, or the best part of a nickname."""
    words = clean.split()
    if len(words) < 2 or words[0].lower() in NAME_NUMBERED:
        return clean
    for w in reversed(words):
        if name_letters(w) >= 2 and (name_letters(w) > 3 or max(w) > "\x7f" or re.search("[aeiouy]", w.lower())):
            return w
    return max(words, key=name_letters)


def fmt_laptime(ms):
    """Returns (display, spoken) for a lap time in ms."""
    total = ms / 1000.0
    m = int(total // 60)
    s = total - m * 60
    display = "{0}:{1:06.3f}".format(m, s)
    whole = int(s)
    tenth = int((s - whole) * 10)
    if m > 0:
        sec_part = ("oh {0}".format(whole) if whole < 10 else str(whole))
        spoken = "{0} {1} point {2}".format(m, sec_part, tenth)
    else:
        spoken = "{0} point {1} seconds".format(whole, tenth)
    return display, spoken


def _ui_track_name(name, layout):
    """The track's own display name from ui/[layout/]ui_track.json."""
    import re
    base = os.path.join(AC_ROOT, "content", "tracks", name or "", "ui")
    for p in ([os.path.join(base, layout, "ui_track.json")] if layout else []) + [os.path.join(base, "ui_track.json")]:
        try:
            with open(p, "rb") as f:
                raw = f.read().decode("utf-8", "ignore")
            m = re.search(r'"name"\s*:\s*"([^"]+)"', raw)
            if m:
                n = m.group(1).split(" - ")[0].split(" (")[0]
                n = re.sub(r"\b(19|20)\d\d\b", "", n)          # drop years
                n = re.sub(r"\b(F1|GP|Layout)\b", "", n)
                n = " ".join(n.replace("-", " ").split())
                if n:
                    return n
        except Exception:
            pass
    return ""


def pretty_track(name, layout):
    ui = _ui_track_name(name, layout)
    if ui:
        return ui
    n = name or "the circuit"
    for p in ("ks_", "rt_", "acu_", "rss_", "fn_", "vrc_", "pk_", "lilski_"):
        if n.lower().startswith(p):
            n = n[len(p):]
    n = n.replace("_", " ").replace("-", " ").strip().title()
    if layout:
        lay = layout.replace("_", " ").replace("-", " ").strip()
        if lay and lay.lower() not in n.lower():
            lay = lay.upper() if len(lay) <= 3 else lay.title()
            n = "{0} {1}".format(n, lay)
    return n


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
EARS = ("both", "left", "right")        # where the race engineer is heard


class Config(object):
    def __init__(self):
        self.voice_enabled = True
        self.voice_name = ""
        self.rate = 1
        self.volume = 100
        self.chattiness = 3
        self.max_window_lines = 6
        self.ai_enabled = False
        self.ai_model = "claude-opus-5-5"
        self.ai_effort = "low"
        self.ai_timeout = 6.0
        self.ai_style = ""
        self.engine = "kokoro"
        self.piper_voice = "en_US-ryan-high"
        self.kokoro_voice = "bm_george"
        self.kokoro_threads = 2
        self.slow_switch = False
        self.engineer = True
        self.engineer_over = False      # he talks over the commentator instead of cutting him off
        self.engineer_ear = "both"      # left | right | both
        self.coaching = True
        self.race_review = True
        self.championship = True
        self.colour_voice = "bf_emma"
        self.chatterbox_model = "turbo"
        self.pace = 1.0
        self.two_voices = True
        self.speed = 1.1
        self.detail = 3
        self.live_share = 30
        self.recordings_only = False    # never load the voice model: nothing on the graphics card
        self.analyst = True
        try:
            import configparser
            cp = configparser.ConfigParser()
            cp.read(CONFIG_FILE)
            self.voice_enabled = cp.getboolean("voice", "enabled", fallback=True)
            self.voice_name = cp.get("voice", "voice_name", fallback="").strip()
            self.rate = cp.getint("voice", "rate", fallback=1)
            self.volume = cp.getint("voice", "volume", fallback=100)
            self.chattiness = max(1, min(3, cp.getint("commentary", "chattiness", fallback=3)))
            self.detail = max(1, min(3, cp.getint("commentary", "detail", fallback=self.detail)))
            self.ai_enabled = cp.getboolean("ai", "enabled", fallback=False)
            self.ai_model = cp.get("ai", "model", fallback=self.ai_model).strip() or self.ai_model
            self.ai_effort = cp.get("ai", "effort", fallback=self.ai_effort).strip() or self.ai_effort
            self.ai_timeout = cp.getfloat("ai", "timeout_seconds", fallback=self.ai_timeout)
            self.ai_style = cp.get("ai", "style", fallback="").strip()
            self.live_share = max(0, min(100, cp.getint("voice", "live_share", fallback=self.live_share)))
            self.analyst = cp.getboolean("commentary", "analyst", fallback=self.analyst)
            self.engine = cp.get("voice", "engine", fallback=self.engine).strip().lower() or "kokoro"
            self.kokoro_voice = cp.get("voice", "kokoro_voice", fallback=self.kokoro_voice).strip() or self.kokoro_voice
            self.kokoro_threads = max(1, min(8, cp.getint("voice", "kokoro_threads", fallback=self.kokoro_threads)))
            self.slow_switch = cp.getboolean("voice", "slow_switch", fallback=self.slow_switch)
            self.engineer = cp.getboolean("engineer", "enabled", fallback=self.engineer)
            self.engineer_over = cp.getboolean("engineer", "talk_over", fallback=False)
            ear = cp.get("engineer", "ear", fallback="both").strip().lower()
            self.engineer_ear = ear if ear in EARS else "both"
            self.coaching = cp.getboolean("engineer", "coaching", fallback=self.coaching)
            self.race_review = cp.getboolean("engineer", "review", fallback=self.race_review)
            self.championship = cp.getboolean("commentary", "championship", fallback=self.championship)
            self.colour_voice = cp.get("voice", "colour_voice", fallback=self.colour_voice).strip() or self.colour_voice
            self.pace = max(0.7, min(1.4, cp.getfloat("voice", "pace", fallback=self.pace)))
            self.chatterbox_model = cp.get("voice", "chatterbox_model", fallback=self.chatterbox_model).strip().lower() or "turbo"
            self.two_voices = cp.getboolean("commentary", "colour_commentator", fallback=self.two_voices)
            self.piper_voice = cp.get("voice", "piper_voice", fallback=self.piper_voice).strip() or self.piper_voice
            self.speed = cp.getfloat("voice", "speed", fallback=self.speed)
            self.recordings_only = cp.getboolean("voice", "recordings_only", fallback=False)
        except Exception as e:
            log("config: " + str(e))
        if self.recordings_only:                # the recordings are the Qwen voice, at normal speed
            self.engine, self.pace, self.ai_enabled = "qwen", 1.0, False

    @staticmethod
    def save(section, key, value):
        """Changes one setting in config.ini and leaves everything else as it is."""
        try:
            with open(CONFIG_FILE, encoding="utf-8-sig") as f:
                lines = f.read().split("\n")
            head = [i for i, l in enumerate(lines) if l.strip().lower() == "[" + section + "]"][0]
            end = next((i for i in range(head + 1, len(lines)) if lines[i].strip().startswith("[")), len(lines))
            new = "{0} = {1}".format(key, value)
            at = [i for i in range(head + 1, end) if re.match(re.escape(key) + r"\s*=", lines[i].strip())]
            if at:
                lines[at[0]] = new
            else:
                lines.insert(head + 1, new)
            with open(CONFIG_FILE + ".new", "w", encoding="utf-8") as f:
                f.write("\n".join(lines))
            os.replace(CONFIG_FILE + ".new", CONFIG_FILE)
        except Exception as e:
            log("could not save the setting: " + repr(e))


_pending_logs = []        # messages from background threads, written by the game's thread
_game_thread = [None]     # the thread AC runs the app on (set in acMain)


def log(msg):
    """AC's ac.* functions are not thread-safe: only the game's own thread may call
    them. Messages from background threads wait here until flush_logs()."""
    if _game_thread[0] is not None and threading.get_ident() != _game_thread[0]:
        _pending_logs.append(str(msg))
        return
    try:
        if ac:
            ac.log("[RaceCommentator] " + str(msg))
    except Exception:
        pass


def flush_logs():
    while _pending_logs:
        log(_pending_logs.pop(0))


_crash_file = None


def enable_crash_trace():
    """If the game dies inside Python code, write where every thread was to
    crash_trace.txt (Python's faulthandler; costs nothing while running)."""
    global _crash_file
    try:
        import faulthandler
        _crash_file = open(os.path.join(APP_DIR, "crash_trace.txt"), "a")
        _crash_file.write("=== session {0}\n".format(time.strftime("%Y-%m-%d %H:%M:%S")))
        _crash_file.flush()
        faulthandler.enable(file=_crash_file, all_threads=True)
    except Exception as e:
        log("crash trace not available: " + repr(e))


# ---------------------------------------------------------------------------
# Shared memory (session type, status, total laps) - optional
# ---------------------------------------------------------------------------
class SessionInfo(object):
    def __init__(self):
        self.mm = None
        try:
            import mmap
            self.mm = mmap.mmap(0, 180, "acpmf_graphics")
        except Exception as e:
            log("shared memory unavailable: " + str(e))

    def read(self):
        """Returns (status, session, total_laps, time_left_seconds) or (-1, -1, 0, -1)."""
        if not self.mm:
            return -1, -1, 0, -1.0
        try:
            self.mm.seek(0)
            data = self.mm.read(176)
            status, session = struct.unpack_from("<ii", data, 4)
            total_laps = struct.unpack_from("<i", data, 172)[0]
            if total_laps < 0 or total_laps > 1000:
                total_laps = 0
            time_left = struct.unpack_from("<f", data, 152)[0] / 1000.0
            if not (0 <= time_left < 100000):
                time_left = -1.0
            return status, session, total_laps, time_left
        except Exception:
            return -1, -1, 0, -1.0

    def close(self):
        try:
            if self.mm:
                self.mm.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Voice output (hidden PowerShell + System.Speech)
# ---------------------------------------------------------------------------
class NameRecorder(object):
    """Recordings-only mode: a second, short-lived Qwen that records the driver names that are
    missing, while the first one plays on without a model. It ends by itself after the last
    name, which frees the graphics card again. Everything slow happens on its own thread."""

    def __init__(self):
        self.lock = threading.Lock()
        self.busy = False
        self.halt = False
        self.made = []              # files that are ready, for the game's thread to pick up

    def start(self, jobs):
        """jobs: [(file name, text, mood)]"""
        self.busy, self.halt = True, False
        t = threading.Thread(target=self._run, args=(jobs,))
        t.daemon = True
        t.start()

    def take(self):
        with self.lock:
            out, self.made = self.made, []
        return out

    def stop(self):
        """Tidy: it finishes the name it is working on, then frees the graphics card."""
        if self.busy:
            self.halt = True
            try:
                with open(RUN_FILE.format("names", "stop"), "w") as f:
                    f.write("stop")
            except Exception as e:
                log("could not write the stop file: " + repr(e))

    def _run(self, jobs):
        qwen, t0, got = os.path.join(APP_DIR, "qwen"), time.time(), 0
        todo, stop = RUN_FILE.format("names", "todo"), RUN_FILE.format("names", "stop")
        left = [f for f, _, _ in jobs]
        try:
            import subprocess
            folder = os.path.join(qwen, "names")
            if not os.path.isdir(folder):
                os.makedirs(folder)
            with open(todo, "w", encoding="utf-8") as f:
                for name, text, mood in jobs:
                    f.write(json.dumps({"text": text, "output_file": os.path.join(folder, name), "piece": 1, "mood": mood,
                                        "tone": "overtake" if mood > 1 else "info", "who": "lead"}) + "\n")
            if os.path.exists(stop):
                os.remove(stop)
            if self.halt:
                return
            voice_note("recording {0} missing driver names with Qwen".format(len(set(f[:14] for f in left))))
            with open(todo, "rb") as src:
                proc = subprocess.Popen([os.path.join(qwen, "python", "python.exe"), "-I", os.path.join(qwen, "qwen_engine.py"),
                                         "--voices", os.path.join(qwen, "voices"), "--stop-file", stop],
                                        stdin=src, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        creationflags=0x08000000 | 0x00004000)
            for raw in iter(proc.stdout.readline, b""):         # "READY", then one answer for every name
                name = os.path.basename(raw.decode("utf-8", "replace").split("|")[0].strip())
                if name in left:
                    left.remove(name)
                    got += 1
                    with self.lock:
                        self.made.append(name)
            proc.wait()
            voice_note("{0} of {1} name recordings made in {2:.0f}s, Qwen is closed again".format(got, len(jobs), time.time() - t0))
        except Exception as e:
            log("could not record names: " + repr(e))
        finally:
            for f in (todo, stop):
                try:
                    os.remove(f)
                except OSError:
                    pass
            self.busy = False


def voice_note(text):
    """A line in voice_log.txt."""
    try:
        with open(VOICE_LOG_FILE, "a", encoding="utf-8") as f:
            f.write(time.strftime("%H:%M:%S ") + text + "\n")
    except Exception:
        pass


class Voice(object):
    """Talks to the speaker helper. All pipe and file I/O happens on a
    background thread, so the game's thread never waits on the voice."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.proc = None
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.outbox = []
        self.sent = 0
        self.done = 0
        self.est_end = 0.0
        self.min_end = 0.0
        self.last_send = 0.0
        self.restarts = 0
        self.ready = False
        self.started_at = 0.0
        self.ready_at = 0.0         # when the voice model finished loading
        self.updates = []           # (sequence number, text actually spoken)
        self.runs = 0
        self.state_file = self.stop_file = ""
        self.clear_old_files()
        if cfg.voice_enabled:
            self.start()

    @staticmethod
    def clear_old_files():
        """Left behind only when a voice helper was killed."""
        try:
            for n in os.listdir(APP_DIR):
                if n.startswith("speaker_run_") or n == "speaker_state.txt":
                    os.remove(os.path.join(APP_DIR, n))
        except Exception:
            pass

    def build_args(self):
        args = ["powershell.exe", "-NoProfile", "-NonInteractive",
                "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
                "-File", SPEAKER_PS1, "-StateFile", self.state_file, "-StopFile", self.stop_file,
                "-Rate", str(self.cfg.rate), "-Volume", str(self.cfg.volume),
                "-LogFile", VOICE_LOG_FILE]
        if self.cfg.voice_name:
            args += ["-Voice", self.cfg.voice_name]
        piper_dir = os.path.join(APP_DIR, "piper")
        args += ["-Engine", self.cfg.engine,
                 "-PiperExe", os.path.join(piper_dir, "piper.exe"),
                 "-PiperModel", os.path.join(piper_dir, "voices", self.cfg.piper_voice + ".onnx"),
                 "-LengthScale", "{0:.2f}".format(1.0 / max(0.5, min(2.0, self.cfg.speed)))]
        args += ["-KokoroDir", os.path.join(APP_DIR, "kokoro"),
                 "-KokoroVoice", self.cfg.kokoro_voice,
                 "-KokoroVoice2", self.cfg.colour_voice,
                 "-KokoroSpeed", "{0:.2f}".format(max(0.5, min(2.0, self.cfg.speed))),
                 "-KokoroThreads", str(self.cfg.kokoro_threads),
                 "-ChatterboxDir", os.path.join(APP_DIR, "chatterbox"),
                 "-QwenDir", os.path.join(APP_DIR, "qwen"),
                 "-Pace", "{0:.2f}".format(self.cfg.pace),
                 "-SlowSwitch", "1" if self.cfg.slow_switch else "0",
                 "-ChatterboxModel", "standard" if self.cfg.chatterbox_model == "standard" else "turbo"]
        if self.cfg.recordings_only:
            args += ["-NoModel"]
        if self.cfg.ai_enabled:
            args += ["-Ai", "-Model", self.cfg.ai_model, "-Effort", self.cfg.ai_effort,
                     "-TimeoutSec", str(self.cfg.ai_timeout)]
            if self.cfg.ai_style:
                args += ["-Style", self.cfg.ai_style]
        return args

    def start(self):
        try:
            import subprocess
            # Own files for every start: an earlier voice may still be finishing its work.
            self.runs += 1
            run = "{0}_{1}".format(int(time.time()), self.runs)
            self.state_file, self.stop_file = RUN_FILE.format(run, "state"), RUN_FILE.format(run, "stop")
            proc = subprocess.Popen(self.build_args(), stdin=subprocess.PIPE,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    creationflags=0x08000000 | 0x00004000)  # NO_WINDOW | BELOW_NORMAL
            with self.lock:
                self.proc = proc
                self.ready = False
                self.started_at = time.time()
                self.ready_at = 0.0
                self.sent = 0
                self.done = 0
                self.updates = []
                self.outbox = []
            t = threading.Thread(target=self._worker, args=(proc, self.state_file))
            t.daemon = True
            t.start()
            log("speaker started")
        except Exception as e:
            self.proc = None
            log("could not start speaker: " + str(e))

    def _worker(self, proc, state_file):
        """Background thread: feeds the helper and reads its progress."""
        last_read = 0.0
        while True:
            with self.lock:
                if self.proc is not proc:
                    break
                item = self.outbox.pop(0) if self.outbox else None
            if item is not None:
                try:
                    proc.stdin.write(item)
                    proc.stdin.flush()
                except Exception as e:
                    log("speaker pipe broken: " + str(e))
                    with self.lock:
                        if self.proc is proc:
                            self.proc = None
                    break
            now = time.time()
            if now - last_read > 0.15:
                last_read = now
                try:
                    with open(state_file, "r", encoding="utf-8-sig") as f:
                        raw = f.read()
                    parts = raw.split("\t", 1)
                    done = int(parts[0].strip() or 0)
                    with self.lock:
                        if not self.ready:
                            self.ready = True
                            self.ready_at = now
                        if done > self.done and len(parts) > 1 and parts[1].strip():
                            self.updates.append((done, parts[1].strip()))
                        if done > self.done:
                            self.done = done
                            if done >= 10:
                                self.restarts = 0       # working well: allow restarts again
                except Exception:
                    pass
                if proc.poll() is not None:
                    log("speaker exited")
                    with self.lock:
                        if self.proc is proc:
                            self.proc = None
                    break
            self.wake.wait(0.1)
            self.wake.clear()

    def stop(self, closing=False):
        """Switches the voice off without waiting: silent at once, and the voice engine
        ends by itself as soon as the graphics card has done the piece it is working on.
        (Killing it in the middle of its work was followed by driver resets.)"""
        with self.lock:
            proc = self.proc
            self.proc = None
            self.outbox = []
        self.wake.set()
        if not proc:
            return
        try:
            with open(self.stop_file, "w") as f:
                f.write("stop")
        except Exception as e:
            log("could not write the stop file: " + repr(e))
        try:
            proc.stdin.close()          # the helper takes this as a stop too
        except Exception:
            pass
        if not closing:                 # when the game closes, the helper sees to it alone
            t = threading.Thread(target=self._reap, args=(proc, 40.0 if self.ready else 100.0))
            t.daemon = True
            t.start()

    @staticmethod
    def _reap(proc, limit):
        """Background thread: ends a helper that is stuck and did not stop by itself."""
        end = time.time() + limit
        while time.time() < end:
            if proc.poll() is not None:
                return
            time.sleep(0.25)
        log("speaker did not stop by itself - ending it")
        try:
            import subprocess
            subprocess.call(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=0x08000000)
        except Exception:
            pass

    def loading(self, now):
        """True while the helper is still loading its voice model."""
        return self.proc is not None and not self.ready and now - self.started_at < 170

    def play_clip(self, name, mood=1, cut=False, who="lead"):
        """A ready-made sound file from qwen/clips: can be heard while the voice is loading.
        Returns its length in seconds, 0 when it isn't there."""
        path = os.path.join(CLIPS_DIR, name + ".wav")
        try:
            secs = (os.path.getsize(path) - 44) / 48000.0       # 24 kHz, 16-bit mono
        except Exception:
            return 0.0
        with self.lock:
            if self.proc is None or secs <= 0:
                return 0.0
            self.outbox.append((json.dumps({"clip": name + ".wav", "mood": mood, "cut": 1 if cut else 0, "who": who}) + "\n").encode("utf-8"))
        self.wake.set()
        return secs

    GAIN = (0.78, 0.88, 0.97, 1.0)      # as $MoodGain in speaker.ps1

    def instant(self, text, parts, now, mood, cut, keep):
        """A ready-made line that doesn't wait for the line being made: the engine picks it up
        from a file. cut: 1 = instead of calm talk, 2 = instead of anything, 0 = after the current line."""
        if self.cfg.engine != "qwen" or abs(self.cfg.pace - 1.0) >= 0.01 or not self.ready or self.proc is None:
            return False
        path = self.stop_file[:-4] + "now"
        try:
            with open(path + "_", "w") as f:
                json.dump({"parts": self.join(parts), "gain": self.GAIN[mood] * max(0, self.cfg.volume) / 100.0, "cut": cut, "keep": 1 if keep else 0}, f)
            os.replace(path + "_", path)
        except Exception:
            return False
        self.est_end = now + self.estimate(text)
        self.min_end = now + 0.3
        return True

    @staticmethod
    def join(parts):
        return "|".join("{0}:{1}".format(f, gap) for f, gap in parts)

    def record(self, name, text, mood, tone, bridge=()):
        """Has the voice record a driver's name for later (qwen/names)."""
        with self.lock:
            if self.proc is None:
                return
            msg = {"record": name, "text": text, "mood": mood, "tone": tone, "bridge": ";".join(self.join(b) for b in bridge)}
            self.outbox.append((json.dumps(msg) + "\n").encode("utf-8"))
        self.wake.set()

    def take_updates(self):
        with self.lock:
            u, self.updates = self.updates, []
        return u

    @staticmethod
    def estimate(text):
        words = len(text.split())
        return 0.5 + words / 2.7

    def busy(self, now):
        """Never blocks: only looks at what the background thread recorded."""
        if now < self.min_end:
            return True
        with self.lock:
            proc, done, sent = self.proc, self.done, self.sent
        if proc is None:
            return now < self.est_end
        if self.loading(now):
            return True                 # lines wait in the queue, where old news drops out
        if done >= sent:
            return False
        # Watchdog: the helper hasn't started the last line for far too long. Time spent
        # loading the voice doesn't count: in VR that alone can take 50 seconds.
        # The 100 s leave the helper time to reload a stuck voice engine by itself.
        limit = self.est_end - self.last_send + 100.0 + (self.cfg.ai_timeout if self.cfg.ai_enabled else 0.0)
        if now - max(self.last_send, self.ready_at) > limit:
            log("speaker not responding - restarting it")
            self.stop()
            self.restarts += 1
            if self.restarts <= 3:
                self.start()
            return False
        return True

    def speak(self, text, now, ctx="", prio=20, who="lead", mood=1, tone="", parts=None, bridge=(), cut=False, over=False):
        """parts: recordings that say it. bridge: ready-made lines the voice may use against
        silence while it makes this one. cut: don't wait for the line being spoken.
        over: heard together with the line being spoken."""
        dur = self.estimate(text)
        if not over:
            self.est_end = now + dur
        self.last_send = now
        with self.lock:
            running = self.proc is not None
        self.min_end = now + (0.3 if running else dur)
        if not running:
            return 0
        msg = {"text": text.replace("\n", " "), "ctx": ctx, "prio": prio, "who": who, "mood": mood, "tone": tone}
        if parts:
            msg["parts"] = self.join(parts)
        if bridge:
            msg["bridge"] = ";".join(self.join(b) for b in bridge)
        if cut:
            msg["cut"] = 1
        if over:
            msg["over"] = 1
        if who == "engineer" and self.cfg.engineer_ear != "both":
            msg["ear"] = self.cfg.engineer_ear
        msg = json.dumps(msg)
        with self.lock:
            self.outbox.append((msg + "\n").encode("utf-8"))
            self.sent += 1
            seq = self.sent
        self.wake.set()
        return seq


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------
class Car(object):
    @property
    def short(self):
        """Full name on first mention (and after a while), surname otherwise."""
        now = time.time()
        if self.name != self.surname and now - self.last_full > 150:
            self.last_full = now
            return self.name
        return self.surname or self.name

    def __init__(self, idx):
        self.idx = idx
        self.raw_name = None
        self.name = ""
        self.surname = ""
        self.last_full = -999.0     # when the full name was last used
        self.pos = 0
        self.spline = 0.0
        self.lap = 0
        self.speed = 0.0
        self.in_pit = False
        self.last = 0
        self.seen_lap = 0          # lap count already commented on (timed sessions)
        self.seen_best = 0
        self.laps_done_session = 0
        self.lap_seen_at = None
        self.start_pos = None
        self.race_seen_lap = None
        self.out_at = 0.0
        self.push_called = False
        self.best = 0
        self.dist = 0.0
        self.avg_ms = 0.0          # average speed m/s (EMA)
        self.max_speed = 0.0
        self.slow_since = None
        self.last_slow_call = -999.0
        self.spd_hist = []
        self.crossed0 = False
        self.fast_at = -999.0
        self.inc_state = None
        self.inc_at = 0.0
        self.inc_pos = 0
        self.last_inc_call = -999.0
        self.hard_decel = -999.0
        self.stop_since = None
        self.last_stop_call = -999.0
        self.pit_changed = -999.0
        self.finished = False
        self.gap_hist = []         # (time, gap to car ahead)
        # lap timing for live "up / down on the best" calls
        self.prev_lap = 0
        self.lap_start = None      # wall time this lap started (None until a lap is seen starting)
        self.laptime_ms = 0        # AC's running lap time, when it gives one
        self.cur_trace = []        # (spline, seconds into the lap)
        self.best_trace = None     # trace of the best lap
        self.pending_trace = None  # (time, trace) waiting for the lap time to update
        self.last_trace_t = 0.0
        self.last_wobble = -999.0
        self.mentioned = -999.0    # last time the running commentary talked about this car


class Line(object):
    def __init__(self, text, prio, now, ttl, key, speech, who="lead", mood=1):
        self.who = who
        self.mood = mood
        self.follow = None
        self.about = None           # group of the line, for the analyst's answer to it
        self.more = None            # a fact to add after a big moment
        self.instant = False        # a big moment with a recording: said at once (Commentator.say_instants)
        self.text = text
        self.speech = speech or text
        self.prio = prio
        self.created = now
        self.expire = now + ttl
        self.key = key


# ---------------------------------------------------------------------------
# The commentator brain
# ---------------------------------------------------------------------------
class Commentator(object):
    def __init__(self, cfg, voice, on_line=None):
        self.cfg = cfg
        self.voice = voice
        self.on_line = on_line
        self.session_info = SessionInfo()
        self.queue = []
        self.history = []
        self.last_spoken = 0.0
        self.last_templates = {}
        self.tmap = None
        self.tmap_key = None
        self.say_who = "lead"
        self.tick_acc = 0.0
        self.engineer = None
        self.story = None
        self.library = None         # recorded lines, when there are any
        if cfg.voice_enabled and cfg.engine == "qwen" and cfg.live_share < 100 and not cfg.ai_enabled and abs(cfg.pace - 1.0) < 0.01:
            try:
                self.library = library.Library(os.path.join(APP_DIR, "qwen"))
                log("ready-made lines: {0}, names: {1}".format(len(self.library.lines), len(self.library.names) // 4))
                if not self.library.lines:
                    self.library = None
                for f in os.listdir(CLIPS_DIR):         # joined for an earlier session
                    if f.startswith("say_"):
                        os.remove(os.path.join(CLIPS_DIR, f))
            except Exception as e:
                log("ready-made lines not available: " + repr(e))
        self.spoken_words = []      # (words, spoken live) of the last lines
        self.last_record = 0.0
        self.names = NameRecorder()
        self.names_seen = (0.0, ())         # (since when, who): wait until everybody is there
        self.names_tried = {}               # file -> how often it was asked for
        self.names_next = 0.0
        self.reset()
        if cfg.championship:
            try:
                self.story = championship.Story(self)
                self.story.log = log
            except Exception as e:
                log("championship story not available: " + repr(e))
        try:
            import engineer
            self.engineer = engineer.RaceEngineer(self)
            self.engineer.log = log
        except Exception as e:
            log("race engineer not available: " + repr(e))

    ordinal = staticmethod(ordinal)

    def tell(self, what, *args):
        """Championship story, when this race belongs to a season. Never in the way of the rest."""
        if self.story:
            try:
                return getattr(self.story, what)(*args)
            except Exception as e:
                log("championship error: " + repr(e))
                self.story = None

    def find_season(self):
        try:
            self.tell("find", ac.getTrackName(0), ac.getTrackConfiguration(0))
        except Exception as e:
            log("championship error: " + repr(e))

    # -- state ------------------------------------------------------------
    def reset(self):
        self.cars = {}
        self.session = -2
        self.total_laps = 0
        self.track_len = 5000.0
        self.track_name = ""
        self.phase = "unknown"      # unknown, grid, racing, finished
        self.pending_inc = []
        self.last_colour = -999.0
        self.calm_until = 0.0
        self.last_yellow = -999.0
        self.race_start_t = 0.0
        self.intro_done = False
        self.confirmed_order = None
        self.cand_order = None
        self.cand_since = 0.0
        self.leader_lap = None
        self.leader_idx = None
        self.overall_best = 0
        self.fl_idx = None
        self.passed = {}
        self.best_seeded = False
        self.last_overtake_call = -999.0
        self.pair_battle = {}       # (a,b) -> since
        self.pair_called = {}       # (a,b) -> time
        self.top_speed = (0.0, None)
        self.finish_count = 0
        self.last_filler = 0.0
        self.queue = []
        self.time_left = -1.0
        self.time_calls = set()
        self.out_calls = 0
        self.last_out_call = -999.0
        self.pole_idx = None
        self.session_len = -1.0
        self.last_filler_opt = None
        self.last_classic_opt = None
        self.opt_used = {}
        self.final_done = False
        self.flag_at = None
        self.finished_t = None
        self.fact_told = {}         # driver -> when a fact about them was last told
        self.fact_used = {}         # group of lines -> when it was last used
        self.last_analyst = -999.0
        self.last_pick = None
        self.passed = {}            # (who, whom) -> when, for places taken straight back
        self.two_at_once = set()
        self.fl_idx = None          # who holds the fastest lap
        self.airing = []            # (start, end, rank) of the lines handed to the voice
        self.last_cut = -999.0
        self.record_gap = 3
        self.last_rundown = 0.0
        self.top_word = "pole"
        self.clip_next = None       # when the next ready-made line may be played
        self.clips_played = []
        self.recent_laps = []       # (time, car) of completed laps, for lap-time calls
        self.lap_called = {}        # car -> lap count whose time was already called
        self.last_wobble_call = -999.0
        if self.story:
            self.story.reset()
        if self.engineer:
            self.engineer.reset()

    # -- speech queue -------------------------------------------------------
    EXACT = ("eng_pen", "eng_dmg1", "eng_dmg2", "eng_dmg3")     # rare, and the number or the part matters: live if possible

    def pick(self, key, options, special=()):
        """Random template (these and the group's extras in phrases.py), avoiding the
        ones used recently for this key. special: groups of ready.py that say more exactly
        what is happening; they are used most of the time."""
        if key in field.AFTER or key in self.INSTANT:
            self.last_pick = key
        if key in self.EXACT and not self.cfg.recordings_only:
            return self.fresh(key, list(options) + phrases.EXTRA.get(key, []))
        if self.library:
            for k in special:
                opts = self.library.options(k, [])
                if opts and random.random() < 0.8:
                    return self.fresh(("ready", k), opts)
        named = not self.library or self.names_ready()
        if self.library and (key in self.INSTANT or key in self.ALWAYS_READY or key.startswith("react_") or not self.live_turn()):
            ready_ones = self.library.options(key, list(options) + phrases.EXTRA.get(key, []),
                                              named or key in self.INSTANT or key in self.WITH_FACT)       # (see by_place)
            if ready_ones:
                return self.fresh(("ready", key), ready_ones)
        parts = phrases.MIX.get(key)
        if parts and random.random() < 0.5:         # an opening and an ending, joined here
            return "".join([self.fresh((key, i), p) for i, p in enumerate(parts)])
        return self.fresh(key, self.about_drivers(
            list(options) + [o for o in phrases.EXTRA.get(key, []) if o == "" or o not in options]))

    @staticmethod
    def about_drivers(options):
        """Only the lines that name a driver, when there are enough of them."""
        named = [o for o in options if o == "" or re.search(r"{[ABCFN]}", o)]
        return named if len(named) >= 3 else options

    # Big moments: always a recording, said the moment they happen. The number is how much they
    # matter: one cuts off anything below it. 0 is calm talk, 1 also the analyst's reactions.
    INSTANT = {"start": 3, "lead": 3, "win": 3, "podium": 2, "pass": 2, "contact": 2, "multi": 2, "spin": 2,
               "stopped": 2, "moment": 2, "fl": 2, "qfl": 2, "pole_new": 2, "pole_self": 2,
               "final_lap": 2, "slowpass": 1, "battle": 1, "closing": 1}
    ALWAYS_READY = ("qinc",)        # belongs to a big moment
    INSTANT_AGE = 5.0               # seconds after which a big moment is old news
    CUT_REST = 6.0                  # fights don't cut off calm talk more often than this

    def rank(self, line):
        if line.instant:
            return self.INSTANT[line.about]
        if line.who == "engineer":
            return 2 if line.prio > 30 else 1
        return 1 if line.who == "analyst" or line.prio >= 60 else 0

    def heard(self, now):
        """(end, rank) of the line that can be heard now; the end is an estimate."""
        self.airing = [x for x in self.airing if x[1] > now]
        return self.airing[0][1:] if self.airing and self.airing[0][0] <= now else (now, -1)

    def say_instants(self, now):
        """Big moments don't wait for their turn. True if one was said or is just waiting for
        the line being heard to end (then nothing else must go in between)."""
        todo = [l for l in self.queue if l.instant]
        if not todo:
            return False
        line = max(todo, key=lambda l: (self.rank(l), l.prio, l.created))
        rank = self.rank(line)
        end, cur = self.heard(now)
        if any(x[0] > now and x[2] >= rank for x in self.airing):
            return True                                     # one that matters as much is next already
        cut = rank > cur and (rank > 1 or now - self.last_cut > self.CUT_REST)
        if not cut and end - now > 0.5:
            return True
        parts = self.recorded(line.speech, line.who)
        if not parts or not self.voice.instant(line.speech, parts, now, line.mood, 0 if not cut else 2 if rank == 3 else 1, rank > 1):
            line.instant = False                            # goes the normal way
            return False
        if cut and end - now > 0.5:
            self.last_cut = now
        self.queue.remove(line)
        start = now if cut else end
        self.airing = ([] if cut else self.airing[:1]) + [(start, start + self.voice.estimate(line.speech), rank)]
        self.count_spoken(line.speech, False)
        self.spoken(line, now, 0)
        if line.more:                                       # the fact about it: only if nothing else happens
            self.say(line.more, 49, 1, now=now)
        return True

    # -- ready-made lines: most of the talk, so the graphics card is left to the game ----
    SHARE_WORDS = 260               # the live share is kept over about this many words

    def live_turn(self):
        """May the next line be made live? Keeps live speech at cfg.live_share percent."""
        if self.cfg.recordings_only:
            return False
        total = sum(w for w, _ in self.spoken_words)
        live = sum(w for w, l in self.spoken_words if l)
        share = self.cfg.live_share
        rest = max(0, self.SHARE_WORDS - total) * share / 100.0      # at the start: as if all went to plan
        return (live + rest) * 100.0 < share * max(total, self.SHARE_WORDS)

    def count_spoken(self, text, live):
        self.spoken_words.append((len(text.split()), live))
        while len(self.spoken_words) > 1 and sum(w for w, _ in self.spoken_words[1:]) > self.SHARE_WORDS:
            self.spoken_words.pop(0)

    def names_ready(self):
        """Enough drivers with a recorded name to use the lines with a name in them."""
        have = sum(1 for c in self.cars.values() if self.library.has_name(c.surname or c.name))
        return have * 2 > len(self.cars)

    def recorded(self, text, who):
        """The recordings that make up this line, or None when it has to be spoken live."""
        if not self.library:
            return None
        names = [(n, c.surname or c.name) for c in self.cars.values() for n in (c.name, c.surname) if n]
        if text[:14].lower() == "the driver in " or " the driver in " in text:
            names += [(n, n) for n in (library.place_name(p) for p in range(library.GRID))]
        return self.library.resolve(text, who if who in ("engineer", "analyst") else "lead", names)

    def by_place(self, text):
        """The same line with "the driver in seventh" for everybody whose name isn't recorded yet."""
        for p, idx in enumerate(self.order()[:library.GRID]):
            c = self.cars[idx]
            if self.library.has_name(c.surname or c.name):
                continue
            for n in sorted(set(x for x in (c.name, c.surname) if x), key=len, reverse=True):
                text = re.sub(r"(?<!\w)" + re.escape(n) + r"(?!\w)", library.place_name(p), text)
        return fix_caps(text[:1].upper() + text[1:])

    def record_apart(self, now):
        """Recordings-only mode: has missing names recorded by a Qwen of its own."""
        if not self.library or now < self.names_next:
            return
        self.names_next = now + 1.0
        for f in self.names.take():
            self.library.add_name(f)
        if self.names.busy:
            if not self.cfg.recordings_only or self.voice.proc is None:
                self.names.stop()
            return
        if not self.cfg.recordings_only or self.voice.proc is None:
            return
        if self.session in (SESSION_RACE, -1) and self.phase == "racing" and now - self.race_start_t > 60:
            return                          # not in the middle of a race: after it, or next time
        who = tuple(sorted(set(c.surname or c.name for c in self.cars.values() if c.surname or c.name)))
        if who != self.names_seen[1]:
            self.names_seen = (now, who)
        if now - self.names_seen[0] < 3:
            return
        focus = self.cars[self.focused] if self.focused in self.cars else None
        first = (focus.surname or focus.name) if focus else ""
        jobs = [j for n in sorted(who, key=lambda n: n != first) for j in self.library.missing(n) if self.names_tried.get(j[0], 0) < 2]
        if jobs:
            jobs.sort(key=lambda j: ("_s0", "_e0", "_s1", "_e1").index(j[0][14:17]))    # every driver once, first of all
            for j in jobs:
                self.names_tried[j[0]] = self.names_tried.get(j[0], 0) + 1
            self.names.start(jobs)

    def record_names(self, now):
        """In a quiet moment: record one more driver's name. Each is needed only once, ever."""
        if not self.library or self.cfg.recordings_only or now - self.last_record < self.record_gap or not self.voice.ready:
            return False
        self.last_record = now
        cars = sorted(self.cars.values(), key=lambda c: (c.idx != self.focused, c.pos))
        for part in ("_s0", "_e0", "_s1", "_e1"):   # the calm ones first (they can stand in for the others), openings first
            for c in cars:
                name = c.surname or c.name
                for f, text, mood in self.library.missing(name) if name else []:
                    if part in f:
                        self.record_gap = 3 if part == "_s0" else 6       # first of all: every driver once
                        self.library.add_name(f)    # not asked for twice
                        self.voice.record(f, text, mood, "overtake" if mood > 1 else "info", self.bridges(now))
                        return True
        self.record_gap = 60                        # all there (until somebody new joins)
        return False

    def talk_line(self):
        """Something general that fits this part of the session."""
        if self.session not in (SESSION_RACE, -1):
            keys = ["talk", "talk_timed"]
        else:
            keys = {"grid": ["talk_before"], "finished": ["talk_after"]}.get(self.phase, ["talk", "talk_race"])
        opts = [t for k in keys for t in self.library.options(k, [])]
        return self.fresh(("ready", keys[-1]), opts) if opts else None

    def driver_facts(self, idx, now, order, ranking):
        if self.session not in (SESSION_RACE, -1):
            return field.timed_facts(self, idx, ranking, now)
        if self.phase == "grid":
            return ["d_grid"]
        if self.phase == "finished":
            return ["d_done"] if self.cars[idx].finished else []
        return field.race_facts(self, idx, order, now)

    WITH_FACT = ("battle", "closing", "trc", "trp", "fp", "ff_far")

    def detail(self, idx, now, order, ranking, by_place=False):
        """A second sentence with an exact fact about this driver, or None."""
        d = field.details(self, idx, order, ranking, self.session in (SESSION_RACE, -1), now)
        if by_place:                                    # "the driver in ninth": the place is said already
            d = [x for x in d if x[0] not in ("place", "t_place")]
        if not d:
            return None
        d.sort(key=lambda x: self.fact_used.get("dd_" + x[0], -999) + random.random() * 10)
        key, slot, value = d[0]
        text = self.fresh(("detail", key), ready.DETAILS[key]).format(**{slot: value})
        if not self.recorded(text, "lead"):
            return None
        self.fact_used["dd_" + key] = now
        return text

    def driver_line(self, now, keys=None, detail=False):
        """(group, line) about a driver who hasn't been talked about for a while: something that
        is true at this moment, ready-made. Goes round the whole field, front to back."""
        order, ranking = self.order(), self.timed_ranking()
        race = self.session in (SESSION_RACE, -1)
        place = dict((idx, p) for p, idx in enumerate(order if race else [c.idx for c in ranking]))
        cars = [c for c in self.cars.values() if (self.library.has_name(c.surname or c.name, True) or c.idx in place)
                and now - self.fact_told.get(c.idx, -999) > 4]
        cars.sort(key=lambda c: max(c.mentioned, self.fact_told.get(c.idx, -999)) + random.random() * 15)
        for c in cars[:8]:
            facts = self.driver_facts(c.idx, now, order, ranking)
            if keys:
                facts = [k for k in facts if k in keys]
            random.shuffle(facts)
            facts.sort(key=lambda k: self.fact_used.get(k, -999) > now - 25)        # not the same kind twice in a row
            for k in facts:
                opts = self.library.options(k, [])
                for _ in range(4 if opts else 0):
                    t, name = self.fresh(("ready", k), opts), c.surname or c.name
                    if not self.library.has_name(name, True):
                        name = library.place_name(min(place[c.idx], library.GRID - 1))        # until the name is recorded
                        name = name[:1].upper() + name[1:] if t.startswith("{") else name
                    text = fix_caps(t.format(N=name))
                    if self.recorded(text, "lead"):
                        extra = self.detail(c.idx, now, order, ranking, "he driver in " in text) if detail else None
                        if extra:
                            text += " " + extra
                        self.fact_told[c.idx] = self.fact_used[k] = now
                        return k, text
        return None

    # -- the race analyst: a second voice, ready-made lines only ---------------------
    def analyst_line(self, keys, now, rest):
        """A line of one of these groups, unless all were heard within the last `rest` seconds."""
        if not (self.library and self.cfg.analyst):
            return None
        keys = [k for k in keys if now - self.fact_used.get(k, -999) >= rest]
        random.shuffle(keys)
        for k in keys:
            opts = self.library.options(k, [])
            if opts:
                self.fact_used[k] = now
                return self.fresh(("ready", k), opts)
        return None

    def analyst_says(self, text, now, prio, ttl):
        self.last_analyst = now
        self.say("Analyst: " + text, prio, ttl, key="analyst", speech=text, now=now, who="analyst", mood=2)

    def analyst_answers(self, line, now):
        """Explains what the commentator is saying now."""
        k = field.AFTER.get(line.about)
        if not k or line.who == "engineer" or now - self.last_analyst < 8 or random.random() > 0.9:
            return
        t = self.analyst_line([k], now, 15)
        if t:
            self.analyst_says(t, now, 50, 7)

    def analyst_reads(self, now):
        """What the race as a whole looks like. True if the analyst had something to say."""
        if now - self.last_analyst < 16:
            return False
        if self.session not in (SESSION_RACE, -1):
            keys = field.timed_state(self, self.timed_ranking(), now)
        else:
            keys = {"grid": ["an_before"], "finished": ["an_after"]}.get(self.phase) or field.race_state(self, self.order(), now)
        t = self.analyst_line(keys, now, 40)
        if t:
            self.analyst_says(t, now, 9, 5)
        return bool(t)


    def small_talk(self, now):
        """Something ready-made, when there is nothing else to say: a driver, or the analyst on the race.
        General talk is only for when there is nobody to talk about."""
        if not self.library or self.queue:
            return
        if random.random() < 0.4 and self.analyst_reads(now):
            return
        d = self.driver_line(now, detail=True)
        if d:
            self.last_pick = d[0]
            self.say(d[1], 8, 5, now=now)
            return
        if self.analyst_reads(now):
            return
        t = self.talk_line()
        if t:
            self.say(t, 8, 5, now=now)

    def bridges(self, now):
        """Short ready-made lines for the voice to use against silence while it makes a live one."""
        out = []
        for _ in range(3):
            d = self.driver_line(now)
            t = d[1] if d else None if out else self.talk_line()
            parts = self.recorded(t, "lead") if t and len(t.split()) <= 12 else None
            if parts and parts not in out:
                out.append(parts)
        return out

    def keep_talking(self, now):
        """Small talk before and after the race: only the line for now is sent, so that
        the big moment doesn't have to wait behind it."""
        if self.library and self.cfg.chattiness >= 3 and not self.queue and not self.voice.busy(now) and now >= self.voice.est_end:
            self.small_talk(now)

    def fresh(self, key, options):
        """One of the options, avoiding the ones used recently for this key."""
        recent = self.last_templates.setdefault(key, [])
        choices = [o for o in options if o not in recent] or options
        t = random.choice(choices)
        recent.append(t)
        del recent[:max(0, len(recent) - len(options) * 2 // 3)]    # two thirds must pass before a repeat
        return t

    def alt(self, text):
        """One of the versions of a line that is written once in the code (phrases.ALT)."""
        return self.pick("=" + text, [text] + phrases.ALT.get(text, []))

    def say(self, text, prio=20, ttl=10.0, key=None, speech=None, now=None, who=None, mood=None):
        now = time.time() if now is None else now
        about, self.last_pick = self.last_pick, None
        who = who or self.say_who
        if not self.cfg.two_voices and who == "colour":
            who = "lead"
        if mood is None:
            # how excited the delivery is: 0 calm, 1 normal, 2 excited, 3 huge
            mood = 3 if prio >= 85 else 2 if prio >= 65 else 1 if prio >= 30 else 0
            if who == "colour":
                mood = min(mood, 2)
        more = None
        if speech == text:
            speech = None
        ready_made = self.recorded(fix_caps(speech or text), who)
        if not ready_made and not speech and self.library and who != "engineer" and (
                about in self.INSTANT or self.cfg.recordings_only or about in self.WITH_FACT and not self.live_turn()):
            general = [t for t in self.library.options(about, [], False) if t and "{" not in t] if about in self.INSTANT else []
            for t in [self.by_place(text)] + random.sample(general, len(general)):
                if self.recorded(t, who):
                    text, ready_made = t, self.recorded(t, who)
                    break
        if ready_made and (about in self.WITH_FACT or about in ("pass", "podium")) and not speech:       # a short call: add a fact about that driver
            idx = next((c.idx for c in self.cars.values() if c.surname and text.startswith((c.surname + " ", c.name + " "))), None)
            extra = self.detail(idx, now, self.order(), self.timed_ranking(), " place" in text or any(p in text for p in self.POSITIONS)) \
                if idx is not None else None
            if extra and self.INSTANT.get(about, 0) > 1:
                more = extra
            elif extra:
                text += " " + extra
        if self.library and not ready_made and self.cfg.recordings_only:
            return                                  # there is no voice that could say it
        if self.library and not ready_made and prio <= 30 and who == "lead" and not self.live_turn():
            return                                  # chat that would need the graphics card: not now
        if mood >= 3 and who == "lead" and not ready_made and random.random() < 0.45 and not re.match(
                r"(Oh|Wow|Look|What|Yes|Ooh|Whoa|And|There's|Big|Contact|Carnage|Chequered|Green|Great|Lights)\b", text):
            lead_in = random.choice(["Oh! ", "Wow! ", "Ohh, ", "Oh, my! "])

            def joined(s):
                # lower-case an ordinary first word ("The gap" -> "Ohh, the gap"), never a name
                if lead_in.endswith(", ") and re.match(
                        r"(The|That|That's|This|It|It's|He|He's|She|They|There|A|An|Final|Into|Down|Up|Now)\b", s):
                    return lead_in + s[:1].lower() + s[1:]
                return lead_in + s
            text = joined(text)
            speech = joined(speech) if speech else speech
        text = fix_caps(text)
        speech = fix_caps(speech) if speech else speech
        if prio <= 12 and text in [h[1] for h in self.history[-10:]]:
            return
        if key is not None:
            self.queue = [l for l in self.queue if l.key != key]
        self.queue.append(Line(text, prio, now, ttl, key, speech, who, mood))
        self.queue[-1].about = about
        if ready_made and about in self.INSTANT and who == "lead" and prio >= 35 and not self.cfg.ai_enabled:
            self.queue[-1].instant = True
            self.queue[-1].more = more
            self.queue[-1].expire = min(self.queue[-1].expire, now + self.INSTANT_AGE)

    POSITIONS = tuple(" %s" % p for p in field.PLACES)

    def pump(self, now):
        self.queue = [l for l in self.queue if l.expire > now]
        if self.say_instants(now):
            return
        busy = self.voice.busy(now)
        self.apply_spoken_updates()
        if not self.queue or busy:
            if not busy:
                self.record_names(now)
            return
        self.queue.sort(key=lambda l: (-l.prio, l.created))
        if self.queue[0].prio <= 12 and self.record_names(now):     # a new driver's name matters more than small talk
            return
        line = self.queue.pop(0)
        ctx = ""
        if self.cfg.ai_enabled:
            try:
                ctx = self.race_context()
            except Exception as e:
                log("context error: " + repr(e))
        tone = event_tone(line.text, line.key, line.mood, line.who)
        over = line.who == "engineer" and self.cfg.engineer_over and self.cfg.engine == "qwen" and abs(self.cfg.pace - 1.0) < 0.01
        parts = self.recorded(line.speech, line.who)
        if self.library:
            self.count_spoken(line.speech, not parts)
            start = max([now] + [x[1] for x in self.airing]) if parts else max([now + 1.5] + [x[1] for x in self.airing])
            if not over:
                self.airing.append((start, start + self.voice.estimate(line.speech), self.rank(line)))
            seq = self.voice.speak(line.speech, now, ctx, line.prio, line.who, line.mood, tone, parts,
                                   () if parts or self.cfg.chattiness < 3 else self.bridges(now), line.prio >= 100, over)
        else:
            seq = self.voice.speak(line.speech, now, ctx, line.prio, line.who, line.mood, tone, over=over)
        self.spoken(line, now, seq)

    def spoken(self, line, now, seq):
        """What follows from a line that was handed to the voice."""
        self.last_line = line
        self.analyst_answers(line, now)
        self.last_spoken = now
        self.history.append([seq, line.text])
        self.history = self.history[-20:]
        if not self.cfg.ai_enabled or seq == 0:
            self.write_log(line.text)
        if self.on_line:
            self.on_line(line.text)
        if line.follow:
            self.do_react(*(line.follow + (now,)))

    # -- ready-made lines while the voice is loading -----------------------------
    CLIP_GAP = 0.4                  # quiet seconds between two of them
    CLIP_FACTS = ("d_grid", "d_t_none", "d_t_pits", "d_t_quick", "d_t_corner", "d_t_traffic")     # groups with sound files (tools/make_library.py)

    def clip(self, kind, now):
        """Play a ready-made line of this kind (phrases.CLIPS), if the voice is still loading."""
        if self.cfg.engine != "qwen" or not self.voice.loading(now):
            return False
        names = sorted(n for n in phrases.CLIPS if n.rstrip("0123456789") == kind and n not in self.clips_played)
        random.shuffle(names)
        for n in names:
            if self.clip_play(n, phrases.CLIPS[n], now, 2 if kind == "start" else 1, kind == "start"):
                return True
        return False

    def clip_joined(self, now):
        """While the voice loads: a line about a driver, or the analyst, from the sound files that are there."""
        if now - self.last_analyst > 14:
            keys = ["an_t_start"] if self.session not in (SESSION_RACE, -1) else ["an_before"] if self.phase == "grid" else []
            t = self.analyst_line(keys, now, 14)
            if t and self.clip_play("an_" + library.line_id("analyst", "", t), t, now, who="analyst"):
                self.last_analyst = now
                return True
        d = self.driver_line(now, self.CLIP_FACTS)
        parts = self.recorded(d[1], "lead") if d else None
        if not parts:
            return False
        try:
            name = "say_" + library.digest(d[1])
            sound = b""
            for f, gap in parts:
                if f.startswith("library/"):
                    path = os.path.join(CLIPS_DIR, "part_" + f[8:22] + ".wav")
                else:
                    path = os.path.join(CLIPS_DIR, "..", f)
                w = wave.open(path, "rb")
                try:
                    if w.getparams()[:3] != (1, 2, 24000):
                        return False
                    sound += w.readframes(w.getnframes()) + b"\0\0" * int(24000 * gap)
                finally:
                    w.close()
            w = wave.open(os.path.join(CLIPS_DIR, name + ".wav"), "wb")
            try:
                w.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
                w.writeframes(sound)
            finally:
                w.close()
        except Exception:                       # a name that is only there as .ogg, or no such part
            return False
        return self.clip_play(name, d[1], now)

    def clip_play(self, name, text, now, mood=1, cut=False, who="lead"):
        secs = self.voice.play_clip(name, mood, cut, who)
        if not secs:
            return False
        self.clips_played.append(name)
        self.clip_next = now + secs + self.CLIP_GAP
        self.history.append([0, text])
        self.write_log(text)
        if self.on_line:
            self.on_line(text)
        return True

    def clip_wait(self, now, kind):
        """Another ready-made line, as long as the voice is loading."""
        if (self.clip_next is not None and now < self.clip_next) or self.cfg.engine != "qwen" or not self.voice.loading(now):
            return
        if self.library and self.clip_joined(now):
            return
        if self.clip(kind, now):
            return
        t = self.talk_line() if self.library else None
        if not t or not self.clip_play("talk_" + library.line_id("lead", "", t), t, now):
            self.clip_next = now + 5

    def write_log(self, text):
        try:
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(time.strftime("%H:%M:%S ") + text + "\n")
        except Exception:
            pass

    def apply_spoken_updates(self):
        """In AI mode, replace the template line with what was actually said."""
        updates = self.voice.take_updates()
        changed = False
        for seq, text in updates:
            for h in self.history:
                if h[0] == seq:
                    h[1] = text
                    changed = True
            if self.cfg.ai_enabled:
                self.write_log(text)
        if changed and self.on_line:
            self.on_line(None)

    def race_context(self):
        """Short factual summary of the race for the AI commentator."""
        order = self.order()
        if not order:
            return ""
        kind = {SESSION_PRACTICE: "Practice", SESSION_QUALIFY: "Qualifying"}.get(self.session, "Race")
        parts = ["{0} at {1}.".format(kind, self.track_name)]
        leader = self.cars[order[0]]
        if kind == "Race":
            if self.phase == "grid":
                parts.append("Cars are on the grid, race not started.")
            elif self.phase == "finished":
                parts.append("The leader has taken the chequered flag.")
            elif self.total_laps:
                parts.append("Lap {0} of {1}.".format(min(leader.lap + 1, self.total_laps), self.total_laps))
            else:
                parts.append("Lap {0}.".format(leader.lap + 1))
            rows = []
            for p, idx in enumerate(order[:6]):
                c = self.cars[idx]
                row = "{0}. {1}".format(p + 1, c.name)
                if p > 0 and self.phase == "racing":
                    ahead = self.cars[order[p - 1]]
                    if ahead.dist - c.dist > 1.0:
                        row += " (lapped)"
                    else:
                        row += " (+{0:.1f}s to car ahead)".format(self.gap_seconds(order[p - 1], idx))
                if c.in_pit:
                    row += " [in pit lane]"
                rows.append(row)
            parts.append("Top of the order: " + "; ".join(rows) + ".")
            parts.append("{0} cars in the race.".format(len(order)))
        else:
            timed = sorted([c for c in self.cars.values() if c.best > 0], key=lambda c: c.best)[:5]
            if timed:
                parts.append("Timesheet: " + "; ".join(
                    "{0}. {1} {2}".format(i + 1, c.name, fmt_laptime(c.best)[0]) for i, c in enumerate(timed)) + ".")
        if self.focused in self.cars:
            f = self.cars[self.focused]
            where = ""
            if self.focused in order and kind == "Race":
                where = ", running {0}".format(ordinal(order.index(self.focused)))
            parts.append("The camera is following {0}{1}.".format(f.name, where))
        if self.overall_best > 0 and kind == "Race":
            parts.append("Fastest lap so far: {0}.".format(fmt_laptime(self.overall_best)[0]))
        return " ".join(parts)

    # -- reading telemetry ----------------------------------------------------
    def read(self, now, dt):
        status, session, total, time_left = self.session_info.read()
        self.status = status
        if session != self.session:
            if self.session != -2:
                log("session changed {0} -> {1}".format(self.session, session))
            self.reset()
            self.session = session
            try:
                self.track_name = pretty_track(ac.getTrackName(0), ac.getTrackConfiguration(0))
            except Exception:
                self.track_name = "the circuit"
            self.start_trackmap()
        self.total_laps = total
        self.time_left = time_left
        try:
            tl = float(ac.getTrackLength(0))
            if tl > 100:
                self.track_len = tl
        except Exception:
            pass

        try:
            self.focused = ac.getFocusedCar()
        except Exception:
            self.focused = 0

        count = ac.getCarsCount()
        seen = set()
        for i in range(count):
            try:
                if not ac.isConnected(i):
                    continue
                name = ac.getDriverName(i)
            except Exception:
                continue
            if not name:
                continue
            seen.add(i)
            c = self.cars.get(i)
            is_new = c is None
            if c is None:
                c = Car(i)
                self.cars[i] = c
            if c.raw_name != name:
                c.raw_name = name
                c.name = clean_name(name)
                c.surname = short_name(c.name)
                c.last_full = c.mentioned = -999.0          # online, a place can go to somebody else
            c.spline = ac.getCarState(i, acsys.CS.NormalizedSplinePosition)
            c.lap = int(ac.getCarState(i, acsys.CS.LapCount))
            c.speed = ac.getCarState(i, acsys.CS.SpeedKMH)
            c.best = int(ac.getCarState(i, acsys.CS.BestLap))
            c.last = int(ac.getCarState(i, acsys.CS.LastLap))
            try:
                c.laptime_ms = int(ac.getCarState(i, acsys.CS.LapTime))
            except Exception:
                c.laptime_ms = 0
            if is_new:
                c.seen_lap = c.lap
                c.seen_best = c.best
                c.prev_lap = c.lap
            else:
                self.track_lap(c, now)
            c.pos = ac.getCarRealTimeLeaderboardPosition(i)
            in_pit = bool(ac.isCarInPitline(i))
            if in_pit != c.in_pit and not is_new:
                c.pit_changed = now
            c.in_pit = in_pit
            sp = c.spline
            if c.lap == 0:
                if 0.0 <= sp < 0.3:
                    c.crossed0 = True       # past the start line on lap 0
                elif sp > 0.5 and not c.crossed0:
                    sp -= 1.0               # still behind the start line
            c.dist = c.lap + sp
            ms = c.speed / 3.6
            if not c.in_pit and ms > 5:
                c.avg_ms = ms if c.avg_ms <= 0 else c.avg_ms * 0.99 + ms * 0.01
            if self.phase == "racing" and not c.in_pit and c.speed > c.max_speed:
                c.max_speed = c.speed
                if c.speed > self.top_speed[0]:
                    self.top_speed = (c.speed, i)
        for i in list(self.cars.keys()):
            if i not in seen:
                del self.cars[i]

        # de-duplicate surnames
        counts = {}
        for c in self.cars.values():
            counts[c.surname] = counts.get(c.surname, 0) + 1
        for c in self.cars.values():
            if counts.get(c.surname, 0) > 1:
                c.surname = c.name

    # -- lap timing (live delta to each car's best lap) ---------------------------
    def lap_elapsed(self, c, now):
        if c.laptime_ms > 0:
            return c.laptime_ms / 1000.0
        return (now - c.lap_start) if c.lap_start is not None else -1.0

    def track_lap(self, c, now):
        if c.lap > c.prev_lap:
            # a lap was completed: keep its trace until AC's lap times update
            if c.lap_start is not None and len(c.cur_trace) > 20:
                c.pending_trace = (now, c.cur_trace)
            c.prev_lap = c.lap
            c.lap_start = now
            c.cur_trace = []
            c.last_trace_t = 0.0
            self.recent_laps.append((now, c.idx))
            self.recent_laps = self.recent_laps[-40:]
        elif c.lap < c.prev_lap:
            c.prev_lap = c.lap
            c.lap_start = None
            c.cur_trace = []
        if c.pending_trace and now - c.pending_trace[0] > 1.0:
            if c.best > 0 and c.last == c.best and not c.in_pit:
                c.best_trace = c.pending_trace[1]
            c.pending_trace = None
        if c.in_pit:
            c.lap_start = None          # out-laps and pit stops are not timed laps
            c.cur_trace = []
            return
        if c.lap_start is None and c.laptime_ms <= 0:
            return
        if now - c.last_trace_t >= 0.4:
            el = self.lap_elapsed(c, now)
            if el >= 0 and (not c.cur_trace or c.spline > c.cur_trace[-1][0]):
                c.cur_trace.append((c.spline, el))
                c.last_trace_t = now

    def live_delta(self, c, now):
        """Seconds up (-) or down (+) on the car's best lap at this point, or None."""
        bt = c.best_trace
        if not bt or c.in_pit or not c.cur_trace or not (0.12 < c.spline < 0.97):
            return None
        el = self.lap_elapsed(c, now)
        if el < 5:
            return None
        s = c.spline
        for k in range(1, len(bt)):
            s0, t0 = bt[k - 1]
            s1, t1 = bt[k]
            if s0 <= s <= s1 and s1 > s0:
                ref = t0 + (t1 - t0) * (s - s0) / (s1 - s0)
                d = el - ref
                return d if abs(d) < 8 else None
        return None

    def order(self):
        return [c.idx for c in sorted(self.cars.values(), key=lambda c: (c.pos, -c.dist))]

    def gap_seconds(self, ahead, behind):
        a, b = self.cars[ahead], self.cars[behind]
        laps = a.dist - b.dist
        meters = laps * self.track_len
        v = b.avg_ms if b.avg_ms > 15 else max(b.speed / 3.6, 25.0)
        return max(0.0, meters / v)

    def start_trackmap(self):
        """Builds the corner map in the background (no hitch at session start)."""
        try:
            track, layout = ac.getTrackName(0), ac.getTrackConfiguration(0)
        except Exception:
            return
        key = (track, layout)
        if key == self.tmap_key and self.tmap is not None:
            return
        self.tmap = None
        self.tmap_key = key

        def work():
            try:
                tm = trackmap.TrackMap().load(trackmap.track_folder(AC_ROOT, track, layout))
                if self.tmap_key == key:
                    self.tmap = tm
                log("track map ready: {0} corners ({1})".format(
                    len(tm.corners), ", ".join(c.name for c in tm.corners)))
            except Exception as e:
                log("track map failed: " + repr(e))
        t = threading.Thread(target=work)
        t.daemon = True
        t.start()

    def where(self, idx):
        """'into Eau Rouge', 'at Turn 4'... or '' when unknown."""
        tm = self.tmap
        if tm is None or not tm.ok or idx not in self.cars:
            return ""
        try:
            return tm.where(self.cars[idx].spline)
        except Exception:
            return ""

    REACTIONS = {
        "lead": ["That's the move we've been waiting for! {A} had been stalking for a while.",
                 "Superb! {A} timed that perfectly, {B} had no answer.",
                 "Well, that changes everything at the front. {B} will have to regroup now.",
                 "Brave, decisive, exactly what you need to lead a race. Lovely from {A}."],
        "pass": ["Nicely done. {A} set that up beautifully.",
                 "{B} will be disappointed with that, left the door wide open.",
                 "That was coming. {A} has been quicker for a little while now.",
                 "Clean and fair, that's how you do it.",
                 "{A} is on a charge, you can see the confidence building.",
                 "Good, hard racing. Nothing {B} could really do there."],
        "contact": ["Ooh, I think that's a racing incident, both wanted the same bit of tarmac.",
                    "That's going to sting. The stewards might want a look at that one.",
                    "Hmm, {A} and {B} will both be checking for damage now.",
                    "That was always on the cards, they'd been so close for so long."],
        "off": ["That's a costly mistake. {A} had been driving so well too.",
                "You never want to see that. Lost the rear, and a lot of time with it.",
                "Just a little too ambitious there from {A}.",
                "That'll hurt. Every second counts out there."],
        "stopped": ["Oh, that doesn't look good for {A}. Not good at all.",
                    "Hopefully {A} can get going again, but it looks serious."],
        "multi": ["Oh, what a mess! Cars everywhere, you just hope everyone's alright.",
                  "That's carnage! This changes the whole race."],
        "win": ["What a performance from {A}. Thoroughly deserved.",
                "Fantastic drive from {A}, controlled it beautifully.",
                "{A} made that look easy, and believe me, it wasn't."],
        "battle": ["{B} is clearly quicker, it's just a case of finding the gap.",
                   "This could go on for a while, {A} is placing the car perfectly.",
                   "You can see {B} probing, looking for any little mistake."],
        "pole": ["What a lap! {A} found time everywhere.",
                 "That's a stunner. {B} will have to dig deep to answer that.",
                 "Everything came together on that lap for {A}."],
    }
    REACTIONS = phrases.merge_reactions(REACTIONS)
    CHANCE = {"lead": 1.0, "pass": 0.45, "contact": 0.9, "off": 0.7, "stopped": 0.7,
              "multi": 1.0, "win": 1.0, "pole": 0.7, "battle": 0.35}

    def react(self, kind, prio, chance=None, **names):
        """Attach a possible reaction from the second commentator to the call just queued.
        It is decided only when that call is actually spoken (see pump)."""
        if self.queue and self.queue[-1].who == "lead":
            self.queue[-1].follow = (kind, prio, chance, names)

    def do_react(self, kind, prio, chance, names, now):
        if not self.cfg.voice_enabled:
            return
        solo = not self.cfg.two_voices     # one commentator: the lead adds the reaction, a bit less often
        gap = (14 if self.cfg.detail >= 3 else 25) * (2 if solo else 1)
        if now - self.last_colour < gap and kind not in ("win", "multi", "lead", "contact"):
            return
        p = self.CHANCE.get(kind, 0.4) if chance is None else chance
        if random.random() > (p * 0.6 if solo and kind not in ("win", "multi") else p):
            return
        opts = [o for o in self.REACTIONS.get(kind, []) if all(("{" + k + "}") not in o or k in names for k in "AB")]
        opts = [o for o in opts if "{" in o] or opts
        if not opts:
            return
        self.last_colour = now
        t = self.pick("react_" + kind, opts)
        self.say(t.format(**names), prio + 30, 8, key="react", now=now, who="lead" if solo else "colour", mood=min(2, max(1, self.last_line.mood)))

    def nm(self, idx):
        return self.cars[idx].short

    # -- main tick --------------------------------------------------------------
    def update(self, dt):
        now = time.time()
        self.tick_acc += dt
        if self.tick_acc >= 0.1:
            self.tick_acc = 0.0
            try:
                self.read(now, dt)
                if self.cars and (self.status in (-1, STATUS_LIVE)):
                    self.analyse(now)
                    self.record_apart(now)
            except Exception as e:
                log("tick error: " + repr(e))
        self.pump(now)

    def analyse(self, now):
        order = self.order()
        if not order:
            return
        if self.session in (SESSION_RACE, -1):
            self.race_logic(now, order)
        else:
            self.timed_session_logic(now, order)
        if self.engineer:
            try:
                self.engineer.update(now, order)
            except Exception as e:
                log("engineer error: " + repr(e))

    # =========================================================================
    # RACE
    # =========================================================================
    def race_logic(self, now, order):
        leader = self.cars[order[0]]
        moving = [c for c in self.cars.values() if c.speed > 15 and not c.in_pit]

        if self.phase == "unknown":
            if leader.lap == 0 and not moving:
                self.phase = "grid"
            else:
                self.phase = "racing"
                self.race_start_t = now - 60
                self.join_mid_race(now, order)
            self.confirmed_order = order
            self.leader_lap = leader.lap
            self.leader_idx = order[0]
            self.seed_bests()

        if self.phase == "grid":
            if not self.intro_done:
                self.intro_done = True
                self.grid_intro(now, order)
            self.clip_wait(now, "wait")
            self.keep_talking(now)
            if leader.lap == 0 and len(moving) >= max(1, len(self.cars) // 3):
                self.phase = "racing"
                self.race_start_t = now
                self.queue = [l for l in self.queue if l.prio >= 100]
                self.clip_next = None
                if not self.clip("start", now):
                    t = self.pick("start", [
                        "Lights out, and away we go!",
                        "And it's lights out! Away they go here at {track}!",
                        "Green light! And we are racing at {track}!",
                        "Here we go, lights out, and a clean getaway from the front!",
                    ])
                    self.say(t.format(track=self.track_name), 100, 6, now=now)
                self.confirmed_order = order
                for p, idx in enumerate(order):
                    self.cars[idx].start_pos = p
            return

        if self.phase == "finished":
            self.check_finishers(now, order)
            self.tell("after", now, order)
            if self.finished_t is None:
                self.finished_t = now
            if now - self.finished_t < 240:
                self.keep_talking(now)
            return

        self.clip_wait(now, "racing")
        self.check_overtakes(now, order)
        self.check_pits(now)
        self.check_incidents(now, True)
        self.check_laps(now, order)
        self.check_fastest(now, race=True)
        self.check_focus_lap(now, order)
        self.check_battles(now, order)
        self.filler(now, order)

    def check_focus_lap(self, now, order):
        f = self.cars.get(self.focused)
        if f is None:
            return
        if f.race_seen_lap is None:
            f.race_seen_lap = f.lap
            return
        if f.lap <= f.race_seen_lap:
            return
        f.race_seen_lap = f.lap
        if self.cfg.detail < 3 or f.last <= 0 or f.in_pit or self.phase != "racing" \
                or f.idx not in order or (self.total_laps and f.lap >= self.total_laps):
            return
        p = order.index(f.idx)
        disp, spoken = fmt_laptime(f.last)
        pb = self.alt(" That's a personal best.") if f.best > 0 and f.last <= f.best and f.lap >= 2 else ""
        parts = []
        if p > 0:
            g = self.gap_seconds(order[p - 1], f.idx)
            if g < 30:
                parts.append("{0} behind {1}".format(fmt_gap(g), self.nm(order[p - 1])))
        if p < len(order) - 1:
            g = self.gap_seconds(f.idx, order[p + 1])
            if g < 30:
                parts.append("{0} ahead of {1}".format(fmt_gap(g), self.nm(order[p + 1])))
        gaps = (", " + ", and ".join(parts)) if parts else ""
        t = self.alt("{F}, a {T} that lap.{PB} Running {P}{GAPS}.")
        self.say(t.format(F=f.short, T=disp, PB=pb, P=ordinal(p), GAPS=gaps), 32, 15,
                 key="focuslap", speech=t.format(F=f.short, T=spoken, PB=pb, P=ordinal(p), GAPS=gaps), now=now)

    def grid_intro(self, now, order):
        n = len(order)
        pole = self.nm(order[0])
        laps = (" over {0} laps".format(self.total_laps) if self.total_laps else "")
        slow = self.voice.loading(now)          # keep these lines until the voice is there
        if self.clip("race", now):              # welcomed already
            t = self.pick("intro2", [
                "{n} cars on the grid here at {track}{laps}, and {pole} is on pole.",
                "This is {track}. {pole} starts from pole position, with {n} cars in the field.",
            ])
        else:
            t = self.pick("intro", [
                "Welcome to {track}. {n} cars on the grid, and {pole} starts from pole position.",
                "Hello and welcome to {track}! {n} drivers ready to go{laps}, {pole} on pole.",
            ])
        self.say(t.format(track=self.track_name, n=n, pole=pole, laps=laps), 95, 120 if slow else 30, now=now)
        if n > 1:
            self.say(self.alt("Alongside on the front row, {0}.").format(self.nm(order[1])), 90, 120 if slow else 30, now=now)
        self.find_season()
        self.tell("intro", now, 120 if slow else 90)
        if self.focused in self.cars and self.focused not in order[:2]:
            fp = order.index(self.focused) if self.focused in order else 0
            self.say(self.alt("{0} lines up in {1}.").format(self.nm(self.focused), ordinal(fp)), 85, 120 if slow else 30, now=now)
        if self.cfg.detail >= 3 and n > 2:
            self.grid_rundown(now, order)

    def order_rundown(self, idxs, opener, prio, ttl, key, now):
        """Read a whole running order / timesheet, five names per line."""
        names = [self.nm(x) for x in idxs]
        if len(names) < 2:
            return
        first = names[:5]
        self.say("{0} {1} leads, from {2}.".format(opener, first[0], join_names(first[1:])),
                 prio, ttl, key=(key, 0), now=now)
        for start in range(5, len(names), 5):
            chunk = names[start:start + 5]
            end = start + len(chunk) - 1
            span = ordinal(start) if len(chunk) == 1 else "{0} to {1}".format(ordinal(start), ordinal(end))
            self.say(self.alt("Then {0}, {1}.").format(join_names(chunk), span), prio - 1, ttl,
                     key=(key, start), now=now)

    def grid_rundown(self, now, order):
        """Read out the whole grid, two rows per line."""
        rows = [order[i:i + 2] for i in range(2, len(order), 2)]       # row 2 onwards
        prio = 88
        for i in range(0, len(rows), 2):
            parts = []
            for r_i, row in enumerate(rows[i:i + 2]):
                row_no = i + r_i + 2
                names = " and ".join(self.nm(x) for x in row)
                parts.append("row {0}, {1}".format(ROW_WORDS.get(row_no, str(row_no)), names))
            text = "On " + "; ".join(parts) + "."
            self.say(text, prio, 90, key=("grid", i), now=now)
            prio -= 1

    def join_mid_race(self, now, order):
        leader = self.cars[order[0]]
        lap = leader.lap + 1
        laps = (" of {0}".format(self.total_laps) if self.total_laps else "")
        self.say(self.alt("Welcome to {0}, we join the action on lap {1}{2}. {3} leads the way.").format(
            self.track_name, lap, laps, leader.short), 60, 20, now=now)

    def seed_bests(self):
        bests = [c.best for c in self.cars.values() if c.best > 0]
        self.overall_best = min(bests) if bests else 0
        self.best_seeded = True

    # -- overtakes --------------------------------------------------------------
    def check_overtakes(self, now, order):
        if self.confirmed_order is None:
            self.confirmed_order = order
            return
        if order == self.confirmed_order:
            self.cand_order = None
            return
        if order != self.cand_order:
            self.cand_order = order
            self.cand_since = now
            return
        if now - self.cand_since < 0.5:
            return
        old = self.confirmed_order
        self.confirmed_order = order
        self.cand_order = None

        old_pos = dict((idx, i) for i, idx in enumerate(old))
        new_pos = dict((idx, i) for i, idx in enumerate(order))
        passes = []
        for a in order:
            if a not in old_pos:
                continue
            for b in order:
                if b == a or b not in old_pos:
                    continue
                if new_pos[a] < new_pos[b] and old_pos[a] > old_pos[b]:
                    passes.append((a, b))
        real = []
        for a, b in passes:
            ca, cb = self.cars[a], self.cars[b]
            if ca.in_pit or cb.in_pit or now - cb.pit_changed < 8 or now - ca.pit_changed < 8:
                continue
            gap_m = abs(ca.dist - cb.dist) * self.track_len
            if gap_m > 250:
                continue
            real.append((a, b))
        if not real:
            return

        lap1 = self.cars[order[0]].lap == 0 and now - self.race_start_t < 120
        chaos_limit = 6 if self.cfg.detail >= 3 else 3
        if len(real) > chaos_limit:
            t = self.pick("chaos", [
                "Positions changing all over the place!",
                "It's chaos out there, cars swapping places everywhere!",
                "A huge shuffle in the order!",
            ])
            self.say(t, 55, 4, key="chaos", now=now)
            # still call a lead change
            real = [p for p in real if new_pos[p[0]] == 0]
            if not real:
                return

        real.sort(key=lambda p: new_pos[p[0]])
        counts = dict((a, sum(1 for x in real if x[0] == a)) for a, _ in real)
        self.two_at_once = set(a for a, n in counts.items() if n > 1 and not lap1)
        if self.library:                # both places in one call
            real = [p for i, p in enumerate(real) if p[0] not in self.two_at_once or p[0] not in [x[0] for x in real[:i]]]
        limit = {1: 1, 2: 2, 3: 4}[self.cfg.detail]
        for a, b in real[:limit]:
            self.announce_pass(a, b, new_pos[a], now, lap1)

    def on_last_lap(self, idx):
        return bool(self.total_laps and self.total_laps > 2 and self.cars[idx].lap == self.total_laps - 1)

    def announce_pass(self, a, b, p, now, lap1):
        ca, cb = self.cars[a], self.cars[b]
        A, B = ca.short, cb.short
        focus = self.focused in (a, b)
        loc = self.where(a)
        L = (" " + loc) if loc else ""
        special = []
        if now - self.passed.get((b, a), -999) < 45:                # straight back
            special.append("lead_back" if p == 0 else "pass_back")
        elif p > 0 and a in self.two_at_once:
            special.append("pass_double")
        elif p > 0 and self.on_last_lap(a):
            special.append("pass_last")
        self.passed[(a, b)] = now
        if p == 0:
            t = self.pick("lead", [
                    "Oh, and {A} takes the lead{L}! Past {B} and into first place!",
                    "There's a new leader! {A} gets by {B}{L}, what a move!",
                    "{A} goes through on {B}{L}, and that's the lead of the race!",
                    "Look at this! {A} sweeps past {B}{L}, and {A} leads!",
            ], special)
            prio = 90
        elif cb.speed < 60 and ca.speed - cb.speed > 40:
            t = self.pick("slowpass", [
                "{A} gets past the slowing {B}{L}, up to {P}.",
                "{B} is a sitting duck, {A} goes by{L} for {P}.",
            ])
            prio = 50
        elif p <= 2:
            t = self.pick("podium", [
                    "{A} moves up to {P}, past {B}{L}!",
                    "Great move{L}! {A} takes {P} away from {B}.",
                    "{A} is through on {B}{L}, and that's {P} now.",
                    "And {B} can't hold on{L}, {A} grabs {P}!",
            ], special)
            prio = 70
        else:
            t = self.pick("pass", [
                    "{A} gets by {B}{L} for {P}.",
                    "{A} makes the move stick on {B}{L}, up into {P}.",
                    "And {A} is through{L}, {B} drops back to {P1}.",
                    "Nice bit of overtaking{L} from {A}, on {B}.",
                    "{A} goes past {B}{L}, now running {P}.",
                    "There's a change of places{L}, {A} ahead of {B} for {P}.",
                    "{B} leaves the door open{L} and {A} says thank you very much.",
            ], special)
            prio = 45
        if focus:
            prio += 25
        if self.cfg.detail < 3 and not focus and p > 2 and now - self.last_overtake_call < 4:
            return
        if lap1 and p > 2 and not focus:
            prio -= 10
        self.last_overtake_call = now
        text = t.format(A=A, B=B, P=ordinal(p), P1=ordinal(p + 1), L=L)
        ttl = 10 if self.cfg.detail >= 3 else 6
        self.say(text, prio, ttl if p > 0 else 12, key=("pass", a), now=now)
        self.react("lead" if p == 0 else "pass", prio, A=ca.surname or ca.name, B=cb.surname or cb.name)

    # -- pits -------------------------------------------------------------------
    def check_pits(self, now):
        if now - self.race_start_t < 15:
            return
        order = self.order()
        for c in self.cars.values():
            if c.pit_changed == now:
                p = order.index(c.idx)
                focus = c.idx == self.focused
                if c.in_pit:
                    t = self.pick("pitin", [
                        "{A} peels into the pit lane from {P}.",
                        "{A} is coming into the pits.",
                        "In comes {A}, pitting from {P}.",
                    ], ["pitin_lead"] if p == 0 else [])
                    prio = 40 + (25 if focus else 0) + (15 if p < 3 else 0)
                else:
                    t = self.pick("pitout", [
                        "{A} rejoins the race in {P}.",
                        "{A} is back out on track, {P}.",
                    ])
                    prio = 30 + (25 if focus else 0)
                self.say(t.format(A=c.short, P=ordinal(p)), prio, 10, key=("pit", c.idx), now=now)

    # -- slow cars / incidents --------------------------------------------------
    # -- incidents: spins, offs, contact, stopped cars ---------------------------
    def check_incidents(self, now, race):
        """Spots sudden losses of speed against the expected racing speed at that
        point of the track, cars going backwards, contact between neighbours and
        cars stopped on track. Groups events within a second into one call."""
        if race and (self.phase not in ("racing", "finished") or now - self.race_start_t < 4):
            return
        tm = self.tmap if (self.tmap is not None and self.tmap.ok and self.tmap.ref) else None
        L = (tm.length if tm is not None and tm.length else 4000.0)
        # Grid, formation lap, red flag: lots of cars crawling is normal, not an incident.
        on_track = [c for c in self.cars.values() if not c.in_pit and not c.finished]
        crawling = [c for c in on_track if c.speed < 20]
        if on_track and len(crawling) >= max(3, len(on_track) * 0.3):
            self.calm_until = now + 8
        if now < self.calm_until:
            self.pending_inc = []
            for c in self.cars.values():
                c.spd_hist = []
                c.inc_state = None
                c.stop_since = None
            return
        for c in self.cars.values():
            if c.spd_hist and abs(c.dist - c.spd_hist[-1][2]) > 0.2:
                c.spd_hist = []             # teleport / lap counter jump: start over
            c.spd_hist.append((now, c.speed, c.dist))
            while c.spd_hist and now - c.spd_hist[0][0] > 2.5:
                c.spd_hist.pop(0)
            if c.in_pit or c.finished or (now - c.pit_changed < 6):
                c.inc_state = None
                c.stop_since = None
                continue
            exp = tm.expected_speed_kmh(c.spline) if tm is not None else 0.0
            recent = [h for h in c.spd_hist if now - h[0] <= 1.2]
            peak = max(h[1] for h in recent) if recent else c.speed
            drop = peak - c.speed
            c.hard_decel = (drop > 45 and (exp <= 0 or c.speed < exp * 0.75)) and now or c.hard_decel
            kind = None
            if c.inc_state is None:
                if tm is not None:
                    if drop > 70 and c.speed < exp * 0.55 and c.speed < exp - 40:
                        kind = "moment"
                elif drop > 90 and c.speed < 60:
                    kind = "moment"
                if (max(h[2] for h in c.spd_hist) - c.dist) * L > 6:
                    kind = "spin"
            elif c.inc_state == "moment" and now - c.inc_at < 3 and (max(h[2] for h in c.spd_hist) - c.dist) * L > 6:
                # it was a spin after all: upgrade the call if not said yet
                c.inc_state = "spin"
                self.pending_inc = [(t, i, ("spin" if i == c.idx else k), s) for t, i, k, s in self.pending_inc]
            # stopped on track
            if c.speed > 60:
                c.fast_at = now
            if c.speed < 8 and now - c.fast_at < 30:
                if c.stop_since is None:
                    c.stop_since = now
                elif now - c.stop_since > 4 and c.inc_state != "stopped" and now - c.last_stop_call > 60:
                    c.last_stop_call = now
                    c.inc_state = "stopped"
                    c.inc_at = now
                    c.inc_pos = c.pos
                    self.pending_inc.append((now, c.idx, "stopped", c.spline))
                    continue
            else:
                c.stop_since = None
            # smaller moments: a slide, a wiggle, a lock-up (light call, no incident)
            if (not kind and c.inc_state is None and tm is not None and exp > 60 and c.speed > 40
                    and drop > 28 and c.speed < exp * 0.84 and c.speed < exp - 18
                    and now - c.last_wobble > 40 and now - self.last_wobble_call > 9
                    and now - c.hard_decel > 0.5 and now - c.last_inc_call > 15):
                c.last_wobble = now
                self.last_wobble_call = now
                self.call_wobble(c, now)
            if kind and now - c.last_inc_call > 25:
                c.inc_state = kind
                c.inc_at = now
                c.inc_pos = c.pos
                self.pending_inc.append((now, c.idx, kind, c.spline))
            # back up to speed: "rejoins"
            if c.inc_state in ("moment", "spin", "stopped") and now - c.inc_at > 2:
                ok_speed = (exp * 0.8) if exp > 0 else 90
                if c.speed > ok_speed and c.speed > 50:
                    self.call_rejoin(c, now, race)
                    c.inc_state = None
                elif now - c.inc_at > 90:
                    c.inc_state = None
        # announce grouped incidents after a short wait
        if self.pending_inc and now - self.pending_inc[0][0] > 0.9:
            batch, self.pending_inc = self.pending_inc, []
            self.call_incident(batch, now, race, L)

    def call_wobble(self, c, now):
        loc = self.where(c.idx)
        L = (" " + loc) if loc else ""
        t = self.pick("wobble", [
            "Little moment for {A}{L}!",
            "Bit of a slide there for {A}{L}.",
            "{A} locks up{L}, just runs a touch deep.",
            "Oh, a twitch from {A}{L}, caught it though.",
            "{A} gets it a little bit sideways{L}!",
            "Ragged moment from {A}{L}, that'll cost a few tenths.",
        ])
        prio = 32 + (25 if c.idx == self.focused else 0) + (10 if c.pos <= 3 else 0)
        self.say(t.format(A=c.short, L=L), prio, 4, key=("wobble", c.idx), now=now, mood=2)
        c.mentioned = now

    def call_incident(self, batch, now, race, L):
        seen, items = set(), []
        if len(batch) > 1 and any(k != "stopped" for _, _, k, _ in batch):
            batch = [b for b in batch if b[2] != "stopped"]
        for t, idx, kind, sp in batch:
            if idx in seen or idx not in self.cars:
                continue
            seen.add(idx)
            items.append((idx, kind, sp))
        if not items:
            return
        for idx, _, _ in items:
            self.cars[idx].last_inc_call = now
        tm = self.tmap
        idx, kind, sp = items[0]
        c = self.cars[idx]
        loc = tm.where(sp) if (tm is not None and tm.ok) else ""
        LOC = (" " + loc) if loc else ""
        focus = any(i == self.focused for i, _, _ in items)
        top = min(self.cars[i].pos for i, _, _ in items) if race else 99
        prio = (75 if race else 55) + (20 if focus else 0) + (10 if top <= 3 else 0)
        A = c.short
        # several cars at once, or a neighbour also braked hard: contact
        others = [i for i, _, _ in items[1:]]
        if not others and kind != "stopped":
            for o in self.cars.values():
                if o.idx == idx or o.in_pit:
                    continue
                if abs(o.dist - c.dist) * L < 30 and now - o.hard_decel < 1.8:
                    others.append(o.idx)
                    break
        if len(others) >= 2:
            names = join_names([A] + [self.cars[i].short for i in others[:3]])
            t = self.pick("multi", [
                "Oh, there's chaos{LOC}! {N} all caught up in it!",
                "Big trouble{LOC}! {N} are all involved, that's a mess!",
                "Carnage{LOC}! {N}, cars everywhere!",
            ])
            self.say(t.format(LOC=LOC, N=names), prio + 10, 10, key="incident", now=now)
            self.react("multi", prio + 10, chance=1.0)
            self.yellow_note(now, loc)
            return
        if others:
            B = self.cars[others[0]].short
            t = self.pick("contact", [
                "Contact{LOC}! {A} and {B} have touched!",
                "Oh, they've made contact{LOC}, {A} and {B}! Both lose time there.",
                "{A} and {B} come together{LOC}! That's a big moment for both.",
                "Ooh, a coming together{LOC} between {A} and {B}!",
            ])
            self.say(t.format(LOC=LOC, A=A, B=B), prio + 5, 9, key="incident", now=now)
            self.react("contact", prio + 5, A=c.surname or c.name, B=self.cars[others[0]].surname or B)
            return
        special = ["out_lead"] if race and self.phase == "racing" and c.inc_pos == 0 and len(self.cars) > 1 else []
        if kind == "spin":
            t = self.pick("spin", [
                "{A} has spun{LOC}! Round goes the car!",
                "Oh, and {A} spins{LOC}! Facing the wrong way!",
                "A spin for {A}{LOC}! That's going to hurt.",
                "{A} loses it{LOC} and spins around!",
            ], special)
        elif kind == "stopped":
            t = self.pick("stopped", [
                "{A} has stopped{LOC}! That could be the end of {A}'s session.",
                "{A} is parked up{LOC}, not moving at all.",
                "Trouble for {A}, stationary{LOC}. The marshals will be looking at that.",
            ], special)
            self.yellow_note(now, loc)
        else:
            t = self.pick("moment", [
                "Oh! {A} goes off{LOC}! A big moment there!",
                "{A} has run wide{LOC} and lost a lot of speed!",
                "Big moment for {A}{LOC}! Off the track!",
                "{A} is in trouble{LOC}! Out of shape and losing time.",
                "Whoa, {A} gets it all wrong{LOC}!",
            ], special)
        if not race and kind != "stopped":
            t += self.pick("qinc", [" That lap is gone.", " That'll ruin the lap.", ""])
        self.say(t.format(A=A, LOC=LOC), prio, 8, key="incident", now=now)
        self.react("stopped" if kind == "stopped" else "off", prio, A=c.surname or c.name)

    def yellow_note(self, now, loc):
        if now - self.last_yellow > 60:
            self.last_yellow = now
            where = (" " + loc) if loc else ""
            self.say(self.alt("Yellow flags out{0}.").format(where), 40, 8, key="yellow", now=now)

    def call_rejoin(self, c, now, race):
        if not race or now - c.last_inc_call > 40:
            return
        lost = c.pos - c.inc_pos
        if lost >= 2:
            t = self.pick("rejoin_lost", [
                "{A} is going again, but that's cost {N} places. Down to {P}.",
                "{A} rejoins in {P}, {N} places lost there.",
            ])
            self.say(t.format(A=c.short, N=lost, P=ordinal(c.pos)), 50 + (20 if c.idx == self.focused else 0),
                     8, key=("rejoin", c.idx), now=now)
        elif c.idx == self.focused or c.pos <= 5:
            t = self.pick("rejoin_ok", [
                "{A} gets going again, still in {P}.",
                "{A} gathers it up and carries on, holding {P}.",
            ])
            self.say(t.format(A=c.short, P=ordinal(c.pos)), 40, 6, key=("rejoin", c.idx), now=now)

    # -- laps / finish ----------------------------------------------------------
    def check_laps(self, now, order):
        leader = self.cars[order[0]]
        if self.leader_lap is None:
            self.leader_lap = leader.lap
            return
        if leader.lap <= self.leader_lap:
            return
        self.leader_lap = leader.lap
        total = self.total_laps
        second = order[1] if len(order) > 1 else None
        gap = fmt_gap(self.gap_seconds(order[0], second)) if second is not None else ""
        A = leader.short
        if total and leader.lap >= total:
            self.phase = "finished"
            leader.finished = True
            self.finish_count = 1
            lead = self.gap_seconds(order[0], second) if second is not None else 99
            special = ["win_close"] if lead < 1.0 else []
            if leader.start_pos is not None and leader.start_pos >= 5:
                special.append("win_charge")
            if second is not None and lead > 12:
                special.append("win_easy")
            random.shuffle(special)
            t = self.pick("win", [
                    "{A} takes the chequered flag! Victory for {A}!",
                    "And {A} wins it! What a drive!",
                    "Chequered flag, and {A} is the winner!",
                    "{A} crosses the line to win the race! Brilliant stuff.",
            ], special)
            self.say(t.format(A=A), 100, 15, now=now)
            self.react("win", 100, A=leader.surname or leader.name, chance=1.0)
            return
        if total and total - leader.lap == 1 and self.library and self.library.options("final_lap", []):
            self.say(self.pick("final_lap", ["Final lap! {A} leads."]).format(A=A), 85, 15, key="lap", now=now)
            return
        if total and total - leader.lap == 1:
            t = self.alt("Final lap! {A} leads").format(A=A)
            if second is not None:
                t += ", {0} clear of {1}.".format(gap, self.nm(second))
            self.say(t, 85, 15, key="lap", now=now)
            return
        every = {1: 0, 2: 5, 3: 2}[self.cfg.detail]
        if every and leader.lap % every == 0 and len(order) > 2:
            self.order_rundown(order, self.alt("The order after lap {0}:").format(leader.lap), 26, 45, "order", now)
        interval = {1: 5, 2: 3, 3: 2}[self.cfg.chattiness]
        if total and leader.lap == total // 2 and total >= 6:
            self.say(self.alt("We're at half distance. {0} leads{1}.").format(
                A, (" by " + gap) if second is not None else ""), 40, 15, key="lap", now=now)
        elif total and total - leader.lap <= 5:
            self.say(self.alt("{0} laps to go. {1} leads.").format(total - leader.lap, A), 35, 12, key="lap", now=now)
        elif leader.lap % interval == 0 and second is not None:
            lapword = ("Lap {0} of {1}".format(leader.lap + 1, total) if total
                       else "Lap {0}".format(leader.lap + 1))
            self.say(self.alt("{0}. {1} leads {2} by {3}.").format(lapword, A, self.nm(second), gap),
                     30, 12, key="lap", now=now)

    def check_finishers(self, now, order):
        total = self.total_laps
        for idx in order:
            c = self.cars[idx]
            if c.finished or not total or c.lap < total:
                continue
            c.finished = True
            self.finish_count += 1
            n = self.finish_count
            if n == 2:
                self.say(self.alt("{0} crosses the line in second.").format(c.short), 90, 15, now=now)
            elif n == 3:
                self.say(self.alt("And {0} completes the podium in third.").format(c.short), 88, 15, now=now)
            elif idx == self.focused:
                self.say(self.alt("{0} takes the flag in {1}{2}.").format(c.short, ordinal(n - 1), self.places_note(c, n - 1)),
                         85, 30, now=now)
            elif self.cfg.detail >= 3:
                self.say(self.alt("{0} home in {1}{2}.").format(c.short, ordinal(n - 1), self.places_note(c, n - 1)),
                         60, 40, now=now)

    def places_note(self, c, pos):
        if c.start_pos is None:
            return ""
        d = c.start_pos - pos
        if d >= 2:
            return ", up {0} places from the start".format(NUMWORDS.get(d, str(d)))
        if d == 1:
            return ", one place better than the start"
        if d <= -2:
            return ", down {0} places on the grid".format(NUMWORDS.get(-d, str(-d)))
        return ""

    # -- fastest laps -----------------------------------------------------------
    def check_fastest(self, now, race):
        if not self.best_seeded:
            self.seed_bests()
            return
        best_car = None
        for c in self.cars.values():
            if c.best > 0 and (self.overall_best == 0 or c.best < self.overall_best):
                if best_car is None or c.best < best_car.best:
                    best_car = c
        if best_car is None:
            return
        first_time = self.overall_best == 0
        self.overall_best = best_car.best
        disp, spoken = fmt_laptime(best_car.best)
        A = best_car.short
        focus = best_car.idx == self.focused
        again, self.fl_idx = best_car.idx == self.fl_idx, best_car.idx
        if race:
            if first_time:
                return  # first completed lap from a standing start: not interesting
            t = self.pick("fl", [
                    "Fastest lap of the race for {A}, a {T}.",
                    "{A} sets the fastest lap, a {T}.",
                    "Quickest lap of the race now belongs to {A}, a {T}.",
                    "Look at the pace from {A}! New fastest lap, a {T}.",
            ], ["fl_again"] if again else [])
            prio = 45 + (20 if focus else 0)
        else:
            t = self.pick("qfl", [
                "{A} goes to the top of the times with a {T}!",
                "Provisional pole for {A}, a {T}.",
                "{A} is fastest now, {T}.",
            ])
            prio = 60 + (20 if focus else 0)
        self.say(t.format(A=A, T=disp), prio, 12, key="fl",
                 speech=t.format(A=A, T=spoken), now=now)

    # -- battles / closing ------------------------------------------------------
    def check_battles(self, now, order):
        if now - self.race_start_t < 30:
            return
        if now < self.calm_until:          # grid / formation / red flag
            self.pair_battle = {}
            return
        for i in range(len(order) - 1):
            a, b = order[i], order[i + 1]
            ca, cb = self.cars[a], self.cars[b]
            if ca.in_pit or cb.in_pit or ca.dist - cb.dist > 0.9:
                self.pair_battle.pop((a, b), None)
                continue
            g = self.gap_seconds(a, b)
            # closing trend sampled every 2s
            if not cb.gap_hist or now - cb.gap_hist[-1][0] >= 2.0:
                cb.gap_hist.append((now, g, a))
                cb.gap_hist = cb.gap_hist[-8:]
            key = (a, b)
            if g < 0.6:
                since = self.pair_battle.setdefault(key, now)
                if now - since > 6 and now - self.pair_called.get(key, -999) > (45 if self.cfg.detail >= 3 else 75):
                    self.pair_called[key] = now
                    special = ["battle_last"] if self.on_last_lap(a) and self.on_last_lap(b) else []
                    if i == 0:
                        special.append("battle_lead")
                    if (i + 2 < len(order) and not self.cars[order[i + 2]].in_pit and self.gap_seconds(b, order[i + 2]) < 0.8
                            and (i == 0 or self.gap_seconds(order[i - 1], a) > 1.0)):       # a is the first of three
                        special.append("battle_three")
                    t = self.pick("battle", [
                        "{B} is right on the gearbox of {A}{L} in the fight for {P}.",
                        "What a battle for {P}! {B} all over the back of {A}{L}.",
                        "{A} under real pressure now from {B}. The gap, {G}.",
                        "{B} looking for a way past {A}{L}, they're nose to tail.",
                        "{A} is going to have to watch the mirrors, {B} is right there.",
                        "This is a great scrap for {P}, {A} defending from {B}{L}.",
                    ], special)
                    prio = 35 + (30 if self.focused in key else 0) + (15 if i < 3 else 0)
                    loc = self.where(b)
                    self.say(t.format(A=ca.short, B=cb.short, P=ordinal(i), G=fmt_gap(g), L=(" " + loc) if loc else ""),
                             prio, 8, key=("battle", key), now=now)
                    self.react("battle", prio, A=ca.surname or ca.name, B=cb.surname or cb.name)
            else:
                self.pair_battle.pop(key, None)
                hist = [h for h in cb.gap_hist if h[2] == a]
                if len(hist) >= 6 and g < 2.5:
                    drop = hist[0][1] - g
                    if drop > 0.6 and now - self.pair_called.get(("close", key), -999) > 90:
                        self.pair_called[("close", key)] = now
                        t = self.pick("closing", [
                    "{B} is reeling in {A}, the gap down to {G}.",
                    "{B} closing fast on {A}, only {G} between them now.",
                    "Watch {B}, catching {A} hand over fist. It's {G} now.",
                        ])
                        prio = 25 + (30 if self.focused in key else 0) + (10 if i < 3 else 0)
                        self.say(t.format(A=ca.short, B=cb.short, G=fmt_gap(g)), prio, 8,
                                 key=("close", key), now=now)

    # -- filler -----------------------------------------------------------------
    def filler(self, now, order):
        self.say_who = "colour"
        try:
            self._filler(now, order)
        finally:
            self.say_who = "lead"

    # Seconds of silence (after the voice has finished) before the running
    # commentary picks something to talk about, per chattiness level.
    # At 3 the next line is prepared while the current one is still being spoken
    # (the voice reports "not busy" as soon as it starts a line), so the talk is
    # practically continuous, like a TV commentator.
    QUIET = {1: 32, 2: 10, 3: 0.2}

    def quiet_enough(self, now):
        if self.queue or self.voice.busy(now):
            return False
        gap = self.QUIET[self.cfg.chattiness]
        return now - self.last_spoken >= gap and now - self.last_filler >= gap

    # Least time between two calls of the same kind (seconds), so non-stop talk stays varied.
    OPT_COOLDOWN = {"champ": 75, "lead": 30, "closest": 40, "focus": 20, "leaderloc": 30, "speed": 120,
                    "laps": 60, "ontrack": 60, "classic": 12, "tfocus": 15}

    def run_fill(self, now, opts, *args):
        """Try the options (name, function, weight) in a weighted random order,
        avoiding the last one used, until one of them says something."""
        pool = [o for o in opts if (o[0] != self.last_filler_opt or o[0] == "driver")
                and now - self.opt_used.get(o[0], -999) >= self.OPT_COOLDOWN.get(o[0], 0)]
        n = len(self.queue)
        while pool:
            total = sum(o[2] for o in pool)
            r = random.random() * total
            for o in pool:
                r -= o[2]
                if r <= 0:
                    break
            pool.remove(o)
            o[1](now, *args)
            if len(self.queue) > n:
                self.last_filler_opt = o[0]
                self.opt_used[o[0]] = now
                return True
        return False

    def _filler(self, now, order):
        if not self.quiet_enough(now):
            return
        self.last_filler = now
        if self.engineer and self.engineer.chat(now, order):
            return              # the race engineer took this quiet moment
        if self.library and not self.live_turn() and random.random() < 0.8:
            self.small_talk(now)
            return
        opts = [("field", self.fill_field, 4), ("pair", self.fill_pair, 3),
                ("laptime", self.fill_laptime, 3), ("trend", self.fill_trend, 3),
                ("leaderloc", self.fill_leader_loc, 1.5)]
        if self.library:
            opts.append(("driver", lambda t, o: self.small_talk(t), 7))
        if len(order) > 1:
            opts.append(("lead", self.fill_lead, 1.5))
            opts.append(("closest", self.fill_closest, 1))
        if self.focused in self.cars:
            opts.append(("focus", self.fill_focus, 1.5))
        if self.top_speed[1] in self.cars and self.top_speed[0] > 100:
            opts.append(("speed", self.fill_speed, 0.4))
        if self.total_laps:
            opts.append(("laps", self.fill_laps, 0.5))
        if self.story and self.story.season:
            opts.append(("champ", lambda t, o: self.tell("fill", t, o), 2.5))
        if not self.run_fill(now, opts, order):
            self.small_talk(now)

    def fill_field(self, now, order):
        """Talk about a car nobody has mentioned for a while, anywhere in the field."""
        cands = [idx for idx in order[1:] if not self.cars[idx].in_pit and idx != self.focused]
        if not cands:
            return
        idx = min(cands, key=lambda i: self.cars[i].mentioned)
        if now - self.cars[idx].mentioned < 30:
            return
        c = self.cars[idx]
        p = order.index(idx)
        ahead = order[p - 1]
        g = self.gap_seconds(ahead, idx)
        loc = self.where(idx)
        L = (" " + loc) if loc else ""
        if g > 30:
            t = self.pick("ff_far", ["{N} running {P} at the moment{L}.",
                                     "Further down, {N} is {P}{L}."])
        else:
            t = self.pick("ff", [
                "{N} running {P}, {G} behind {A}.",
                "Let's check on {N}, in {P} at the moment, {G} off {A}.",
                "{N} holding {P}{L}, {G} back from {A}.",
                "{N} up to {P} so far, chasing {A}, {G} the gap.",
                "There's {N}{L}, {P}, and {G} adrift of {A}.",
            ])
        self.say(t.format(N=c.short, P=ordinal(p), G=fmt_gap(g), A=self.nm(ahead), L=L), 9, 5, now=now)
        c.mentioned = now

    def fill_pair(self, now, order):
        """A close fight somewhere behind the front runners."""
        pairs = []
        for i in range(2, len(order) - 1):
            a, b = order[i], order[i + 1]
            if self.cars[a].in_pit or self.cars[b].in_pit:
                continue
            g = self.gap_seconds(a, b)
            if g < 1.5 and now - self.pair_called.get(("fp", a, b), -999) > 60:
                pairs.append((g, i, a, b))
        if not pairs:
            return
        g, i, a, b = random.choice(pairs)
        self.pair_called[("fp", a, b)] = now
        loc = self.where(b)
        L = (" " + loc) if loc else ""
        t = self.pick("fp", [
            "Down in {P}, {B} is right with {A}{L}, {G} between them.",
            "Further back, a good fight for {P}: {A}, with {B} just {G} behind.",
            "Keep an eye on {B}, all over {A} in the fight for {P}.",
            "{A} and {B} nose to tail{L}, that's the battle for {P}.",
        ])
        self.say(t.format(A=self.nm(a), B=self.nm(b), P=ordinal(i), G=fmt_gap(g), L=L), 11, 5, now=now)
        self.cars[a].mentioned = self.cars[b].mentioned = now

    def fill_laptime(self, now, order):
        """The lap time a car has just done."""
        cands = []
        for t0, idx in self.recent_laps:
            c = self.cars.get(idx)
            if c is None or now - t0 > 30 or now - t0 < 1.2 or c.last <= 0 or c.in_pit:
                continue
            if self.lap_called.get(idx) == c.lap:
                continue
            cands.append(idx)
        if not cands:
            return
        idx = random.choice(cands[-6:])
        c = self.cars[idx]
        self.lap_called[idx] = c.lap
        p = order.index(idx) if idx in order else c.pos
        extra = ""
        if c.last == c.best:
            extra = self.pick("flt_pb", [" A personal best.", " That's the best lap so far for {N}."])
        elif c.best > 0 and c.last - c.best < 3000:
            extra = self.alt(" {D} off the best.").format(D=fmt_gap((c.last - c.best) / 1000.0, fine=True))
        t = self.pick("flt", [
            "{N}, a {T} on that last lap, running {P}.",
            "A {T} for {N} there, in {P}.",
            "{N} crosses the line, a {T}, still {P}.",
        ])
        self.say_t(t + extra.replace("{N}", c.short), c.last, 10, 6, now=now, N=c.short, P=ordinal(p))
        c.mentioned = now

    def fill_trend(self, now, order):
        """Who is catching whom, who is pulling away."""
        opts = []
        for i in range(len(order) - 1):
            a, b = order[i], order[i + 1]
            cb = self.cars[b]
            hist = [h for h in cb.gap_hist if h[2] == a and now - h[0] >= 9]
            if not hist or cb.in_pit or self.cars[a].in_pit:
                continue
            g = self.gap_seconds(a, b)
            d = hist[0][1] - g          # > 0: closing
            if g < 6 and abs(d) >= 0.3 and now - self.pair_called.get(("tr", a, b), -999) > 50:
                opts.append((abs(d) + (1 if self.focused in (a, b) else 0), i, a, b, g, d))
        if not opts:
            return
        opts.sort(reverse=True)
        _, i, a, b, g, d = opts[0] if random.random() < 0.6 else random.choice(opts)
        self.pair_called[("tr", a, b)] = now
        if d > 0:
            t = self.pick("trc", [
                "{B} chipping away at {A}, {D} quicker over the last few corners. The gap, {G}.",
                "{B} is the faster car right now, {G} behind {A} and closing.",
                "{A} has {B} coming, the gap down to {G}.",
            ])
        else:
            t = self.pick("trp", [
                "{A} edging away from {B}, the gap out to {G}.",
                "{B} losing touch with {A} a little, it's {G} now.",
                "{A} has found some pace, {G} clear of {B} now.",
            ])
        self.say(t.format(A=self.nm(a), B=self.nm(b), D=fmt_gap(abs(d)), G=fmt_gap(g), P=ordinal(i)),
                 12 + (10 if self.focused in (a, b) else 0), 5, now=now)
        self.cars[a].mentioned = self.cars[b].mentioned = now

    def fill_leader_loc(self, now, order):
        if len(order) < 2:
            return
        loc = self.where(order[0])
        if not loc:
            return
        g = self.gap_seconds(order[0], order[1])
        t = self.pick("fll", [
            "{A} leads {L}, {G} in hand over {B}.",
            "Here's the leader, {A}, {L}, with {B} {G} back.",
            "{A} still out front {L}, {B} following, {G} behind.",
        ])
        self.say(t.format(A=self.nm(order[0]), B=self.nm(order[1]), G=fmt_gap(g), L=loc), 9, 5, now=now)

    def fill_lead(self, now, order):
        g = self.gap_seconds(order[0], order[1])
        if g > 60:
            return
        t = self.pick("fl_lead", [
            "{A} still leads, {G} ahead of {B}.",
            "At the front it's {A}, with {B} {G} behind.",
            "The gap at the front between {A} and {B} is {G}.",
        ])
        self.say(t.format(A=self.nm(order[0]), B=self.nm(order[1]), G=fmt_gap(g)), 10, 5, now=now)

    def fill_closest(self, now, order):
        best = None
        for i in range(len(order) - 1):
            a, b = order[i], order[i + 1]
            if self.cars[a].in_pit or self.cars[b].in_pit:
                continue
            g = self.gap_seconds(a, b)
            if best is None or g < best[0]:
                best = (g, i, a, b)
        if best and best[0] < 3:
            g, i, a, b = best
            self.say(self.alt("Closest fight on track right now is for {0}: {1} and {2}, separated by {3}.").format(
                ordinal(i), self.nm(a), self.nm(b), fmt_gap(g)), 10, 5, now=now)

    def fill_focus(self, now, order):
        f = self.focused
        if f not in order:
            return
        p = order.index(f)
        F = self.nm(f)
        if p == 0 and len(order) > 1:
            g = self.gap_seconds(f, order[1])
            self.say(self.alt("{0} out in front, {1} clear of {2}.").format(F, fmt_gap(g), self.nm(order[1])), 12, 5, now=now)
        elif p > 0:
            ahead = order[p - 1]
            g = self.gap_seconds(ahead, f)
            if g > 60:
                self.say(self.alt("{0} currently running in {1}.").format(F, ordinal(p)), 12, 5, now=now)
            else:
                t = self.pick("fl_focus", [
                    "{F} running in {P}, {G} behind {A}.",
                    "{F} is in {P}, chasing {A}. The gap, {G}.",
                ])
                self.say(t.format(F=F, P=ordinal(p), G=fmt_gap(g), A=self.nm(ahead)), 12, 5, now=now)

    def fill_speed(self, now, order):
        v, idx = self.top_speed
        self.say(self.alt("Top speed of the race so far belongs to {0}, {1} kilometres per hour.").format(
            self.nm(idx), int(v)), 8, 5, now=now)

    def fill_laps(self, now, order):
        left = self.total_laps - self.cars[order[0]].lap
        if left > 1:
            self.say(self.alt("{0} laps remaining here at {1}.").format(left, self.track_name), 8, 5, now=now)

    # =========================================================================
    # PRACTICE / QUALIFYING
    # =========================================================================
    def say_t(self, template, ms, prio, ttl, key=None, now=None, **kw):
        """say() a template containing {T} (lap time): display and spoken forms."""
        disp, spoken = fmt_laptime(ms)
        kw_d = dict(kw); kw_d["T"] = disp
        kw_s = dict(kw); kw_s["T"] = spoken
        self.say(template.format(**kw_d), prio, ttl, key=key,
                 speech=template.format(**kw_s), now=now)

    def timed_ranking(self):
        timed = [c for c in self.cars.values() if c.best > 0]
        timed.sort(key=lambda c: c.best)
        return timed

    def timed_session_logic(self, now, order):
        quali = self.session == SESSION_QUALIFY
        self.top_word = "pole" if quali else "the top time"
        if not self.intro_done:
            self.intro_done = True
            self.race_start_t = now
            self.session_len = self.time_left
            kind = "qualifying" if quali else "practice"
            mins = int(round(self.time_left / 60.0)) if self.time_left > 0 else 0
            length = " {0} minutes on the clock, and".format(mins) if mins > 0 else ""
            slow = self.voice.loading(now)
            if self.clip("quali" if quali else "practice", now):
                t = self.pick("qintro2", [
                    "This is {K} here at {TR}, with {N} cars ready to go.",
                    "{N} drivers here at {TR} for {K}, all of them after {TOP}.",
                ])
            else:
                t = self.pick("qintro", [
                    "Welcome to {K} here at {TR}.{L} {N} cars ready to go.",
                    "Hello and welcome to {TR}, it's {K}.{L} {N} drivers fighting for {TOP}.",
                ])
            self.say(t.format(K=kind, TR=self.track_name, L=length, N=len(order),
                              TOP=self.top_word), 60, 120 if slow else 20, now=now)
            self.find_season()
            self.tell("timed_intro", now, kind, 120 if slow else 30)
            for c in self.cars.values():
                c.seen_lap = c.lap
                c.seen_best = c.best
            ranking = self.timed_ranking()
            self.pole_idx = ranking[0].idx if ranking else None
            return
        self.clip_wait(now, "waitq")
        self.check_time_left(now)
        self.check_pit_traffic(now)
        self.check_incidents(now, False)
        self.check_timed_laps(now)
        self.timed_filler(now)
        self.check_timesheet(now)

    def check_time_left(self, now):
        tl = self.time_left
        if tl < 0 or self.session_len <= 0:
            return
        marks = [(600, "Ten minutes to go in this session."),
                 (300, "Five minutes remaining, time to get a lap in!"),
                 (120, "Two minutes left! Anyone not on track now is running out of time."),
                 (60, "Final minute of the session."),
                 (0, "The chequered flag is out! Anyone already on a lap can still improve.")]
        for mark, text in marks:
            if tl <= mark and mark not in self.time_calls and self.session_len > mark + 30:
                self.time_calls.add(mark)
                if tl > mark - 20:                       # don't announce stale marks
                    self.say(self.alt(text), 55 if mark <= 120 else 35, 10, key="time", now=now)

    def check_pit_traffic(self, now):
        for c in self.cars.values():
            if c.pit_changed != now or now - self.race_start_t < 3:
                continue
            focus = c.idx == self.focused
            if c.in_pit:
                if focus:
                    self.say(self.pick("qin", [
                        "{F} heads back to the pits.",
                        "{F} is coming in.",
                    ]).format(F=c.short), 35, 8, key=("pit", c.idx), now=now)
                continue
            # left the pit lane
            c.out_at = now
            if focus:
                self.say(self.pick("qout_f", [
                    "And {F} is out on track now.",
                    "Here comes {F}, out of the pit lane.",
                    "{F} heads out to join the action.",
                ]).format(F=c.short), 45, 10, key=("pit", c.idx), now=now)
            elif self.out_calls == 0:
                self.out_calls += 1
                self.last_out_call = now
                self.say(self.pick("qout_first", [
                    "And the cars are starting to filter out onto the circuit.",
                    "The pit lane is open, and the cars are making their way out.",
                ]), 40, 10, key="outs", now=now)
            elif now - self.last_out_call > 60:
                ranking = self.timed_ranking()
                pos = [x.idx for x in ranking].index(c.idx) if c.best > 0 else -1
                if 0 <= pos < 3:
                    self.last_out_call = now
                    self.say(self.alt("{0}, currently {1}, is heading back out for another go.").format(
                        c.short, ordinal(pos)), 25, 10, key=("pit", c.idx), now=now)

    def check_timed_laps(self, now):
        for c in self.cars.values():
            if c.lap > c.seen_lap and c.lap_seen_at is None:
                c.lap_seen_at = now                      # wait a moment for lap times to update
            if c.lap_seen_at is None or now - c.lap_seen_at < 0.6:
                continue
            c.lap_seen_at = None
            c.seen_lap = c.lap
            improved = c.best > 0 and (c.seen_best == 0 or c.best < c.seen_best)
            had_time = c.seen_best > 0
            old_best = c.seen_best
            c.seen_best = c.best
            c.laps_done_session += 1
            if improved:
                self.on_improvement(c, had_time, now, old_best)
            elif c.idx == self.focused and c.last > 0 and old_best > 0 and not c.in_pit:
                down = (c.last - old_best) / 1000.0
                if 0 < down < 2.5:
                    t = self.pick("noimp", [
                        "No improvement for {F} that time, a {T}, {G} down.",
                        "{F} can't find any more time on that one. A {T}, {G} off the best.",
                        "Not quite there for {F}, {G} slower than before.",
                    ])
                    self.say_t(t, c.last, 45, 8, key=("lap", c.idx), now=now,
                               F=c.short, G=fmt_gap(down, fine=True))
            # push lap after an out-lap for the focused car
            if c.idx == self.focused and not c.in_pit and c.out_at and now - c.out_at < 400 \
                    and c.laps_done_session >= 1 and not c.push_called:
                c.push_called = True
                self.say(self.pick("push", [
                    "{F} is on a push lap now. Let's see what's there.",
                    "Here we go, {F} starting a flying lap.",
                ]).format(F=c.short), 30, 6, key=("push", c.idx), now=now)
            if c.in_pit:
                c.push_called = False

    def on_improvement(self, c, had_time, now, old_best=0):
        ranking = self.timed_ranking()
        idxs = [x.idx for x in ranking]
        pos = idxs.index(c.idx)
        focus = c.idx == self.focused
        A = c.short
        if pos == 0:
            prev_pole = self.pole_idx
            self.pole_idx = c.idx
            if len(ranking) == 1:
                t = self.pick("bench", [
                    "{A} sets the first benchmark, a {T}.",
                    "First time on the board goes to {A}, a {T}.",
                ])
                self.say_t(t, c.best, 55, 10, key="pole", now=now, A=A)
            elif prev_pole == c.idx:
                g = fmt_gap((ranking[1].best - c.best) / 1000.0, fine=True)
                t = self.pick("pole_self", [
                    "{A} goes even quicker! A {T}, and {G} clear now.",
                    "{A} improves at the top, a {T}.",
                ])
                self.say_t(t, c.best, 60 + (20 if focus else 0), 10, key="pole", now=now, A=A, G=g)
            else:
                second = ranking[1]
                g = fmt_gap((second.best - c.best) / 1000.0, fine=True)
                t = self.pick("pole_new", [
                    "Oh, {A} goes fastest! A {T}, {G} quicker than {B}.",
                    "And that's a new {TOP}! {A}, a {T}, beating {B} by {G}.",
                    "Brilliant lap from {A}, straight to the top. {G} faster than {B}.",
                ])
                self.say_t(t, c.best, 75 + (15 if focus else 0), 12, key="pole", now=now,
                           A=A, B=second.short, G=g, TOP=self.top_word)
                self.react("pole", 75, A=c.surname or c.name, B=second.surname or second.name)
            return
        old_pos = len([x for x in ranking if x.idx != c.idx and old_best > 0 and x.best < old_best])
        g = fmt_gap((c.best - ranking[0].best) / 1000.0, fine=True)
        if focus and had_time and old_pos == pos:
            t = self.pick("imp_same", [
                "Better from {A}, a {T}, but it's still {P}.",
                "{A} improves to a {T}, though that's not enough to move up from {P}.",
            ])
            self.say_t(t, c.best, 55, 10, key=("lap", c.idx), now=now, A=A, P=ordinal(pos))
            return
        if focus:
            t = self.pick("imp_f", [
                "{A} improves! That's good enough for {P}, {G} off {TOP}.",
                "Better from {A}, a {T}, up to {P}.",
                "{A} finds some time! A {T}, and that's {P}, {G} behind {B}.",
            ]) if had_time else self.pick("first_f", [
                "{A} is on the board with a {T}, {P} for now.",
                "First timed lap for {A}, a {T}. That's {P}, {G} off the top.",
            ])
            self.say_t(t, c.best, 70, 10, key=("lap", c.idx), now=now, A=A, P=ordinal(pos), G=g,
                       B=ranking[0].short, TOP=self.top_word)
        elif pos <= 4:
            t = self.pick("imp_top", [
                "{A} goes {P}, {G} off the pace.",
                "Into {P} goes {A}, a {T}.",
                "{A} slots into {P}, {G} down on {B}.",
            ])
            self.say_t(t, c.best, 40 if pos > 2 else 50, 8, key=("lap", c.idx), now=now,
                       A=A, P=ordinal(pos), G=g, B=ranking[0].short)
        elif self.cfg.detail >= 3:
            t = self.pick("imp_rest", [
                "{A} improves, up to {P}.",
                "Better from {A}, that's {P} now, {G} off the top.",
                "{A} finds time and moves into {P}.",
            ]) if had_time else self.pick("first_rest", [
                "{A} sets a first time, {P} for now.",
                "{A} on the board in {P}, {G} off the pace.",
            ])
            self.say_t(t, c.best, 28, 12, key=("lap", c.idx), now=now,
                       A=A, P=ordinal(pos), G=g)

    def check_timesheet(self, now):
        ranking = self.timed_ranking()
        if len(ranking) < 3:
            return
        idxs = [c.idx for c in ranking]
        word = "Provisional pole:" if self.session == SESSION_QUALIFY else self.alt("On the timesheet,")
        # final classification once the flag is out and things settle
        if self.time_left == 0 and self.session_len > 0:
            if self.final_done:
                return
            if self.flag_at is None:
                self.flag_at = now
            elif now - self.flag_at > 75:
                self.final_done = True
                opener = (self.alt("That's the end of qualifying! Pole position goes to") if self.session == SESSION_QUALIFY
                          else self.alt("That's the end of the session. Fastest of all,"))
                self.say("{0} {1}, with a {2}.".format(opener, ranking[0].short, fmt_laptime(ranking[0].best)[0]),
                         90, 60, key="final", speech="{0} {1}, with a {2}.".format(
                             opener, ranking[0].short, fmt_laptime(ranking[0].best)[1]), now=now)
                self.order_rundown(idxs, self.alt("The final order:"), 70, 90, "final_order", now)
            return
        if self.cfg.detail >= 3 and now - self.last_rundown > 150 and now - self.race_start_t > 120:
            self.last_rundown = now
            self.order_rundown(idxs, word, 18, 45, "sheet", now)

    def timed_filler(self, now):
        self.say_who = "colour"
        try:
            self._timed_filler(now)
        finally:
            self.say_who = "lead"

    def _timed_filler(self, now):
        if not self.quiet_enough(now):
            return
        self.last_filler = now
        if self.engineer and self.engineer.chat(now, self.order()):
            return              # the race engineer took this quiet moment
        if self.library and not self.live_turn() and random.random() < 0.8:
            self.small_talk(now)
            return
        opts = [("flying", self.tf_flying, 5), ("sheet", self.tf_sheet, 3),
                ("tlap", self.tf_lap, 2.5), ("ontrack", self.tf_ontrack, 0.3),
                ("classic", self.tf_classic, 3)]
        if self.library:
            opts.append(("driver", self.small_talk, 7))
        if self.focused in self.cars:
            opts.append(("tfocus", self.tf_focus_live, 2.5))
        if len(self.timed_ranking()) < 3:
            # early on, before the times come in: who is out there, and the circuit
            opts += [("outlap", self.tf_outlap, 4), ("track", self.tf_track, 0.4)]
        if not self.run_fill(now, opts):
            self.small_talk(now)

    def tf_outlap(self, now):
        """A car out on track without a lap time yet: where it is."""
        cands = [c for c in self.cars.values() if not c.in_pit and c.speed > 30 and now - c.mentioned > 25]
        if not cands:
            return
        c = min(cands, key=lambda x: x.mentioned)
        loc = self.where(c.idx)
        L = (" " + loc) if loc else ""
        if c.best > 0:
            t = self.pick("outl_b", ["{N} back out there{L}, looking to improve on a {T}.",
                                     "{N}{L}, the time to beat for now a {T}."])
            self.say_t(t, c.best, 9, 6, now=now, N=c.short, L=L)
        elif c.laps_done_session >= 1 or c.push_called:
            t = self.pick("outl_f", ["{N} on a first flying lap{L}, no time on the board yet.",
                                     "{N}{L}, pushing now, looking for a first banker lap."])
            self.say(t.format(N=c.short, L=L), 10, 6, now=now)
        else:
            t = self.pick("outl", [
                "{N} out on track{L}, building tyre temperature.",
                "There's {N}{L}, on the out lap, getting everything up to temperature.",
                "{N}{L}, warming up for a first proper run.",
                "Here's {N}{L}, no time on the board yet, this lap is all about preparation.",
            ])
            self.say(t.format(N=c.short, L=L), 9, 6, now=now)
        c.mentioned = now

    def tf_track(self, now):
        """A word about the circuit (a couple of times per session at most)."""
        tm = self.tmap
        if tm is None or not tm.ok or now - self.pair_called.get("trackinfo", -999) < 240:
            return
        self.pair_called["trackinfo"] = now
        km = (tm.length or self.track_len) / 1000.0
        names = [c.name for c in tm.corners if c.name and not c.name.lower().startswith("turn")]
        bits = []
        if km > 0.5:
            bits.append("{0:.1f} kilometres a lap here at {1}".format(km, self.track_name))
        if len(tm.corners) >= 3:
            bits.append("{0} corners to get right".format(len(tm.corners)))
        if not bits:
            return
        t = "{0}.".format(", and ".join(bits))
        if names:
            key = random.choice(names)
            t += " " + random.choice([self.alt("{0} is the one where you can make or lose a lap."),
                                      self.alt("Watch {0}, plenty of time to be found there."),
                                      self.alt("Get {0} right and the lap time comes.")]).format(key)
        self.say(t[:1].upper() + t[1:], 8, 8, now=now)

    def tf_flying(self, now, focus_only=False):
        """Live delta of a car on a flying lap against its best."""
        ranking = self.timed_ranking()
        top = [c.idx for c in ranking[:5]]
        cands = []
        for c in self.cars.values():
            if focus_only and c.idx != self.focused:
                continue
            d = self.live_delta(c, now)
            if d is None or now - self.pair_called.get(("fly", c.idx), -999) < 25:
                continue
            w = abs(d) + (2 if c.idx == self.focused else 0) + (1 if c.idx in top else 0)
            cands.append((w, c, d))
        if not cands:
            return
        cands.sort(key=lambda x: -x[0])
        _, c, d = cands[0] if random.random() < 0.7 else random.choice(cands)
        self.pair_called[("fly", c.idx)] = now
        loc = self.where(c.idx)
        L = (" " + loc) if loc else ""
        D = fmt_gap(abs(d), fine=True)
        if d < -0.05:
            t = self.pick("fly_up", [
                "{N} on a flying lap, and {D} up on the best{L}! This could be quick.",
                "Looking good for {N}, {D} up{L}, keep it together...",
                "{N} is finding time, {D} up{L}.",
            ])
            prio = 22
        elif d > 0.05:
            t = self.pick("fly_dn", [
                "{N} {D} down{L}, not the best lap so far.",
                "{N} losing a little{L}, {D} off the pace of the best.",
                "{D} down for {N}{L}, that lap might not count for much.",
            ])
            prio = 14
        else:
            t = self.pick("fly_eq", [
                "{N} right on the pace of the best{L}, a matter of hundredths.",
                "Nothing in it for {N}{L}, level with the best lap.",
            ])
            prio = 18
        if c.idx == self.focused:
            prio += 15
        self.say(t.format(N=c.short, D=D, L=L), prio, 4, key=("fly", c.idx), now=now)
        c.mentioned = now

    def tf_focus_live(self, now):
        self.tf_flying(now, focus_only=True)

    def tf_sheet(self, now):
        """Someone on the timesheet nobody has mentioned for a while."""
        ranking = self.timed_ranking()
        if len(ranking) < 2:
            return
        cands = [c for c in ranking[1:] if now - c.mentioned > 50]
        if not cands:
            return
        c = min(cands, key=lambda x: x.mentioned)
        p = [x.idx for x in ranking].index(c.idx)
        g = (c.best - ranking[0].best) / 1000.0
        t = self.pick("sheet", [
            "{N} is {P} on the timesheet, a {T}, {G} off {TOP}.",
            "{N} sits {P} for now with a {T}.",
            "Down in {P}, {N}, a {T}, {G} away from {A}.",
        ])
        self.say_t(t, c.best, 9, 6, now=now, N=c.short, P=ordinal(p), G=fmt_gap(g, fine=True),
                   TOP=self.top_word, A=ranking[0].short)
        c.mentioned = now

    def tf_lap(self, now):
        """A lap just completed that did not improve (improvements are called elsewhere)."""
        cands = []
        for t0, idx in self.recent_laps:
            c = self.cars.get(idx)
            if c is None or now - t0 > 25 or now - t0 < 1.5 or c.last <= 0 or c.best <= 0:
                continue
            if self.lap_called.get(idx) == c.lap or c.last == c.best:
                continue
            if c.last - c.best > 4000:
                continue                # an out-lap or a slow lap: not worth a call
            cands.append(idx)
        if not cands:
            return
        c = self.cars[random.choice(cands[-6:])]
        self.lap_called[c.idx] = c.lap
        t = self.pick("tlap", [
            "{N} with a {T}, {G} away from a personal best.",
            "A {T} for {N}, no improvement, {G} down.",
            "{N} completes the lap, a {T}. Not quite there, {G} slower.",
        ])
        self.say_t(t, c.last, 10, 6, now=now, N=c.short, G=fmt_gap((c.last - c.best) / 1000.0, fine=True))
        c.mentioned = now

    def tf_ontrack(self, now):
        on = [c for c in self.cars.values() if not c.in_pit]
        box = len(self.cars) - len(on)
        if not on or now - self.pair_called.get("ontrack", -999) < 90:
            return
        self.pair_called["ontrack"] = now
        if box == 0:
            t = self.alt("Everyone is out on track now, all {0} cars.").format(len(on))
        elif len(on) == 1:
            t = self.alt("Just one car out on track at the moment, {0}.").format(on[0].short)
        else:
            t = random.choice([
                self.alt("{0} cars out on track right now, {1} still in the pits."),
                self.alt("Busy out there, {0} cars circulating, {1} sitting in the garage."),
            ]).format(len(on), box)
        self.say(t, 8, 6, now=now)

    def tf_classic(self, now):
        ranking = self.timed_ranking()
        opts = []
        if len(ranking) >= 3:
            opts.append("top3")
            opts.append("spread")
        if self.focused in self.cars:
            opts += ["focus", "focus"]
        if self.time_left > 90 and now - self.pair_called.get("clock", -999) > 80 and \
                all(abs(self.time_left - m) > 45 for m in (600, 300, 120, 60)):
            opts.append("time")
        notime = len([c for c in self.cars.values() if c.best <= 0])
        if notime >= 2 and ranking:
            opts.append("notime")
        if not opts:
            return
        if len(set(opts)) > 1 and self.last_classic_opt in opts:
            opts = [x for x in opts if x != self.last_classic_opt]
        o = random.choice(opts)
        self.last_classic_opt = o
        if o == "top3":
            a, b, c = ranking[0], ranking[1], ranking[2]
            t = self.pick("f_top3", [
                "As it stands, {A} holds {TOP} with a {T}, ahead of {B} and {C}.",
                "{A} still on top, a {T}. {B} second, {C} third.",
            ])
            self.say_t(t, a.best, 12, 6, now=now, A=a.short, B=b.short, C=c.short, TOP=self.top_word)
        elif o == "spread":
            g = (ranking[2].best - ranking[0].best) / 1000.0
            self.say(self.alt("Just {0} covering the top three, it's very tight.").format(fmt_gap(g, fine=True))
                     if g < 0.5 else self.alt("{0} between first and third, {1} has a decent margin.").format(
                         fmt_gap(g), ranking[0].short), 10, 6, now=now)
        elif o == "focus":
            f = self.cars[self.focused]
            idxs = [x.idx for x in ranking]
            if f.best <= 0:
                if now - self.pair_called.get("notime_f", -999) < 60:
                    return
                self.pair_called["notime_f"] = now
                self.say(self.alt("{0} still to set a time.").format(f.short), 12, 6, now=now)
            elif idxs and idxs[0] == f.idx:
                self.say(self.alt("{0} sitting on {1} at the moment.").format(f.short, self.top_word), 12, 6, now=now)
            else:
                p = idxs.index(f.idx)
                g = fmt_gap((f.best - ranking[0].best) / 1000.0, fine=True)
                self.say(self.pick("f_focus", [
                    "{F} is {P} for now, {G} off {TOP}.",
                    "{F} currently {P}. {G} the gap to {A}.",
                ]).format(F=f.short, P=ordinal(p), G=g, TOP=self.top_word, A=ranking[0].short),
                    12, 6, now=now)
        elif o == "time":
            self.pair_called["clock"] = now
            m = int(self.time_left // 60)
            self.say(self.alt("{0} minutes left on the clock.").format(m) if m > 1 else self.alt("About a minute to go."),
                     8, 6, now=now)
        elif o == "notime":
            self.say(self.alt("{0} drivers still without a lap time.").format(notime), 8, 6, now=now)


# ---------------------------------------------------------------------------
# AC app glue
# ---------------------------------------------------------------------------
appWindow = None
labels = []
btn_voice = None
btn_radio = None
btn_live = None
btn_ear = None
btn_chat = None
cfg = None
voice = None
brain = None


def refresh_labels():
    if not labels or brain is None:
        return
    lines = [h[1] for h in brain.history[-len(labels):]]
    lines = [""] * (len(labels) - len(lines)) + lines
    for i, l in enumerate(labels):
        ac.setText(l, lines[i])
        a = 0.45 + 0.55 * (i + 1) / len(labels)
        ac.setFontColor(l, 1, 1, 1, a)


def on_toggle_voice(*args):
    if voice.proc:
        voice.stop()
        brain.names.stop()
        ac.setText(btn_voice, "Voice: OFF")
    else:
        voice.start()
        ac.setText(btn_voice, "Voice: ON" if voice.proc else "Voice: ERR")


def on_live(*args):
    """Live voice on or off. Off: only recordings, the graphics card is left alone. Remembered."""
    cfg.recordings_only = not cfg.recordings_only
    cfg.save("voice", "recordings_only", 1 if cfg.recordings_only else 0)
    ac.setText(btn_live, "Live: OFF" if cfg.recordings_only else "Live: ON")
    brain.names.stop()
    if voice.proc:
        voice.stop()
        voice.start()


def on_radio(*args):
    """Race engineer on team radio: cuts in / talks over the commentator (both remembered) / off."""
    if not cfg.engineer:
        cfg.engineer, cfg.engineer_over = True, False
    elif not cfg.engineer_over and cfg.engine == "qwen":
        cfg.engineer_over = True
    else:
        cfg.engineer = False
    if cfg.engineer:
        cfg.save("engineer", "talk_over", 1 if cfg.engineer_over else 0)
    if not cfg.engineer and brain:
        brain.queue = [l for l in brain.queue if l.who != "engineer"]
    ac.setText(btn_radio, radio_label())


def on_ear(*args):
    """Where the race engineer is heard: both ears, left or right. Remembered. (The commentators: always both.)"""
    cfg.engineer_ear = EARS[(EARS.index(cfg.engineer_ear) + 1) % len(EARS)]
    cfg.save("engineer", "ear", cfg.engineer_ear)
    ac.setText(btn_ear, ear_label())


def ear_label():
    return "Engineer ear: " + cfg.engineer_ear.upper()


def radio_label():
    return "Radio: OFF" if not cfg.engineer else "Radio: OVER" if cfg.engineer_over else "Radio: CUT"


def on_chat(*args):
    cfg.chattiness = cfg.chattiness % 3 + 1
    ac.setText(btn_chat, "Chatty: {0}".format(cfg.chattiness))


def acMain(ac_version):
    global appWindow, labels, btn_voice, btn_chat, btn_radio, btn_live, btn_ear, cfg, voice, brain
    _game_thread[0] = threading.get_ident()
    enable_crash_trace()
    cfg = Config()
    voice = Voice(cfg)
    brain = Commentator(cfg, voice, on_line=lambda t: refresh_labels())

    appWindow = ac.newApp(APP_NAME)
    n = cfg.max_window_lines
    ac.setSize(appWindow, 575, 62 + n * 22)
    row = 36 + n * 22                 # all buttons at the bottom: the top belongs to the window's title
    ac.drawBorder(appWindow, 0)
    ac.setBackgroundOpacity(appWindow, 0.55)
    labels = []
    for i in range(n):
        l = ac.addLabel(appWindow, "")
        ac.setPosition(l, 10, 30 + i * 22)
        ac.setFontSize(l, 15)
        labels.append(l)
    btn_voice = ac.addButton(appWindow, "Voice: ON" if voice.proc else "Voice: OFF")
    ac.setPosition(btn_voice, 10, row)
    ac.setSize(btn_voice, 90, 20)
    ac.addOnClickedListener(btn_voice, on_toggle_voice)
    if brain.library:
        btn_live = ac.addButton(appWindow, "Live: OFF" if cfg.recordings_only else "Live: ON")
        ac.setPosition(btn_live, 105, row)
        ac.setSize(btn_live, 90, 20)
        ac.addOnClickedListener(btn_live, on_live)
    btn_radio = ac.addButton(appWindow, radio_label())
    ac.setPosition(btn_radio, 200, row)
    ac.setSize(btn_radio, 100, 20)
    ac.addOnClickedListener(btn_radio, on_radio)
    if cfg.engine == "qwen":
        btn_ear = ac.addButton(appWindow, ear_label())
        ac.setPosition(btn_ear, 305, row)
        ac.setSize(btn_ear, 170, 20)
        ac.addOnClickedListener(btn_ear, on_ear)
    btn_chat = ac.addButton(appWindow, "Chatty: {0}".format(cfg.chattiness))
    ac.setPosition(btn_chat, 480, row)
    ac.setSize(btn_chat, 85, 20)
    ac.addOnClickedListener(btn_chat, on_chat)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write("\n=== New session {0} ===\n".format(time.strftime("%Y-%m-%d %H:%M")))
    except Exception:
        pass
    return APP_NAME


_last_err = [0.0]


def acUpdate(deltaT):
    if _pending_logs:
        flush_logs()
    if not brain:
        return
    try:
        brain.update(deltaT)
    except Exception as e:
        # never let a commentary problem reach the game; log at most every 10 s
        if time.time() - _last_err[0] > 10:
            _last_err[0] = time.time()
            log("update error: " + repr(e))


def acShutdown():
    if voice:
        voice.stop(closing=True)
    if brain:
        brain.names.stop()
        brain.session_info.close()
        if brain.engineer:
            brain.engineer.close()
