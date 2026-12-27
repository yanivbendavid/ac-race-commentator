"""The championship story for Race Commentator.

Reads the seasons kept by the AC Lap Matcher's championship page
(Documents/Assetto Corsa/ac-championship/championships/*.json, only read, never
written) and recognises when the race being driven is a round of one of them: same
track and layout, and the same drivers in the same cars. The commentator then knows the
round, the standings, what the player needs, and how the points would look right now.

Without such a season nothing here ever speaks. Runs on AC's Python 3.3 (no f-strings).
"""
import json
import os
import threading

RACE = 2


def documents_folder():
    """The user's Documents folder, also when it was moved (OneDrive, another disk)."""
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                           r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders")
        try:
            return os.path.expandvars(winreg.QueryValueEx(k, "Personal")[0])
        finally:
            winreg.CloseKey(k)
    except Exception:
        return os.path.join(os.path.expanduser("~"), "Documents")


def seasons_folder():
    return os.path.join(documents_folder(), "Assetto Corsa", "ac-championship", "championships")


def load_seasons(folder):
    """All seasons in the folder, the most recently used first. Broken files are skipped."""
    out = []
    try:
        names = [n for n in os.listdir(folder) if n.lower().endswith(".json")]
    except Exception:
        return out
    for n in names:
        path = os.path.join(folder, n)
        try:
            with open(path, "r", encoding="utf-8") as f:
                d = json.load(f)
            if d["rounds"] and len(d["entrants"]) > 1 and d["rules"]["points"]:
                out.append((os.path.getmtime(path), d))
        except Exception:
            pass
    out.sort(key=lambda x: -x[0])
    return [d for _, d in out]


def norm(s):
    return " ".join(str(s or "").lower().split())


def pts_text(n):
    return "1 point" if n == 1 else "{0} points".format(n)


class Season(object):
    """One season, seen from the round that is being driven. Drivers are car numbers."""

    def __init__(self, data, round_index):
        self.data = data
        self.round = round_index
        self.rounds = len(data["rounds"])
        self.points_table = [int(p) for p in data["rules"]["points"]]
        self.n = len(data["entrants"])
        rules = data["rules"]
        self.fl_points = int(rules.get("fastestLap") or 0)
        self.fl_top10 = bool(rules.get("fastestLapTop10"))
        self.bonus = self.fl_points + int(rules.get("pole") or 0)
        ids = dict((e["id"], i) for i, e in enumerate(data["entrants"]))
        self.before = [0] * self.n                          # points before this race
        self.finishes = [[] for _ in range(self.n)]
        self.scored = 0
        for ri, rd in enumerate(data["rounds"]):
            res = rd.get("result")
            if not res or ri == round_index:                # driving it again: the old result goes
                continue
            self.scored += 1
            for row in res.get("rows", []):
                i = ids.get(row.get("id"))
                if i is not None:
                    self.before[i] += int(row.get("points") or 0)
                    self.finishes[i].append(int(row.get("position") or 99))
        self.last = self.scored == self.rounds - 1          # the title is decided today
        name = " ".join(str(data.get("name") or "").split())
        self.name = "the " + name if name and len(name) <= 32 and " - " not in name else "the championship"

    def points(self, pos):
        """For a finishing position (0 = the winner)."""
        return self.points_table[pos] if 0 <= pos < len(self.points_table) else 0

    def ranking(self, points, finishes):
        """Car numbers, best first; equal points are split by the better results."""
        def key(i):
            return (-points[i], [-finishes[i].count(p) for p in range(1, self.n + 1)], i)
        return sorted(range(self.n), key=key)

    def table_before(self):
        return self.ranking(self.before, self.finishes), self.before

    def table_now(self, order, fastest=None):
        """(ranking, points) if the race ended in this order."""
        pts, fin = list(self.before), [list(f) for f in self.finishes]
        for pos, idx in enumerate(order):
            if 0 <= idx < self.n:
                pts[idx] += self.points(pos)
                fin[idx].append(pos + 1)
                if idx == fastest and self.fl_points and (pos < 10 or not self.fl_top10):
                    pts[idx] += self.fl_points
        return self.ranking(pts, fin), pts

    def left_points(self):
        """The most one driver can still score, this race included."""
        return (self.rounds - self.scored) * (self.points(0) + self.bonus)

    def safe_position(self, me):
        """The worst finish (0 = win) that puts `me` on top whatever the others do, or None."""
        others = [self.before[i] for i in range(self.n) if i != me]
        for pos in range(self.n - 1, -1, -1):
            rival = max(others) + self.points(1 if pos == 0 else 0) + self.bonus
            if self.before[me] + self.points(pos) > rival:
                return pos
        return None

    def hope_position(self, me):
        """The worst finish that still gives `me` a chance to lead afterwards, or None."""
        top = max(self.before[i] for i in range(self.n) if i != me)
        for pos in range(self.n - 1, -1, -1):
            if self.before[me] + self.points(pos) + self.bonus >= top:
                return pos
        return None


def find_season(seasons, track, layout, names):
    """The season and round for this grid, or None. names = {car number: driver name}."""
    best = None
    for d in seasons:
        ents = d["entrants"]
        if len(names) != len(ents) or sorted(names) != list(range(len(ents))):
            continue
        # car 0 is the player, whose name may differ (it is set in Content Manager)
        same = sum(1 for i in range(1, len(ents)) if norm(names[i]) == norm(ents[i].get("name")))
        if same < 0.9 * (len(ents) - 1):
            continue
        fits = [i for i, r in enumerate(d["rounds"])
                if norm(r.get("track")) == norm(track) and norm(r.get("layout")) == norm(layout)]
        if not fits:
            continue
        todo = [i for i in fits if not d["rounds"][i].get("result")]
        if todo:
            return Season(d, todo[0])
        if best is None:
            best = Season(d, fits[-1])
    return best


class Story(object):
    """What the commentator says about it. Speaks through Commentator.say()."""

    def __init__(self, brain):
        self.b = brain
        self.log = lambda msg: None
        self.seasons = []
        self.folder = seasons_folder()
        self.reset()

    def reset(self):
        self.season = None
        self.looked = False
        self.done = False
        self.finish_at = None
        self.top_next = False
        self.loader = threading.Thread(target=self.load)    # each session: a round may just have been scored
        self.loader.daemon = True
        self.loader.start()

    def load(self):
        self.seasons = load_seasons(self.folder)

    def find(self, track, layout):
        """Once per session, when the grid is known."""
        if self.looked:
            return self.season
        self.looked = True
        self.loader.join(0.3)               # two small files: normally long done
        names = dict((i, c.raw_name) for i, c in self.b.cars.items())
        self.season = find_season(self.seasons, track, layout, names)
        if self.season:
            s = self.season
            self.log("championship round {0} of {1}: {2}".format(s.round + 1, s.rounds, s.data.get("name")))
        return self.season

    def nm(self, i):
        return self.b.cars[i].short if i in self.b.cars else str(self.season.data["entrants"][i].get("name"))

    def ordinal(self, pos):
        return self.b.ordinal(pos)

    # ------------------------------------------------------------------ before the race
    def intro(self, now, ttl):
        s, b = self.season, self.b
        if not s:
            return
        rank, pts = s.table_before()
        a, c = rank[0], rank[1]
        won = s.scored > 0 and s.left_points() < pts[a] - pts[c]    # nobody can catch the leader any more
        if s.scored == 0:
            t = b.pick("ch_first", ["It's the opening round of {C}, and everybody starts on zero.",
                                    "A new season begins here. {N} rounds of {C}, and this is the first."])
        elif s.last and not won:
            t = b.pick("ch_last", ["This is the last round of {C}, and the title is decided today.",
                                   "It all comes down to this, the season finale of {C}."])
        else:
            t = b.pick("ch_round", ["This is round {R} of {N} in {C}.", "We've reached round {R} of {N} in {C}."])
        b.say(t.format(C=s.name, R=s.round + 1, N=s.rounds), 89.5, ttl, key="champ0", now=now, mood=1)
        if s.scored == 0:
            return
        gap = pts[a] - pts[c]
        if won:
            t = b.pick("ch_won", ["{A} already has the title, {G} clear of {B} with nobody able to catch up.",
                                  "The championship is settled, {A} is out of reach with {G} over {B}."])
        elif gap:
            t = b.pick("ch_top", ["{A} leads the championship, {G} ahead of {B}.",
                                  "At the top of the standings it's {A}, with {G} in hand over {B}."])
        else:
            t = b.pick("ch_level", ["{A} and {B} are level on points at the top of the championship.",
                                    "Nothing between {A} and {B} in the standings, they have the same points."])
        b.say(t.format(A=self.nm(a), B=self.nm(c), G=pts_text(gap)), 89.4, ttl, key="champ1", now=now, mood=1)
        t = None if won else self.target(b.focused, rank, pts)
        if t:
            b.say(t, 89.3, ttl, key="champ2", now=now, mood=1)

    def target(self, me, rank, pts):
        """What the player needs today. Only what is certain from the points."""
        s, b = self.season, self.b
        if not 0 <= me < s.n:
            return None
        F, P, G = self.nm(me), self.ordinal(rank.index(me)), pts_text(pts[rank[0]] - pts[me])
        safe = s.safe_position(me)
        if safe is not None and safe >= s.n - 1:
            return b.alt("{0} stays on top of the championship whatever happens today.").format(F)
        what = "the title" if s.last else "the championship lead"
        if safe == 0:
            return b.pick("ch_win", ["A win today makes {F} certain of {W}.",
                                     "{F} can be sure of {W} by winning today."]).format(F=F, W=what)
        if safe is not None:
            if s.last:
                t = b.pick("ch_title", ["{F} is champion with {P} or better, whatever the others do.",
                                        "The sums are simple for {F}: finish {P} or better, and the title is won."])
            else:
                t = b.pick("ch_keep", ["Finish {P} or better, and {F} is sure to lead the championship tonight.",
                                       "{F} needs {P} or better to be certain of the championship lead."])
            return t.format(F=F, P=self.ordinal(safe))
        if rank[0] == me:
            return None
        hope = s.hope_position(me)
        if hope is None:
            return b.pick("ch_far", ["{F} is {P} in the standings, {G} off the top.",
                                     "{F} comes here {P} in the championship, with {G} to make up."]).format(F=F, P=P, G=G)
        if hope == 0:
            return b.pick("ch_must", ["Only a win gives {F} a chance of {W} today.",
                                      "{F} has to win today to have any hope of {W}."]).format(F=F, W=what)
        if s.points(hope) == 0:
            return b.pick("ch_near", ["{F} is right there too, {P} in the standings."]).format(F=F, P=P)
        return b.pick("ch_need", ["{F} needs at least {P} today to have a chance of {W}.",
                                  "Anything less than {P}, and {F} can't get to {W} today."]).format(
            F=F, P=self.ordinal(hope), W=what)

    def timed_intro(self, now, kind, ttl):
        s = self.season
        if s:
            self.b.say(self.b.pick("ch_quali", ["This is {K} for round {R} of {N} in {C}.",
                                                "It's round {R} of {N} in {C}, and we start with {K}."]).format(
                K=kind, R=s.round + 1, N=s.rounds, C=s.name), 58, ttl, key="champ0", now=now, mood=1)

    # ------------------------------------------------------------------ during and after
    def fastest(self):
        cars = [c for c in self.b.cars.values() if c.best > 0]
        return min(cars, key=lambda c: c.best).idx if cars else None

    def fill(self, now, order):
        """A quiet moment: how the points would look if it ended like this."""
        s, b = self.season, self.b
        if not s or b.phase != "racing" or b.cars[order[0]].lap < 1:
            return
        rank, pts = s.table_now(order, self.fastest())
        a, c, me = rank[0], rank[1], b.focused
        self.top_next = not self.top_next
        if me != a and 0 <= me < s.n and self.top_next:
            t = b.pick("ch_now_f", ["If it ends like this, {F} is {P} in the championship, {G} behind {A}.",
                                    "With these positions, {F} would be {P} in the standings, {G} off {A}."])
            t = t.format(F=self.nm(me), P=self.ordinal(rank.index(me)), A=self.nm(a), G=pts_text(pts[a] - pts[me]))
        elif pts[a] == pts[c]:
            return
        elif s.last:
            t = b.pick("ch_now_t", ["As it stands, {A} is the champion, {G} ahead of {B}.",
                                    "Right now the title goes to {A}, by {G}, with {B} next."])
            t = t.format(A=self.nm(a), B=self.nm(c), G=pts_text(pts[a] - pts[c]))
        else:
            t = b.pick("ch_now", ["As they run, {A} leads the championship by {G}, from {B}.",
                                  "On the points right now, {A} is top of the championship, {G} clear of {B}."])
            t = t.format(A=self.nm(a), B=self.nm(c), G=pts_text(pts[a] - pts[c]))
        b.say(t, 14, 6, key="champ", now=now)

    def after(self, now, order):
        """The standings, a little after the player has finished."""
        s, b = self.season, self.b
        if not s or self.done or b.focused not in b.cars or b.focused >= s.n:
            return
        if self.finish_at is None:
            if b.cars[b.focused].finished:
                self.finish_at = now
            return
        if now - self.finish_at < 6:
            return
        self.done = True
        rank, pts = s.table_now(order, self.fastest())
        a, c, me = rank[0], rank[1], b.focused
        if s.last:
            t = b.pick("ch_end_t", ["Provisionally, {A} is the champion! What a season.",
                                    "On the provisional points, the title belongs to {A}!"]).format(A=self.nm(a))
        elif me == a:
            t = b.pick("ch_end_1", ["Provisionally, that puts {F} on top of the championship, {G} ahead of {B}.",
                                    "And {F} leads the championship after this one, {G} clear of {B}, provisionally."])
            t = t.format(F=self.nm(me), B=self.nm(c), G=pts_text(pts[a] - pts[c]))
        else:
            t = b.pick("ch_end", ["Provisionally, that leaves {F} {P} in the championship, {G} behind {A}.",
                                  "In the provisional standings, {F} is {P}, and {A} leads by {G}."])
            t = t.format(F=self.nm(me), P=self.ordinal(rank.index(me)), A=self.nm(a), G=pts_text(pts[a] - pts[me]))
        b.say(t, 84, 60, key="champ", now=now, mood=2 if s.last else 1)

    def result(self, order, me):
        """For the race engineer: (points today, place in the standings 0.., gap to the top) or None."""
        s = self.season
        if not s or me not in order or me >= s.n:
            return None
        rank, pts = s.table_now(order, self.fastest())
        return pts[me] - s.before[me], rank.index(me), pts[rank[0]] - pts[me]
