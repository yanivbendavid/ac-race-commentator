"""Makes the ready-made lines that are heard while the voice is still loading:
qwen/clips/<name>.wav for every line in phrases.CLIPS, in the commentator's voice.

Run it with the voice's own Python, for example:
  <AC>/apps/python/RaceCommentator/qwen/python/python.exe tools/make_clips.py <AC>/apps/python/RaceCommentator [names...]
Every line is made a few times and the most natural length is kept.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import phrases  # noqa: E402

TRIES = 3
TONES = {"start": ("start", 3), "wait": ("info", 1), "waitq": ("info", 1)}


def main():
    app = sys.argv[1]
    names = sys.argv[2:] or sorted(phrases.CLIPS)
    out = os.path.join(ROOT, "qwen", "clips")
    os.makedirs(out, exist_ok=True)
    tmp = tempfile.mkdtemp()
    engine = subprocess.Popen(
        [os.path.join(app, "qwen", "python", "python.exe"), "-I", os.path.join(app, "qwen", "qwen_engine.py"),
         "--voices", os.path.join(app, "qwen", "voices")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
    if engine.stdout.readline().strip() != "READY":
        sys.exit("the voice did not start")
    for name in names:
        text = phrases.CLIPS[name]
        tone, mood = TONES.get(re.sub(r"\d+$", "", name), ("welcome", 2))
        made = []
        for i in range(TRIES):
            path = os.path.join(tmp, "%s_%d.wav" % (name, i))
            engine.stdin.write(json.dumps({"text": text, "output_file": path, "mood": mood, "tone": tone}) + "\n")
            engine.stdin.flush()
            if engine.stdout.readline().strip() == path:
                with wave.open(path) as w:
                    assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (24000, 1, 2)
                    made.append((w.getnframes() / 24000.0, path))
        made.sort()
        secs, best = made[len(made) // 2]
        shutil.copyfile(best, os.path.join(out, name + ".wav"))
        print("%-10s %.1fs of %s  %s" % (name, secs, ["%.1f" % m[0] for m in made], text), flush=True)
    engine.stdin.close()
    engine.wait(30)
    shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
