"""Corner coaching and the race log for the race engineer.

Watches the player's own laps: how long every corner takes (from just before the braking
zone to the next one, so a bad exit counts too), where the brakes go on, the lowest speed
and the speed on the exit. Compared with the player's own best through the same corner it
says where time is lost and what was different. Laps through traffic, off the track or
with a spin don't count.

Also keeps the lap times and mishaps of the race for the review after the flag.
Runs on AC's Python 3.3 (no f-strings).
"""

try:
    import ac
    import acsys
except ImportError:         # offline tests
    ac = acsys = None


def median(v):
    v = sorted(v)
    n = len(v)
    return None if not n else v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2.0


def brake_pedal():
    try:
        return float(ac.getCarState(0, acsys.CS.Brake))
    except Exception:
        return 0.0


class Segment(object):
    def __init__(self, start, corner):
        self.start, self.end = start, 0.99
        self.name = corner.name
        self.apex, self.slow = corner.apex, corner.min_speed
        self.out = 0.0          # where the exit speed is taken


def segments(tm):
    """The lap cut at the braking points: one piece per corner, very close corners together."""
    L = tm.length or 4000.0
    out = []
    for c in tm.corners:
        start = max(0.0, c.entry - 60.0 / L)
        if out and (start - out[-1].start) * L < 150:
            if c.min_speed < out[-1].slow:
                out[-1].name, out[-1].apex, out[-1].slow = c.name, c.apex, c.min_speed
            continue
        if out:
            out[-1].end = start
        out.append(Segment(start, c))
    out = [s for s in out if s.end - s.start > 80.0 / L and s.start < 0.98]
    for s in out:
        s.out = min(s.end, s.apex + 120.0 / L)
    return out


class Lap(object):
    def __init__(self, number):
        self.number = number
        self.pts = []           # (track position, seconds, km/h, brake 0..1)
        self.bad = []           # track positions that don't count (traffic, off, spin)
        self.pit = False
        self.ms = None
        self.at = None
        self.whole = False      # seen from line to line
        self.corner = {}        # segment number -> (seconds, slowest, exit speed, braking point)
        self.slip = None        # (kind, where) of a spin or stop


class Coach(object):
    KEEP = 60

    def __init__(self):
        self.reset()

    def reset(self):
        self.tm = None
        self.segs = []
        self.cur = None
        self.laps = []
        self.told = {}              # segment -> (lap number, loss then, best then)
        self.told_lap = -99

    # ------------------------------------------------------------------ watching
    def feed(self, now, me, tm, traffic, off, slip, where):
        """Every tick. traffic: a car close ahead; off: off the track; slip: spinning or stopped."""
        if tm is not None and tm is not self.tm and getattr(tm, "ok", False):
            self.tm, self.segs = tm, segments(tm)
        for lap in self.laps[-2:]:
            if lap.ms is None and now - lap.at > 1.2:       # AC updates the lap time just after the line
                lap.ms = me.last if me.last > 0 else 0
        s, t = me.spline, me.laptime_ms / 1000.0
        cur = self.cur
        if cur is None or me.lap != cur.number:
            if cur is not None and me.lap == cur.number + 1:
                self.close(cur, now)
            cur = self.cur = Lap(me.lap)
        if me.in_pit:
            cur.pit = True
        if slip and not cur.slip:
            cur.slip = (slip, where)
        if traffic or off or slip:
            if not cur.bad or abs(cur.bad[-1] - s) > 0.004:
                cur.bad.append(s)
        if t <= 0:
            return
        if cur.pts:
            s0, t0 = cur.pts[-1][0], cur.pts[-1][1]
            if s <= s0 or t <= t0 or s - s0 > 0.5:
                return
        elif t > 3.0 or s > 0.5:        # a lap counts only when it is seen from the line
            return
        cur.pts.append((s, t, me.speed, brake_pedal()))

    def close(self, lap, now):
        lap.at = now
        p = lap.pts
        gaps = max([b[0] - a[0] for a, b in zip(p, p[1:])] or [1.0])
        lap.whole = bool(p) and p[0][0] < 0.05 and p[-1][0] > 0.985 and gaps < 0.03 and not lap.pit
        if lap.whole:
            for i, g in enumerate(self.segs):
                if any(g.start - 0.01 <= x <= g.end for x in lap.bad):
                    continue
                c = self.measure(p, g)
                if c:
                    lap.corner[i] = c
        lap.pts = []
        self.laps.append(lap)
        del self.laps[:-self.KEEP]

    @staticmethod
    def at(p, s, col):
        """Value at track position s, between two samples."""
        for a, b in zip(p, p[1:]):
            if a[0] <= s <= b[0]:
                return a[col] + (b[col] - a[col]) * (s - a[0]) / (b[0] - a[0])
        return None

    def measure(self, p, g):
        t0, t1, out = self.at(p, g.start, 1), self.at(p, g.end, 1), self.at(p, g.out, 2)
        inside = [x for x in p if g.start <= x[0] <= g.end]
        if t0 is None or t1 is None or out is None or len(inside) < 3:
            return None
        brake = None
        for a, b in zip(inside, inside[1:]):
            if b[0] > g.apex:
                break
            if b[3] >= 0.15:
                k = 0.0 if a[3] >= 0.15 else (0.15 - a[3]) / (b[3] - a[3])
                brake = a[0] + (b[0] - a[0]) * k
                break
        return t1 - t0, min(x[2] for x in inside), out, brake

    # ------------------------------------------------------------------ comparing
    def best(self, i):
        v = [l.corner[i] for l in self.laps if i in l.corner]
        return min(v) if v else None

    def usual(self, i, laps):
        """The typical values of these laps."""
        v = [l.corner[i] for l in laps if i in l.corner]
        if not v:
            return None
        brakes = [x[3] for x in v if x[3] is not None]
        return median([x[0] for x in v]), median([x[1] for x in v]), median([x[2] for x in v]), median(brakes)

    def advice(self, i, was):
        """What was different on the best one: later, earlier, middle, exit or None."""
        b = self.best(i)
        L = self.tm.length or 4000.0
        early = (b[3] - was[3]) * L if b[3] is not None and was[3] is not None else 0.0
        if early >= 8 and was[1] <= b[1] + 3:
            return "later"
        if early <= -8 and was[2] <= b[2] - 3:
            return "earlier"
        if was[1] <= b[1] - 4:
            return "middle"
        if was[2] <= b[2] - 4:
            return "exit"
        return None

    def losing(self, laps, least, need=3):
        """[(seconds lost per lap, segment)], the worst first."""
        out = []
        for i in range(len(self.segs)):
            if sum(1 for l in self.laps if i in l.corner) < need:
                continue
            u = self.usual(i, laps)
            if u:
                loss = u[0] - self.best(i)[0]
                if least <= loss <= 1.5:                # more than that was a mistake, not a habit
                    out.append((loss, i))
        out.sort(reverse=True)
        return out

    def tip(self):
        """Something new to say: ("lose" | "better", corner, seconds, advice) or None."""
        whole = [l for l in self.laps if l.whole]
        if len(whole) < 3 or whole[-1].number <= self.told_lap:
            return None
        last = whole[-1]
        for i, (num, loss, best) in sorted(self.told.items()):
            if last.number > num and i in last.corner:      # did the last tip help?
                left = last.corner[i][0] - best
                if left < loss * 0.4 and loss - left >= 0.1:
                    del self.told[i]
                    self.told_lap = last.number
                    return "better", self.segs[i].name, loss - left, None
        for loss, i in self.losing(whole[-2:], 0.12):
            if i in self.told and last.number - self.told[i][0] < 4:
                continue
            self.told[i] = (last.number, loss, self.best(i)[0])
            self.told_lap = last.number
            return "lose", self.segs[i].name, loss, self.advice(i, self.usual(i, whole[-2:]))
        return None

    def lap_loss(self):
        """Where the lap just finished lost most to the player's best lap: (corner, seconds) or None."""
        timed = [l for l in self.laps if l.whole and l.ms]
        if len(timed) < 2 or timed[-1] is not self.laps[-1]:
            return None
        last, ref = timed[-1], min(timed, key=lambda l: l.ms)
        diff = [(last.corner[i][0] - ref.corner[i][0], i) for i in last.corner if i in ref.corner]
        if last is ref or not diff or max(diff)[0] < 0.1:
            return None
        return self.segs[max(diff)[1]].name, max(diff)[0]

    # ------------------------------------------------------------------ after the race
    def costly(self):
        """The mishap that cost most: (kind, where, seconds) or None."""
        good = [l.ms for l in self.laps if l.ms and l.whole and not l.slip and l.number > 0]
        if len(good) < 2:
            return None
        usual, out = median(good), []
        for l in self.laps:
            if l.ms and l.number > 0 and (l.slip or l.pit):
                lost = (l.ms - usual) / 1000.0
                if lost >= 1.5:
                    out.append((lost, "pit" if l.pit else l.slip[0], "" if l.pit else l.slip[1]))
        if not out:
            return None
        lost, kind, where = max(out)
        return kind, where, lost

    def work_on(self):
        """The corner to work on, over the whole race: (corner, seconds per lap, advice) or None."""
        whole = [l for l in self.laps if l.whole]
        for loss, i in self.losing(whole, 0.08):
            return self.segs[i].name, loss, self.advice(i, self.usual(i, whole))
        return None

    def spread(self):
        """How far apart the clean laps were, in seconds, or None."""
        good = [l.ms for l in self.laps if l.ms and l.whole and not l.slip and not l.bad]
        return (max(good) - min(good)) / 1000.0 if len(good) >= 4 else None
