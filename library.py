"""Ready-made speech: lines recorded beforehand, so the graphics card has nothing to do for them.

qwen/library/<hash>_<mood>.ogg   whole lines, and lines without the driver's name they start or end with
qwen/names/<hash>_<s|e><0|1>.ogg or .wav driver names (s = opens a line, e = closes it; 0 calm, 1 excited)

Which recordings belong to a line is found from its text alone: anything recorded word for word
is ready, everything else is spoken live. tools/make_library.py makes the recordings.
Runs on AC's Python 3.3 and on the voice's own Python.
"""
import hashlib
import os
import random
import re

import field
import phrases
import ready

GRID = 40                                   # positions recorded as a name: "The driver in seventh"
PLACES = 20                                 # positions recorded for the lines with a place in them
SLOT = re.compile(r"{(\w*)}")
# groups where {N} is a driver (elsewhere it is a number)
N_IS_NAME = set("ff ff_far flt flt_pb sheet tlap fly_up fly_dn fly_eq outl outl_b outl_f".split()
                + [k for k in ready.READY if k.startswith("d_")])
C_IS_NAME = set(["f_top3"])
# groups for the quiet moments, where a very short line says too little
QUIET = set("ff ff_far fl_focus fl_lead fll flt sheet tlap outl outl_b outl_f f_focus f_top3 trc trp fp".split())
# places (counted from 0) that can occur in a group; default: all
RANGE = {"podium": (1, 3), "pass": (3, PLACES), "ff": (1, PLACES), "ff_far": (1, PLACES), "fl_focus": (1, PLACES),
         "slowpass": (1, PLACES), "imp_top": (1, 10), "imp_rest": (1, PLACES), "first_rest": (1, PLACES),
         "={0} home in {1}{2}.": (3, PLACES), "={0} takes the flag in {1}{2}.": (3, PLACES),
         "={0} lines up in {1}.": (2, PLACES), "={0} currently running in {1}.": (1, PLACES),
         "eng_lose": (1, PLACES), "eng_podium": (1, 3), "eng_finish": (3, PLACES), "eng_gain": (0, PLACES),
         "={0} laps to go.": (1, PLACES), "={0} minutes left in the session.": (1, PLACES),
         "=Fuel check: about {0} laps in the tank.": (1, PLACES), "eng_start_down": (1, PLACES), "=You're P{0}, {1} off the top.": (1, PLACES)}
# how excited a group is recorded (0 calm .. 3 huge); default 0
MOOD = {"battle_lead": 2, "battle_last": 2, "battle_three": 1, "pass_back": 2, "pass_double": 3, "pass_last": 3, "lead_back": 3,
        "out_lead": 3, "pitin_lead": 2, "win_close": 3, "win_easy": 3, "win_charge": 3, "final_lap": 3, "fl_again": 2,
        "=Final minute of the session.": 1, "=Two minutes left! Anyone not on track now is running out of time.": 1,
        "=The chequered flag is out! Anyone already on a lap can still improve.": 2,
        "battle": 1, "closing": 1, "pass": 2, "podium": 2, "lead": 3, "slowpass": 1, "fl": 2, "moment": 2, "spin": 2,
        "wobble": 1, "stopped": 2, "contact": 3, "multi": 3, "=Yellow flags out{0}.": 1, "rejoin_ok": 1,
        "rejoin_lost": 1, "pitin": 1, "pitout": 1, "win": 3, "={0} crosses the line in second.": 2,
        "=And {0} completes the podium in third.": 2, "={0} takes the flag in {1}{2}.": 1, "start": 3, "chaos": 2,
        "imp_top": 1, "imp_f": 2, "first_f": 1, "pole_new": 2, "pole_self": 2, "qfl": 2, "fly_up": 1, "push": 1,
        "d_up_big": 1, "d_gain": 1, "d_press": 1, "d_sandwich": 1, "d_pb": 1, "d_t_improved": 1, "d_chase": 1, "d_grid": 1,
        "={F}, a {T} that lap.{PB} Running {P}{GAPS}.": 1, "={0} out in front, {1} clear of {2}.": 1}
AN_BIG = ("an_pass", "an_lead", "an_off", "an_contact", "an_win", "an_start", "an_final")      # the second voice at its loudest; else 2
REACT_MOOD = {"win": 2, "lead": 2, "multi": 2, "contact": 2, "pole": 2}
ENG_MOOD = {"eng_win": 3, "eng_spin": 2, "eng_moment": 2, "eng_yellow": 2, "eng_yellow_n": 2, "eng_blue": 2,
            "eng_blue_n": 2, "eng_dmg2": 1, "eng_dmg3": 2, "eng_podium": 2, "eng_final": 2, "eng_purple": 2, "eng_pole": 2, "eng_push": 2, "eng_defend": 2}


def norm(text):
    return " ".join(text.split()).lower()


def digest(*parts):
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:14]


def line_id(who, kind, text):
    """kind: "" = whole line, "tail" = follows a name, "head" = a name follows, "mid" = between two."""
    return digest(who, kind, norm(text))


def name_id(name):
    return digest("name", norm(name))


def voice_of(key):
    return "analyst" if key.startswith("an_") else "engineer" if key.startswith("eng_") or key in ready.READY_ENG else "lead"


PLACE_WORDS = ("first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth fourteenth "
               "fifteenth sixteenth seventeenth eighteenth nineteenth twentieth").split()


def place_name(p):
    """Stands in for a driver whose name has not been recorded yet. p counts from 0."""
    n = p + 1
    word = PLACE_WORDS[p] if n <= 20 else {30: "thirtieth", 40: "fortieth"}.get(n) or \
        {2: "twenty", 3: "thirty"}[n // 10] + "-" + PLACE_WORDS[n % 10 - 1]
    return "the driver in " + word


def slots(key, eng, own):
    """(name slots, position slots) of a group. own = the templates of ready.py."""
    if key.startswith("="):
        if not own:
            return "", ""
        if eng:
            return "", ready.POS.get(key, "")
        return ("F", "P") if key.startswith("={F}") else (ready.NAMES.get(key, "0"), ready.POS.get(key, ""))
    if eng:
        return "", ("P" if own else "")
    if key.startswith(("ch_", "an_")):
        return "", ""
    names = "ABF" + ("N" if key in N_IS_NAME else "") + ("C" if key in C_IS_NAME else "")
    return names, ("P" if own else "")


def split(key, template, eng=False, own=False):
    """(kind, text without the name) when the template can be recorded, else None."""
    names, places = slots(key, eng, own)
    t = template.strip()
    found = SLOT.findall(t)
    who = [s for s in found if s in names and s]
    if len(who) > 2 or any(s not in names and s not in places for s in found) or not t:
        return None
    if not who:
        return "", t
    if len(who) == 2:
        m = re.match(r"^{\w+} (.+) {\w+}[.!?]$", t)
        return ("mid", m.group(1)) if m and not SLOT.search(m.group(1)) else None
    slot = "{" + who[0] + "}"
    if t.startswith(slot + " "):
        return "tail", t[len(slot) + 1:]
    m = re.match(r"^(.* ){0}[.!?]$".format(re.escape(slot)), t)
    return ("head", m.group(1).strip()) if m else None


class Library(object):
    """The recordings that are there, and what they can say."""

    def __init__(self, folder):
        self.lines_dir = os.path.join(folder, "library")
        self.names_dir = os.path.join(folder, "names")
        self.lines = {}             # id -> (file, mood)
        self.names = {}             # <id>_<variant> -> file
        self.usable = {}            # group -> its templates that can be recorded
        self.scan()

    def scan(self):
        for folder, where in ((self.lines_dir, "library/"), (self.names_dir, "names/")):
            try:
                for f in os.listdir(folder):
                    if re.match(r"^[0-9a-f]{14}_[0-9se]+\.(ogg|wav)$", f):     # not a half-written one
                        if where == "names/" or f[15] in "se":      # "The driver in seventh" is shipped with the lines
                            self.add_name(f, where)
                        else:
                            self.add_line(f)
            except OSError:
                pass

    def add_line(self, f):
        self.lines[f[:14]] = (f, int(f[15:16]))

    def add_name(self, f, where="names/"):
        if not self.names.get(f[:-4], "").endswith(".wav"):
            self.names[f[:-4]] = where + f

    def options(self, key, options, with_names=True):
        """The templates of this group (and the given ones) that need no graphics card."""
        who = voice_of(key)
        eng = who == "engineer"
        own = {"engineer": ready.READY_ENG, "analyst": ready.READY_AN, "lead": ready.READY}[who].get(key, [])
        out = []
        for templates, mine in ((own, True), (options, False)):
            for t in templates:
                if t == "" and mine:
                    out.append(t)
                    continue
                k = (key, t)
                if k not in self.usable:
                    self.usable[k] = split(key, t, eng, mine)
                    if self.usable[k] and not SLOT.search(self.usable[k][1]):       # recorded for real?
                        if line_id(who, *self.usable[k]) not in self.lines:
                            self.usable[k] = None
                if self.usable[k] and (with_names or not self.usable[k][0]):
                    out.append(t)
        named = [t for t in out if t == "" or self.usable.get((key, t), ("",))[0]]
        if with_names and len(named) >= 3:                  # lines that say who it is about
            out = named
        if key in QUIET or key.startswith("d_"):            # in quiet moments: no scraps
            out = [t for t in out if len(t.split()) >= 6] or out
        return out

    def name_part(self, name, place, mood):
        """The recording of a name, in the wanted excitement if there is one."""
        i = name_id(name)
        for v in ((1, 0) if mood >= 2 else (0, 1)):
            f = self.names.get("{0}_{1}{2}".format(i, place, v))
            if f:
                return f
        return None

    def has_name(self, name, opening=False):
        i = name_id(name)
        if opening:                         # enough to start a line with it
            return i + "_s0" in self.names
        return i + "_s0" in self.names and i + "_e0" in self.names

    def missing(self, name):
        """What is still to be recorded of a name: [(file, text, mood)]."""
        i, out = name_id(name), []
        for v, text, mood in (("s0", name + ",", 1), ("e0", name + ".", 1), ("s1", name + ",", 2), ("e1", name + "!", 2)):
            if "{0}_{1}".format(i, v) not in self.names:
                out.append(("{0}_{1}.wav".format(i, v), text, mood))
        return out

    def resolve(self, text, who, names):
        """The recordings that say this text: [(file, seconds of silence after it)], or None.
        names: (as written, as recorded) of the drivers in the session."""
        text = " ".join(text.split())
        parts = self.one(text, who, names)
        if parts:
            return parts
        out, todo = [], re.split(r"(?<=[.!?]) ", text)
        while todo:                         # as many sentences at once as there is a recording for
            for n in range(len(todo), 0, -1):
                p = self.one(" ".join(todo[:n]), who, names)
                if p:
                    break
            else:
                return None
            out.extend(p)
            todo = todo[n:]
        return out

    def one(self, text, who, names):
        hit = self.lines.get(line_id(who, "", text))
        if hit:
            return [("library/" + hit[0], 0.22)]
        if who != "lead":
            return None
        low = text.lower()
        bare = low.rstrip(".!?")
        for n, rec in names:
            n = n.lower()
            if low.startswith(n + " "):
                hit = self.lines.get(line_id(who, "tail", text[len(n) + 1:]))
                part = hit and self.name_part(rec, "s", hit[1])
                if part:
                    return [(part, 0.03), ("library/" + hit[0], 0.22)]
                for n2, rec2 in names:
                    if bare.endswith(" " + n2.lower()):
                        hit = self.lines.get(line_id(who, "mid", text[len(n) + 1:len(bare) - len(n2) - 1]))
                        a, b = (self.name_part(rec, "s", hit[1]), self.name_part(rec2, "e", hit[1])) if hit else (None, None)
                        if a and b:
                            return [(a, 0.03), ("library/" + hit[0], 0.03), (b, 0.22)]
            if bare.endswith(" " + n):
                head = text[:len(bare) - len(n) - 1]
                hit = self.lines.get(line_id(who, "head", head))
                part = hit and self.name_part(rec, "e", hit[1])
                if part:
                    return [("library/" + hit[0], 0.12 if head[-1:] in ",;" else 0.24 if head[-1:] in ".!?" else 0.03),
                            (part, 0.22)]
        return None


# ---------------------------------------------------------------- what to record (tools/make_library.py)

def wanted(groups, engineer_alts, ordinal):
    """Everything to record: {id: (who, mood, group, text)}. groups: the templates written in the code."""
    out = {}
    all_groups = {}
    for src in (groups, phrases.EXTRA, dict(("=" + k, [k] + v) for k, v in phrases.ALT.items())):
        for k, v in src.items():
            all_groups.setdefault(k, []).extend(v)
    todo = [(k, t, False, k.startswith("eng_") or k[1:] in engineer_alts) for k, v in all_groups.items() for t in v]
    todo += [(k, t, True, eng) for src, eng in ((ready.READY, False), (ready.READY_ENG, True), (ready.READY_AN, False))
             for k, v in src.items() for t in v]
    for key, template, own, eng in todo:
        s = split(key, template, eng, own)
        if not s:
            continue
        kind, text = s
        who = "engineer" if eng else voice_of(key)
        mood = ((3 if key in AN_BIG else 2) if who == "analyst" else ENG_MOOD.get(key, 1) if eng else REACT_MOOD.get(key[6:], 1) if key.startswith("react_") else MOOD.get(key, 0))
        slot = SLOT.search(text)
        lo, hi = RANGE.get(key, (0, PLACES)) if slot else (0, 1)
        for p in range(lo, hi):
            full = SLOT.sub(str(p + 1) if eng else ordinal(p), text) if slot else text
            if kind not in ("tail", "mid"):
                full = full[:1].upper() + full[1:]
            i = line_id(who, kind, full)
            if i not in out or out[i][1] < mood:
                out[i] = (who, mood, key, kind, full)
    for key, templates in ready.DETAILS.items():
        for t in templates:
            slot = SLOT.search(t)
            for v in field.VALUES[slot.group(1)]:
                full = SLOT.sub(v, t)
                out.setdefault(line_id("lead", "", full), ("lead", 0, "detail", "", full))
    return out
