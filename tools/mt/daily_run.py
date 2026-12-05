#!/usr/bin/env python3
"""(mt309 note-mt309-z20) The public run's daily window: one session a day (10:00-14:00 PST by default) for every seat at
once, on top of full_run.py.
  tools/mt/daily_run.py RUN [--window 10:00-14:00] [--tz America/Los_Angeles] [--execute] [--once]
Each step reads the clock and op/full-run.json, so starting it again (after a chonk restart) is the resume command:
- in the window, with no session yet today and every seat with fresh quota room, it starts the next shift for every
  seat (ending at the window's end), sets the session rule (one seat at its stop stops every seat), makes sure the
  watch runs, and resumes the world;
- in the window with the session running, it makes sure the watch runs (the watch restarts clients that are gone);
- once the session has ended (the window's end, or a seat's stop) or outside the window, the world stays paused.
A stopped session does not resume the same day; the next window starts once every seat has room again. A session
starts late in a window only with at least MIN_MINUTES left. The operator's own shutdown (phase stopped) is left alone.
Without --execute it prints what one step would do."""
import argparse
import datetime
import json
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

from run_state import ROOT, alert, lock, op_dir, pinned, read, write
import full_run

MIN_MINUTES = 30
POLL_S = 30


def window_of(now, window, tz):
    """(local date, window start epoch, window end epoch) for the day of `now`."""
    local = datetime.datetime.fromtimestamp(now, tz)
    (h1, m1), (h2, m2) = [map(int, x.split(":")) for x in window.split("-")]
    start = local.replace(hour=h1, minute=m1, second=0, microsecond=0)
    end = local.replace(hour=h2, minute=m2, second=0, microsecond=0)
    return local.date().isoformat(), start.timestamp(), end.timestamp()


def rooms_for(state, now):
    brief = read(full_run.Path.home()/'.cache/ai-usage/agent-brief.json', {})
    hits, rooms = {}, {}
    for folder in {a['folder'] for a in state['agents'].values()}:
        h, r = full_run.quota(brief, full_run.Path(folder)/'team.tsv', now); hits.update(h); rooms.update(r)
    return hits, rooms


def watcher_alive(run):
    out = subprocess.run(['pgrep', '-f', f'full_run.py watch {run}$'], capture_output=True, text=True).stdout.split()
    return bool(out)


def start_watcher(op, run):
    with (op/'full-watch.log').open('a') as log:
        p = subprocess.Popen([sys.executable, str(ROOT/'tools/mt/full_run.py'), 'watch', run], cwd=ROOT,
                             stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    with (op/'helpers.pid').open('a') as out: out.write(str(p.pid) + '\n')
    return p.pid


def decide(state, daily, now, window, tz, hits, rooms):
    """One step's action, from the clock and the state alone: ('start', minutes) | ('watch',) | ('end',) | ('pause',)
    | ('wait', why) | ('idle', why)."""
    day, ws, we = window_of(now, window, tz)
    phase = state['phase']
    if phase == 'stopped':
        return ('idle', 'the operator stopped the run')
    if phase == 'running':
        return ('watch',) if ws <= now < we else ('end',)
    if not daily.get('paused'):
        return ('pause',)
    if not (ws <= now < we):
        return ('idle', 'outside the window')
    if day in daily.get('days', {}):
        return ('idle', f"today's session already {daily['days'][day].get('end_why') or 'ran'}")
    left = int((we - now) / 60)
    if left < MIN_MINUTES:
        return ('idle', f'{left} min left in the window')
    names = list(state['agents'])
    missing = [n for n in names if n not in rooms]
    if missing:
        return ('wait', 'no fresh quota room for ' + ', '.join(sorted(missing)) + (f" (at the stop: {', '.join(sorted(hits))})" if hits else ''))
    return ('start', left)


def step(run, window, tz, execute, now=None):
    pinned(); op = op_dir(run); now = now or time.time()
    dpath = op/'daily.json'
    daily = read(dpath, {}) or {}
    state = read(op/'full-run.json'); assert state, 'no full-run.json'
    hits, rooms = rooms_for(state, now)
    action = decide(state, daily, now, window, tz, hits, rooms)
    day = window_of(now, window, tz)[0]
    if not execute:
        return action
    if action[0] == 'start':
        with lock(op/'agents.lock'):
            state = read(op/'full-run.json')
            state['phase'] = 'running'; state['session_rule'] = True; state.pop('session_stop', None)
            names = list(state['agents'])
            for a in state['agents'].values(): a.pop('hold_reason', None)
            full_run.change(op, state, names, action[1], reason='shift')
            state['max_shifts'] = max(a['shift'] for a in state['agents'].values())
            full_run.indexes(op, state); write(op/'full-run.json', state)
        if not watcher_alive(run): start_watcher(op, run)
        full_run.pause_world(False)
        daily.setdefault('days', {})[day] = dict(start=now, minutes=action[1])
        daily['paused'] = False
        full_run.event(op, 'session-started', day=day, minutes=action[1])
    elif action[0] == 'watch':
        if not watcher_alive(run):
            start_watcher(op, run); alert(op, 'daily-watch-restarted', f'{run}: the watch was not running in the window')
    elif action[0] == 'end':
        with lock(op/'agents.lock'):
            state = read(op/'full-run.json')
            for a in state['agents'].values():
                full_run.stop_client(a); a['held'] = True; a['hold_reason'] = 'window'; a['completed'] = True
            state['phase'] = 'shifts-complete'; write(op/'full-run.json', state)
        full_run.pause_world(True); daily['paused'] = True
        d = daily.setdefault('days', {}).setdefault(day, {}); d.update(end=now, end_why='ended at the window')
        full_run.event(op, 'session-ended', day=day, why='window')
    elif action[0] == 'pause':
        full_run.pause_world(True); daily['paused'] = True
        why = 'a seat reached its stop' if state['phase'] == 'session-stopped' else 'the shift ended'
        stop = state.get('session_stop') or {}
        sday = window_of(stop.get('at', now), window, tz)[0]
        d = daily.setdefault('days', {}).setdefault(sday, {}); d.setdefault('end', now); d['end_why'] = why
        full_run.event(op, 'session-ended', day=sday, why=why)
    elif action[0] == 'wait' and daily.get('waiting') != [day, action[1]]:
        daily['waiting'] = [day, action[1]]; alert(op, 'daily-waiting', action[1])
    daily['last'] = dict(at=now, action=list(action))
    write(dpath, daily)
    return action


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('run'); p.add_argument('--window', default='10:00-14:00'); p.add_argument('--tz', default='America/Los_Angeles')
    p.add_argument('--execute', action='store_true'); p.add_argument('--once', action='store_true')
    a = p.parse_args(); tz = ZoneInfo(a.tz)
    if not a.execute or a.once:
        print(json.dumps(step(a.run, a.window, tz, a.execute))); return
    while True:
        try: print(time.strftime('%H:%M:%S'), json.dumps(step(a.run, a.window, tz, True)), flush=True)
        except Exception as e: alert(op_dir(a.run), 'daily-error', e)
        time.sleep(POLL_S)


if __name__ == '__main__':
    main()
