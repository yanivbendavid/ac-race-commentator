"""What is true right now about each driver, and about the race as a whole.

Every fact has a group of ready-made lines: d_* in ready.READY (the commentator, always with the
driver's name) and an_* in ready.READY_AN (the race analyst, who explains what the commentator just
said, or reads the race). Nothing here is made up: a group is only offered while its fact holds.
"""


def behind_info(b, order, i):
    """(gap ahead, gap behind) in seconds; None without a neighbour on track."""
    cars = b.cars
    up = b.gap_seconds(order[i - 1], order[i]) if i > 0 and not cars[order[i - 1]].in_pit else None
    down = b.gap_seconds(order[i], order[i + 1]) if i < len(order) - 1 and not cars[order[i + 1]].in_pit else None
    return up, down


def closing(b, ahead, idx, now):
    """Seconds won on the car ahead over the last 10-15 s (negative: lost), or None."""
    c = b.cars[idx]
    old = [h for h in c.gap_hist if h[2] == ahead and now - h[0] >= 9]
    return old[0][1] - b.gap_seconds(ahead, idx) if old else None


def race_facts(b, idx, order, now):
    c, i, n = b.cars[idx], order.index(idx), len(order)
    if c.in_pit or c.finished or c.speed < 40 or c.inc_state:
        return []
    out = []
    up, down = behind_info(b, order, i)
    ran = now - b.race_start_t
    if i == 0:
        out.append("d_leader")
    elif i < 3:
        out.append("d_podium")
    elif i == 3 and n > 5:
        out.append("d_fourth")
    elif i < 10 and n >= 20:
        out.append("d_topten")
    elif i == n - 1:
        out.append("d_last")
    if c.start_pos is not None and ran > 25:
        won = c.start_pos - i
        out.append("d_up_big" if won >= 4 else "d_up" if won >= 1 else "d_down" if won <= -2 else "d_same" if won == 0 else "")
    if up is not None and down is not None and up < 1.2 and down < 1.2:
        out.append("d_sandwich")
    elif down is not None and down < 1.0:
        out.append("d_press")
    elif up is not None and 0.6 < up < 2.0:
        out.append("d_chase")
    elif up is not None and up > 4 and down is not None and down > 4 and ran > 60:
        out.append("d_alone")
    if up is not None and up < 8:
        d = closing(b, order[i - 1], idx, now)
        if d is not None and abs(d) >= 0.3:
            out.append("d_gain" if d > 0 else "d_slip")
    if c.best > 0 and c.last > 0 and c.lap >= 2 and c.lap_start and now - c.lap_start < 45:
        off = (c.last - c.best) / float(c.best)
        out.append("d_pb" if off <= 0 else "d_steady" if off < 0.004 else "d_slow" if 0.015 < off < 0.2 else "")
    if b.overall_best and c.best == b.overall_best and b.cars[order[0]].lap >= 2:
        out.append("d_quickest")
    return [k for k in out if k]


def timed_facts(b, idx, ranking, now):
    c = b.cars[idx]
    if c.in_pit:
        return ["d_t_pits2"] if c.best > 0 else ["d_t_pits"] if not c.out_at else []
    if c.speed < 30:
        return []
    if c.best <= 0:
        out = ["d_t_none", "d_t_none"]
        if c.speed > 170:
            out.append("d_t_quick")
        elif 40 < c.speed < 95:
            out.append("d_t_corner")
        if any(o is not c and not o.in_pit and 5 < ((o.spline - c.spline) % 1.0) * b.track_len < 60 for o in b.cars.values()):
            out.append("d_t_traffic")
        return out
    i, n, out = ranking.index(c), len(ranking), []
    if i == 0:
        out.append("d_t_top")
    else:
        if (c.best - ranking[i - 1].best) < 200:
            out.append("d_t_close")
        off = (c.best - ranking[0].best) / float(ranking[0].best)
        if off > 0.02:
            out.append("d_t_far")
        elif off < 0.004:
            out.append("d_t_near")
        if n >= 6:
            out.append("d_t_high" if i < n // 2 else "d_t_low")
    if c.last > 0 and c.last == c.best and c.lap_start and now - c.lap_start < 40:
        out.append("d_t_improved")
    return out


def race_state(b, order, now):
    """Groups of the analyst's own lines that hold for the whole race."""
    out, n = [], len(order)
    if n < 3:
        return out
    lead = b.cars[order[0]]
    ran = now - b.race_start_t
    g = b.gap_seconds(order[0], order[1])
    out.append("an_r_gap_big" if g > 4 else "an_r_gap_small" if g < 1.2 else "an_r_gap_mid")
    d = closing(b, order[0], order[1], now)
    if d is not None and abs(d) >= 0.3:
        out.append("an_r_lead_shrinks" if d > 0 else "an_r_lead_grows")
    gaps = [b.gap_seconds(order[i], order[i + 1]) for i in range(n - 1)]
    run = most = 0
    for x in gaps:
        run = run + 1 if x < 1.0 else 0
        most = max(most, run)
    if most >= 3:
        out.append("an_r_train")
    if ran > 60 and sum(1 for x in gaps if x > 2) > (n - 1) * 0.6:
        out.append("an_r_spread")
    if sum(1 for x in gaps if x < 1.0) >= 4:
        out.append("an_r_fights")
    if lead.lap <= 1 and ran < 150:
        out.append("an_r_early")
    if b.total_laps:
        left = b.total_laps - lead.lap
        if lead.lap >= 2 and left > max(2, b.total_laps // 3):
            out.append("an_r_middle")
        elif 0 < left <= 3 and lead.lap >= 2:
            out.append("an_r_late")
    if ran > 60:
        won = [b.cars[i].start_pos - p for p, i in enumerate(order) if b.cars[i].start_pos is not None]
        if won and max(won) >= 4:
            out.append("an_r_mover")
        if won and sum(1 for w in won if w) < len(won) * 0.35:
            out.append("an_r_static")
        elif won and sum(1 for w in won if w) > len(won) * 0.7:
            out.append("an_r_shuffled")
    return out


def timed_state(b, ranking, now):
    out = []
    n = len(b.cars)
    if not ranking:
        return ["an_t_start"]
    if len(ranking) < n * 0.5 and n > 2:
        out.append("an_t_waiting")
    if len(ranking) >= 3:
        top = (ranking[2].best - ranking[0].best) / float(ranking[0].best)
        out.append("an_t_tight" if top < 0.004 else "an_t_open" if top > 0.012 else "")
    if len(ranking) >= 2 and (ranking[1].best - ranking[0].best) / float(ranking[0].best) > 0.006:
        out.append("an_t_gap")
    if b.session_len > 0 and 0 < b.time_left < 240:
        out.append("an_t_late")
    return [k for k in out if k]


# what the analyst may add after a line of this group: {group just heard: group of the analyst}
AFTER = {"start": "an_start", "final_lap": "an_final", "pass": "an_pass", "podium": "an_pass", "lead": "an_lead", "slowpass": "an_slowpass", "battle": "an_battle",
         "fp": "an_battle", "closing": "an_closing", "trc": "an_closing", "d_gain": "an_closing", "trp": "an_away",
         "d_slip": "an_away", "moment": "an_off", "spin": "an_off", "wobble": "an_wobble", "contact": "an_contact",
         "multi": "an_contact", "stopped": "an_stopped", "rejoin_lost": "an_rejoin", "pitin": "an_pit", "fl": "an_fl",
         "d_quickest": "an_fl", "d_press": "an_press", "d_sandwich": "an_sandwich", "d_alone": "an_alone",
         "ff_far": "an_alone", "d_up_big": "an_up", "d_up": "an_up", "d_down": "an_down", "d_chase": "an_chase",
         "d_slow": "an_slow", "d_steady": "an_steady", "d_pb": "an_pb", "d_leader": "an_leader", "win": "an_win",
         "pole_new": "an_t_lap", "imp_top": "an_t_lap", "imp_rest": "an_t_lap", "fly_up": "an_t_up", "fly_dn": "an_t_dn",
         "noimp": "an_t_dn", "tlap": "an_t_dn", "d_t_close": "an_t_close", "d_t_far": "an_t_far",
         "d_t_none": "an_t_none", "outl": "an_t_none", "d_t_pits2": "an_t_pits", "d_t_top": "an_t_top"}


# ---------------------------------------------------------------- exact facts, for a second sentence (ready.DETAILS)
NUMBERS = "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()
PLACES = ("first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth fourteenth "
          "fifteenth sixteenth seventeenth eighteenth nineteenth twentieth").split()
GAPS = [(0.5, "less than half a second"), (1.0, "less than a second"), (1.3, "just over a second"),
        (1.75, "about a second and a half")] + [(n + 1.5, "about %s seconds" % NUMBERS[n]) for n in range(1, 10)] \
    + [(12.5, "about ten seconds"), (17.5, "about fifteen seconds"), (22.5, "about twenty seconds"),
       (27.5, "about twenty-five seconds"), (32.5, "about thirty seconds"), (60, "more than half a minute")]
TENTHS = [(0.1, "less than a tenth"), (0.15, "just a tenth")] + [(n / 10.0 + 0.15, "%s tenths" % NUMBERS[n]) for n in range(1, 9)] \
    + [(1.05, "about a second")] + [g for g in GAPS if g[0] > 1.05]
VALUES = {"P": PLACES, "G": [w for _, w in GAPS], "D": [w for _, w in TENTHS],
          "K": ["one place"] + [n + " places" for n in NUMBERS[1:]], "N": NUMBERS[1:],
          "S": [str(v) for v in range(50, 321, 10)], "W": ["first", "middle", "last"]}


def words(table, secs):
    return next((w for limit, w in table if secs < limit), None)


def details(b, idx, order, ranking, race, now):
    """[(group, slot, value)]: facts with a number in them that hold for this driver now."""
    c, out = b.cars[idx], []
    if race:
        if b.phase != "racing" or c.finished:
            return []
        i = order.index(idx)
        up, down = behind_info(b, order, i)
        if 0 < i < len(PLACES):
            out.append(("place", "P", PLACES[i]))
        if up is not None:
            out.append(("ahead", "G", words(GAPS, up)))
        if down is not None:
            out.append(("behind", "G", words(GAPS, down)))
        if i > 1:
            out.append(("leader", "G", words(GAPS, b.gap_seconds(order[0], idx))))
        if c.start_pos is not None and now - b.race_start_t > 25:
            won = c.start_pos - i
            if 0 < abs(won) <= 20:
                out.append(("won" if won > 0 else "lost", "K", VALUES["K"][abs(won) - 1]))
            if won and c.start_pos < len(PLACES):
                out.append(("start", "P", PLACES[c.start_pos]))
        if c.lap >= 2 and c.best and 0 < c.last - c.best < 5000 and c.lap_start and now - c.lap_start < 45:
            out.append(("lap", "D", words(TENTHS, (c.last - c.best) / 1000.0)))
        left = b.total_laps - c.lap if b.total_laps else 0
        if 2 <= left <= 20:
            out.append(("laps", "N", NUMBERS[left - 1]))
    elif not c.in_pit:
        if c.best > 0 and c in ranking:
            i = ranking.index(c)
            if 0 < i < len(PLACES):
                out.append(("t_place", "P", PLACES[i]))
            if i > 0:
                out.append(("t_top", "D", words(TENTHS, (c.best - ranking[0].best) / 1000.0)))
                out.append(("t_next", "D", words(TENTHS, (c.best - ranking[i - 1].best) / 1000.0)))
        if 2 <= c.laps_done_session <= 20:
            out.append(("t_done", "N", NUMBERS[c.laps_done_session - 1]))
        if 50 <= c.speed <= 320:
            out.append(("speed", "S", str(int(round(c.speed / 10.0)) * 10)))
        out.append(("where", "W", VALUES["W"][min(2, int(max(0.0, c.spline) * 3))]))
    return [d for d in out if d[2]]
