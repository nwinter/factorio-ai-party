#!/usr/bin/env python3
"""(cp29, note-mt309-z51) The team run's days for the site: which day videos ran, and when the next shift starts.

  python3 site/team_days.py refresh --config CONFIG     (tools/site-refresh.sh, before the build)

CONFIG is a private JSON file outside the repository, beside the run's broadcast receipts:
  {"run": "pub1", "runs_dir": "<the folder holding RUN/op/public-site>"}
Its folder holds broadcasts/dayN.json (tools/mt/public_broadcast.py create's receipts). refresh asks YouTube for each
day's lifecycle and writes days.json beside CONFIG with public fields only (run id, day number, video id, title,
times, lifecycle, privacy), then prints the runs_dir for the build's team run archive. A failed YouTube read keeps the
last days.json. The build reads days.json with --team-days and never calls YouTube.
"""
import argparse
import datetime
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo('America/Los_Angeles')
API = 'https://www.googleapis.com/youtube/v3'


def receipts(folder):
    """(day, receipt) for each broadcasts/dayN.json, by day."""
    found = []
    for p in Path(folder).glob('day*.json'):
        m = re.fullmatch(r'day(\d{1,3})\.json', p.name)
        if not m:
            continue
        try:
            r = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(r, dict) and isinstance(r.get('id'), str):
            found.append((int(m.group(1)), r))
    return sorted(found, key=lambda x: x[0])


def lookup(api, ids):
    """{video id: YouTube's row} for the ids, 50 a request."""
    rows = {}
    for i in range(0, len(ids), 50):
        part = ids[i:i + 50]
        url = API + '/liveBroadcasts?' + urlencode({'id': ','.join(part), 'part': 'id,snippet,status', 'maxResults': 50})
        for row in api.call('GET', url).get('items', []):
            rows[row['id']] = row
    return rows


def days(found, rows, run):
    out = []
    for day, r in found:
        row = rows.get(r['id']) or {}
        snip, status = row.get('snippet') or {}, row.get('status') or {}
        req = (r.get('request') or {}).get('snippet') or {}
        out.append({'day': day, 'video': r['id'], 'title': str(snip.get('title') or req.get('title') or f'Day {day}')[:200],
                    'scheduled': snip.get('scheduledStartTime') or req.get('scheduledStartTime'),
                    'start': snip.get('actualStartTime'), 'end': snip.get('actualEndTime'),
                    'status': status.get('lifeCycleStatus'), 'privacy': status.get('privacyStatus')})
    return {'schema': 1, 'run': run, 'days': out}


def refresh(config, api=None):
    config = Path(config)
    cfg = json.loads(config.read_text())
    run = cfg.get('run')
    if not isinstance(run, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', run):
        raise SystemExit(f'{config}: no valid "run"')
    found = receipts(config.parent / 'broadcasts')
    if api is None:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools/mt'))
        from broadcast_rotation import LiveAPI
        api = LiveAPI()
    data = days(found, lookup(api, [r['id'] for _, r in found]), run)
    data['updated'] = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
    tmp = config.parent / 'days.json.tmp'
    tmp.write_text(json.dumps(data, indent=2) + '\n')
    tmp.replace(config.parent / 'days.json')
    return cfg.get('runs_dir') or ''


def stamp(value):
    try:
        return datetime.datetime.fromisoformat(str(value).replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


def finished(data):
    """The days whose public broadcast ran to the end, newest first (a day that never ran is skipped)."""
    rows = [d for d in (data or {}).get('days', []) if d.get('status') == 'complete' and d.get('privacy') == 'public'
            and isinstance(d.get('video'), str) and re.fullmatch(r'[A-Za-z0-9_-]{6,20}', d['video'])]
    return sorted(rows, key=lambda d: (stamp(d.get('start') or d.get('scheduled')) or 0, d['day']), reverse=True)


def day_date(d):
    """'Wed Dec 9' in Pacific time, from the broadcast's start (else its schedule)."""
    t = stamp(d.get('start') or d.get('scheduled'))
    if t is None:
        return ''
    at = datetime.datetime.fromtimestamp(t, PACIFIC)
    return f'{at:%a %b} {at.day}'


def upcoming(data, now):
    """The next shift: the earliest public day still to run (ready, or scheduled later than now)."""
    rows = [d for d in (data or {}).get('days', []) if d.get('privacy') == 'public'
            and d.get('status') in ('created', 'ready', 'testStarting', 'testing') and stamp(d.get('scheduled'))]
    rows = [d for d in rows if stamp(d['scheduled']) > now - 6 * 3600]
    return min(rows, key=lambda d: stamp(d['scheduled']), default=None)


def status_fields(data, now):
    """status.json's replay (the newest finished day) and next (the next shift), when the run has them."""
    out = {}
    done = finished(data)
    if done:
        d = done[0]
        out['replay'] = {'youtube_video_id': d['video'], 'day': d['day'],
                         'label': f'Not live. Last shift: Day {d["day"]}, {day_date(d)}.'.replace(', .', '.')}
    nxt = upcoming(data, now)
    if nxt:
        out['next'] = {'title': f'Day {nxt["day"]} of the team race', 'when': nxt['scheduled']}
    return out


def drop_past_next(status, fields, now):
    """(cp30d, note-mt309-z62 14:55) with no team day upcoming, status.json's hand-set 'next' stays only while its time
    is still ahead: a past one (Dec 14: 'Day 4', Dec 13 10:00) would read as the next shift. One that cannot be read
    stays. FIELDS' own next (from upcoming(), up to 6 h after its start) is never touched."""
    nxt = status.get('next')
    if 'next' not in fields and isinstance(nxt, dict):
        when = stamp(nxt.get('when'))
        if when is not None and when <= now:
            status.pop('next')
    return status


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('command', choices=['refresh'])
    ap.add_argument('--config', required=True)
    a = ap.parse_args()
    print(refresh(a.config))


if __name__ == '__main__':
    main()
