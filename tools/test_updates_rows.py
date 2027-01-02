#!/usr/bin/env python3
"""The Updates page's open rows: priority, owner and re-plans (d26 batch235 UR, viewer Aurora site:5022):
python3 tools/test_updates_rows.py

Checks, on a temp copy (never site/content/operator-updates.json) and with every time given (no clock):
- add and set take --priority and --owner (a role; a person's name or an account refused); set --owner keeps the owner
  it replaces in owner_history; a re-plan keeps the first planned date (replanned); the id, the asked date and who
  asked stay;
- the page: each open row's priority and owner (and before), nothing on a live row; the backlog line at the top and in
  updates.json; a row without the fields renders, and so does one from before Jan 1 2027 that still has its review
  times, which the page does not show; load() refuses a bad priority or owner; the owner check refuses every name
  build.py's _BLOCKED keeps off the site;
- the review commands are gone (due, reviewed, --next-review).
"""
import html, json, re, subprocess, sys, tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "site"))
import updates  # noqa: E402

TOOL = REPO / "tools" / "operator_updates.py"


def esc(s):
    return html.escape(str(s), quote=True)


def main():
    with tempfile.TemporaryDirectory() as d:
        f = str(Path(d) / "u.json")
        assert Path(f).resolve() != (REPO / "site" / "content" / "operator-updates.json").resolve()

        def run(*a):
            return subprocess.run([sys.executable, str(TOOL), "--file", f, *a], capture_output=True, text=True)

        def rows():
            return {u["id"]: u for u in updates.load(f)["updates"]}

        def ok(*a):
            r = run(*a)
            assert r.returncode == 0, (a, r.stdout, r.stderr)
            return r.stdout.strip()

        ok("add", "old-ask", "--title", "Old ask", "--by", "Aurora", "--ref", "site:4400", "--asked", "2026-10-23 08:00",
           "--at", "2026-10-23 09:00", "--priority", "urgent", "--owner", "engineer batch228")
        ok("add", "new-ask", "--title", "New ask", "--by", "Sol", "--ref", "#2400", "--asked", "2026-10-25 08:00", "--at", "2026-10-25 09:00")
        ok("add", "later-ask", "--title", "Later ask", "--by", "Aurora", "--ref", "site:4500", "--asked", "2026-10-24 08:00",
           "--at", "2026-10-24 09:00", "--priority", "later")
        ok("add", "done-ask", "--title", "Done ask", "--by", "Aurora", "--status", "live", "--work", "batch200", "--at", "2026-10-24 10:00")
        u = rows()["old-ask"]
        assert (u["priority"], u["owner"]) == ("urgent", "engineer batch228"), u
        # refused, the file unchanged: a person's name or an account as owner, an unknown priority, a review time
        before = Path(f).read_text()
        for bad in (["--owner", "Nick"], ["--owner", "nick winter"], ["--owner", "claude-b session"], ["--owner", "a@b.example"],
                    ["--owner", "x" * 81], ["--owner", " "], ["--priority", "high"], ["--next-review", "+4h"]):
            r = run("set", "old-ask", *bad, "--at", "2026-10-25 10:00")
            assert r.returncode != 0, (bad, r.stdout)
        assert Path(f).read_text() == before
        # the work changes hands and is re-planned: the id, the asked date and who asked stay; the first planned date too
        out = ok("set", "old-ask", "--status", "in progress", "--work", "batch228 W1", "--at", "2026-10-24 09:00")
        out = ok("set", "old-ask", "--owner", "engineer batch233", "--priority", "normal", "--at", "2026-10-25 11:00")
        assert out == "old-ask: priority normal; owner engineer batch233", out
        out = ok("set", "old-ask", "--status", "planned", "--at", "2026-10-25 12:00")
        assert out == "old-ask: planned again 2026-10-25 12:00 (first planned 2026-10-23 09:00)", out
        u = rows()["old-ask"]
        assert u["id"] == "old-ask" and u["requested_by"] == [{"name": "Aurora", "ref": "site:4400"}], u
        assert u["dates"] == {"asked": "2026-10-23 08:00", "planned": "2026-10-23 09:00", "in progress": "2026-10-24 09:00",
                              "replanned": "2026-10-25 12:00"}, u["dates"]
        assert u["owner_history"] == [{"owner": "engineer batch228", "until": "2026-10-25 11:00"}] and u["owner"] == "engineer batch233", u
        assert updates.stage(u) == updates.when("2026-10-25 12:00")
        for gone in (["due"], ["reviewed", "old-ask"]):
            assert run(*gone).returncode == 2, gone  # no such command
        # the page: an open row's priority and owner, the backlog line; a live row has none; a row without the fields
        # renders, and one from before the reviews ended keeps its times in the file only
        data = json.loads(Path(f).read_text())
        data["updates"].append({"id": "bare", "title": "Bare", "status": "in progress", "work": "batch100", "dates": {"in progress": "2026-10-20 10:00"},
                                "next_review": "2026-10-26 14:40", "reviewed": "2026-10-26 10:40"})
        data["backlog_reviewed"] = "2026-10-26 10:43"
        Path(f).write_text(json.dumps(data))
        data = updates.load(f)
        built = updates.when("2026-10-26 15:00")
        body, _ = updates.build_page(data, {}, {}, esc, built=built)
        li = {m.group(1): m.group(0) for m in re.finditer(r'<li class="upd" [^>]*id="u-([^"]+)".*?</li>', body, re.S)}
        assert ('<p class="small upd-owner"><span class="fx-chip fx-chip--blue upd-priority">normal</span> · Owner engineer batch233'
                ' <span class="muted">(before: engineer batch228)</span></p>') in li["old-ask"], li["old-ask"]
        assert "planned again Sun 25 Oct 12:00" in li["old-ask"], li["old-ask"]
        assert "upd-owner" not in li["done-ask"], li["done-ask"]
        assert '<span class="muted">no priority set</span> · <span class="muted">no owner set</span></p>' in li["bare"], li["bare"]
        assert "14:40" not in body and "10:43" not in body and "review" not in "".join(li.values()).lower(), "a review time on the page"
        line = "4 rows open (planned or in progress)."
        assert f'<p class="small upd-backlog" id="upd-backlog">{line}</p>' in body, body[:1500]
        assert updates.updates_json(data, {}, {}, esc, built=built)["backlog"] == line
        # load() refuses what the tool would
        for k, v in (("priority", "high"), ("owner", "Nick"), ("owner_history", [{"owner": "operator"}])):
            bad = json.loads(Path(f).read_text())
            bad["updates"][0][k] = v
            g = Path(d) / "bad.json"
            g.write_text(json.dumps(bad))
            try:
                updates.load(g)
                raise AssertionError(f"load took {k}={v!r}")
            except ValueError:
                pass
    # the owner check refuses every name the build keeps off the site (build.py _BLOCKED), and takes roles
    src = (REPO / "site" / "build.py").read_text()
    pat = re.search(r'_BLOCKED = re\.compile\(r"(.*?)"\)', src).group(1)
    names = re.findall(r"[A-Za-z][A-Za-z-]+", pat.replace("(?i:", "").replace("\\b", " "))
    assert len(names) >= 7, names  # the account and tool names (the owner's name left the list d27)
    for n in names:
        assert not updates.owner_ok(f"engineer {n}") and not updates.owner_ok(f"engineer {n.lower()}"), n
    for role in ("operator", "engineer batch233", "analyst", "the stream's owner"):
        assert updates.owner_ok(role), role
    print("updates rows: ok (priority and owner on add and set, owner history and re-plans keep the first dates, the "
          "page's owner and backlog lines, no review times, roles only)")

if __name__ == "__main__":
    main()
