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

import coach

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


NO_FLAG, BLUE, YELLOW, BLACK, WHITE, CHEQUERED, PENALTY = range(7)


class Telemetry(object):
    """The player's car from AC's shared memory: fuel, damage, tyres off the
    track (physics page), flags and penalties (graphics page). Offsets are
    those of AC's SPageFilePhysics / SPageFileGraphic (pack 4)."""

    def __init__(self):
        self.phys = self.page(252, "acpmf_physics")
        self.graph = self.page(280, "acpmf_graphics")

    @staticmethod
    def page(size, name):
        try:
            import mmap
            return mmap.mmap(0, size, name)
        except Exception:
            return None

    def _get(self, mm, fmt, offset):
        if not mm:
            return None
        try:
            return struct.unpack(fmt, mm[offset:offset + struct.calcsize(fmt)])
        except Exception:
            return None

    def read(self):
        """Fuel in litres, or None."""
        v = self._get(self.phys, "<f", 12)
        return v[0] if v and 0 <= v[0] < 1000 else None

    def damage(self):
        """[front, rear, left, right, centre] body damage (0 = none), or None."""
        v = self._get(self.phys, "<5f", 224)
        return list(v) if v and all(0 <= x < 100000 for x in v) else None

    def tyres_out(self):
        v = self._get(self.phys, "<i", 244)
        return v[0] if v and 0 <= v[0] <= 4 else 0

    def flag(self):
        v = self._get(self.graph, "<i", 268)
        return v[0] if v and 0 <= v[0] <= 6 else NO_FLAG

    def penalty(self):
        """Penalty time in seconds shown by the game (0 = none)."""
        v = self._get(self.graph, "<f", 264)
        return v[0] if v and 0 <= v[0] < 1000 else 0.0

    def close(self):
        for mm in (self.phys, self.graph):
            try:
                if mm:
                    mm.close()
            except Exception:
                pass


class RaceEngineer(object):
    def __init__(self, brain):
        self.b = brain
        self.fuel = Telemetry()     # fuel, damage, flags, track limits
        self.log = lambda msg: None # the app sets its log here
        self.coach = coach.Coach()  # corner times and lap log of the player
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
        self.flag = NO_FLAG
        self.flag_since = 0.0
        self.blue_said = -999.0
        self.yellow_said = -999.0
        self.black_said = -999.0
        self.yellow_seen = set()    # (car, incident time) already warned about
        self.penalty = None
        self.pen_flag = False
        self.cuts = 0               # times off the track (3+ wheels out)
        self.cut_on = False
        self.cut_since = None
        self.cut_where = ""
        self.dmg_base = None        # damage already talked about
        self.dmg_seen = None
        self.dmg_at = None
        self.dmg_said = -999.0
        self.dmg_heavy = False
        self.box_said = False
        self.push_lap = -99
        self.flag_lap = None        # laps we had done when the leader finished
        self.finish_at = None
        self.review_done = False
        self.coach.reset()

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
        try:
            self.coach.feed(now, me, self.b.tmap, self.traffic(me), self.fuel.tyres_out() >= 3,
                            me.inc_state, self.at(ME) if me.inc_state else "")
        except Exception as e:
            self.log("coach error: " + repr(e))
        if self.b.session == RACE or self.b.session == -1:
            self.race(now, order, me)
        else:
            self.timed(now, order, me)

    def traffic(self, me):
        """A car close enough up the road to hold us up: this part of the lap says little."""
        reach = max(12.0, me.speed / 3.6 * 0.6)
        return any(i != ME and not c.in_pit and 0 < self.metres(ME, i) < reach for i, c in self.b.cars.items())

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

        if phase == "finished" and self.flag_lap is None:
            self.flag_lap = me.lap
        # a lapped car finishes when it next crosses the line
        if me.finished or (self.flag_lap is not None and me.lap > self.flag_lap):
            self.finish(now, me)
            self.review(now, me, order)
            return

        self.incidents(now, me, order)
        self.flags(now, order, me)
        self.limits(now, me)
        self.damage(now, me)
        self.pits(now, me)
        self.positions(now, order, me)
        self.laps(now, order, me)

    def finish(self, now, me):
        if self.finish_done:
            return
        self.finish_done = True
        self.finish_at = now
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
        extra = self.b.alt(" Up {0} from the start, good work.").format(gained) if gained > 0 else ""
        t = self.pick("finish", ["That's the flag. P{P}.{X} Bring it back to the pits.",
                                 "Chequered flag, P{P}.{X} Thanks for today."])
        self.say(t.format(P=p, X=extra), 1, "eng_finish", 15, True, now)

    ADVICE = {"later": ("co_later", ["Brake a bit later there.", "You can brake later, you've done it before."]),
              "earlier": ("co_earlier", ["You're braking too deep. A bit earlier, and use the exit.",
                                         "Brake a touch earlier and get a better exit."]),
              "middle": ("co_middle", ["Carry more speed through the middle.", "Come off the brakes sooner and let it roll."]),
              "exit": ("co_exit", ["Get on the power earlier.", "Work on the exit, it carries all the way down the next straight."])}

    def advice(self, kind):
        return " " + self.pick(*self.ADVICE[kind]) if kind in self.ADVICE else ""

    def review(self, now, me, order):
        """About ten seconds after the flag: the race in roughly twenty seconds."""
        if self.review_done or not self.b.cfg.race_review or now - self.finish_at < 10 or me.speed < 0:
            return
        self.review_done = True
        co, parts = self.coach, []
        # how it went
        sp, P = me.start_pos, me.pos + 1
        if sp is not None:
            n = abs(sp - me.pos)
            N = "one place" if n == 1 else "{0} places".format(n)
            key, opts = (("rv_up", ["Okay, quick review. P{S} to P{P}, that's {N} gained."]) if me.pos < sp else
                         ("rv_down", ["Okay, quick review. We started P{S} and finished P{P}, so {N} lost."]) if me.pos > sp else
                         ("rv_same", ["Okay, quick review. We started P{P} and finished P{P}."]))
            first = self.pick(key, opts).format(S=sp + 1, P=P, N=N)
        else:
            first = self.b.alt("Okay, quick review. P{0} at the flag.").format(P)
        if me.best > 0:
            top = min(c.best for c in self.b.cars.values() if c.best > 0)
            if me.best <= top:
                first += self.pick("rv_fast", [" Best lap {T}, the fastest of the race."]).format(T=laptime(me.best))
            else:
                first += self.pick("rv_best", [" Best lap {T}, {G} off the fastest."]).format(
                    T=laptime(me.best), G=tenths((me.best - top) / 1000.0))
        parts.append(first)
        # where the time went, and one thing to work on
        text = ""
        cost, work = co.costly(), co.work_on()
        if cost:
            kind, where, lost = cost
            key, opts = {"pit": ("rv_pit", ["The stop cost about {N} seconds."]),
                         "stopped": ("rv_stop", ["Stopping{W} cost about {N} seconds."])}.get(
                kind, ("rv_spin", ["The moment{W} cost about {N} seconds."]))
            text = self.pick(key, opts).format(W=where, N=int(round(lost))) + " "
        spread = co.spread()
        if work:
            name, loss, kind = work
            text += self.pick("rv_work", ["One thing to work on: {C}, about {T} a lap in it."]).format(
                C=name, T=tenths(loss)) + self.advice(kind)
        elif self.cuts >= 4:
            text += self.pick("rv_limits", ["One thing to work on: track limits. We were off {N} times."]).format(N=self.cuts)
        elif sum(1 for l in co.laps if l.slip) >= 2:
            text += self.pick("rv_clean", ["One thing to work on: a clean race. The pace is there."])
        elif spread is not None and spread < 1.0:
            text += self.pick("rv_steady", ["Very consistent, all your clean laps within {T}."]).format(T=tenths(spread))
        if text:
            parts.append(text.strip())
        # the championship
        story = getattr(self.b, "story", None)
        res = story.result(order, ME) if story else None
        if res:
            pts, rank, gap = res
            X = "no points" if pts == 0 else "one point" if pts == 1 else "{0} points".format(pts)
            if rank == 0:
                parts.append(self.pick("rv_ch1", ["That's {X}, and we lead the championship."]).format(X=X))
            else:
                parts.append(self.pick("rv_ch", ["That's {X}. P{R} in the championship, {G} off the top."]).format(
                    X=X, R=rank + 1, G="1 point" if gap == 1 else "level on points" if gap == 0 else "{0} points".format(gap)
                    ).replace("level on points off the top", "level on points with the top"))
        for i, t in enumerate(parts):
            self.say(t, 1, "eng_review{0}".format(i), 60, True, now)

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
            opts = ["Okay, you're back. P{P}. Let's go.", "Good, you're going again. P{P}, head down."]
            if not self.dmg_heavy:
                opts.append("Car looks okay on telemetry. P{P}, keep going.")
            t = self.pick("rejoin", opts)
            self.say(t.format(P=me.pos + 1), 1, "eng_rejoin", 8, True, now)

    # ------------------------------------------------------------------ flags, limits, damage
    def metres(self, frm, to):
        """How far car `to` is ahead of car `frm` along the track, in metres."""
        tm = self.b.tmap
        L = tm.length if tm is not None and getattr(tm, "ok", False) and tm.length else 4000.0
        return ((self.b.cars[to].spline - self.b.cars[frm].spline) % 1.0) * L

    def at(self, idx):
        """' at Turn 5' / ' on the main straight' for car idx, or ''."""
        w = self.b.where(idx)
        for pre in ("into ", "out of "):
            if w.startswith(pre):
                w = "at " + w[len(pre):]
        return " " + w if w else ""

    def flags(self, now, order, me):
        b, tel = self.b, self.fuel
        f = tel.flag()
        if f != self.flag:
            self.flag, self.flag_since = f, now
        steady = now - self.flag_since > 0.5
        # blue flag: being lapped
        if f == BLUE and steady and now - self.blue_said > 40:
            self.blue_said = now
            lapper, best = None, None
            for i, c in b.cars.items():
                if i == ME or c.in_pit or c.dist <= me.dist + 0.5:
                    continue
                d = self.metres(i, ME)              # how far behind us he is
                if d < 400 and (best is None or d < best):
                    lapper, best = i, d
            if lapper is not None:
                t = self.pick("blue_n", ["Blue flag. {A} is coming through to lap you, let him by.",
                                         "Blue flags, {A} behind is a lap up. Give him room, don't fight him."])
                t = t.format(A=b.cars[lapper].short)
            else:
                t = self.pick("blue", ["Blue flag. Faster car behind, let him through when it's safe.",
                                       "Blue flags for you. Let him by and lose as little time as you can."])
            self.say(t, 2, "eng_flag", 12, True, now)
            return
        if f == BLACK and steady and now - self.black_said > 60:
            self.black_said = now
            self.say(self.b.alt("Black flag. We're being called in, box this lap."), 3, "eng_flag", 12, True, now)
            return
        # penalties
        p = tel.penalty()
        if self.penalty is None:
            self.penalty = p
        if p > self.penalty + 0.5:
            self.say(self.pick("pen", ["That's a {N} second penalty. Keep it clean from here.",
                                       "We've been given {N} seconds. Stay calm, clean laps now."])
                     .format(N=int(round(p - self.penalty))), 2, "eng_pen", 12, True, now)
            self.penalty = p
            self.pen_flag = True
            return
        if p < self.penalty:
            self.penalty = p                        # served
        if f == PENALTY and steady and not self.pen_flag:
            self.pen_flag = True
            self.say(self.b.alt("We've got a penalty. Check the screen, and keep it clean."), 2, "eng_pen", 12, True, now)
            return
        if f != PENALTY and p <= 0:
            self.pen_flag = False
        # a car in trouble ahead of us: our own yellow flag, with where and who
        if me.in_pit or self.inc_said:
            return
        for i, c in b.cars.items():
            if i == ME or c.inc_state not in ("stopped", "spin") or now - c.inc_at > 20:
                continue
            key = (i, round(c.inc_at, 1))
            if key in self.yellow_seen:
                continue
            d = self.metres(ME, i)
            if 60 < d < 1500:
                self.yellow_seen.add(key)
                self.yellow_said = now
                t = self.pick("yellow_n", ["Yellow flag{W}, {A} has {X}. Careful, no overtaking.",
                                           "Careful, yellow{W}. {A} has {X}, slow car ahead."])
                self.say(t.format(W=self.at(i) or " ahead", A=c.short,
                                  X="stopped" if c.inc_state == "stopped" else "spun"), 3, "eng_yellow", 10, True, now)
                return
        if f == YELLOW and steady and now - self.yellow_said > 45:
            self.yellow_said = now
            self.say(self.pick("yellow", ["Yellow flag. Careful, no overtaking.",
                                          "Yellow flags, lift a little, no overtaking."]), 2, "eng_yellow", 10, True, now)

    CUT_WORDS = {2: ("twice", "two"), 4: ("four times", "four"), 6: ("six times", "six")}

    def limits(self, now, me):
        off = (self.fuel.tyres_out() >= 3 and me.speed > 40 and not me.in_pit
               and not me.inc_state and not self.inc_said)
        if not off:
            self.cut_since = None
            self.cut_on = False
            return
        if self.cut_since is None:
            self.cut_since, self.cut_where = now, self.at(ME)
        elif not self.cut_on and now - self.cut_since > 0.3:
            self.cut_on = True
            self.cuts += 1
            words = self.CUT_WORDS.get(self.cuts)
            if words:
                t = self.pick("limits", ["That's {N} off the track{W}. Watch the track limits.",
                                         "Track limits{W}, that's {K} now. Keep it inside the white lines."])
                self.say(t.format(N=words[0], K=words[1], W=self.cut_where), 2, "eng_limits", 10, True, now)

    PARTS = ["front", "rear", "left-side", "right-side", "floor"]

    def damage(self, now, me):
        d = self.fuel.damage()
        if d is None:
            return
        if self.dmg_base is None or sum(d) < sum(self.dmg_seen) - 1:
            self.dmg_base = self.dmg_seen = d       # first look, or repaired in the pits
            self.dmg_at = None
            return
        if sum(d) > sum(self.dmg_seen) + 0.5:
            self.dmg_seen, self.dmg_at = d, now     # still changing: wait until it settles
            return
        if self.dmg_at is None or now - self.dmg_at < 1.5:
            return
        self.dmg_at = None
        new = [x - y for x, y in zip(d, self.dmg_base)]
        self.dmg_base = d
        hit = sum(new)
        self.log("damage +{0:.1f} (now {1})".format(hit, ", ".join("{0:.1f}".format(x) for x in d)))
        if hit < 3 or now - self.dmg_said < 15 or self.inc_said == "stopped":
            return
        self.dmg_said = now
        part = self.PARTS[max(range(5), key=lambda k: new[k])]
        b = self.b
        left = (b.total_laps - me.lap) if b.total_laps else 0
        if hit < 15:
            t = self.pick("dmg1", ["Light {R} damage, the car looks okay. Keep going.",
                                   "Small hit, a bit of {R} damage. Nothing serious."])
            mood = 1
        elif hit < 45:
            t = self.pick("dmg2", ["We've got {R} damage. You'll feel it, adjust your lines.",
                                   "Okay, {R} damage on the car. Still driveable, careful in the quick corners."])
            mood = 2
        else:
            self.dmg_heavy = True
            t = self.pick("dmg3", ["That's heavy {R} damage. Take it easy and see how the car feels.",
                                   "Big hit, heavy {R} damage. Nurse it for now."])
            if left >= 3 and not self.box_said:
                self.box_said = True
                t += self.b.alt(" Box this lap if it doesn't feel right, we'll fix it.")
            mood = 3
        self.say(t.format(R=part), mood, "eng_dmg", 10, True, now)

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
                    nxt = self.b.alt(" Next car is {0}, {1} ahead.").format(self.b.cars[a].short, num(g))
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
                if self.fuel_box(now, me):
                    return
            # last lap: a priority call
            if b.total_laps and me.lap == b.total_laps - 1 and not self.final_done:
                self.final_done = True
                extra = ""
                if a is not None and ga is not None and ga < 1.5:
                    extra = self.b.alt(" {0} is {1} ahead, this is your chance!").format(b.cars[a].short, num(ga))
                elif bh is not None and gb is not None and gb < 1.0:
                    extra = self.b.alt(" {0} is right behind, defend!").format(b.cars[bh].short)
                t = self.pick("final", ["Last lap. Bring it home.{X}", "Final lap, P{P}. Stay focused.{X}"])
                self.say(t.format(P=me.pos + 1, X=extra), 2, "eng_final", 10, True, now)
                self.lap_due = None
            return
        if self.lap_due is None or now < self.lap_due or me.in_pit or self.inc_said:
            return
        self.lap_due = None
        push = self.push_call(me, order)
        if push:
            self.say(push, 2, "eng_push", 10, True, now)
            return
        chat = b.cfg.chattiness
        if chat <= 1 and me.lap % 3:
            return
        if chat == 2 and me.lap % 2:
            return
        parts = self.lap_report(me, order)
        if parts:
            self.say(" ".join(parts[:2]), 1, "eng_lap", 10, False, now)

    def push_call(self, me, order):
        """The car ahead is struggling (push now) or the one behind is quicker (defend)."""
        b = self.b
        if me.lap - self.push_lap < 3 or me.last <= 0 or me.lap < 2:
            return None
        a, bh = self.ahead_behind(order, me)
        if a is not None:
            ca, ga = b.cars[a], self.gap_to(a, ME)
            if (ca.last > 0 and not ca.in_pit and ga is not None and 0.3 < ga < 3.0
                    and ca.last - me.last >= 400):
                self.push_lap = me.lap
                return self.pick("push", [
                    "{A} is struggling, his last lap was {T} slower. Push now, you can get him!",
                    "{A} is in trouble, {T} off your pace. Go now, {G} to him!"]).format(
                    A=ca.short, T=tenths((ca.last - me.last) / 1000.0), G=num(ga))
        if bh is not None:
            cb, gb = b.cars[bh], self.gap_to(ME, bh)
            if cb.last > 0 and not cb.in_pit and gb is not None and gb < 1.5 and me.last - cb.last >= 400:
                self.push_lap = me.lap
                return self.pick("defend", [
                    "{B} is quicker, {T} last lap. Defend, cover the inside.",
                    "Heads up, {B} is {T} a lap faster and {G} behind. Defend."]).format(
                    B=cb.short, T=tenths((me.last - cb.last) / 1000.0), G=num(gb))
        return None

    def fuel_box(self, now, me):
        """Not enough fuel to finish and about a lap left in the tank: box."""
        b = self.b
        lap = me.lap
        left = (b.total_laps - lap) if b.total_laps else 0
        f1, f0 = self.fuel_at_lap.get(lap), self.fuel_at_lap.get(lap - 1)
        if self.box_said or left < 1 or f1 is None or f0 is None or me.in_pit:
            return False
        used = f0 - f1
        if used < 0.05 or used > 20:
            return False
        in_tank = f1 / used
        if in_tank < 1.6 and in_tank < left - 0.2:
            self.box_said = True
            self.say(self.b.alt("Box, box. Box this lap for fuel, we can't make it to the end."), 3, "eng_box", 15, True, now)
            return True
        return False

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
                parts.append(self.b.alt("{0}, {1} off your best.").format(laptime(me.last), tenths(d)))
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
                    parts.append(self.b.alt("{0} is {1} ahead, he's pulling away a bit, {2} a lap.").format(
                        b.cars[a].short, num(ga), tenths(-d)))
                else:
                    parts.append(self.b.alt("Gap to {0} is {1}.").format(b.cars[a].short, num(ga)))
            elif gb is not None and pbh == bh and pgb is not None and gb - pgb > 0.2 and gb < 6:
                parts.append(self.b.alt("{0} is {1} behind and dropping back. Good job.").format(b.cars[bh].short, num(gb)))
            if not parts:
                # nothing changed: the plain gap, as engineers give every lap
                if a is not None and ga is not None and ga < 15:
                    parts.append(self.b.alt("P{0}. Gap to {1} is {2}.").format(me.pos + 1, b.cars[a].short, num(ga)))
                elif bh is not None and gb is not None and gb < 15:
                    parts.append(self.b.alt("P{0}. Gap behind is {1} to {2}.").format(me.pos + 1, num(gb), b.cars[bh].short))
        left = (b.total_laps - lap) if b.total_laps else 0
        if left in (10, 5, 3, 2) and left not in self.laps_said:
            self.laps_said.add(left)
            parts.append(self.b.alt("{0} laps to go.").format(left))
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
            return self.b.alt("Fuel is good to the end.")
        short = (need - f1) / used
        return self.b.alt("Fuel is tight, about {0} short. Lift and coast into the big stops.").format(
            "a lap" if short <= 1.2 else "{0:.0f} laps".format(short))

    # ------------------------------------------------------------------ practice / qualifying
    def timed(self, now, order, me):
        b = self.b
        if not self.grid_done:
            self.grid_done = True
            kind = "qualifying" if b.session == QUALIFY else "practice"
            mins = int(round(b.time_left / 60.0)) if b.time_left > 0 else 0
            t = " {0} minutes.".format(mins) if mins else ""
            self.say(self.b.alt("Radio check, loud and clear. It's {0}.{1} Head out when you're ready.").format(kind, t),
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
            txt = self.b.alt("{0}, P{1}. {2} off the top.").format(T, rank + 1, tenths(gap))
            if self.prev_best:
                txt += self.b.alt(" Improved by {0}.").format(tenths((self.prev_best - me.best) / 1000.0))
            self.say(txt, 1, "eng_lap", 10, True, now)
        else:
            d = (me.last - me.best) / 1000.0 if me.best > 0 else 0
            t = self.b.alt("{0}, no improvement. {1} off your best.").format(T, tenths(d))
            lost = self.coach.lap_loss() if b.cfg.coaching else None
            if lost:
                t += self.pick("co_lap", [" You lost {T} at {C}.", " Most of it at {C}, {T}."]).format(C=lost[0], T=tenths(lost[1]))
            self.say(t, 0, "eng_lap", 10, False, now)

    # ------------------------------------------------------------------ quiet moments
    # The commentator offers his quiet-moment slots; the engineer takes one every so
    # often instead (so the total talk, and the work for the voice, stay the same).
    CHAT_EVERY = {1: None, 2: 35.0, 3: 16.0}
    TOPIC_COOLDOWN = {"coach": 45, "pit_status": 60, "pit_target": 70, "pit_behind": 90, "pit_time": 90, "pit_track": 60,
                      "pit_fuel": 240, "pit_wait": 75, "ahead": 25, "behind": 30, "delta": 30, "leader": 90, "tyres": 90,
                      "pace": 75, "fuel": 120, "laps": 100, "time": 240, "session": 60, "encourage": 70}

    def chat(self, now, order):
        """Called in the commentator's quiet moments. True if the engineer spoke."""
        if not self.enabled():
            return False
        every = self.CHAT_EVERY.get(self.b.cfg.chattiness)
        if every is None or now - self.last_chat < every or now - self.last_talk < 10:
            return False
        me = self.b.cars[ME]
        race = self.b.session == RACE or self.b.session == -1
        waiting = me.in_pit and not race and self.grid_done and self.b.time_left != 0
        if not waiting and (me.in_pit or me.finished or self.inc_said or me.speed < 30):
            return False
        if race and (self.b.phase != "racing" or now - self.b.race_start_t < 25):
            return False
        if waiting:
            topics = [("pit_status", 3), ("pit_target", 2), ("pit_behind", 2), ("pit_time", 2),
                      ("pit_track", 2), ("pit_fuel", 1), ("pit_wait", 1.5), ("coach", 4)]
        elif race:
            topics = [("ahead", 4), ("behind", 3), ("delta", 2), ("leader", 1), ("tyres", 1.5),
                      ("pace", 1.5), ("fuel", 1), ("laps", 1), ("encourage", 1), ("coach", 6)]
        else:
            topics = [("coach", 6), ("delta", 4), ("session", 3), ("time", 1.5), ("tyres", 1.5), ("encourage", 1)]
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
            return self.b.alt("{0} is {1} ahead, he's pulling away a little. Stay with him.").format(A, num(g))
        if g < 0.15:
            return self.b.alt("You're right with {0}, side by side. Be brave.").format(A)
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
            return self.b.alt("{0} is {1} behind and closing, {2} in twenty seconds. Watch your mirrors.").format(B, num(g), tenths(d))
        if d is not None and d > 0.2:
            return self.b.alt("{0} is dropping back, {1} behind now. Good job.").format(B, num(g))
        if g < 0.15:
            return self.b.alt("{0} is right alongside. Hold your line.").format(B)
        if g < 0.8:
            return self.b.alt("{0} is right on your gearbox, {1}. Cover the inside.").format(B, num(g))
        return self.b.alt("Gap behind is {0} to {1}.").format(num(g), B)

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
        return self.b.alt("Leader is {0}, {1} seconds up the road.").format(self.b.cars[order[0]].short, "{0:.0f}".format(g) if g >= 10 else num(g))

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
            return self.b.alt("Tyres are still a bit cold. Keep working them.")
        if hot > 105:
            front = max(t[0], t[1]) >= max(t[2], t[3])
            return self.b.alt("{0} are running hot. Look after them through the fast stuff.").format("Fronts" if front else "Rears")
        return self.pick("c_tyres", ["Tyre temps look good, all in the window.", "Tyres are in the window. You can push."])

    def topic_pace(self, now, order, me):
        laps = [c.last for c in self.b.cars.values() if c.last > 0 and c.idx != ME]
        if me.last <= 0 or len(laps) < 3:
            return None
        laps.sort()
        faster = sum(1 for x in laps if x < me.last)
        if faster <= len(laps) // 4:
            return self.b.alt("Your pace is strong, one of the quickest out there. Keep it up.")
        if faster >= len(laps) * 3 // 4:
            return self.b.alt("We're a bit slow on that last lap. Smooth inputs, focus on your exits.")
        return self.b.alt("Pace is okay. Keep it consistent.")

    def topic_fuel(self, now, order, me):
        f = self.fuel.read()
        if f is None or not self.fuel_at_lap or len(self.fuel_at_lap) < 2:
            return None
        laps = sorted(self.fuel_at_lap)
        used = (self.fuel_at_lap[laps[0]] - self.fuel_at_lap[laps[-1]]) / max(1, laps[-1] - laps[0])
        if used < 0.05 or f / used < 1.5:
            return None                     # nothing to say, or the box call has it
        n = int(round(f / used))
        return self.b.alt("Fuel check: about {0} laps in the tank.").format(n) if n != 1 else self.b.alt("Fuel check: about a lap left in the tank.")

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
            return self.b.alt("You're still P1. Nobody's beaten your time.")
        gap = (me.best - ranking[0].best) / 1000.0
        return self.b.alt("You're P{0}, {1} off the top.").format(rank + 1, tenths(gap))

    def topic_time(self, now, order, me):
        tl = self.b.time_left
        if tl is None or tl <= 60:
            return None
        return self.b.alt("{0} minutes left in the session.").format(int(tl // 60))

    # waiting in the pits (practice / qualifying)
    def my_rank(self):
        ranking = self.b.timed_ranking()
        return ranking, next((i for i, c in enumerate(ranking) if c.idx == ME), None)

    def topic_pit_status(self, now, order, me):
        ranking, rank = self.my_rank()
        if rank is None:
            return self.pick("pit_notime", ["We don't have a time on the board yet.",
                                            "No lap time from us so far. Head out when you're ready."])
        if rank == 0:
            return self.pick("pit_p1", ["You're P1 as it stands.", "Nobody's beaten your time yet. P1."])
        return self.pick("pit_rank", ["You're P{P} right now, {G} off the top.",
                                      "As it stands you're P{P}. The top is {G} away."]).format(
            P=rank + 1, G=tenths((me.best - ranking[0].best) / 1000.0))

    def topic_pit_target(self, now, order, me):
        ranking, rank = self.my_rank()
        if not ranking or rank == 0:
            return None
        if rank is None or rank == 1:
            return self.pick("pit_target", ["Time to beat is a {T}, from {A}.",
                                            "{A} is fastest with a {T}."]).format(
                T=laptime(ranking[0].best), A=ranking[0].short)
        up = ranking[rank - 1]
        return self.pick("pit_next", ["{G} more and you take P{P} from {A}.",
                                      "{A} is the next one to beat, {G} faster than you."]).format(
            G=tenths((me.best - up.best) / 1000.0), P=rank, A=up.short)

    def topic_pit_behind(self, now, order, me):
        ranking, rank = self.my_rank()
        if rank is None or rank + 1 >= len(ranking):
            return None
        bh = ranking[rank + 1]
        return self.pick("pit_behind", ["{B} is next behind you on the times, {G} slower.",
                                        "You have {G} over {B} on the timesheet."]).format(
            B=bh.short, G=tenths((bh.best - me.best) / 1000.0))

    def topic_pit_time(self, now, order, me):
        tl = self.b.time_left
        if tl is None or tl <= 0:
            return None
        ranking, rank = self.my_rank()
        lap = (me.best if me.best > 0 else ranking[0].best if ranking else 0) / 1000.0
        if lap and tl < lap * 1.1:
            return None                     # too late for an out lap: nothing useful to say
        if lap and tl < lap * 2.5:
            return self.pick("pit_last", ["If you want another lap, go now. It's the last chance.",
                                          "Time for one more run, but you need to leave now."])
        if tl < 120:
            return None
        return self.pick("pit_time", ["{N} minutes left in the session.",
                                      "We still have {N} minutes. Go when you're ready."]).format(N=int(tl // 60))

    def topic_pit_track(self, now, order, me):
        others = [c for c in self.b.cars.values() if c.idx != ME]
        if len(others) < 3:
            return None
        out = sum(1 for c in others if not c.in_pit and c.speed > 30)
        if out == 0:
            return self.pick("pit_empty", ["Track is empty. You'd have it to yourself.",
                                           "Nobody's out there right now. Good moment to go."])
        if out * 3 <= len(others):
            return self.pick("pit_quiet", ["Track is quiet, only {N} out there.",
                                           "Just {N} on track. Good time for a clean lap."]).format(
                N="one car" if out == 1 else "{0} cars".format(out))
        return self.pick("pit_busy", ["It's busy out there, {N} cars on track.",
                                      "{N} cars on track. We'll look for a gap."]).format(N=out)

    def topic_pit_fuel(self, now, order, me):
        f = self.fuel.read()
        if f is None or f < 2:
            return None
        return self.pick("pit_fuel", ["You have {N} litres of fuel on board.",
                                      "Fuel is {N} litres. Change it now if you want to."]).format(N=int(round(f)))

    def topic_pit_wait(self, now, order, me):
        return self.pick("pit_wait", ["No rush. Go when you feel ready.", "Take your time. Think the lap through."])

    def topic_coach(self, now, order, me):
        if not self.b.cfg.coaching:
            return None
        tip = self.coach.tip()
        if not tip:
            return None
        kind, corner, secs, how = tip
        self.log("coach: {0} {1} {2:.2f} {3}".format(kind, corner, secs, how))
        if kind == "better":
            return self.pick("co_better", ["Better at {C}, that's {T} found.", "{C} was much better, {T} quicker."]).format(
                C=corner, T=tenths(secs))
        return self.pick("co_lose", ["You're losing {T} at {C}.", "{C} is where the time is, {T} a lap."]).format(
            C=corner, T=tenths(secs)) + self.advice(how)

    def topic_encourage(self, now, order, me):
        opts = ["Looking good. Keep it clean.", "Nice and smooth, keep doing what you're doing.",
                "Good job so far. Stay focused."]
        if not self.dmg_base or sum(self.dmg_base) < 3:
            opts.append("Everything looks good on the car. Keep going.")
        return self.pick("c_enc", opts)

    def close(self):
        self.fuel.close()
