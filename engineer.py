"""Race engineer for Race Commentator: talks to the player on team radio.

Only about the player's own car (car 0): the start, positions gained and lost,
lap times, gaps ahead and behind and whether they are shrinking, fuel, laps to
go, spins and stops, pit exit, the last lap and the finish. Calm and short, the
way real engineers talk, and more urgent when it matters.

Runs on AC's Python 3.3 (no f-strings). Uses the commentator's data (cars,
order, gaps) and speaks through Commentator.say(..., who="engineer").
"""
import random
import struct

ME = 0                      # the player's car is always car 0 in Assetto Corsa
RACE, QUALIFY = 2, 1


def num(sec):
    """1.23 -> '1.2', 0.42 -> 'point 4' (how engineers say gaps)."""
    s = "{0:.1f}".format(abs(sec))
    return "point " + s[2:] if s.startswith("0.") else s


def tenths(sec):
    """0.34 -> 'three tenths', 1.2 -> '1.2 seconds'."""
    t = int(round(abs(sec) * 10))
    if t <= 0:
        return "a hundredth or two"
    if t == 1:
        return "a tenth"
    if t < 10:
        return ["", "", "two", "three", "four", "five", "six", "seven", "eight", "nine"][t] + " tenths"
    return "{0:.1f} seconds".format(abs(sec))


def laptime(ms):
    """84321 -> '1:24.3' spoken naturally by the voice ('one twenty-four three')."""
    total = ms / 1000.0
    m = int(total // 60)
    s = total - m * 60
    whole, tenth = int(s), int((s - int(s)) * 10)
    if m:
        return "{0} {1} {2}".format(m, ("oh " + str(whole)) if whole < 10 else whole, tenth)
    return "{0} point {1}".format(whole, tenth)


class Fuel(object):
    """Fuel level from AC's physics shared memory (litres), or None."""

    def __init__(self):
        self.mm = None
        try:
            import mmap
            self.mm = mmap.mmap(0, 64, "acpmf_physics")
        except Exception:
            self.mm = None

    def read(self):
        if not self.mm:
            return None
        try:
            self.mm.seek(0)
            v = struct.unpack_from("<f", self.mm.read(16), 12)[0]
            return v if 0 <= v < 1000 else None
        except Exception:
            return None

    def close(self):
        try:
            if self.mm:
                self.mm.close()
        except Exception:
            pass


class RaceEngineer(object):
    def __init__(self, brain):
        self.b = brain
        self.fuel = Fuel()
        self.reset()

    def reset(self):
        self.last_talk = -999.0
        self.grid_done = False
        self.start_done = False
        self.seen_lap = None
        self.lap_due = None         # when to talk about the lap just finished
        self.pos = None
        self.pos_since = 0.0
        self.pos_said = None
        self.lap_gaps = {}          # lap -> (ahead idx, gap, behind idx, gap)
        self.in_pit = False
        self.inc_said = None        # incident state already talked about
        self.final_done = False
        self.finish_done = False
        self.fuel_at_lap = {}       # lap -> litres at the start of it
        self.fuel_said_lap = -99
        self.delta_lap = -1
        self.out_lap_said = -1
        self.laps_said = set()
        self.prev_best = 0
        self.cur_best = 0
        self.outlap = False
        self.gap_hist = []          # (time, ahead idx, gap, behind idx, gap) every 2 s
        self.last_chat = -999.0
        self.topic_used = {}
        self.last_topic = None

    # ------------------------------------------------------------------ speech
    def say(self, text, mood=1, key="eng", ttl=8.0, urgent=False, now=None):
        """Short team-radio line. Routine calls keep a little space between them."""
        if not urgent and now - self.last_talk < 12:
            return False
        self.last_talk = now
        text = text[:1].upper() + text[1:]
        self.b.say("Radio: " + text, 95 if urgent else 92, ttl, key=key, speech=text,
                   now=now, who="engineer", mood=mood)
        return True

    def pick(self, key, options):
        return self.b.pick("eng_" + key, options)

    def enabled(self):
        return self.b.cfg.engineer and ME in self.b.cars

    # ------------------------------------------------------------------ main
    def update(self, now, order):
        if not self.enabled():
            return
        me = self.b.cars[ME]
        if not self.gap_hist or now - self.gap_hist[-1][0] >= 2.0:
            a, bh = self.ahead_behind(order, me)
            self.gap_hist.append((now, a, self.gap_to(a, ME) if a is not None else None,
                                  bh, self.gap_to(ME, bh) if bh is not None else None))
            self.gap_hist = self.gap_hist[-25:]
        if self.b.session == RACE or self.b.session == -1:
            self.race(now, order, me)
        else:
            self.timed(now, order, me)

    def ahead_behind(self, order, me):
        try:
            i = order.index(ME)
        except ValueError:
            return None, None
        a = order[i - 1] if i > 0 else None
        b = order[i + 1] if i + 1 < len(order) else None
        return a, b

    def gap_to(self, a, b):
        try:
            return self.b.gap_seconds(a, b)
        except Exception:
            return None

    # ------------------------------------------------------------------ race
    def race(self, now, order, me):
        b = self.b
        phase = b.phase
        if phase == "grid":
            if not self.grid_done:
                self.grid_done = True
                laps = " {0} laps today.".format(b.total_laps) if b.total_laps else ""
                t = self.pick("grid", [
                    "Radio check. P{P} on the grid.{L} Good launch, and keep it clean into turn one.",
                    "Okay, radio check. Starting P{P}.{L} Focus on the start, nice and clean.",
                    "Loud and clear. P{P} on the grid.{L} Get a good jump and stay out of trouble.",
                ])
                self.say(t.format(P=me.pos + 1 if me.pos >= 0 else "?", L=laps), 1, "eng_grid", 20, True, now)
            return
        if phase != "racing" and phase != "finished":
            return

        # the start
        if not self.start_done and now - b.race_start_t > 9:
            self.start_done = True
            self.pos, self.pos_said, self.pos_since = me.pos, me.pos, now
            sp = me.start_pos
            if sp is not None and me.pos < sp:
                t = self.pick("start_up", ["Great start! Up to P{P}.", "Good launch, that's P{P} now. Keep it tidy.",
                                           "Nice start, you made up {N}. P{P}."])
            elif sp is not None and me.pos > sp:
                t = self.pick("start_down", ["Okay, lost {N} at the start. No panic, long way to go. P{P}.",
                                             "Tough start, P{P}. Stay calm, the pace is there."])
            else:
                t = self.pick("start_same", ["Good, clean start. P{P}. Settle in.", "Clean getaway, P{P}. Find your rhythm."])
            n = abs(me.pos - sp) if sp is not None else 0
            self.say(t.format(P=me.pos + 1, N=("one place" if n == 1 else "{0} places".format(n))), 2, "eng_start", 8, True, now)
            return

        if me.finished:
            self.finish(now, me)
            return

        self.incidents(now, me, order)
        self.pits(now, me)
        self.positions(now, order, me)
        self.laps(now, order, me)

    def finish(self, now, me):
        if self.finish_done:
            return
        self.finish_done = True
        p = me.pos + 1
        if p == 1:
            t = self.pick("win", ["Yes! Yes! P1! You won it! Fantastic job, mate!",
                                  "That's it! You win! P1! What a drive!"])
            self.say(t, 3, "eng_win", 15, True, now)
            return
        if p <= 3:
            t = self.pick("podium", ["P{P}! That's a podium! Great drive today.",
                                     "Chequered flag, P{P}, on the podium! Really good job."])
            self.say(t.format(P=p), 2, "eng_win", 15, True, now)
            return
        gained = (me.start_pos - me.pos) if me.start_pos is not None else 0
        extra = " Up {0} from the start, good work.".format(gained) if gained > 0 else ""
        t = self.pick("finish", ["That's the flag. P{P}.{X} Bring it back to the pits.",
                                 "Chequered flag, P{P}.{X} Thanks for today."])
        self.say(t.format(P=p, X=extra), 1, "eng_finish", 15, True, now)

    def incidents(self, now, me, order):
        st = me.inc_state
        if st and st != self.inc_said:
            self.inc_said = st
            if st == "stopped":
                t = self.pick("stopped", ["Talk to me, are you okay? Can you get it going?",
                                          "We see you stopped. Are you okay? Get it restarted if you can."])
            elif st == "spin":
                t = self.pick("spin", ["Spin, spin! Careful rejoin, cars coming.",
                                       "Okay, you've spun. Hold the brakes, wait for the gap, then go."])
            else:
                t = self.pick("moment", ["Big moment! You okay?", "Whoa, careful! Stay with it."])
            self.say(t, 3, "eng_inc", 6, True, now)
        elif not st and self.inc_said:
            self.inc_said = None
            t = self.pick("rejoin", ["Okay, you're back. P{P}. Let's go.", "Good, you're going again. P{P}, head down.",
                                     "Car looks okay on telemetry. P{P}, keep going."])
            self.say(t.format(P=me.pos + 1), 1, "eng_rejoin", 8, True, now)

    def pits(self, now, me):
        if me.in_pit != self.in_pit:
            self.in_pit = me.in_pit
            if not me.in_pit and me.lap > 0:
                t = self.pick("pitexit", ["Pit exit, watch the white line. P{P}.",
                                          "Good stop. Out of the pits in P{P}, cold tyres, careful."])
                self.say(t.format(P=me.pos + 1), 1, "eng_pit", 10, True, now)

    def positions(self, now, order, me):
        if me.pos != self.pos:
            self.pos, self.pos_since = me.pos, now
            return
        # announce once the new position has held for 2 seconds (not a flicker)
        if self.pos_said is None or self.pos == self.pos_said or now - self.pos_since < 2:
            return
        gained = self.pos < self.pos_said
        self.pos_said = self.pos
        if me.in_pit or self.inc_said:
            return
        a, bh = self.ahead_behind(order, me)
        if gained:
            nxt = ""
            if a is not None:
                g = self.gap_to(a, ME)
                if g is not None and g < 6:
                    nxt = " Next car is {0}, {1} ahead.".format(self.b.cars[a].short, num(g))
            t = self.pick("gain", ["P{P}. Nice move!{N}", "Good job, that's P{P}.{N}", "Yes, P{P}! Well done.{N}"])
            self.say(t.format(P=self.pos + 1, N=nxt), 2, "eng_pos", 6, True, now)
        else:
            who = self.b.cars[a].short if a is not None else "He"
            t = self.pick("lose", ["{A} got by. P{P}. Stay with him, you'll get chances.",
                                   "Lost one to {A}. P{P}. Keep calm, stay close.",
                                   "P{P}, {A} is through. Tuck in behind, use the tow."])
            self.say(t.format(A=who, P=self.pos + 1), 2, "eng_pos", 6, True, now)

    def laps(self, now, order, me):
        b = self.b
        if self.seen_lap is None:
            self.seen_lap = me.lap
        if me.lap > self.seen_lap:
            self.seen_lap = me.lap
            self.lap_due = now + 1.5            # AC updates the lap time just after the line
            a, bh = self.ahead_behind(order, me)
            ga = self.gap_to(a, ME) if a is not None else None
            gb = self.gap_to(ME, bh) if bh is not None else None
            self.lap_gaps[me.lap] = (a, ga, bh, gb)
            f = self.fuel.read()
            if f is not None:
                self.fuel_at_lap[me.lap] = f
            # last lap: a priority call
            if b.total_laps and me.lap == b.total_laps - 1 and not self.final_done:
                self.final_done = True
                extra = ""
                if a is not None and ga is not None and ga < 1.5:
                    extra = " {0} is {1} ahead, this is your chance!".format(b.cars[a].short, num(ga))
                elif bh is not None and gb is not None and gb < 1.0:
                    extra = " {0} is right behind, defend!".format(b.cars[bh].short)
                t = self.pick("final", ["Last lap. Bring it home.{X}", "Final lap, P{P}. Stay focused.{X}"])
                self.say(t.format(P=me.pos + 1, X=extra), 2, "eng_final", 10, True, now)
                self.lap_due = None
            return
        if self.lap_due is None or now < self.lap_due or me.in_pit or self.inc_said:
            return
        self.lap_due = None
        chat = b.cfg.chattiness
        if chat <= 1 and me.lap % 3:
            return
        if chat == 2 and me.lap % 2:
            return
        parts = self.lap_report(me, order)
        if parts:
            self.say(" ".join(parts[:2]), 1, "eng_lap", 10, False, now)

    def lap_report(self, me, order):
        b = self.b
        parts = []
        lap = me.lap
        if me.last > 0 and lap >= 2:
            if me.last == me.best and b.overall_best and me.best <= b.overall_best:
                parts.append(self.pick("purple", ["{T}, fastest lap of the race!", "Purple lap, {T}. Great job."])
                             .format(T=laptime(me.last)))
            elif me.last == me.best:
                parts.append(self.pick("pb", ["{T}, that's your best.", "{T}. Personal best, nice."])
                             .format(T=laptime(me.last)))
            elif random.random() < 0.45:
                d = (me.last - me.best) / 1000.0
                parts.append("{0}, {1} off your best.".format(laptime(me.last), tenths(d)))
        cur = self.lap_gaps.get(lap)
        prev = self.lap_gaps.get(lap - 1)
        if cur:
            a, ga, bh, gb = cur
            pa, pga, pbh, pgb = prev if prev else (None, None, None, None)
            if gb is not None and pbh == bh and pgb is not None and gb < 2.5 and pgb - gb > 0.15:
                parts.insert(0, self.pick("behind_close", [
                    "{B} is {G} behind, he's quicker, {T} a lap. Watch your mirrors.",
                    "Gap behind is {G} to {B}, and closing. Defend the inside."]).format(
                    B=b.cars[bh].short, G=num(gb), T=tenths(pgb - gb)))
            elif ga is not None and pa == a and pga is not None and ga < 8:
                d = pga - ga
                if d > 0.1:
                    parts.append(self.pick("catch", [
                        "Gap to {A} is {G}. You took {T} out of him that lap.",
                        "{A} is {G} ahead, you're catching, {T} a lap."]).format(
                        A=b.cars[a].short, G=num(ga), T=tenths(d)))
                elif d < -0.15:
                    parts.append("{0} is {1} ahead, he's pulling away a bit, {2} a lap.".format(
                        b.cars[a].short, num(ga), tenths(-d)))
                else:
                    parts.append("Gap to {0} is {1}.".format(b.cars[a].short, num(ga)))
            elif gb is not None and pbh == bh and pgb is not None and gb - pgb > 0.2 and gb < 6:
                parts.append("{0} is {1} behind and dropping back. Good job.".format(b.cars[bh].short, num(gb)))
            if not parts:
                # nothing changed: the plain gap, as engineers give every lap
                if a is not None and ga is not None and ga < 15:
                    parts.append("P{0}. Gap to {1} is {2}.".format(me.pos + 1, b.cars[a].short, num(ga)))
                elif bh is not None and gb is not None and gb < 15:
                    parts.append("P{0}. Gap behind is {1} to {2}.".format(me.pos + 1, num(gb), b.cars[bh].short))
        left = (b.total_laps - lap) if b.total_laps else 0
        if left in (10, 5, 3, 2) and left not in self.laps_said:
            self.laps_said.add(left)
            parts.append("{0} laps to go.".format(left))
        fuel = self.fuel_note(lap, left)
        if fuel:
            parts.append(fuel)
        return parts

    def fuel_note(self, lap, left):
        if left <= 1 or lap - self.fuel_said_lap < 6:
            return ""
        f1, f0 = self.fuel_at_lap.get(lap), self.fuel_at_lap.get(lap - 1)
        if f1 is None or f0 is None:
            return ""
        used = f0 - f1
        if used < 0.05 or used > 20:
            return ""                       # no fuel use in this session, or a refuel
        self.fuel_said_lap = lap
        need = used * left
        if f1 >= need * 1.05:
            return "Fuel is good to the end."
        short = (need - f1) / used
        return "Fuel is tight, about {0} short. Lift and coast into the big stops.".format(
            "a lap" if short <= 1.2 else "{0:.0f} laps".format(short))

    # ------------------------------------------------------------------ practice / qualifying
    def timed(self, now, order, me):
        b = self.b
        if not self.grid_done:
            self.grid_done = True
            kind = "qualifying" if b.session == QUALIFY else "practice"
            mins = int(round(b.time_left / 60.0)) if b.time_left > 0 else 0
            t = " {0} minutes.".format(mins) if mins else ""
            self.say("Radio check, loud and clear. It's {0}.{1} Head out when you're ready.".format(kind, t),
                     1, "eng_hello", 20, True, now)
            self.seen_lap = me.lap
            self.in_pit = me.in_pit
            return
        self.incidents(now, me, order)
        # leaving the pits: out lap
        if me.in_pit != self.in_pit:
            self.in_pit = me.in_pit
            if not me.in_pit:
                self.outlap = True          # the lap now starting is an out lap: no lap-time call
            if not me.in_pit and self.out_lap_said != me.lap:
                self.out_lap_said = me.lap
                self.say(self.pick("outlap", ["Out lap. Build the tyre temperature, track is clear.",
                                              "Okay, out lap. Get some heat in the tyres and brakes."]),
                         1, "eng_out", 10, True, now)
        if me.lap > self.seen_lap:
            self.seen_lap = me.lap
            self.prev_best = self.cur_best
            if self.outlap:
                self.outlap = False         # that was the out lap
            else:
                self.lap_due = now + 1.5
            return
        self.cur_best = me.best
        if self.lap_due is not None and now >= self.lap_due:
            self.lap_due = None
            self.timed_lap(now, me)
            return
        # live delta once per flying lap, around halfway
        if b.cfg.chattiness >= 2 and self.delta_lap != me.lap and 0.45 < me.spline < 0.6 and not me.in_pit:
            d = b.live_delta(me, now)
            if d is not None and abs(d) >= 0.1:
                self.delta_lap = me.lap
                if d < 0:
                    self.say(self.pick("up", ["You're up {T}. Keep it going.", "Up {T} on your best, nice."])
                             .format(T=tenths(d)), 1, "eng_delta", 4, False, now)
                else:
                    self.say(self.pick("down", ["Down {T} on your best.", "You're {T} down. Clean up the next sector."])
                             .format(T=tenths(d)), 1, "eng_delta", 4, False, now)

    def timed_lap(self, now, me):
        b = self.b
        if me.last <= 0 or me.in_pit:
            return
        ranking = b.timed_ranking()
        rank = next((i for i, c in enumerate(ranking) if c.idx == ME), None)
        top = ranking[0].best if ranking else 0
        improved = me.last == me.best and (not self.prev_best or me.best < self.prev_best)
        T = laptime(me.last)
        if improved and rank is not None:
            if rank == 0:
                txt = self.pick("pole", ["{T}! That's P1, top of the times!", "{T}, P1! Great lap!"]).format(T=T)
                self.say(txt, 2, "eng_lap", 10, True, now)
                return
            gap = (me.best - top) / 1000.0
            txt = "{0}, P{1}. {2} off the top.".format(T, rank + 1, tenths(gap))
            if self.prev_best:
                txt += " Improved by {0}.".format(tenths((self.prev_best - me.best) / 1000.0))
            self.say(txt, 1, "eng_lap", 10, True, now)
        else:
            d = (me.last - me.best) / 1000.0 if me.best > 0 else 0
            self.say("{0}, no improvement. {1} off your best.".format(T, tenths(d)), 0, "eng_lap", 10, False, now)

    # ------------------------------------------------------------------ quiet moments
    # The commentator offers his quiet-moment slots; the engineer takes one every so
    # often instead (so the total talk, and the work for the voice, stay the same).
    CHAT_EVERY = {1: None, 2: 35.0, 3: 16.0}
    TOPIC_COOLDOWN = {"ahead": 25, "behind": 30, "delta": 30, "leader": 90, "tyres": 90,
                      "pace": 75, "fuel": 120, "laps": 100, "time": 240, "session": 60, "encourage": 70}

    def chat(self, now, order):
        """Called in the commentator's quiet moments. True if the engineer spoke."""
        if not self.enabled():
            return False
        every = self.CHAT_EVERY.get(self.b.cfg.chattiness)
        if every is None or now - self.last_chat < every or now - self.last_talk < 10:
            return False
        me = self.b.cars[ME]
        if me.in_pit or me.finished or self.inc_said or me.speed < 30:
            return False
        race = self.b.session == RACE or self.b.session == -1
        if race and (self.b.phase != "racing" or now - self.b.race_start_t < 25):
            return False
        if race:
            topics = [("ahead", 4), ("behind", 3), ("delta", 2), ("leader", 1), ("tyres", 1.5),
                      ("pace", 1.5), ("fuel", 1), ("laps", 1), ("encourage", 1)]
        else:
            topics = [("delta", 4), ("session", 3), ("time", 1.5), ("tyres", 1.5), ("encourage", 1)]
        pool = [t for t in topics if t[0] != self.last_topic
                and now - self.topic_used.get(t[0], -999) >= self.TOPIC_COOLDOWN.get(t[0], 30)]
        while pool:
            total = sum(w for _, w in pool)
            r = random.random() * total
            for t in pool:
                r -= t[1]
                if r <= 0:
                    break
            pool.remove(t)
            text = getattr(self, "topic_" + t[0])(now, order, me)
            if text:
                self.last_chat = now
                self.last_topic = t[0]
                self.topic_used[t[0]] = now
                return self.say(text, 1, "eng_chat", 8, True, now)
        return False

    def trend(self, now, which):
        """(idx, gap now, change over about 20 s, + = growing) for the car ahead (1) or behind (3)."""
        if not self.gap_hist:
            return None, None, None
        cur = self.gap_hist[-1]
        idx, g = cur[which], cur[which + 1]
        if idx is None or g is None:
            return None, None, None
        old = [h for h in self.gap_hist if now - h[0] >= 18 and h[which] == idx and h[which + 1] is not None]
        return idx, g, (g - old[-1][which + 1]) if old else None

    def topic_ahead(self, now, order, me):
        a, g, d = self.trend(now, 1)
        if a is None or g > 12:
            return None
        A = self.b.cars[a].short
        if d is not None and d < -0.15:
            return self.pick("c_close", ["{A} is {G} ahead. You're closing, {T} in the last twenty seconds.",
                                         "Gap to {A} coming down, {G} now. Keep pushing."]).format(A=A, G=num(g), T=tenths(d))
        if d is not None and d > 0.2:
            return "{0} is {1} ahead, he's pulling away a little. Stay with him.".format(A, num(g))
        if g < 0.15:
            return "You're right with {0}, side by side. Be brave.".format(A)
        if g < 1.0:
            return self.pick("c_dirty", ["You're right with {A}, {G}. Be patient, he'll make a mistake.",
                                         "{G} to {A}. Get a good exit and you can have a look."]).format(A=A, G=num(g))
        return self.pick("c_hold", ["Gap to {A} holding at {G}.", "{A} is {G} up the road."]).format(A=A, G=num(g))

    def topic_behind(self, now, order, me):
        bh, g, d = self.trend(now, 3)
        if bh is None or g > 8:
            return None
        B = self.b.cars[bh].short
        if d is not None and d < -0.15:
            return "{0} is {1} behind and closing, {2} in twenty seconds. Watch your mirrors.".format(B, num(g), tenths(d))
        if d is not None and d > 0.2:
            return "{0} is dropping back, {1} behind now. Good job.".format(B, num(g))
        if g < 0.15:
            return "{0} is right alongside. Hold your line.".format(B)
        if g < 0.8:
            return "{0} is right on your gearbox, {1}. Cover the inside.".format(B, num(g))
        return "Gap behind is {0} to {1}.".format(num(g), B)

    def topic_delta(self, now, order, me):
        d = self.b.live_delta(me, now)
        if d is None or abs(d) < 0.05:
            return None
        if d < 0:
            return self.pick("c_up", ["You're up {T} on your best lap right now.",
                                      "Up {T} on your best. Good lap so far."]).format(T=tenths(d))
        return self.pick("c_down", ["You're {T} down on your best this lap.",
                                    "Down {T} on your best. Clean up the next corners."]).format(T=tenths(d))

    def topic_leader(self, now, order, me):
        if not order or order[0] == ME:
            return None
        g = self.gap_to(order[0], ME)
        if g is None or g > 60:
            return None
        return "Leader is {0}, {1} seconds up the road.".format(self.b.cars[order[0]].short, "{0:.0f}".format(g) if g >= 10 else num(g))

    def topic_tyres(self, now, order, me):
        try:
            import ac, acsys
            t = list(ac.getCarState(ME, acsys.CS.CurrentTyresCoreTemp))
        except Exception:
            return None
        if len(t) < 4 or not all(10 < x < 200 for x in t):
            return None
        avg, hot = sum(t) / 4.0, max(t)
        if avg < 60:
            return "Tyres are still a bit cold. Keep working them."
        if hot > 105:
            front = max(t[0], t[1]) >= max(t[2], t[3])
            return "{0} are running hot. Look after them through the fast stuff.".format("Fronts" if front else "Rears")
        return self.pick("c_tyres", ["Tyre temps look good, all in the window.", "Tyres are in the window. You can push."])

    def topic_pace(self, now, order, me):
        laps = [c.last for c in self.b.cars.values() if c.last > 0 and c.idx != ME]
        if me.last <= 0 or len(laps) < 3:
            return None
        laps.sort()
        faster = sum(1 for x in laps if x < me.last)
        if faster <= len(laps) // 4:
            return "Your pace is strong, one of the quickest out there. Keep it up."
        if faster >= len(laps) * 3 // 4:
            return "We're a bit slow on that last lap. Smooth inputs, focus on your exits."
        return "Pace is okay. Keep it consistent."

    def topic_fuel(self, now, order, me):
        f = self.fuel.read()
        if f is None or not self.fuel_at_lap or len(self.fuel_at_lap) < 2:
            return None
        laps = sorted(self.fuel_at_lap)
        used = (self.fuel_at_lap[laps[0]] - self.fuel_at_lap[laps[-1]]) / max(1, laps[-1] - laps[0])
        if used < 0.05:
            return None
        return "Fuel check: about {0:.0f} laps in the tank.".format(f / used)

    def topic_laps(self, now, order, me):
        b = self.b
        if not b.total_laps:
            return None
        left = b.total_laps - me.lap
        if left < 2:
            return None
        return self.pick("c_laps", ["{N} laps to go. Keep it clean.", "{N} to go. Stay focused."]).format(N=left)

    def topic_session(self, now, order, me):
        ranking = self.b.timed_ranking()
        rank = next((i for i, c in enumerate(ranking) if c.idx == ME), None)
        if rank is None:
            return None
        if rank == 0:
            return "You're still P1. Nobody's beaten your time."
        gap = (me.best - ranking[0].best) / 1000.0
        return "You're P{0}, {1} off the top.".format(rank + 1, tenths(gap))

    def topic_time(self, now, order, me):
        tl = self.b.time_left
        if tl is None or tl <= 60:
            return None
        return "{0} minutes left in the session.".format(int(tl // 60))

    def topic_encourage(self, now, order, me):
        return self.pick("c_enc", ["Looking good. Keep it clean.", "Nice and smooth, keep doing what you're doing.",
                                   "Good job so far. Stay focused.", "Everything looks good on the car. Keep going."])

    def close(self):
        self.fuel.close()
