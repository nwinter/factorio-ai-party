#!/usr/bin/env python3
"""(note-mt309-z25) A labeled picture of a natural-build map: the starts in their team colours, the shared oil field,
the clear radius round each start, the natural oil left in the generated area, water, ores, nests and a scale.

  python3 tools/mt/map_picture.py BUILD_DIR --out map.png [--clear D] [--generated R]

BUILD_DIR holds natural-build's build.json, grid.json and layout.json. --clear D draws the map as a build at clear
distance D would leave it (whole natural fields within D of a start removed from the read before the build), and
--generated R marks the square that build made (R from the middle), so a build at another D can be compared on the
same terrain."""
import argparse, json, math, os

TEAM_RGB = {"green": "#2e9e44", "yellow": "#e0b400", "blue": "#2f6fd6", "red": "#d03a2f"}
ORE_RGB = {"i": "#7f93a8", "c": "#d9824b", "k": "#3b3b3b", "s": "#b59a6b", "u": "#7ccf3c"}
ORE_NAME = {"i": "iron", "c": "copper", "k": "coal", "s": "stone", "u": "uranium"}


def fields(points, link=40):
    """Oil wells in fields: wells within `link` of each other join (LUA_BUILD's comps)."""
    parent = list(range(len(points)))
    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]; i = parent[i]
        return i
    for i in range(len(points)):
        for j in range(i + 1, len(points)):
            if math.dist(points[i], points[j]) <= link:
                parent[find(i)] = find(j)
    out = {}
    for i, p in enumerate(points):
        out.setdefault(find(i), []).append(tuple(p))
    return list(out.values())


def oil_at(build, spawns, clear):
    """(natural oil left, removed, shared wells) for a build at clear distance `clear`: whole fields with a well within
    `clear` of a start removed; the shared field as built."""
    sh = (build.get("built") or {}).get("shared_oil") or {}
    sc = sh.get("centre")
    shared = [tuple(p) for p in build["oil_after"] if sc and math.dist(p, (sc["x"], sc["y"])) <= 40]
    left, removed, n = [], [], 0
    for f in fields(build["oil_before"]):
        near = any(math.dist(p, sp) <= clear for p in f for sp in spawns)
        (removed if near else left).extend(f); n += near
    return left, removed, shared, n


def nearest(points, spawns):
    out = []
    for sp in spawns:
        d, p = min(((math.dist(p, sp), p) for p in points), default=(None, None))
        out.append((round(d) if d else None, p))
    return out


def draw(build, grid, lay, out, clear=None, generated=None):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Circle, Rectangle
    import numpy as np
    teams = lay["teams"]
    spawns = [tuple(t["spawns"]["nauvis"]) for t in teams]
    centre = (sum(x for x, _ in spawns) / 3, sum(y for _, y in spawns) / 3)
    clear = clear or build["oil_clear"]
    left, removed, shared, nf = oil_at(build, spawns, clear)
    x0, y0, size = grid["x0"], grid["y0"], grid["size"]
    ext = (x0, x0 + size, y0 + size, y0)   # map y grows south: north at the top
    fig, ax = plt.subplots(figsize=(12, 12), dpi=110)
    land = np.ones((1, 1, 3)) * np.array([0.93, 0.91, 0.85])
    ax.imshow(land, extent=ext)
    w = np.array([[int(ch) / 9 for ch in row] for row in grid["water"]["rows"]])
    rgba = np.zeros(w.shape + (4,)); rgba[..., :3] = (0.36, 0.6, 0.85); rgba[..., 3] = np.clip(w * 1.1, 0, 1)
    ax.imshow(rgba, extent=ext, interpolation="nearest")
    ore = grid["ore"]["rows"]
    orgba = np.zeros((len(ore), len(ore), 4))
    for r, row in enumerate(ore):
        for c, ch in enumerate(row):
            if ch in ORE_RGB:
                h = ORE_RGB[ch].lstrip("#"); orgba[r, c] = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)] + [0.55]
    ax.imshow(orgba, extent=ext, interpolation="nearest")
    if grid.get("nests"):
        nx, ny = zip(*grid["nests"]); ax.scatter(nx, ny, s=7, c="#c0392b", marker="^", linewidths=0, label="enemy nest", zorder=3)
    if removed:
        rx, ry = zip(*removed); ax.scatter(rx, ry, s=16, facecolors="none", edgecolors="#888888", linewidths=0.8, label="natural oil removed by the build", zorder=4)
    if left:
        lx, ly = zip(*left); ax.scatter(lx, ly, s=22, c="black", label="natural oil left (a well)", zorder=5)
    if shared:
        sx, sy = zip(*shared); ax.scatter(sx, sy, s=40, c="#8e44ad", edgecolors="white", linewidths=0.6, zorder=6,
                                          label=f"shared oil field ({len(shared)} wells)")
        mx, my = sum(sx) / len(sx), sum(sy) / len(sy)
        d = (build.get("shared_oil_distance") or [round(math.dist((mx, my), spawns[0]))])[0]
        ax.annotate(f"shared field\n{len(shared)} wells, {d} from each start", (mx, my), xytext=(mx + 60, my - 90), fontsize=10,
                    color="#5b2c6f", arrowprops=dict(arrowstyle="-", color="#5b2c6f"), zorder=7)
    near = nearest(left, spawns)
    for t, sp, (d, p) in zip(teams, spawns, near):
        col = TEAM_RGB.get(t["name"], "black")
        ax.add_patch(Circle(sp, clear, fill=False, ls="--", lw=1.6, ec=col, zorder=6))
        ax.scatter([sp[0]], [sp[1]], s=260, c=col, edgecolors="black", linewidths=1.2, zorder=10)
        label = f"{t['name']} start" + (f"\nnearest other oil {d}" if d else "\nno other oil in the generated area")
        dx, dy = sp[0] - centre[0], sp[1] - centre[1]; k = math.hypot(dx, dy) or 1
        ax.annotate(label, sp, xytext=(sp[0] + (150 + 90 * abs(dx / k)) * dx / k, sp[1] + 150 * dy / k), ha="center", va="center", fontsize=10, fontweight="bold",
                    color=col, zorder=9,
                    bbox=dict(boxstyle="round,pad=0.2", fc="white", ec="none", alpha=0.75))
        if p:
            ax.plot([sp[0], p[0]], [sp[1], p[1]], color=col, lw=0.8, ls=":", zorder=5)
    if generated:
        g = generated
        ax.add_patch(Rectangle((centre[0] - g, centre[1] - g), 2 * g, 2 * g, fill=False, ec="#555555", lw=1.2, ls="-.", zorder=6))
        ax.text(centre[0] - g + 12, centre[1] - g + 40, "generated at the build; oil outside it appears once a team explores there",
                fontsize=9, color="#333333", zorder=7, bbox=dict(boxstyle="round,pad=0.2", fc="white", ec="none", alpha=0.7))
    else:
        ax.text(x0 + 12, y0 + 40, "the whole picture is the area generated at the build", fontsize=9, color="#333333", zorder=7,
                bbox=dict(boxstyle="round,pad=0.2", fc="white", ec="none", alpha=0.7))
    # scale bar, 500 tiles, bottom left
    bx, by = x0 + 0.05 * size, y0 + 0.95 * size
    ax.plot([bx, bx + 500], [by, by], color="black", lw=4, zorder=9)
    ax.text(bx + 250, by - 25, "500 tiles", ha="center", fontsize=10, zorder=9)
    from matplotlib.lines import Line2D
    handles, labels = ax.get_legend_handles_labels()
    handles.append(Line2D([], [], color="#444444", ls="--")); labels.append(f"clear radius {round(clear)} round each start")
    for ch in "ikcsu":
        if any(ch in row for row in ore):
            handles.append(Rectangle((0, 0), 1, 1, fc=ORE_RGB[ch], alpha=0.55)); labels.append(ORE_NAME[ch] + " ore")
    handles.append(Rectangle((0, 0), 1, 1, fc=(0.36, 0.6, 0.85))); labels.append("water")
    ax.legend(handles, labels, loc="upper right", fontsize=9, framealpha=0.85)
    ax.set_xlim(x0, x0 + size); ax.set_ylim(y0 + size, y0)
    ax.set_xlabel("x (tiles)"); ax.set_ylabel("y (tiles, north up)")
    ax.set_title(f"Seed {build['seed']}: natural oil cleared within {round(clear)} of each start "
                 f"(nearest other oil {', '.join(str(d) for d, _ in near)})", fontsize=12)
    fig.tight_layout(); fig.savefig(out); plt.close(fig)
    return {"clear": round(clear), "left_wells": len(left), "removed_wells": len(removed), "fields_removed": nf,
            "nearest_other_oil": [d for d, _ in near], "shared_wells": len(shared)}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("build_dir")
    ap.add_argument("--out", required=True)
    ap.add_argument("--clear", type=float)
    ap.add_argument("--generated", type=float, help="mark the square a build made, this far from the middle")
    a = ap.parse_args()
    rd = lambda n: json.load(open(os.path.join(a.build_dir, n)))
    print(json.dumps(draw(rd("build.json"), rd("grid.json"), rd("layout.json"), a.out, a.clear, a.generated)))


if __name__ == "__main__":
    main()
