"""Records the ready-made lines (ready.py and the fitting ones in the other files) and driver names.

  <AC>/apps/python/RaceCommentator/qwen/python/python.exe tools/make_library.py <AC>/apps/python/RaceCommentator [options]
  --count          only say how much there is to do
  --names a;b;c    also record these driver names (kept in the app, never in the repository)
  --seasons        also record the drivers of the championships made in the AC Lap Matcher app
  --manager-names  also record the names Content Manager gives to computer drivers (about 350)
  --names-only     names, no lines
  --workers 3      voices working side by side
It continues where it stopped, and stops by itself when the game is started.
"""
import argparse
import ast
import glob
import json
import os
import re
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True
import RaceCommentator as rc  # noqa: E402
import library  # noqa: E402


def code_groups():
    """Templates written in the code itself, and the once-only lines the engineer says."""
    groups, eng = {}, set()
    for f in ("RaceCommentator.py", "championship.py", "engineer.py"):
        with open(os.path.join(ROOT, f), encoding="utf-8") as h:
            tree = ast.parse(h.read())
        for n in ast.walk(tree):
            if not isinstance(n, ast.Call) or not n.args or not isinstance(n.args[0], ast.Constant):
                continue
            name = getattr(n.func, "attr", "")
            if name == "pick" and len(n.args) == 2 and isinstance(n.args[1], ast.List):
                key = ("eng_" if f == "engineer.py" else "") + n.args[0].value
                groups.setdefault(key, []).extend(x.value for x in n.args[1].elts if isinstance(x, ast.Constant))
            elif name == "alt" and f == "engineer.py":
                eng.add(n.args[0].value)
    for k, v in rc.Commentator.REACTIONS.items():
        groups["react_" + k] = list(v)
    return groups, eng


def game_running():
    out = subprocess.run(["tasklist", "/NH", "/FI", "IMAGENAME eq acs.exe"], capture_output=True, text=True).stdout
    return "acs.exe" in out.lower()


def season_names():
    names = set()
    for f in glob.glob(os.path.expanduser("~/Documents/Assetto Corsa/ac-championship/championships/*.json")):
        with open(f, encoding="utf-8") as h:
            names |= set(e.get("name") or "" for e in json.load(h).get("entrants", []))
    return names


def manager_names():
    """The names Content Manager gives to computer drivers."""
    f = os.path.expandvars("%LOCALAPPDATA%/AcTools Content Manager/Data/Miscellaneous/NationalitiesAndNames.json")
    try:
        with open(f, encoding="utf-8-sig") as h:
            return set(n for n in re.findall(r'"((?:[^"\\]|\\.)*)"', h.read()) if " " in n)
    except OSError:
        return set()


def spoken_name(raw):
    """The way the commentary uses a name most: the surname."""
    return rc.short_name(rc.clean_name(raw)) or raw


class Worker(threading.Thread):
    def __init__(self, app, jobs, state):
        threading.Thread.__init__(self, daemon=True)
        self.app, self.jobs, self.state = app, jobs, state

    def run(self):
        while not self.state["stop"] and self.jobs:
            try:
                return self.work()
            except OSError:                 # the voice process ended: start another
                self.state["failed"] += 1
                if self.state["failed"] > 10:
                    return

    def work(self):
        qwen = os.path.join(self.app, "qwen")
        cmd = [os.path.join(qwen, "python", "python.exe"), "-I", os.path.join(ROOT, "qwen_engine.py"),
               "--voices", os.path.join(ROOT, "qwen", "voices")]    # not the app's: a new voice isn't there yet
        model = os.path.join(qwen, "models", "Qwen3-TTS-12Hz-0.6B-Base")
        if os.path.isdir(model):
            cmd += ["--model", model]
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                             encoding="utf-8", env=dict(os.environ, HF_HOME=os.path.join(qwen, "hf")))
        if p.stdout.readline().strip() != "READY":
            self.state["failed"] += 1
            return
        while not self.state["stop"]:
            try:
                path, text, who, mood, tone, tries = self.jobs.pop()
            except IndexError:
                break
            words = max(1, len(text.split()))
            expect = 0.25 + 0.34 * words
            made = []
            for i in range(max(tries, 4)):
                tmp = "%s.%d.%d%s" % (path, id(self) % 9999, i, path[-4:])
                p.stdin.write(json.dumps({"text": text, "output_file": tmp, "piece": 1, "mood": mood, "tone": tone,
                                          "who": who}) + "\n")
                p.stdin.flush()
                reply = p.stdout.readline().strip().split("|")
                if reply[0] == tmp:
                    secs = float(reply[1])
                    made.append((secs, tmp))
                    if i + 1 >= tries and 0.5 * expect - 0.15 < secs < 1.6 * expect + 0.35:
                        break           # a sensible length: nothing cut off, nothing added
                elif not reply[0]:
                    self.jobs.append((path, text, who, mood, tone, tries))
                    raise OSError("voice ended")
            if made:
                made.sort()
                best = made[len(made) // 2]
                if not 0.5 * expect - 0.15 < best[0] < 1.6 * expect + 0.35:
                    self.state["odd"].append("%.1fs %s" % (best[0], text))
                os.replace(best[1], path)
                for _, t in made:
                    if os.path.exists(t):
                        os.remove(t)
                self.state["done"] += 1
                self.state["secs"] += best[0]
            else:
                self.state["odd"].append("FAILED " + text)
        p.stdin.close()
        p.wait(60)


def talk_clips():
    """The general talk as sound files the helper can play while the voice is still loading."""
    import soundfile
    lib = library.Library(os.path.join(ROOT, "qwen"))
    have = set()
    for key, lines in library.ready.READY.items():
        for t in lines if key.startswith("talk") else []:
            i = library.line_id("lead", "", t)
            if i in lib.lines:
                name = "talk_" + i + ".wav"
                have.add(name)
                dest = os.path.join(ROOT, "qwen", "clips", name)
                if not os.path.exists(dest):
                    a, sr = soundfile.read(os.path.join(lib.lines_dir, lib.lines[i][0]), dtype="float32")
                    soundfile.write(dest, a, sr, subtype="PCM_16")
    # lines about drivers (the app puts the name in front) and the analyst, for the same loading time
    for keys, src in ((rc.Commentator.CLIP_FACTS, library.ready.READY), (("an_t_start", "an_before"), library.ready.READY_AN)):
        for key in keys:
            for t in src[key]:
                kind, text = library.split(key, t, False, True)
                if kind == "head":
                    text = text[:1].upper() + text[1:]
                i = library.line_id(library.voice_of(key), kind, text)
                if i in lib.lines:
                    name = ("part_" if kind else "an_") + i + ".wav"
                    have.add(name)
                    a, sr = soundfile.read(os.path.join(lib.lines_dir, lib.lines[i][0]), dtype="float32")
                    soundfile.write(os.path.join(ROOT, "qwen", "clips", name), a, sr, subtype="PCM_16")
    for f in os.listdir(os.path.join(ROOT, "qwen", "clips")):
        if f.startswith(("talk_", "part_", "an_")) and f not in have:
            os.remove(os.path.join(ROOT, "qwen", "clips", f))
    print("talk clips:", len(have))


def names_to_wav(folder):
    """AC's own Python can only join .wav files."""
    import soundfile
    for f in os.listdir(folder):
        if f.endswith(".ogg"):
            a, sr = soundfile.read(os.path.join(folder, f), dtype="float32")
            soundfile.write(os.path.join(folder, f[:-4] + ".wav"), a, sr, subtype="PCM_16")
            os.remove(os.path.join(folder, f))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("app")
    ap.add_argument("--count", action="store_true")
    ap.add_argument("--names", default="")
    ap.add_argument("--seasons", action="store_true")
    ap.add_argument("--manager-names", action="store_true")
    ap.add_argument("--names-only", action="store_true")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    groups, eng = code_groups()
    want = library.wanted(groups, eng, rc.ordinal)
    out = os.path.join(ROOT, "qwen")
    lib = library.Library(out)
    app_lib = library.Library(os.path.join(a.app, "qwen"))
    for d in (lib.lines_dir, app_lib.names_dir):
        os.makedirs(d, exist_ok=True)
    jobs = []
    if not a.names_only:
        for i, (who, mood, key, kind, text) in want.items():
            if i not in lib.lines:
                sample = "Prado " + text if kind == "tail" else "Prado " + text + " Smith!" if kind == "mid" else text + " Prado!" if kind == "head" else text
                tone = rc.event_tone(sample, "react" if key.startswith("react_") else key, mood, who)
                jobs.append((os.path.join(lib.lines_dir, "%s_%d.ogg" % (i, mood)), text, who, mood, tone, 1))
        for p in range(library.GRID):           # "The driver in seventh": until a name is recorded
            n = library.place_name(p)
            for v, text in (("s0", n[:1].upper() + n[1:] + ","), ("e0", n + ".")):
                if "%s_%s" % (library.name_id(n), v) not in lib.names:
                    jobs.append((os.path.join(lib.lines_dir, "%s_%s.ogg" % (library.name_id(n), v)), text, "lead", 1, "info", 1))
        for f in os.listdir(lib.lines_dir):
            if f.endswith(".tmp"):
                os.remove(os.path.join(lib.lines_dir, f))
        for i in set(lib.lines) - set(want):
            print("no longer used:", lib.lines[i][0])
    raw = [n for n in a.names.split(";") if n.strip()] + (sorted(season_names()) if a.seasons else [])
    names = sorted(set(spoken_name(n) for n in raw if n.strip()))
    for n in names:
        for f, text, mood in app_lib.missing(n):
            jobs.append((os.path.join(app_lib.names_dir, f), text, "lead", mood, "overtake" if mood > 1 else "info", 3))
    if a.manager_names:
        extra = []
        for n in sorted(set(spoken_name(n) for n in manager_names()) - set(names)):
            for f, text, mood in app_lib.missing(n):
                extra.append((mood, (os.path.join(app_lib.names_dir, f), text, "lead", mood, "overtake" if mood > 1 else "info", 1)))
        extra.sort(key=lambda x: -x[0])             # jobs are taken from the end: the calm ones first
        jobs = [j for _, j in extra] + jobs
    kinds = {}
    for who, mood, key, kind, text in want.values():
        k = (who, {"": "whole line", "tail": "name + line", "head": "line + name", "mid": "name + line + name"}[kind])
        kinds[k] = kinds.get(k, 0) + 1
    print("wanted", len(want), kinds, "names", len(names), "| to record now:", len(jobs), flush=True)
    if a.count:
        return
    names_to_wav(app_lib.names_dir)
    if not jobs:
        talk_clips()
        return
    if a.limit:
        jobs = jobs[-a.limit:]
    state = {"stop": False, "done": 0, "secs": 0.0, "odd": [], "failed": 0}
    total, t0 = len(jobs), time.time()
    workers = [Worker(a.app, jobs, state) for _ in range(min(a.workers, total))]
    for w in workers:
        w.start()
    last = 0
    while any(w.is_alive() for w in workers):
        time.sleep(3)
        if game_running() and not state["stop"]:
            state["stop"] = True
            print("the game is running: stopping, start me again later", flush=True)
        if state["done"] >= last + 200:
            last = state["done"]
            el = time.time() - t0
            print("%d of %d, %.0f s, about %.0f min left" % (last, total, el, (total - last) * el / last / 60), flush=True)
    print("made %d of %d in %.0f s, %.0f s of speech, voice restarts %d" % (
        state["done"], total, time.time() - t0, state["secs"], state["failed"]))
    talk_clips()
    print("odd lengths:", len(state["odd"]))
    for o in state["odd"]:
        print("  ", o)


if __name__ == "__main__":
    main()
