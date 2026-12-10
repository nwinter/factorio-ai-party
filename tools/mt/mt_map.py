#!/usr/bin/env python3
"""(mt274, private: multi-team phase 1) A Space Age map for N teams, and its forces.

  python3 tools/mt/mt_map.py layout [--teams 4] [--distance 1300]                   # print the layout
  python3 tools/mt/mt_map.py create --dir DIR [--teams 4] [--distance D] [--seed S] [--docker NAME]
  python3 tools/mt/mt_map.py setup  --dir DIR --port P --password-file F            # forces, spawns, resources
  python3 tools/mt/mt_map.py assign --port P --password-file F --player NAME --team T
  python3 tools/mt/mt_map.py join   --dir DIR --port P --password-file F [--team T]        # macOS clients
  python3 tools/mt/mt_map.py chart-test --dir DIR --port P --password-file F [--seconds 60]
  python3 tools/mt/mt_map.py report --dir DIR --port P --password-file F [--corridor]
  python3 tools/mt/mt_map.py contacts --port P --password-file F
  python3 tools/mt/mt_map.py add-humans --port P --password-file F [--human-factor 1.75]   # a human team on a map without one
  (layout and create take --humans: the human team in the layout, its start a starting point)

create writes DIR/layout.json and DIR/map-gen-settings.json and, with --docker, makes DIR/saves/mt.zip with the
headless build in DIR/factorio (factorio --create, mods from DIR/mods). Every start is a starting point (a biter-free
starting area with water and the game's starter ores, which setup then replaces). Natural ore and oil patches are
made less frequent (NATURAL), so the placed patches are most of what lies near the starts.

setup runs on a server with this branch's harness (fh deploy, and control.lua's on_chunk_charted from the mod
folder): mt_setup (one force per team, at war, chart not shared, a spawn per team on every planet), mt_generate round
each start and site, then mt_resources: the starts' natural resources cleared and the same primary patches placed for
each team (rotated with its bearing), and the shared patches between neighbouring starts (second) and in the middle
(third). Each team needs a LuaPlayer to chart: a client joins once as mt-TEAM and `assign` moves it in.
"""
import argparse, json, math, os, subprocess, sys, time, uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
TEAMS = ["red", "blue", "green", "yellow", "orange", "purple", "cyan", "pink"]
PLANETS = ["vulcanus", "fulgora", "gleba", "aquilo"]
# natural patches: frequency x (size and richness unchanged)
NATURAL = {"iron-ore": 0.3, "copper-ore": 0.3, "coal": 0.3, "stone": 0.3, "crude-oil": 0.3}
# each team's own patches, in the team's frame: u away from the middle of the map, v across (tiles); r radius; amount
PRIMARY = [
    {"name": "iron-ore", "u": 70, "v": -45, "r": 18, "amount": 1_500_000},
    {"name": "copper-ore", "u": 70, "v": 45, "r": 16, "amount": 1_200_000},
    {"name": "coal", "u": -15, "v": -80, "r": 14, "amount": 1_000_000},
    {"name": "stone", "u": -15, "v": 80, "r": 11, "amount": 600_000},
    {"name": "crude-oil", "u": 140, "v": 0, "wells": 6, "amount": 3_600_000},
]
# shared sites: e along the line between the two starts, w toward the middle of the map
SECOND = [
    {"name": "iron-ore", "e": -40, "w": 0, "r": 20, "amount": 2_000_000},
    {"name": "copper-ore", "e": 40, "w": 0, "r": 18, "amount": 1_600_000},
    {"name": "coal", "e": 0, "w": -45, "r": 16, "amount": 1_200_000},
    {"name": "stone", "e": 0, "w": 45, "r": 12, "amount": 800_000},
    {"name": "crude-oil", "e": 0, "w": 0, "wells": 6, "amount": 4_800_000},
]
THIRD = [
    {"name": "iron-ore", "e": -55, "w": 0, "r": 24, "amount": 3_000_000},
    {"name": "copper-ore", "e": 55, "w": 0, "r": 22, "amount": 2_400_000},
    {"name": "coal", "e": 0, "w": -55, "r": 20, "amount": 2_000_000},
    {"name": "stone", "e": 0, "w": 55, "r": 14, "amount": 1_200_000},
    {"name": "crude-oil", "e": 0, "w": 0, "wells": 8, "amount": 6_400_000},
]
CLEAR_START, CLEAR_SECOND, CLEAR_THIRD = 320, 110, 130
# a patch moves to the nearest dry spot (water, a lake in the middle): at most this far (tiles)
SHIFT_START, SHIFT_SITE = 64, 288
# (mt274 tests, seed 274274, water and nests walked on a 32-tile grid) at 1000 tiles apart with the game's enemy settings
# every pair of starts had a path keeping 128 tiles from every nest, at 2000 still 96; at 1300 with enemy bases
# frequency 2 no pair had one keeping 96 tiles (3 of 6 pairs one keeping 64)
DISTANCE, ENEMY = 1300, (2.0, 1.0)
# (mt275) a second site slides as a whole along the line as far from both its starts, up to this far, to dry land
SLIDE = 400
# each team's own patches on the other planets, in its frame there (u away from (0,0)); `clear` names the natural
# resources removed within PLANET_CLEAR of each spawn first. Amounts near the means of what the four spawns of the
# mt274 map had within 256 tiles (mt275 survey); coal and calcite on Vulcanus were within 15% and are left as made.
PLANET_CLEAR = 256
PLANET_PATCHES = {
    "vulcanus": {"clear": ["tungsten-ore", "sulfuric-acid-geyser"], "patches": [
        {"name": "tungsten-ore", "u": 150, "v": -150, "r": 16, "amount": 180_000},
        {"name": "sulfuric-acid-geyser", "u": 85, "v": 10, "wells": 20, "amount": 20_000_000}]},
    "fulgora": {"clear": ["scrap"], "patches": [{"name": "scrap", "u": 80, "v": 0, "r": 14, "amount": 40_000_000}]},
    "gleba": {"clear": ["stone"], "patches": [{"name": "stone", "u": 45, "v": 0, "r": 11, "amount": 400_000}]},
    "aquilo": {"clear": ["crude-oil", "fluorine-vent", "lithium-brine"], "patches": [
        {"name": "crude-oil", "u": 28, "v": 0, "wells": 12, "amount": 12_000_000},
        {"name": "fluorine-vent", "u": -50, "v": 60, "wells": 4, "amount": 1_000_000},
        {"name": "lithium-brine", "u": -50, "v": -60, "wells": 5, "amount": 1_400_000}]},
}
SHIFT_PLANET = 96
# (mt275) setup --close-corridors: no pair of starts keeps a path this far from every nest
CLOSE_MARGIN = 64
PLANET_RING = 600  # each team's spawn on the other planets: this far from (0,0), on the team's bearing
# (mt278, part H) a human team: one more force, farther out than the AI teams (its nearest AI start HUMAN_FACTOR x their
# distance away), on the bearing between the first two AI starts, with the same primary patches; nests within
# HUMAN_NEST_CLEAR of its start are removed on a map made without it (add-humans)
HUMAN_TEAM, HUMAN_FACTOR, HUMAN_NEST_CLEAR = "white", 1.75, 400
HUMAN_BOX, HUMAN_WET = 150, 0.05


def layout(teams=4, distance=DISTANCE, planet_ring=PLANET_RING, team_names=None, home="away", middle=True):
    """Starts on a ring round (0,0), neighbours `distance` apart; patches and sites in map coordinates.
    home: where each team's own Nauvis patches lie, "away" from the middle of the map (u as in PRIMARY) or "toward" it
    (u negated). (mt308) In r307 (1,300 apart, away) every team built round its own patches, on the side away from
    the others, and no team met another in six hours; toward puts the same patches on the side facing them.
    middle=False: no third site in the middle (three or more teams); at 400 tiles apart, home toward, its patches would
    lie on the shared sites' (mt308 contact test map)."""
    assert home in ("away", "toward"), home
    hu = -1 if home == "toward" else 1
    assert 2 <= teams <= len(TEAMS)
    names = team_names or TEAMS[:teams]
    assert len(names) == teams and len(set(names)) == teams and set(names) <= set(TEAMS), 'unique supported team names required'
    ring = distance / 2 / math.sin(math.pi / teams) if teams > 2 else distance / 2
    out = {"teams": [], "sites": [], "distance": distance, "ring": round(ring, 1), "home": home, "middle": middle, "patches": [], "clear": [], "place_sites": [],
           "planets": {p: {"clear": [], "patches": []} for p in PLANETS}}
    for i in range(teams):
        ang = 2 * math.pi * i / teams + math.pi / teams + (math.pi / 2 if teams == 2 else 0)
        ux, uy = math.cos(ang), math.sin(ang)
        sx, sy = round(ring * ux) + 0.5, round(ring * uy) + 0.5
        t = {"name": names[i], "bearing_deg": round(math.degrees(ang), 1), "spawns": {"nauvis": [sx, sy]}}
        for p in PLANETS:
            px, py = round(planet_ring * ux) + 0.5, round(planet_ring * uy) + 0.5
            t["spawns"][p] = [px, py]
            spec = PLANET_PATCHES.get(p)
            if spec:
                out["planets"][p]["clear"].append({"x": px, "y": py, "r": PLANET_CLEAR, "names": spec["clear"]})
                for q in spec["patches"]:
                    x, y = px + q["u"] * ux - q["v"] * uy, py + q["u"] * uy + q["v"] * ux
                    out["planets"][p]["patches"].append(dict({k: v for k, v in q.items() if k not in ("u", "v")}, x=round(x) + 0.5,
                                                             y=round(y) + 0.5, site=f"{p} {names[i]}", max_shift=SHIFT_PLANET))
        out["teams"].append(t)
        out["clear"].append({"x": sx, "y": sy, "r": CLEAR_START})
        for q in PRIMARY:
            x = sx + hu * q["u"] * ux - q["v"] * uy
            y = sy + hu * q["u"] * uy + q["v"] * ux
            out["patches"].append(dict({k: v for k, v in q.items() if k not in ("u", "v")}, x=round(x) + 0.5, y=round(y) + 0.5,
                                       site="start " + names[i], max_shift=SHIFT_START))

    def site(name, cx, cy, ex, ey, kind, clear):
        n = math.hypot(ex, ey) or 1
        ex, ey = ex / n, ey / n
        wx, wy = -ey, ex
        if wx * -cx + wy * -cy < 0:  # w toward the middle
            wx, wy = -wx, -wy
        out["sites"].append({"name": name, "x": round(cx) + 0.5, "y": round(cy) + 0.5, "kind": kind})
        out["clear"].append({"x": round(cx) + 0.5, "y": round(cy) + 0.5, "r": clear})
        if kind == "second":
            # the site slides as a whole along w (as far from both starts): natural resources cleared along it too
            for d in range(-SLIDE, SLIDE + 1, 100):
                if d:
                    out["clear"].append({"x": round(cx + d * wx) + 0.5, "y": round(cy + d * wy) + 0.5, "r": clear, "along": name})
            out["place_sites"].append({"name": name, "x": round(cx) + 0.5, "y": round(cy) + 0.5, "axis": [round(wx, 4), round(wy, 4)],
                                       "slide": SLIDE, "patches": [dict({k: v for k, v in q.items() if k not in ("e", "w")},
                                                                        dx=round(q["e"] * ex + q["w"] * wx), dy=round(q["e"] * ey + q["w"] * wy))
                                                                   for q in SECOND]})
            return
        for q in THIRD:
            x = cx + q["e"] * ex + q["w"] * wx
            y = cy + q["e"] * ey + q["w"] * wy
            out["patches"].append(dict({k: v for k, v in q.items() if k not in ("e", "w")}, x=round(x) + 0.5, y=round(y) + 0.5, site=name,
                                       max_shift=SHIFT_SITE))

    ts = out["teams"]
    for i in range(teams if teams > 2 else 1):
        a, b = ts[i], ts[(i + 1) % teams]
        (ax, ay), (bx, by) = a["spawns"]["nauvis"], b["spawns"]["nauvis"]
        site(f"second {a['name']}-{b['name']}", (ax + bx) / 2, (ay + by) / 2, bx - ax, by - ay, "second", CLEAR_SECOND)
    if teams >= 3:
        if middle:
            site("third middle", 0, 0, 1, 0, "third", CLEAR_THIRD)
    else:
        (ax, ay), (bx, by) = ts[0]["spawns"]["nauvis"], ts[1]["spawns"]["nauvis"]
        px, py = -(by - ay) / distance, (bx - ax) / distance
        for k, sgn in (("north", 1), ("south", -1)):
            cx, cy = sgn * px * distance * 0.4, sgn * py * distance * 0.4
            out["sites"].append({"name": f"third {k}", "x": round(cx) + 0.5, "y": round(cy) + 0.5, "kind": "third"})
            out["clear"].append({"x": round(cx) + 0.5, "y": round(cy) + 0.5, "r": CLEAR_THIRD})
            for q in THIRD:
                x, y = cx + q["e"] * (bx - ax) / distance + q["w"] * px, cy + q["e"] * (by - ay) / distance + q["w"] * py
                out["patches"].append(dict({k2: v for k2, v in q.items() if k2 not in ("e", "w")}, x=round(x) + 0.5, y=round(y) + 0.5,
                                           site=f"third {k}", max_shift=SHIFT_SITE))
    return out


def human_target(lay, factor=HUMAN_FACTOR):
    """(radius, bearing in radians) of the human start: on the bearing between the first two AI starts, its nearest AI
    start factor x the AI distance away."""
    n, d, ring = len(lay["teams"]), lay["distance"], lay["ring"]
    th = math.pi / n if n > 2 else math.pi / 2
    ang = math.radians(lay["teams"][0]["bearing_deg"]) + th
    want = factor * d
    # the distance from the nearest AI start (ring, th away in angle) is want: R^2 - 2 R ring cos(th) + ring^2 = want^2
    return ring * math.cos(th) + math.sqrt(max(0.0, want ** 2 - (ring * math.sin(th)) ** 2)), ang


def human_part(lay, factor=HUMAN_FACTOR, at=None):
    """The human team for a layout: its spawns (Nauvis and the planets, factor x the AI ring's spacing out), the natural
    resources cleared round its start and its primary patches (as an AI team's, rotated with its bearing). at: (radius,
    bearing) found on the map (add-humans: dry land) in place of the target."""
    rad, ang = at or human_target(lay, factor)
    ux, uy = math.cos(ang), math.sin(ang)
    sx, sy = round(rad * ux) + 0.5, round(rad * uy) + 0.5
    t = {"name": HUMAN_TEAM, "bearing_deg": round(math.degrees(ang), 1), "spawns": {"nauvis": [sx, sy]}, "humans": True}
    out = {"team": t, "clear": [{"x": sx, "y": sy, "r": CLEAR_START}], "patches": [], "planets": {}, "radius": round(rad, 1),
           "nearest_ai": round(min(math.dist((sx, sy), u["spawns"]["nauvis"]) for u in lay["teams"]), 1)}
    for q in PRIMARY:
        x, y = sx + q["u"] * ux - q["v"] * uy, sy + q["u"] * uy + q["v"] * ux
        out["patches"].append(dict({k: v for k, v in q.items() if k not in ("u", "v")}, x=round(x) + 0.5, y=round(y) + 0.5,
                                   site="start " + HUMAN_TEAM, max_shift=SHIFT_START))
    pr = PLANET_RING * factor
    for p in PLANETS:
        px, py = round(pr * ux) + 0.5, round(pr * uy) + 0.5
        t["spawns"][p] = [px, py]
        spec = PLANET_PATCHES.get(p)
        out["planets"][p] = {"clear": [], "patches": []}
        if spec:
            out["planets"][p]["clear"].append({"x": px, "y": py, "r": PLANET_CLEAR, "names": spec["clear"]})
            for q in spec["patches"]:
                x, y = px + q["u"] * ux - q["v"] * uy, py + q["u"] * uy + q["v"] * ux
                out["planets"][p]["patches"].append(dict({k: v for k, v in q.items() if k not in ("u", "v")}, x=round(x) + 0.5,
                                                         y=round(y) + 0.5, site=f"{p} {HUMAN_TEAM}", max_shift=SHIFT_PLANET))
    return out


def with_humans(lay, factor=HUMAN_FACTOR):
    """The layout with the human team in it (create --humans: its start a starting point of the map from tick 0)."""
    h = human_part(lay, factor)
    lay = json.loads(json.dumps(lay))
    lay["teams"].append(h["team"])
    lay["clear"] += h["clear"]
    lay["patches"] += h["patches"]
    for p, spec in h["planets"].items():
        lay["planets"][p]["clear"] += spec["clear"]
        lay["planets"][p]["patches"] += spec["patches"]
    lay["humans"] = {"team": HUMAN_TEAM, "factor": factor, "radius": h["radius"], "nearest_ai": h["nearest_ai"]}
    return lay


def map_gen_settings(lay, base, seed, enemy_frequency=1.0, enemy_size=1.0):
    mgs = json.loads(json.dumps(base))
    mgs = {k: v for k, v in mgs.items() if not k.startswith("_")}
    mgs["seed"] = seed
    mgs["starting_points"] = [{"x": t["spawns"]["nauvis"][0], "y": t["spawns"]["nauvis"][1]} for t in lay["teams"]]
    for name, f in NATURAL.items():
        c = mgs["autoplace_controls"].setdefault(name, {"frequency": 1, "size": 1, "richness": 1})
        c["frequency"] = f
    e = mgs["autoplace_controls"].setdefault("enemy-base", {"frequency": 1, "size": 1})
    e["frequency"], e["size"] = enemy_frequency, enemy_size
    return mgs


class Op:
    """Operator calls to the harness over RCON (remote.call dispatch, operator: true)."""

    def __init__(self, port, password, host="127.0.0.1", timeout=600):
        from pog import Rcon
        self.r = Rcon(host, port, password, timeout=timeout)

    def lua(self, cmd):
        return self.r.command(cmd)

    def call(self, action, args=None):
        req = json.dumps({"id": "mt-" + uuid.uuid4().hex, "action": action, "operator": True, "args": args or {}})
        t0 = time.time()
        out = self.r.command("/silent-command rcon.print(remote.call('agent_harness','dispatch'," + "[==[" + req + "]==]))")
        took = time.time() - t0
        try:
            r = json.loads(out)
        except ValueError:
            raise SystemExit(f"{action}: {out[:400]}")
        if not r.get("ok"):
            raise SystemExit(f"{action}: {r.get('error')}")
        return r["result"], took


def op_from(a):
    pw = open(a.password_file).read().strip()
    op = Op(a.port, pw, a.host)
    # the first command after a server starts can come back empty (docs/SETUP.md): read until a reply comes
    for _ in range(10):
        out = op.lua("/silent-command rcon.print('ready')")
        if out.strip() == "ready":
            break
        time.sleep(1)
    return op


def cmd_layout(a):
    lay = layout(a.teams, a.distance, a.planet_ring, a.team_names, a.home, not a.no_middle)
    print(json.dumps(with_humans(lay, a.human_factor) if a.humans else lay, indent=1))


def cmd_create(a):
    os.makedirs(a.dir, exist_ok=True)
    lay = layout(a.teams, a.distance, a.planet_ring, a.team_names, a.home, not a.no_middle)
    if a.humans:
        lay = with_humans(lay, a.human_factor)
    lay["seed"] = a.seed
    base = json.load(open(os.path.join(a.dir, "factorio/data/map-gen-settings.example.json")))
    lay["enemy"] = {"frequency": a.enemy_frequency, "size": a.enemy_size}
    json.dump(map_gen_settings(lay, base, a.seed, a.enemy_frequency, a.enemy_size), open(os.path.join(a.dir, "map-gen-settings.json"), "w"), indent=1)
    json.dump(lay, open(os.path.join(a.dir, "layout.json"), "w"), indent=1)
    print("layout:", os.path.join(a.dir, "layout.json"))
    if a.docker:
        os.makedirs(os.path.join(a.dir, "saves"), exist_ok=True)
        os.makedirs(os.path.join(a.dir, "factorio/saves"), exist_ok=True)
        t0 = time.time()
        r = subprocess.run(["docker", "run", "--rm", "--platform", "linux/amd64", "--name", a.docker, "-v", f"{a.dir}:/pog",
                            "debian:bookworm-slim", "/pog/factorio/bin/x64/factorio", "--create", "/pog/saves/mt.zip",
                            "--map-gen-settings", "/pog/map-gen-settings.json", "--mod-directory", "/pog/mods"],
                           capture_output=True, text=True)
        tail = [l for l in r.stdout.splitlines() if "rror" in l or "Saving" in l or "finished" in l.lower()][-6:]
        print("\n".join(tail))
        print(f"create: {time.time() - t0:.1f} s, exit {r.returncode}")


def cmd_setup(a):
    lay = json.load(open(os.path.join(a.dir, "layout.json")))
    op = op_from(a)
    times = {}
    res, times["mt_setup"] = op.call("mt_setup", {"teams": [{"name": t["name"], "spawns": t["spawns"]} for t in lay["teams"]]})
    print("mt_setup", json.dumps(res))
    t0 = time.time()
    for c in lay["clear"]:
        # the chunks a patch may move into are made too (a chunk made later would bring its natural ore)
        reach = c["r"] + (SHIFT_START if c["r"] == CLEAR_START else 48 if c.get("along") else SHIFT_SITE) + 32
        op.call("mt_generate", {"surface": "nauvis", "position": [c["x"], c["y"]], "radius": math.ceil(reach / 32)})
    times["generate nauvis"] = time.time() - t0
    res, times["mt_resources nauvis"] = op.call("mt_resources", {"surface": "nauvis", "clear": lay["clear"], "patches": lay["patches"],
                                                                 "sites": lay.get("place_sites", [])})
    if a.close_corridors:
        # (mt275) the box round the starts made, then nests placed by script until no pair of starts keeps a path
        # CLOSE_MARGIN tiles from every nest (water blocked)
        t0 = time.time()
        op.call("mt_generate", {"surface": "nauvis", "position": [0, 0], "radius": min(64, math.ceil((lay["ring"] + 400) / 32))})
        c, _ = op.call("mt_corridor", {"surface": "nauvis", "nest_margin": CLOSE_MARGIN, "margin": 300, "water": True, "close": True, "place": True})
        times["close corridors"] = time.time() - t0
        print("corridors at", CLOSE_MARGIN, "tiles: nests placed", len(c.get("picked") or [1]) - 1, (c.get("picked") or ["none needed"])[:-1],
              (c.get("picked") or [""])[-1])
    t0 = time.time()
    for p in PLANETS:
        for t in lay["teams"]:
            x, y = t["spawns"][p]
            op.call("mt_generate", {"surface": p, "position": [x, y], "radius": math.ceil((PLANET_CLEAR + SHIFT_PLANET + 32) / 32)})
    times["generate planets"] = time.time() - t0
    for p in PLANETS:
        spec = lay.get("planets", {}).get(p)
        if spec and spec["patches"]:
            r2, times["mt_resources " + p] = op.call("mt_resources", {"surface": p, "clear": spec["clear"], "patches": spec["patches"]})
            res["placed"] += r2["placed"]
            print(p, "cleared", r2["cleared"], "natural resource entities")
    starts = {t["name"]: t["spawns"]["nauvis"] for t in lay["teams"]}

    def near(p):
        d = sorted((math.dist(xy, (p["x"], p["y"])), n) for n, xy in starts.items())[:2]
        return ", ".join(f"{n} {v:.0f}" for v, n in d)
    short = [f"{p['site']} {p['name']} {p['amount']} ({p['tiles']} tiles) at ({p['x']},{p['y']})"
             + (f" moved {p['shifted']}" if p.get("shifted") else "") + (" NO DRY SPOT" if p.get("no_dry_spot") else "")
             + (f" slid {p['slid']}" if p.get("slid") else "") + (f"; nearest starts: {near(p)}" if p["site"].split()[0] in ("start", "second", "third") else "")
             for p in res["placed"]]
    json.dump(res["placed"], open(os.path.join(a.dir, "placed.json"), "w"), indent=1)
    print("cleared", res["cleared"], "natural resource entities; placed", len(short), "patches")
    for line in short:
        print("  ", line)
    print("times (s):", json.dumps({k: round(v, 1) for k, v in times.items()}))


def cmd_assign(a):
    res, _ = op_from(a).call("mt_assign", {"player": a.player, "team": a.team})
    print(json.dumps(res))


def cmd_report(a):
    lay = json.load(open(os.path.join(a.dir, "layout.json")))
    op = op_from(a)
    out = {}
    out["check"], _ = op.call("mt_check", {})
    sites = [{"name": s["name"], "x": s["x"], "y": s["y"], "r": 90 if s["kind"] == "second" else 110, "nest_r": 150} for s in lay["sites"]]
    out["survey nauvis"], _ = op.call("mt_survey", {"surface": "nauvis", "radius": 200, "nest_radius": 600, "sites": sites})
    for p in PLANETS:
        out["survey " + p], _ = op.call("mt_survey", {"surface": p, "radius": 150, "nest_radius": 400})
    if a.corridor:
        for m in a.margins:
            out[f"corridor {m}"], _ = op.call("mt_corridor", {"surface": "nauvis", "nest_margin": m, "margin": 300})
    print(json.dumps(out, indent=1))


MAC_APP = os.environ.get("MT_FACTORIO_APP", "/Users/owner/code/factorio-mac-2.0.77/factorio.app")
MT_DIR = os.environ.get("MT_DIR", "/Users/owner/pog-mt")  # the iMac server's folder (tools/mt/imac_mt.sh)


def ssh(host, cmd, check=True):
    # (cp28d, note-mt309-z47) a host that is this machine: the command runs here in zsh, as ssh ran it there
    from run_state import is_local
    argv = ["/bin/zsh", "-c", cmd] if is_local(host) else ["ssh", "-o", "ConnectTimeout=10", "-o", "BatchMode=yes", host, cmd]
    r = subprocess.run(argv, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise SystemExit(f"ssh {host}: {cmd[:120]}: {r.stderr.strip()[:400]}")
    return r.stdout


def client_usage(host, pid):
    """RSS (MB) and CPU % of the client process, and the GPU's VRAM in use (MB, the AMD driver's PerformanceStatistics inUseVidMemoryBytes)."""
    ps = ssh(host, f"ps -o rss=,%cpu= -p {pid}", check=False).split()
    vram = ssh(host, "ioreg -r -d 1 -w 0 -c IOAccelerator | grep -o '\"inUseVidMemoryBytes\"=[0-9]*' | head -1", check=False)
    v = int(vram.split("=")[1]) // 2**20 if "=" in vram else None
    return {"rss_mb": int(ps[0]) // 1024 if ps else None, "cpu_pct": float(ps[1]) if len(ps) > 1 else None, "vram_used_mb": v}


def start_client(a, name):
    """One join's client on the iMac: its own write-data folder (config, the server's mods, player-data with the name),
    medium sprites, low video memory, no audio, connecting to the mt server there; started in the GUI session with
    `open -n -a` (ssh alone gets no window). Returns its PID, found by its own config path (pgrep -lf, then read)."""
    d = f"{a.mt_dir}/clients/{name}"
    cfg = (f"[path]\nread-data=__PATH__system-read-data__\nwrite-data={d}\n[other]\ncheck-updates=false\n"
           "show-tips-and-tricks=false\n[sound]\nmaster-muted=true\nmusic-volume=0\n[graphics]\nfull-screen=false\n"
           "graphics-quality=medium\nvideo-memory-usage=low\ntexture-streaming=true\n")
    ssh(a.client_host, f"mkdir -p '{d}/config' && rm -rf '{d}/mods' && cp -R '{a.mt_dir}/mods' '{d}/mods' && "
                       f"printf '{cfg}' > '{d}/config/config.ini' && printf '{{\"service-username\": \"{name}\"}}' > '{d}/player-data.json'")
    # (mt278) a server with a game password (imac_mt.sh POG_MT_HUMANS=1): the client gives it
    pwf = os.path.expanduser("~/.config/pog/mt-humans.pw")
    pw = f" --password '{open(pwf).read().strip()}'" if os.environ.get("POG_MT_HUMANS") == "1" and os.path.exists(pwf) else ""
    ssh(a.client_host, f"open -n -a '{a.client_app}' --args --config '{d}/config/config.ini' --mp-connect 127.0.0.1:{a.game_port}{pw} --disable-audio")
    for _ in range(20):
        rows = ssh(a.client_host, f"pgrep -lf '{d}/config/config.ini'", check=False).strip().splitlines()
        rows = [r for r in rows if "factorio" in r and f"{d}/config/config.ini" in r]
        if rows:
            return int(rows[0].split()[0])
        time.sleep(1)
    raise SystemExit(f"{name}: no client process found")


def stop_client(a, pid):
    """The client this started, by its PID: SIGTERM, then SIGKILL after 20 s."""
    ssh(a.client_host, f"kill {pid}", check=False)
    for _ in range(20):
        if ssh(a.client_host, f"kill -0 {pid} 2>/dev/null && echo up", check=False).strip() != "up":
            return
        time.sleep(1)
    ssh(a.client_host, f"kill -9 {pid}", check=False)


def cmd_join(a):
    """Per team, one client at a time: a client on the iMac joins the mt server as mt-TEAM, is moved into its force as
    a spectator (mt_assign), and quits. Prints the time to join and the client's RSS, CPU and the GPU's VRAM in use."""
    lay = json.load(open(os.path.join(a.dir, "layout.json")))
    op = op_from(a)
    base = client_usage(a.client_host, 1)
    print("before: VRAM in use", base["vram_used_mb"], "MB")
    for t in lay["teams"]:
        if a.team and t["name"] != a.team:
            continue
        name = "mt-" + t["name"]
        t0 = time.time()
        pid = start_client(a, name)
        joined, peak = False, None
        while time.time() - t0 < a.join_timeout:
            out = op.lua(f"/silent-command local p=game.get_player('{name}') rcon.print(p and p.connected and 'yes' or 'no')")
            u = client_usage(a.client_host, pid)
            if u["rss_mb"] and (not peak or u["rss_mb"] > peak["rss_mb"]):
                peak = u
            if out.strip() == "yes":
                joined = True
                break
            if u["rss_mb"] is None:
                break
            time.sleep(2)
        took = time.time() - t0
        if joined:
            res, _ = op.call("mt_assign", {"player": name, "team": t["name"]})
            now = client_usage(a.client_host, pid)
            print(f"{name}: joined after {took:.0f} s (pid {pid}); peak {json.dumps(peak)}; at join {json.dumps(now)};", json.dumps(res))
        else:
            print(f"{name}: no join within {took:.0f} s (pid {pid}); see {a.mt_dir}/clients/{name}/factorio-current.log")
        if not a.keep:
            stop_client(a, pid)
            print(f"{name}: client {pid} stopped")
        if not joined:
            raise SystemExit(f'{name}: setup join failed; baseline is not ready')


def cmd_chart_test(a):
    """Per team: a radar and an electric-energy-interface (test entities) at its spawn; after --seconds of game time,
    the chunks the force charted round it; then both removed."""
    lay = json.load(open(os.path.join(a.dir, "layout.json")))
    op = op_from(a)
    for t in lay["teams"]:
        x, y = t["spawns"]["nauvis"]
        op.lua(f"/silent-command local s=game.surfaces.nauvis s.create_entity{{name='radar',position={{{x + 20},{y + 20}}},force='{t['name']}'}} "
               f"s.create_entity{{name='electric-energy-interface',position={{{x + 23},{y + 20}}},force='{t['name']}'}} "
               f"s.create_entity{{name='medium-electric-pole',position={{{x + 21.5},{y + 22.5}}},force='{t['name']}'}}")
    op.lua("/silent-command game.tick_paused=false")
    t0 = time.time()
    tick0 = int(op.lua("/silent-command rcon.print(game.tick)"))
    while int(op.lua("/silent-command rcon.print(game.tick)")) - tick0 < a.seconds * 60:
        time.sleep(2)
    res, _ = op.call("mt_check", {"chunks": 5})
    for row in res["teams"]:
        print(f"{row['team']}: players {row['players']}, charted round spawn {row['charted_round_spawn']}")
    print(f"({a.seconds} s of game time in {time.time() - t0:.0f} s)")
    for t in lay["teams"]:
        x, y = t["spawns"]["nauvis"]
        op.lua(f"/silent-command for _,e in ipairs(game.surfaces.nauvis.find_entities_filtered{{area={{{{{x + 15},{y + 15}}},{{{x + 30},{y + 30}}}}},"
               f"name={{'radar','electric-energy-interface','medium-electric-pole'}},force='{t['name']}'}}) do e.destroy() end")


def cmd_seed_search(a):
    """Per seed: the map made on the iMac (its native build, the mt server stopped), the mt server started on it, the
    Nauvis setup (forces, resources, second sites slid), the box round the starts made, and the corridor walk at 64 and
    96 tiles (water blocked); nests within 600 of each start; each second patch's distances to its two starts. The
    server is stopped after each seed."""
    root = os.path.dirname(os.path.dirname(HERE))
    sh = os.path.join(HERE, "imac_mt.sh")
    subprocess.run([sh, "stop"], check=False, capture_output=True)
    base = json.load(open(os.path.join(a.dir, "factorio/data/map-gen-settings.example.json")))
    rows = []
    for seed in a.seeds:
        d = os.path.join(a.dir, "seeds", str(seed))
        os.makedirs(d, exist_ok=True)
        lay = layout(a.teams, a.distance, a.planet_ring, a.team_names, a.home, not a.no_middle)
        lay.update(seed=seed, enemy={"frequency": a.enemy_frequency, "size": a.enemy_size})
        json.dump(lay, open(os.path.join(d, "layout.json"), "w"), indent=1)
        mgs = map_gen_settings(lay, base, seed, a.enemy_frequency, a.enemy_size)
        json.dump(mgs, open(os.path.join(d, "map-gen-settings.json"), "w"))
        t0 = time.time()
        rd = f"{a.mt_dir}/seeds/{seed}"
        ssh(a.client_host, f"mkdir -p '{rd}'")
        subprocess.run(["scp", "-q", os.path.join(d, "map-gen-settings.json"), f"{a.client_host}:{rd}/mgs.json"], check=True)
        ssh(a.client_host, f"'{a.client_app}/Contents/MacOS/factorio' --config '{a.mt_dir}/config/config.ini' --create '{rd}/map.zip' "
                           f"--map-gen-settings '{rd}/mgs.json' --mod-directory '{a.mt_dir}/mods' > '{rd}/create.out' 2>&1")
        created = time.time() - t0
        r = subprocess.run([sh, "start", f"imac:{rd}/map.zip"], capture_output=True, text=True)
        if r.returncode != 0:
            print(seed, "start failed:", r.stdout[-300:], r.stderr[-300:])
            continue
        try:
            op = op_from(a)
            t1 = time.time()
            op.call("mt_setup", {"teams": [{"name": t["name"], "spawns": {"nauvis": t["spawns"]["nauvis"]}} for t in lay["teams"]],
                                 "create_surfaces": False})
            for c in lay["clear"]:
                reach = c["r"] + (SHIFT_START if c["r"] == CLEAR_START else 48 if c.get("along") else SHIFT_SITE) + 32
                op.call("mt_generate", {"surface": "nauvis", "position": [c["x"], c["y"]], "radius": math.ceil(reach / 32)})
            res, _ = op.call("mt_resources", {"surface": "nauvis", "clear": lay["clear"], "patches": lay["patches"], "sites": lay["place_sites"]})
            setup_s = time.time() - t1
            op.call("mt_generate", {"surface": "nauvis", "position": [0, 0], "radius": min(64, math.ceil((lay["ring"] + 400) / 32))})
            cor = {}
            for m in (64, 96):
                c, _ = op.call("mt_corridor", {"surface": "nauvis", "nest_margin": m, "margin": 300, "water": True})
                cor[m] = [x.split(":")[0] for x in c["pairs"] if x.split(": ", 1)[1].startswith("open path")]
            sv, _ = op.call("mt_survey", {"surface": "nauvis", "radius": 200, "nest_radius": 600})
            starts = {t["name"]: t["spawns"]["nauvis"] for t in lay["teams"]}
            gap, slid, dry = 0, [], 0
            for p in res["placed"]:
                if p["site"].startswith("second "):
                    two = p["site"].split()[1].split("-")
                    d1, d2 = (math.dist(starts[n], (p["x"], p["y"])) for n in two)
                    gap = max(gap, abs(d1 - d2))
                    if p.get("slid") is not None:
                        slid.append(p["slid"])
                if p.get("no_dry_spot"):
                    dry += 1
            row = {"seed": seed, "open64": cor[64], "open96": cor[96], "nests600": [x["nests"] for x in sv["starts"]],
                   "nearest_nest": [x.get("nearest_nest") for x in sv["starts"]], "water200": [x["water_tiles"] for x in sv["starts"]],
                   "second_gap_max": round(gap), "sites_slid": sorted(set(slid)), "no_dry_spot": dry,
                   "create_s": round(created, 1), "setup_s": round(setup_s, 1)}
            rows.append(row)
            print(json.dumps(row), flush=True)
        finally:
            subprocess.run([sh, "stop"], check=False, capture_output=True)
    json.dump(rows, open(os.path.join(a.dir, "seeds", "search.json"), "w"), indent=1)


def cmd_add_humans(a):
    """The human team on a map made without it (mt275-final): mt_setup again with every team (the AI teams' forces and
    spawns as they are, contacts kept), its start's chunks made, natural resources cleared and its patches placed, the
    nests within HUMAN_NEST_CLEAR of its start removed, and its planet spawns' patches."""
    lay = layout(a.teams, a.distance, a.planet_ring, a.team_names, a.home, not a.no_middle)
    op = op_from(a)
    # dry land: from the target outward (farther only, never nearer an AI start) and round its bearing, the first spot
    # whose box of +-HUMAN_BOX tiles is under HUMAN_WET water (mt275-final: the target sat in a lake, 55% water)
    rad0, ang0 = human_target(lay, a.human_factor)
    found, tried = None, []
    for dr in range(0, 901, 150):
        for dd in (0, -8, 8, -16, 16, -24, 24):
            rad, ang = rad0 + dr, ang0 + math.radians(dd)
            x, y = round(rad * math.cos(ang)) + 0.5, round(rad * math.sin(ang)) + 0.5
            if min(math.dist((x, y), t["spawns"]["nauvis"]) for t in lay["teams"]) < a.human_factor * lay["distance"] - 1:
                continue
            op.call("mt_generate", {"surface": "nauvis", "position": [x, y], "radius": math.ceil(HUMAN_BOX / 32) + 1})
            wet = int(op.lua(f"/silent-command rcon.print(game.surfaces.nauvis.count_tiles_filtered{{area={{{{{x - HUMAN_BOX},{y - HUMAN_BOX}}},"
                             f"{{{x + HUMAN_BOX},{y + HUMAN_BOX}}}}},collision_mask='water_tile'}})").strip())
            frac = wet / (2 * HUMAN_BOX) ** 2
            tried.append(f"({x},{y}) {frac:.0%}")
            if frac < HUMAN_WET:
                found = (rad, ang)
                break
        if found:
            break
    print("dry land:", "; ".join(tried))
    if not found:
        raise SystemExit("no spot under the water limit: a human start needs another seed or factor")
    h = human_part(lay, a.human_factor, at=found)
    teams = [{"name": t["name"], "spawns": t["spawns"]} for t in lay["teams"]] + [{"name": h["team"]["name"], "spawns": h["team"]["spawns"]}]
    res, _ = op.call("mt_setup", {"teams": teams})
    print("mt_setup", json.dumps(res))
    x, y = h["team"]["spawns"]["nauvis"]
    t0 = time.time()
    op.call("mt_generate", {"surface": "nauvis", "position": [x, y], "radius": math.ceil((max(CLEAR_START + SHIFT_START, HUMAN_NEST_CLEAR) + 32) / 32)})
    # the nests first: a patch is placed only where nothing stands (mt275-final: iron, coal and oil came out empty)
    gone = op.lua(f"/silent-command local n=0 for _,e in ipairs(game.surfaces.nauvis.find_entities_filtered{{position={{{x},{y}}},radius={HUMAN_NEST_CLEAR},"
                  f"force='enemy'}}) do if e.valid then e.destroy() n=n+1 end end rcon.print(n)")
    print(f"enemies removed within {HUMAN_NEST_CLEAR} of the start: {gone.strip()}")
    r, _ = op.call("mt_resources", {"surface": "nauvis", "clear": h["clear"], "patches": h["patches"], "sites": []})
    print(f"nauvis: start ({x},{y}), {h['radius']} from (0,0), nearest AI start {h['nearest_ai']}; cleared {r['cleared']}; placed",
          [f"{p['name']} {p['amount']} ({p.get('tiles')} tiles) at ({p['x']},{p['y']})" + (f" moved {p['shifted']}" if p.get("shifted") else "")
           + (" NO DRY SPOT" if p.get("no_dry_spot") else "") for p in r["placed"]])
    for p in PLANETS:
        spec = h["planets"][p]
        surface_made = op.lua(f"/silent-command rcon.print(game.get_surface('{p}') and 'yes' or 'no')").strip() == "yes"
        if not (spec["patches"] and surface_made):
            continue
        px, py = h["team"]["spawns"][p]
        op.call("mt_generate", {"surface": p, "position": [px, py], "radius": math.ceil((PLANET_CLEAR + SHIFT_PLANET + 32) / 32)})
        r2, _ = op.call("mt_resources", {"surface": p, "clear": spec["clear"], "patches": spec["patches"]})
        print(f"{p}: spawn ({px},{py}); cleared {r2['cleared']}; placed {len(r2['placed'])}")
    print(f"(in {time.time() - t0:.0f} s)")


def cmd_contacts(a):
    res, _ = op_from(a).call("mt_contacts", {})
    print(json.dumps(res, indent=1))


# (mt309 note-mt309-z16) The public run's map: a normal infinite map (default generation, the starts the game's own
# starting points with its starter patches and water), chosen by seed. Per start: each ore's nearest tile and its
# tiles and amount within 150, water within 100, cliffs within 150, the nearest nest and nests within 400, uranium
# within 300, and the crude oil out to OIL_R from the middle (the build later keeps one shared field in the middle and
# removes natural oil within oil_clear of each start). Fair when every bound in natural_verdict holds.
ORES = ("iron-ore", "copper-ore", "coal", "stone")
OIL_R = 900


def oil_reach(spawns, centre, oil_clear=None):
    """(note-mt309-z25) (clear distance D, reach): natural oil fields are cleared whole within D of each start; chunks
    are made and oil read out to the reach from the middle. With D given the reach is the ring radius + D + 64 (at least
    OIL_R), so the clearing covers every direction round each start; without it, the build as before (D 1.6 x the ring
    radius, at least 500, and the reach OIL_R)."""
    ring = max(math.dist(sp, centre) for sp in spawns)
    if not oil_clear:
        return max(1.6 * ring, 500), OIL_R
    return oil_clear, max(OIL_R, math.ceil(ring + oil_clear + 64))


# (note-mt309-z25) the built map's terrain for map_picture.py: water per BxB block (a digit, tenths of the block) and
# the main ore per chunk (a letter, or '.' under 32 tiles), one band of rows a call; and the nests in the area.
LUA_GRID = r"""
local s=game.surfaces.nauvis local P=helpers.json_to_table(%s) local rows={}
local ores={{"iron-ore","i"},{"copper-ore","c"},{"coal","k"},{"stone","s"},{"uranium-ore","u"}}
for r=P.r0,P.r1-1 do local row={} local y=P.y0+r*P.b
  for c=0,P.n-1 do local x=P.x0+c*P.b local area={{x,y},{x+P.b,y+P.b}}
    if P.kind=="water" then local w=s.count_tiles_filtered{area=area,collision_mask="water_tile"}
      row[#row+1]=string.char(48+math.floor(w*9/(P.b*P.b)+0.5))
    else local best,bn="." ,31 for _,o in ipairs(ores) do local k=s.count_entities_filtered{area=area,name=o[1]} if k>bn then best,bn=o[2],k end end
      row[#row+1]=best end end
  rows[#rows+1]=table.concat(row) end
rcon.print(table.concat(rows,"/"))
"""
LUA_NESTS = r"""
local s=game.surfaces.nauvis local P=helpers.json_to_table(%s) local out={}
for _,e in pairs(s.find_entities_filtered{area={{P.x0,P.y0},{P.x1,P.y1}},type="unit-spawner"}) do out[#out+1]={math.floor(e.position.x),math.floor(e.position.y)} end
rcon.print(helpers.table_to_json(out))
"""


def read_grid(op, centre, reach):
    """The generated square round the middle as map_picture.py reads it: water at 8 tiles, ores per chunk, nests."""
    one = lambda code, spec: " ".join(l.strip() for l in (code % ("[==[" + json.dumps(spec) + "]==]")).splitlines() if l.strip())
    cx, cy = math.floor(centre[0] / 32), math.floor(centre[1] / 32)
    k = math.ceil(reach / 32)
    x0, y0, size = (cx - k) * 32, (cy - k) * 32, (2 * k + 1) * 32
    out = {"x0": x0, "y0": y0, "size": size}
    for kind, b, band in (("water", 8, 24), ("ore", 32, 8)):
        n, rows = size // b, []
        for r0 in range(0, n, band):
            got = op.lua("/silent-command " + one(LUA_GRID, {"kind": kind, "b": b, "x0": x0, "y0": y0, "n": n, "r0": r0, "r1": min(n, r0 + band)}))
            rows += got.strip().split("/")
        assert len(rows) == n and all(len(r) == n for r in rows), f"{kind} grid: {len(rows)} rows"
        out[kind] = {"block": b, "rows": rows}
    out["nests"] = json.loads(op.lua("/silent-command " + one(LUA_NESTS, {"x0": x0, "y0": y0, "x1": x0 + size, "y1": y0 + size})))
    return out
LUA_NATURAL = r"""
local s=game.surfaces.nauvis local P=helpers.json_to_table(%s) local out={starts={},oil={}}
local function dist(a,b) return math.sqrt((a.x-b.x)^2+(a.y-b.y)^2) end
for _,st in ipairs(P.starts) do local c={x=st[2],y=st[3]} local o={name=st[1]}
  for _,ore in ipairs{"iron-ore","copper-ore","coal","stone","uranium-ore"} do local near,t,a=nil,0,0
    for _,e in pairs(s.find_entities_filtered{position=c,radius=300,name=ore}) do local d=dist(e.position,c)
      if not near or d<near then near=d end if d<=150 then t=t+1 a=a+e.amount end end
    o[ore]={near=near and math.floor(near) or nil,tiles150=t,amount150=a} end
  o.water100=s.count_tiles_filtered{position=c,radius=100,collision_mask="water_tile"}
  o.cliffs150=s.count_entities_filtered{position=c,radius=150,type="cliff"}
  local nn,n4=nil,0 for _,e in pairs(s.find_entities_filtered{position=c,radius=500,type="unit-spawner"}) do local d=dist(e.position,c)
    if not nn or d<nn then nn=d end if d<=400 then n4=n4+1 end end
  o.nest_near=nn and math.floor(nn) or nil o.nests400=n4
  out.starts[#out.starts+1]=o end
for _,e in pairs(s.find_entities_filtered{position={0,0},radius=P.oil_r,name="crude-oil"}) do out.oil[#out.oil+1]={math.floor(e.position.x),math.floor(e.position.y)} end
rcon.print(helpers.table_to_json(out))
"""


# (note-mt309-z16/z20) The public map's build on a chosen natural seed (the plan's adjustments), run after LUA_NATURAL.
# Lines are joined with spaces before sending: no Lua comments in it.
LUA_BUILD = r"""
local s=game.surfaces.nauvis local P=helpers.json_to_table(%s) local out={}
local function d2(a,b) return (a.x-b.x)^2+(a.y-b.y)^2 end
local starts={} for _,st in ipairs(P.starts) do starts[#starts+1]={x=st[2],y=st[3]} end
local function comps(ents,link)
  local n=#ents local parent={} for i=1,n do parent[i]=i end
  local function find(i) while parent[i]~=i do parent[i]=parent[parent[i]] i=parent[i] end return i end
  if link<=2 then local at={} for i,e in ipairs(ents) do at[math.floor(e.position.x)*1048576+math.floor(e.position.y)]=i end
    for i,e in ipairs(ents) do local x,y=math.floor(e.position.x),math.floor(e.position.y)
      for dx=-1,1 do for dy=-1,1 do local j=at[(x+dx)*1048576+(y+dy)] if j then local a,b=find(i),find(j) if a~=b then parent[a]=b end end end end end
  else for i=1,n do for j=i+1,n do if d2(ents[i].position,ents[j].position)<=link*link then local a,b=find(i),find(j) if a~=b then parent[a]=b end end end end end
  local g={} for i=1,n do local r=find(i) g[r]=g[r] or {} table.insert(g[r],ents[i]) end
  local list={} for _,v in pairs(g) do list[#list+1]=v end return list end
local function near_any(c,r) for _,e in ipairs(c) do for _,st in ipairs(starts) do if d2(e.position,st)<=r*r then return true end end end return false end
local function around(name,r) local seen,ents={},{} for _,st in ipairs(starts) do
    for _,e in pairs(s.find_entities_filtered{position=st,radius=r,name=name}) do local k=math.floor(e.position.x)*1048576+math.floor(e.position.y)
      if not seen[k] then seen[k]=true ents[#ents+1]=e end end end return ents end
local nests={} for i,st in ipairs(starts) do local n=0
  for _,e in pairs(s.find_entities_filtered{position=st,radius=P.nest_r,force="enemy",type={"unit-spawner","turret","unit"}}) do e.destroy() n=n+1 end nests[i]=n end
out.nests_removed=nests
local f,w=0,0 for _,c in ipairs(comps(around("crude-oil",P.oil_clear+200),P.oil_link)) do if near_any(c,P.oil_clear) then f=f+1 for _,e in ipairs(c) do e.destroy() w=w+1 end end end
out.oil_removed={fields=f,wells=w}
local up,ut,cut=0,0,0 for _,c in ipairs(comps(around("uranium-ore",P.uranium_r+150),1)) do if near_any(c,P.uranium_r) then up=up+1
    for _,e in ipairs(c) do if not near_any({e},P.uranium_r+148) then cut=cut+1 end e.destroy() ut=ut+1 end end end
out.uranium_removed={patches=up,tiles=ut,beyond_reach=cut}
out.scaled={}
for i,st in ipairs(starts) do for ore,fs in pairs(P.scale) do local fct=fs[i] if fct~=1 then local tiles,patches,edge=0,0,0
  for _,c in ipairs(comps(s.find_entities_filtered{position=st,radius=P.comp_r,name=ore},1)) do local hit=false
    for _,e in ipairs(c) do if d2(e.position,st)<=P.scale_r*P.scale_r then hit=true break end end
    if hit then patches=patches+1 for _,e in ipairs(c) do if d2(e.position,st)>(P.comp_r-2)^2 then edge=edge+1 end
      e.amount=math.max(1,math.floor(e.amount*fct+0.5)) tiles=tiles+1 end end end
  out.scaled[#out.scaled+1]={start=P.starts[i][1],ore=ore,factor=fct,patches=patches,tiles=tiles,at_reach=edge} end end end
local rng=game.create_random_generator(P.oil.seed) local c={x=P.centre[1],y=P.centre[2]} local found=nil
for r=0,P.oil.max_shift,4 do local k=math.max(1,math.floor(2*math.pi*r/4)) for j=0,k-1 do
    local q={x=math.floor(c.x+r*math.cos(2*math.pi*j/k))+0.5,y=math.floor(c.y+r*math.sin(2*math.pi*j/k))+0.5}
    if s.can_place_entity{name="crude-oil",position=q} then found=q break end end if found then break end end
local wells={} if found then wells[1]=found local tries=0
  while #wells<P.oil.wells and tries<2000 do tries=tries+1 local b=wells[rng(1,#wells)] local a=rng()*2*math.pi local r=5+rng()*4
    local q={x=math.floor(b.x+r*math.cos(a))+0.5,y=math.floor(b.y+r*math.sin(a))+0.5} local ok=s.can_place_entity{name="crude-oil",position=q}
    if ok then for _,v in ipairs(wells) do if d2(v,q)<25 then ok=false break end end end
    if ok then wells[#wells+1]=q end end
  for _,q in ipairs(wells) do s.create_entity{name="crude-oil",position=q,amount=P.oil.amount} end end
out.shared_oil={wells=#wells,centre=found,shift=found and math.floor(math.sqrt(d2(found,c))) or nil,each=P.oil.amount}
rcon.print(helpers.table_to_json(out))
"""


def natural_verdict(starts, oil, spawns, oil_clear):
    """(ok, [reasons], worst ratio, nearest other oil per start, [adjustments]) for one seed's three starts. The probe's
    JSON leaves out a field that was nil in Lua (no tile of an ore in range, no nest within 500).
    Hard bounds pick the seed (what only the terrain gives): every ore within 150 of every start, nearest-patch
    distances within 60 of each other, water, cliffs, open routes. The build evens the rest, as public-run-plan-mt309.md
    says: ore amounts (each start's patches within 150 scaled to the middle start's, on the same tiles), uranium
    (whole patches within 300 removed), nests (whole nests removed within 250 of a start and down to the fewest count
    within 400 plus 2), other oil (whole fields cleared out to an even nearest distance)."""
    bad, adjust, ratios = [], [], []
    for ore in ORES:
        near = [st[ore].get("near") for st in starts]
        if any(n is None or n > 150 for n in near):
            bad.append(f"{ore}: not within 150 of every start ({near})"); continue
        if max(near) - min(near) > 60: bad.append(f"{ore} nearest: {min(near)}..{max(near)} (over 60)")
        amt = [st[ore].get("amount150", 0) for st in starts]
        r = max(amt) / max(min(amt), 1); ratios.append(r)
        mid = sorted(amt)[1]
        if r > 1.15:   # each start's patches within 150 scaled to the middle start's amount, on the same tiles
            adjust.append(f"{ore}: amounts {amt} scaled to {mid} (x{min(amt) and mid / min(amt):.2f}..x{mid / max(amt):.2f})")
    if any(st["water100"] < 300 for st in starts): bad.append(f"water within 100: {[st['water100'] for st in starts]} (under 300)")
    cl = [st["cliffs150"] for st in starts]
    if max(cl) >= 40 and max(cl) > 2 * max(min(cl), 1): bad.append(f"cliffs within 150: {cl}")
    un = [st["uranium-ore"].get("near") for st in starts]
    if any(u is not None for u in un):   # not needed early: whole uranium patches within 300 of a start removed
        adjust.append(f"uranium within 300 {un}: removed")
    nn = [st.get("nest_near") or 10**6 for st in starts]
    n4 = [st.get("nests400", 0) for st in starts]
    if min(nn) < 250: adjust.append(f"nests: removed within 250 of a start (nearest now {nn})")
    if max(n4) - min(n4) > 2: adjust.append(f"nests within 400 {n4}: removed down to {min(n4) + 2} at most")
    # the nearest oil left after the build removes natural oil within oil_clear of each start
    left = [p for p in oil if all(math.dist(p, sp) > oil_clear for sp in spawns)]
    near_oil = [min((math.dist(p, sp) for p in left), default=None) for sp in spawns]
    if None in near_oil:   # the map is infinite: other oil lies farther than the search reads
        adjust.append(f"other oil: none within {OIL_R} of the middle beyond the clear radius at some starts ({near_oil})")
    elif max(near_oil) / min(near_oil) > 1.2:
        adjust.append(f"other oil {[round(x) for x in near_oil]}: whole fields cleared out to about {round(max(near_oil) / 1.2)}")
    return not bad, bad, round(max(ratios), 3) if ratios else None, near_oil, adjust


def natural_mgs(lay, base, seed, enemy_frequency=1.0):
    mgs = {k: v for k, v in json.loads(json.dumps(base)).items() if not k.startswith("_")}
    mgs["seed"] = seed
    mgs.setdefault("autoplace_controls", {}).setdefault("enemy-base", {"frequency": 1, "size": 1})["frequency"] = enemy_frequency
    mgs["starting_points"] = [{"x": t["spawns"]["nauvis"][0], "y": t["spawns"]["nauvis"][1]} for t in lay["teams"]]
    return mgs


def cmd_natural_search(a):
    """Per seed: the map made on the iMac with default generation and the three starts as its starting points, the mt
    server started on it, forces and spawns set (mt_setup), chunks made out to OIL_R from the middle, LUA_NATURAL
    read, the corridor walk at 64, and the server stopped. Rows in DIR/natural/search.json."""
    import random
    sh = os.path.join(HERE, "imac_mt.sh")
    subprocess.run([sh, "stop"], check=False, capture_output=True)
    base = json.load(open(os.path.join(a.dir, "factorio/data/map-gen-settings.example.json")))
    seeds = a.seeds or [random.randrange(1, 2**31) for _ in range(a.count)]
    out_dir = os.path.join(a.dir, "natural"); os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "search.json")
    rows = json.load(open(path)) if os.path.exists(path) else []
    lay = layout(3, a.distance, a.planet_ring, ["green", "yellow", "blue"], "away", False)
    spawns = [tuple(t["spawns"]["nauvis"]) for t in lay["teams"]]
    centre = sum(x for x, _ in spawns) / 3, sum(y for _, y in spawns) / 3
    oil_clear, reach = oil_reach(spawns, centre, a.oil_clear)
    for seed in seeds:
        d = os.path.join(out_dir, str(seed)); os.makedirs(d, exist_ok=True)
        mgs = natural_mgs(lay, base, seed, a.natural_enemy_frequency)
        json.dump(mgs, open(os.path.join(d, "map-gen-settings.json"), "w"))
        t0 = time.time(); rd = f"{a.mt_dir}/natural/{seed}"
        ssh(a.client_host, f"mkdir -p '{rd}'")
        subprocess.run(["scp", "-q", os.path.join(d, "map-gen-settings.json"), f"{a.client_host}:{rd}/mgs.json"], check=True)
        ssh(a.client_host, f"'{a.client_app}/Contents/MacOS/factorio' --config '{a.mt_dir}/config/config.ini' --create '{rd}/map.zip' "
                           f"--map-gen-settings '{rd}/mgs.json' --mod-directory '{a.mt_dir}/mods' > '{rd}/create.out' 2>&1")
        created = time.time() - t0
        r = subprocess.run([sh, "start", f"imac:{rd}/map.zip"], capture_output=True, text=True)
        if r.returncode != 0:
            print(seed, "start failed:", r.stdout[-300:], r.stderr[-300:], flush=True); continue
        try:
            op = op_from(a); t1 = time.time()
            op.call("mt_setup", {"teams": [{"name": t["name"], "spawns": {"nauvis": t["spawns"]["nauvis"]}} for t in lay["teams"]],
                                 "create_surfaces": False})
            op.call("mt_generate", {"surface": "nauvis", "position": [round(centre[0]), round(centre[1])], "radius": math.ceil(reach / 32)})
            spec = json.dumps({"starts": [[t["name"], *t["spawns"]["nauvis"]] for t in lay["teams"]], "oil_r": reach})
            got = json.loads(op.lua("/silent-command " + " ".join(l.strip() for l in (LUA_NATURAL % ("[==[" + spec + "]==]")).splitlines() if l.strip())))
            c, _ = op.call("mt_corridor", {"surface": "nauvis", "nest_margin": 64, "margin": 300, "water": True})
            open64 = [x.split(":")[0] for x in c["pairs"] if x.split(": ", 1)[1].startswith("open path")]
            ok, why, worst, near_oil, adjust = natural_verdict(got["starts"], got["oil"], spawns, oil_clear)
            if len(open64) < 3: ok = False; why.append(f"open routes at 64: {open64}")
            row = dict(seed=seed, distance=a.distance, ok=ok, worst_ratio=worst, why=why, adjust=adjust, open64=open64,
                       nearest_other_oil=[round(x) if x else None for x in near_oil], oil_clear=round(oil_clear),
                       starts=got["starts"], create_s=round(created, 1), measure_s=round(time.time() - t1, 1))
            row["enemy_frequency"] = a.natural_enemy_frequency
            rows = [x for x in rows if (x["seed"], x.get("enemy_frequency", 1.0)) != (seed, a.natural_enemy_frequency)] + [row]
            json.dump(rows, open(path, "w"), indent=1)
            print(json.dumps({k: row[k] for k in ("seed", "ok", "worst_ratio", "why", "adjust", "nearest_other_oil", "create_s", "measure_s")}), flush=True)
        finally:
            subprocess.run([sh, "stop"], check=False, capture_output=True)


def build_factors(starts, tol=1.15):
    """Per ore, each start's factor to the middle start's amount within 150 (1 for every start when the spread is within
    tol already)."""
    out = {}
    for ore in ORES:
        amt = [st[ore].get("amount150", 0) for st in starts]
        if min(amt) <= 0 or max(amt) / min(amt) <= tol:
            continue
        mid = sorted(amt)[1]
        out[ore] = [round(mid / a, 4) for a in amt]
    return out


def build_acceptance(before, after, factors):
    """The z11 acceptance for the natural build: every ore's tiles within 150 of every start unchanged (no start patch
    cut), the scaled amounts at their targets within 1%, nothing else moved."""
    bad = []
    for i, (b, a) in enumerate(zip(before, after)):
        for ore in ORES:
            tb, ta = b[ore].get("tiles150", 0), a[ore].get("tiles150", 0)
            if tb != ta: bad.append(f"start {i + 1} {ore}: tiles within 150 {tb} -> {ta}")
            want = b[ore].get("amount150", 0) * (factors.get(ore, [1, 1, 1])[i])
            got = a[ore].get("amount150", 0)
            if want and abs(got - want) > 0.01 * want: bad.append(f"start {i + 1} {ore}: amount {got}, wanted about {round(want)}")
    return bad


def cmd_natural_build(a):
    """(note-mt309-z20) The public test map on a chosen natural seed: the seed's map (natural-search made it on the iMac)
    started, forces and spawns set, chunks made out to OIL_R, measured, LUA_BUILD (nests within 250, whole oil fields
    within the clear radius, whole uranium patches within 300, each start's ore patches within 150 scaled to the middle
    start's amount, one shared field of 8 wells at the centre), measured again, judged, one setup player joined into
    each force (cmd_join: start-mt.sh's full mode needs them), saved as DIR/natural/SEED/test-map.zip, and the server
    stopped."""
    assert a.seeds and len(a.seeds) == 1, "natural-build takes one --seeds SEED"
    seed = a.seeds[0]
    sh = os.path.join(HERE, "imac_mt.sh")
    out_dir = os.path.join(a.dir, "natural", str(seed)); rd = f"{a.mt_dir}/natural/{seed}"
    if a.tag:   # (note-mt309-z25) a trial build's files in their own folder, beside the seed's
        out_dir = os.path.join(out_dir, a.tag); os.makedirs(out_dir, exist_ok=True)
    lay = layout(3, a.distance, a.planet_ring, ["green", "yellow", "blue"], "away", False)
    spawns = [tuple(t["spawns"]["nauvis"]) for t in lay["teams"]]
    centre = sum(x for x, _ in spawns) / 3, sum(y for _, y in spawns) / 3
    oil_clear, reach = oil_reach(spawns, centre, a.oil_clear)
    spec = json.dumps({"starts": [[t["name"], *t["spawns"]["nauvis"]] for t in lay["teams"]], "oil_r": reach})
    probe = lambda op: json.loads(op.lua("/silent-command " + " ".join(l.strip() for l in (LUA_NATURAL % ("[==[" + spec + "]==]")).splitlines() if l.strip())))
    subprocess.run([sh, "stop"], check=False, capture_output=True)
    r = subprocess.run([sh, "start", f"imac:{rd}/map.zip"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-300:] + r.stderr[-300:]
    try:
        op = op_from(a)
        op.call("mt_setup", {"teams": [{"name": t["name"], "spawns": {"nauvis": t["spawns"]["nauvis"]}} for t in lay["teams"]],
                             "create_surfaces": False})
        t0 = time.time()
        op.call("mt_generate", {"surface": "nauvis", "position": [round(centre[0]), round(centre[1])], "radius": math.ceil(reach / 32)})
        gen_s = round(time.time() - t0, 1)
        before = probe(op)
        factors = build_factors(before["starts"])
        bspec = json.dumps({"starts": [[t["name"], *t["spawns"]["nauvis"]] for t in lay["teams"]], "oil_clear": oil_clear,
                            "oil_link": 40, "uranium_r": 300, "nest_r": 250, "scale": factors, "scale_r": 150, "comp_r": 300,
                            "centre": [round(centre[0]), round(centre[1])],
                            "oil": {"wells": 8, "amount": 300_000, "seed": seed % 2**31, "max_shift": 40}})
        t0 = time.time()
        built = json.loads(op.lua("/silent-command " + " ".join(l.strip() for l in (LUA_BUILD % ("[==[" + bspec + "]==]")).splitlines() if l.strip())))
        took = round(time.time() - t0, 1)
        after = probe(op)
        c, _ = op.call("mt_corridor", {"surface": "nauvis", "nest_margin": 64, "margin": 300, "water": True})
        open64 = [x.split(":")[0] for x in c["pairs"] if x.split(": ", 1)[1].startswith("open path")]
        ok, why, worst, near_oil, adjust = natural_verdict(after["starts"], after["oil"], spawns, oil_clear)
        accept = build_acceptance(before["starts"], after["starts"], factors)
        shared = built.get("shared_oil") or {}
        shared_d = [round(math.dist((shared["centre"]["x"], shared["centre"]["y"]), sp)) for sp in spawns] if shared.get("centre") else None
        # other oil now: every well left except the shared field's
        sc = shared.get("centre")
        other = [p for p in after["oil"] if not sc or math.dist(p, (sc["x"], sc["y"])) > 40]
        nearest_other = [round(min((math.dist(p, sp) for p in other), default=0)) or None for sp in spawns]
        grid = read_grid(op, centre, reach)
        json.dump(grid, open(os.path.join(out_dir, "grid.json"), "w"))
        # (pubt1) start-mt.sh's full mode needs one setup player per force: the joins (cmd_join) on this running world
        json.dump(lay, open(os.path.join(out_dir, "layout.json"), "w"), indent=1)
        import copy as _copy
        ja = _copy.copy(a); ja.dir = out_dir; ja.team = None; ja.keep = False
        cmd_join(ja)
        joined = json.loads(op.lua('/silent-command local o={} for _,n in ipairs{' + ','.join(json.dumps(t["name"]) for t in lay["teams"]) +
                                   '} do o[n]=#game.forces[n].players end rcon.print(helpers.table_to_json(o))'))
        assert all(v >= 1 for v in joined.values()), f"setup players missing: {joined}"
        save = f"pub-test-{seed}"
        op.lua(f'/silent-command game.server_save("{save}") rcon.print("saved")')
        time.sleep(5)
        ssh(a.client_host, f"ls -la '{a.mt_dir}/data/saves/{save}.zip'")
        from autosave import stalls
        log = subprocess.run(["ssh", "-o", "BatchMode=yes", a.client_host, f"cat '{a.mt_dir}/server.out'"], capture_output=True, text=True).stdout
        stall = [x for x in stalls(log) if x[0] == save + ".zip"]
        subprocess.run(["scp", "-q", f"{a.client_host}:{a.mt_dir}/data/saves/{save}.zip", os.path.join(out_dir, "test-map.zip")], check=True)
        row = dict(seed=seed, factors=factors, built=built, build_s=took, verdict_ok=ok, why=why, adjust_left=adjust, setup_players=joined,
                   acceptance=accept or "pass", open64=open64, shared_oil_distance=shared_d, nearest_other_oil=nearest_other,
                   oil_clear=round(oil_clear), reach=reach, generate_s=gen_s, save_stall_s=stall[-1][1] if stall else None,
                   oil_before=before["oil"], oil_after=after["oil"],
                   before=before["starts"], after=after["starts"], save=os.path.join(out_dir, "test-map.zip"))
        json.dump(row, open(os.path.join(out_dir, "build.json"), "w"), indent=1)
        print(json.dumps({k: row[k] for k in ("seed", "factors", "built", "build_s", "verdict_ok", "why", "adjust_left", "acceptance",
                                               "open64", "shared_oil_distance", "nearest_other_oil", "oil_clear", "reach", "generate_s",
                                               "save_stall_s", "save")}), flush=True)
    finally:
        subprocess.run([sh, "stop"], check=False, capture_output=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("layout", "create", "setup", "assign", "join", "chart-test", "report", "contacts", "seed-search", "add-humans",
                 "natural-search", "natural-build"):
        p = sub.add_parser(name)
        p.add_argument("--teams", type=int, default=4)
        p.add_argument("--team-names", nargs='+', choices=TEAMS)
        p.add_argument("--distance", type=float, default=DISTANCE)
        p.add_argument("--home", choices=("away", "toward"), default="away", help="each team's own patches: away from or toward the middle")
        p.add_argument("--no-middle", action="store_true", help="three or more teams: no third site in the middle")
        p.add_argument("--planet-ring", type=float, default=PLANET_RING)
        p.add_argument("--dir")
        p.add_argument("--seed", type=int, default=274274)
        p.add_argument("--docker")
        p.add_argument("--host", default="127.0.0.1")
        p.add_argument("--port", type=int, default=27274)
        p.add_argument("--password-file")
        p.add_argument("--player")
        p.add_argument("--team")
        p.add_argument("--planet-chunks", type=int, default=4)
        p.add_argument("--corridor", action="store_true")
        p.add_argument("--margins", type=int, nargs="*", default=[64, 96, 128])
        p.add_argument("--enemy-frequency", type=float, default=ENEMY[0])
        p.add_argument("--enemy-size", type=float, default=ENEMY[1])
        p.add_argument("--natural-enemy-frequency", type=float, default=1.0, help="natural-search: enemy base frequency (vanilla 1)")
        p.add_argument("--client-app", default=MAC_APP)
        p.add_argument("--client-host", default="imac.local")
        p.add_argument("--mt-dir", default=MT_DIR)
        p.add_argument("--keep", action="store_true", help="join: leave the client running")
        p.add_argument("--seeds", type=int, nargs="*", default=[])
        p.add_argument("--close-corridors", action="store_true")
        p.add_argument("--game-port", type=int, default=34475)
        p.add_argument("--join-timeout", type=int, default=240)
        p.add_argument("--seconds", type=int, default=60)
        p.add_argument("--humans", action="store_true", help="layout, create: with the human team (HUMAN_TEAM)")
        p.add_argument("--human-factor", type=float, default=HUMAN_FACTOR)
        p.add_argument("--count", type=int, default=40, help="natural-search: random seeds when --seeds is empty")
        p.add_argument("--oil-clear", type=float, help="natural-search/build: clear natural oil fields within this of each start (default 1.6 x the ring radius)")
        p.add_argument("--tag", help="natural-build: write the build's files in natural/SEED/TAG (a trial)")
    a = ap.parse_args()
    if os.environ.get('POG_CLAIM_OWNER') and a.cmd in ('setup','assign','join','chart-test','seed-search','add-humans','natural-search','natural-build'):
        from run_state import claim
        claim()
    {"layout": cmd_layout, "create": cmd_create, "setup": cmd_setup, "assign": cmd_assign, "join": cmd_join,
     "chart-test": cmd_chart_test, "report": cmd_report, "contacts": cmd_contacts, "seed-search": cmd_seed_search,
     "add-humans": cmd_add_humans, "natural-search": cmd_natural_search, "natural-build": cmd_natural_build}[a.cmd](a)


if __name__ == "__main__":
    main()
