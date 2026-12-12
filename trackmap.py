# Track map for Race Commentator (Python 3.3 compatible - no f-strings).
#
# Finds the corners of the current track from the AI racing line
# (ai/fast_lane.ai: AI target speed at every point of the lap) and names them
# with the track's own data/sections.ini where it has names ("Eau Rouge"),
# otherwise "Turn 1", "Turn 2"...
# Also gives the expected racing speed at any point, used to spot incidents.

import os
import struct


def _read_text(path):
    with open(path, "rb") as f:
        raw = f.read()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except Exception:
            pass
    return ""


def _nice(text):
    t = " ".join(text.replace("_", " ").split())
    if t.isupper() or t.islower():
        t = " ".join(w.capitalize() if len(w) > 2 else w.lower() for w in t.split())
        t = t[0].upper() + t[1:] if t else t
    return t


def load_sections(path):
    """[(in, out, name)] from data/sections.ini."""
    out = []
    if not os.path.isfile(path):
        return out
    cur = {}
    for line in _read_text(path).splitlines() + ["[END]"]:
        line = line.strip()
        if line.startswith("["):
            if "IN" in cur and "OUT" in cur and cur.get("TEXT"):
                try:
                    out.append((float(cur["IN"]), float(cur["OUT"]), _nice(cur["TEXT"])))
                except ValueError:
                    pass
            cur = {}
        elif "=" in line:
            k, v = line.split("=", 1)
            cur[k.strip().upper()] = v.split(";")[0].strip()
    out.sort()
    return out


def load_ai_line(path):
    """Returns (positions 0..1, speeds m/s, track length m) or None."""
    if not os.path.isfile(path):
        return None
    with open(path, "rb") as f:
        b = f.read()
    if len(b) < 16:
        return None
    ver, count, _lt, _samples = struct.unpack_from("<4i", b, 0)
    if count < 50 or 16 + 20 * count + 4 > len(b):
        return None
    lengths = []
    off = 16
    for i in range(count):
        lengths.append(struct.unpack_from("<f", b, off + 20 * i + 12)[0])
    off += 20 * count
    extra = struct.unpack_from("<i", b, off)[0]
    off += 4
    if extra != count or off + 72 * count > len(b):
        return None
    speeds = [struct.unpack_from("<f", b, off + 72 * i)[0] for i in range(count)]
    total = lengths[-1] if lengths[-1] > 0 else None
    if not total:
        return None
    pos = [l / total for l in lengths]
    return pos, speeds, total


class Corner(object):
    def __init__(self, entry, apex, exit_, name, min_speed):
        self.entry = entry      # spline 0..1 where braking starts
        self.apex = apex
        self.exit = exit_       # where the car is back up to speed
        self.name = name
        self.min_speed = min_speed


class TrackMap(object):
    def __init__(self):
        self.ok = False
        self.length = 0.0
        self.corners = []
        self.sections = []
        self.ref = []           # expected speed (m/s) in 500 bins

    # ------------------------------------------------------------------ build
    def load(self, track_dir):
        """track_dir = content/tracks/<track>/<layout> (or the track folder)."""
        self.sections = load_sections(os.path.join(track_dir, "data", "sections.ini"))
        ai = load_ai_line(os.path.join(track_dir, "ai", "fast_lane.ai"))
        if ai is None:
            self.ok = bool(self.sections)
            self._sections_as_corners()
            return self
        pos, spd, total = ai
        self.length = total
        n = len(spd)
        step = total / float(n)
        # smooth over ~20 m
        w = max(1, int(10.0 / step))
        sm = []
        for i in range(n):
            a, b = max(0, i - w), min(n, i + w + 1)
            sm.append(sum(spd[a:b]) / float(b - a))
        # expected speed in 500 bins
        bins = 500
        self.ref = [0.0] * bins
        cnt = [0] * bins
        for p, v in zip(pos, sm):
            k = min(bins - 1, int(p * bins))
            self.ref[k] += v
            cnt[k] += 1
        for k in range(bins):
            if cnt[k]:
                self.ref[k] /= cnt[k]
            else:
                self.ref[k] = self.ref[k - 1] if k else 0.0
        # corners = local speed minima with a real speed drop
        win = max(2, int(60.0 / step))         # minimum within +-60 m
        back = max(2, int(350.0 / step))       # look 350 m back for the approach speed
        cands = []
        for i in range(n):
            v = sm[i]
            lo = sm[max(0, i - win):i + win + 1]
            if v > min(lo) + 1e-6:
                continue
            approach = max(sm[max(0, i - back):i + 1] + (sm[i - back:] if i - back < 0 else []))
            if approach - v < max(6.0, 0.12 * approach):
                continue
            cands.append(i)
        # merge minima closer than 120 m
        merged = []
        for i in cands:
            if merged and (i - merged[-1]) * step < 120:
                if sm[i] < sm[merged[-1]]:
                    merged[-1] = i
            else:
                merged.append(i)
        corners = []
        for i in merged:
            # entry: walk back while speed keeps rising (max 400 m)
            j = i
            while j > 0 and (i - j) * step < 400 and sm[j - 1] >= sm[j] - 0.05:
                j -= 1
            # exit: walk forward until back to 92% of the next local max (max 300 m)
            k = i
            peak = sm[i]
            while k < n - 1 and (k - i) * step < 300:
                k += 1
                peak = max(peak, sm[k])
                if sm[k] < peak - 0.5:
                    break
            corners.append(Corner(pos[j], pos[i], pos[k], None, sm[i]))
        self.corners = corners
        self._name_corners()
        self.ok = True
        return self

    def _sections_as_corners(self):
        self.corners = [Corner(a, (a + b) / 2.0, b, name, 0.0) for a, b, name in self.sections
                        if "straight" not in name.lower()]

    def _name_corners(self):
        used = set()
        for c in self.corners:
            for a, b, name in self.sections:
                if a - 0.012 <= c.apex <= b + 0.012 and name not in used and "straight" not in name.lower():
                    c.name = name
                    used.add(name)
                    break
        # number every corner in lap order; named ones keep their name
        for i, c in enumerate(self.corners):
            if not c.name:
                c.name = "Turn {0}".format(i + 1)

    # ------------------------------------------------------------------ queries
    def expected_speed_kmh(self, s):
        if not self.ref:
            return 0.0
        s = s % 1.0
        return self.ref[min(len(self.ref) - 1, int(s * len(self.ref)))] * 3.6

    def _dist(self, a, b):
        """Forward distance from a to b in metres (wrapping)."""
        d = (b - a) % 1.0
        return d * (self.length or 4000.0)

    def where(self, s):
        """Short phrase for spline position s: 'into Eau Rouge', 'at Turn 4'..."""
        if not self.ok:
            return ""
        s = s % 1.0
        L = self.length or 4000.0
        for c in self.corners:
            if self._dist(c.entry, s) <= self._dist(c.entry, c.exit) + 1e-9:
                to_apex = self._dist(s, c.apex)
                if self._dist(c.entry, s) <= self._dist(c.entry, c.apex) and to_apex > 25:
                    return "into " + c.name
                if to_apex <= 25 or self._dist(c.apex, s) <= 35:
                    return "at " + c.name
                return "out of " + c.name
        # a named straight?
        for a, b, name in self.sections:
            if a <= s <= b and "straight" in name.lower():
                return "on the " + name
        if s * L < 250 or (1.0 - s) * L < 250:
            return "on the main straight"
        nxt = None
        best = None
        for c in self.corners:
            d = self._dist(s, c.entry)
            if best is None or d < best:
                best, nxt = d, c
        if nxt is not None:
            if best < 350:
                return "on the run down to " + nxt.name
            return "down the straight towards " + nxt.name
        return ""


def track_folder(ac_root, track, layout):
    base = os.path.join(ac_root, "content", "tracks", track)
    if layout:
        p = os.path.join(base, layout)
        if os.path.isdir(p):
            return p
    return base
