#!/usr/bin/env python3
"""(mt309 note-mt309-z20) The public run's daily window: one session a day (10:00-14:00 PST by default) for every seat at
once, on top of full_run.py.
  tools/mt/daily_run.py RUN [--window 10:00-14:00] [--tz America/Los_Angeles] [--execute] [--once]
The window is --window, else op/daily.json's "window" (resume_run.py --window sets it), else 10:00-14:00.
Each step reads the clock and op/full-run.json, so starting it again (after a chonk restart) is the resume command:
- in the window, with no session yet today and every seat with fresh quota room, it starts the next shift for every
  seat (ending at the window's end), sets the session rule (one seat at its stop stops every seat), makes sure the
  watch runs, and resumes the world;
- a running session it did not start (launch.py's, started paused) is taken over once in the window: the session rule
  set, every seat's deadline at the window's end, the shift count capped there, and the world resumed;
- in the window with the session running, it makes sure the watch runs (the watch restarts clients that are gone);
- once the session has ended (the window's end, or a seat's stop) or outside the window, the world stays paused.
The server watchdog runs at every step: a server that is down for SERVER_DOWN_STEPS steps, or up with RCON silent for
SERVER_HUNG_STEPS, is restarted from the newest whole rotating save (autosave.py's slots on the iMac), at most
MAX_RESTARTS a day; outside a session the world is paused again after it.
A stopped session does not resume the same day; the next window starts once every seat has room again. A session
starts late in a window only with at least MIN_MINUTES left. The operator's own shutdown (phase stopped) is left alone.
Without --execute it prints what one step would do."""
import argparse
import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

from run_state import ROOT, alert, is_local, lock, lock_within, op_dir, pinned, read, server_host, write
import full_run

MIN_MINUTES = 30
POLL_S = 30
SERVER_DOWN_STEPS, SERVER_HUNG_STEPS, MAX_RESTARTS = 2, 10, 3
IMAC_MT = ROOT/'tools/mt/imac_mt.sh'


def server_status():
    """'up' | 'hung' (the process lives, RCON does not answer) | 'down' | 'unreachable' (cp28c, note-mt309-z42/z44:
    the iMac does not answer ssh, or the status call times out; on Dec 9 it raised TimeoutExpired, so nothing counted)."""
    try:
        out = subprocess.run([str(IMAC_MT), 'status'], capture_output=True, text=True, timeout=180).stdout.strip()
    except subprocess.TimeoutExpired:
        return 'unreachable'
    if out.startswith('unreachable'):
        return 'unreachable'
    if out.startswith('running'):
        return 'hung' if 'RCON does not answer' in out else 'up'
    return 'down'


def newest_save(run):
    """The newest rotating save of this run on the iMac whose ZIP reads whole."""
    import autosave
    code = ('import glob,json,os,sys,zipfile\n'
            'fs=sorted(glob.glob(sys.argv[1]+"/"+sys.argv[2]+"-auto-*.zip"),key=os.path.getmtime,reverse=True)\n'
            'for f in fs:\n'
            '  try:\n'
            '    with zipfile.ZipFile(f) as z:\n'
            '      if z.testzip() is None: print(json.dumps([f,os.path.getmtime(f)])); break\n'
            '  except Exception: pass\n')
    out = autosave.remote(code, autosave.REMOTE, run).strip()
    return json.loads(out) if out else None


STALL_ALERT_S = 1.0


def save_stalls(run):
    """The run's rotating saves in the server's log since it last started: [[file, seconds], ...] (autosave.stalls)."""
    import autosave, shlex
    path = os.environ.get('MT_DIR', '/Users/owner/pog-mt21') + '/server.out'
    if is_local():   # (cp28d) the server on this machine
        text = Path(path).read_text(errors='replace') if Path(path).exists() else ''
    else:
        text = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', server_host(), 'cat ' + shlex.quote(path)],
                              capture_output=True, text=True, timeout=60).stdout
    return autosave.stalls(text, run)


def stall_check(op, run, daily, day, before_restart=False):
    """(note-mt309 01:55 reading, operator) At each session end: the day's longest save stall in its record; an alert
    over STALL_ALERT_S (the operator then moves the rotation to 10 minutes)."""
    try:
        rows = save_stalls(run)
    except Exception as e:
        alert(op, 'save-stall-unread', e); return None
    worst = max((r[1] for r in rows), default=None)
    d = daily.setdefault('days', {}).setdefault(day, {})
    if worst is not None:
        # (note-mt309-z23) the reader sees the running server's log only: before a restart its saves are kept
        d['save_stall_max'] = max(worst, d.get('save_stall_max') or 0)
        d['save_stall_saves'] = len(rows) + d.get('save_stall_saves_before', 0)
        if before_restart:
            d['save_stall_saves_before'] = d['save_stall_saves']
        if d['save_stall_max'] > STALL_ALERT_S:
            alert(op, 'save-stall-over-1s', f"{run}: the longest rotating save today stalled the world {d['save_stall_max']} s")
    return worst


RESTART_NOTICE = ('Note from the run: the game server restarted after a fault, and the world went back to a save from about '
                  '{m} ago. What you did or wrote down in {last} did not happen in the world as it is now; '
                  'check the current state before you continue.')
RESTART_NOTICE_UNKNOWN = ('Note from the run: the game server restarted after a fault, and the world went back to a save from '
                          'before the outage. Some of what you did or wrote down just before the outage did not happen in '
                          'the world as it is now; check the current state before you continue.')


def restart_notice(op, minutes):
    """(operator on pubt1) The same line to every seat after a server restart: how far the world went back. No team or
    rival facts. Returns the seats told. (cp28c) minutes None (the outage start unknown): no number."""
    from team_views import Reader
    state = read(op/'full-run.json', {}) or {}
    reader, told = Reader(), []
    if minutes is None:
        text = RESTART_NOTICE_UNKNOWN
    else:
        n = max(1, round(minutes))
        text = RESTART_NOTICE.format(m='1 minute' if n == 1 else f'{n} minutes',
                                     last='that last minute' if n == 1 else f'those last {n} minutes')
    for a in state.get('agents', {}).values():
        try:
            reader.op('tell', {'to': a['name'], 'text': text}, team=a['team']); told.append(a['name'])
        except Exception as e:
            alert(op, 'restart-notice-failed', f"{a['name']}: {e}")
    return told


def server_watch(op, run, daily, phase, day, now):
    """None when the server is fine; else what the watchdog did."""
    sv = server_status()
    if sv == 'up':
        # (cp28c, note-mt309-z44) the outage starts after the last step that read up: the restart notice counts to it
        daily['server_bad'] = 0; daily['server_last_up'] = now; return None
    daily['server_bad'] = daily.get('server_bad', 0) + 1
    if daily['server_bad'] < (SERVER_HUNG_STEPS if sv == 'hung' else SERVER_DOWN_STEPS):
        return ('server', sv, daily['server_bad'])
    if sv == 'unreachable':
        # (cp28c, note-mt309-z42/z44) no restart attempt: newest_save and imac_mt.sh start need the iMac itself. A
        # session holds every seat as a failed restart does; outside one nothing changes until the iMac answers.
        if phase == 'running':
            return ('server', sv, 'held' if hold_for_server(op, daily, day, now, sv) else 'hold pending')
        if daily.get('unreachable_alert') != day:
            daily['unreachable_alert'] = day; alert(op, 'server-unreachable', 'the iMac does not answer: no restart until it does')
        return ('server', sv, daily['server_bad'])
    done = [r for r in daily.get('restarts', []) if r.get('day') == day]
    if len(done) >= MAX_RESTARTS:
        if daily.get('restart_budget_alert') != day:
            daily['restart_budget_alert'] = day; alert(op, 'server-restart-budget', f'{sv}: {len(done)} restarts today already')
        return ('server', sv, 'no restarts left today')
    if phase == 'running':
        stall_check(op, run, daily, day, before_restart=True)
    save = newest_save(run)
    if not save:
        alert(op, 'server-no-save', f'{sv}: no whole rotating save of {run} on the iMac'); return ('server', sv, 'no save')
    if sv == 'hung':
        subprocess.run([str(IMAC_MT), 'stop'], capture_output=True, text=True, timeout=180)
    r = subprocess.run([str(IMAC_MT), 'start', 'imac:' + save[0]], capture_output=True, text=True, timeout=400)
    ok = r.returncode == 0
    daily.setdefault('restarts', []).append(dict(day=day, at=now, was=sv, save=save[0], save_mtime=save[1], ok=ok))
    daily['server_bad'] = 0
    if ok and phase != 'running':
        full_run.pause_world(True)
    if ok:
        # (cp28c, note-mt309-z44) how far the world went back: from the save to the outage's start, never to now (a
        # long outage is not lost play); unknown, or a save after it, gives no number
        last_up = daily.get('server_last_up')
        daily['restarts'][-1]['told'] = restart_notice(op, (last_up - save[1]) / 60 if last_up and last_up >= save[1] else None)
    alert(op, 'server-restarted' if ok else 'server-restart-failed',
          f"{sv}: from {save[0].rsplit('/', 1)[-1]} (saved {int((now - save[1]) / 60)} min before)" + ('' if ok else ': ' + (r.stdout + r.stderr)[-300:]))
    full_run.event(op, 'server-restarted', was=sv, save=save[0], ok=ok)
    if not ok and phase == 'running':
        hold_for_server(op, daily, day, now)
    return ('server', sv, 'restarted' if ok else 'restart failed')


def stream_auto(daily, day):
    """(cp27e, note-mt309-z31) daily.json's stream_auto: true, a list of days, or {day: true}. Absent = off."""
    v = daily.get('stream_auto')
    return v is True or (isinstance(v, list) and day in v) or (isinstance(v, dict) and bool(v.get(day)))


def stream_launch(op, run, daily, day, action):
    """stream_day.py start|stop, detached so this loop never waits, once per day and action, only on a stream_auto
    day. Recorded in daily.json before the launch: a daily_run restart never starts a day's stream twice."""
    if not stream_auto(daily, day):
        return None
    d = daily.setdefault('days', {}).setdefault(day, {})
    key = 'stream_' + action
    if key in d:
        return None
    args = [sys.executable, str(ROOT/'tools/mt/stream_day.py'), action, run]
    if action == 'stop' and (d.get('stream_start') or {}).get('pid'):
        args += ['--after-pid', str(d['stream_start']['pid'])]
    d[key] = dict(at=time.time()); write(op/'daily.json', daily)
    with (op/'stream-day.log').open('a') as log:
        p = subprocess.Popen(args, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             start_new_session=True)
    d[key]['pid'] = p.pid; write(op/'daily.json', daily)
    return p.pid


def stream_check(op, run, daily, day):
    """In a stream_auto session whose start has finished: a live session or a ready staging whose supervisor is gone
    (chonk restarted) needs section D by hand (the broadcast is still live, so D needs A for a new one). Alerts once."""
    d = (daily.get('days') or {}).get(day) or {}
    st = d.get('stream_start')
    if not stream_auto(daily, day) or not st or 'stream_stop' in d or 'stream_needs_d' in d:
        return False
    try:
        os.kill(int(st.get('pid')), 0); return False   # still starting
    except (OSError, ValueError, TypeError):
        pass
    import public_session, public_stream
    session = read(op/'public-session.json', {}) or {}
    stream = read(op/'public-stream.json', {}) or {}
    gone = []
    if session.get('phase') == 'live' and not public_session.owned_pid(session.get('pid'), run):
        gone.append('public session')
    if stream.get('phase') in ('starting', 'ready') and not public_stream.owned(stream, run):
        gone.append('public stream')
    if not gone:
        return False
    d['stream_needs_d'] = time.time()
    alert(op, 'stream-needs-section-d', f"{' and '.join(gone)} supervisor gone (chonk restarted?): run section D by hand "
          f"(stop --keep-world, stream stop, A --install, B)")
    return True
HOLD_LOCK_S = 300
STEP_LOCK_S = 60   # (cp30a) how long a start, adopt, hold or end waits for the watch to release agents.lock


def agents_lock(op):
    """(cp30a, note-mt309-z56) agents.lock for a step's seat change, waiting up to STEP_LOCK_S for the watch's gap: the
    watch holds it through each loop, and at the window's end it is stopping the same seats, so a non-blocking lock
    raised EAGAIN ([Errno 35], Dec 9 and 13) and the step waited for the next poll. Past the bound: a clear error,
    nothing changed, the next step retries."""
    handle = lock_within(op/'agents.lock', STEP_LOCK_S)
    if handle is None:
        raise RuntimeError(f'agents.lock stayed busy for {STEP_LOCK_S} s (the watch holds it): nothing changed; the next step retries')
    return handle


def pending_hold(op, daily, now):
    """A hold that found agents.lock busy, retried at each step until it holds (or the server reads up)."""
    day = daily.get('hold_pending')
    if not day:
        return None
    state = read(op/'full-run.json', {}) or {}
    if state.get('phase') != 'running':
        daily.pop('hold_pending', None); return None
    return hold_for_server(op, daily, day, now)


def hold_for_server(op, daily, day, now, sv=None):
    """(cp27d, note-mt309-z30/z31) The first failed restart in a session holds every seat, as the window's end does,
    so no seat keeps calling a dead server. Unless the server reads up again: a restart that failed on a blip while
    the old server still runs holds nothing. The day counts as ended; the next day's start gives all six a fresh
    shift once the server is up (the server watch comes first in each step). Returns the seats held. (cp28c) sv: the
    status the caller just read (an unreachable iMac is not read twice)."""
    sv = sv or server_status()
    if sv == 'up':
        daily.pop('hold_pending', None)
        alert(op, 'server-restart-failed-but-up', 'the restart failed but the server reads up: seats not held')
        return []
    held = []
    handle = lock_within(op/'agents.lock', HOLD_LOCK_S)
    if handle is None:
        # (operator 16:21) a watch hung on the dead server with the lock held must not hang this loop: retry the
        # hold at the next step, alerting once a day
        daily['hold_pending'] = day
        if daily.get('hold_lock_alert') != day:
            daily['hold_lock_alert'] = day
            alert(op, 'seat-hold-failed', f'lock busy: agents.lock held over {HOLD_LOCK_S} s; the hold retries each step')
        return []
    with handle:
        state = read(op/'full-run.json')
        for a in state['agents'].values():
            try:
                full_run.stop_client(a)
            except Exception as e:
                alert(op, 'seat-hold-failed', f"{a['name']}: {e}")
            a['held'] = True; a['hold_reason'] = 'server'; a['completed'] = True; held.append(a['name'])
        state['phase'] = 'server-held'; write(op/'full-run.json', state)
    daily.pop('hold_pending', None)
    daily['paused'] = True   # nothing to pause on a dead server; a later restart pauses the world (phase not running)
    d = daily.setdefault('days', {}).setdefault(day, {}); d.update(end=now, end_why='server failed')
    full_run.event(op, 'session-ended', day=day, why='server', seats=sorted(held))
    why = 'the iMac is unreachable' if sv == 'unreachable' else f'{sv} after a failed restart'
    alert(op, 'seats-held-server', f'{why}: {len(held)} seats held until the next daily session')
    announce_day(op, daily, day, daily.get('window') or '10:00-14:00', 'server')
    stream_launch(op, op.parent.name, daily, day, 'stop')   # (z31 answer 3) a dead world is not streamed
    return held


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


CLIS = {'claude': ['/Users/owner/.local/bin/claude', '--version'], 'codex': ['codex', '--version'],
        'agy': ['/Users/owner/.local/bin/agy', '--version']}   # agy: the run's POG_AGY_BIN when it names one


def cli_versions():
    out = {}
    for k, cmd in CLIS.items():
        if k == 'agy' and os.environ.get('POG_AGY_BIN'):
            cmd = [os.environ['POG_AGY_BIN'], '--version']
        if k == 'codex' and os.environ.get('POG_CODEX_BIN'):   # (cp29a) the run's own Codex copy when named
            cmd = [os.environ['POG_CODEX_BIN'], '--version']
        try: out[k] = subprocess.run(cmd, capture_output=True, text=True, timeout=30).stdout.strip().splitlines()[0]
        except Exception as e: out[k] = f'unreadable: {e}'[:80]
    return out


def version_check(op, daily):
    """(note-mt309-z18) The CLI versions at the first session are the run's pins; a later session start with another
    version alerts (the session still starts)."""
    v = cli_versions()
    pins = daily.setdefault('pins', v)
    changed = {k: [pins.get(k), v[k]] for k in v if pins.get(k) != v[k]}
    if changed:
        alert(op, 'cli-version-changed', '; '.join(f'{k}: {a} -> {b}' for k, (a, b) in changed.items()))
    return v, changed


# (note-mt309-z22, Nick d27) a line in the site's chat at each session start and planned stop, and at a quota stop
LINES = {'start': "Today's session has started: all three teams play until {end} PST.",
         'end': "Today's session has ended. Play resumes at the next daily session, {start}-{end} PST.",
         'server': "Today's session stopped early: the game server failed. Play resumes at the next daily session, {start}-{end} PST.",
         'quota': ("Play is paused: one of the models has reached its usage limit, so all teams wait together. Play resumes "
                   "at the first daily session ({start}-{end} PST) after the limit resets, expected {when}.")}


def announce_day(op, daily, day, window, kind, until=None):
    """One site chat line per day and kind (full_run.say posts only while the public session is live)."""
    d = daily.setdefault('days', {}).setdefault(day, {})
    key = 'announced_' + kind
    if d.get(key):
        return False
    start, end = window.split('-')
    when = time.strftime('%a %b %-d', time.localtime(until)) if until else 'later this week'
    text = LINES[kind].format(start=start, end=end, when=when)
    session = read(op/'public-session.json', {}) or {}
    # a public broadcast only: an unlisted test's live session posts nothing to the production site
    if session.get('phase') != 'live' or session.get('privacy') != 'public':
        return False
    try:
        full_run.say(op, f'daily-{day}-{kind}', text); d[key] = time.time(); return True
    except Exception as e:
        alert(op, 'announcement-failed', e); return False


def decide(state, daily, now, window, tz, hits, rooms):
    """One step's action, from the clock and the state alone: ('start', minutes) | ('watch',) | ('end',) | ('pause',)
    | ('wait', why) | ('idle', why)."""
    day, ws, we = window_of(now, window, tz)
    phase = state['phase']
    if phase == 'stopped':
        return ('idle', 'the operator stopped the run')
    if phase == 'running':
        if now < ws and day not in daily.get('days', {}):
            # (note-mt309-z23) resume_run --hold: every seat held until the window, whose start gives all six a fresh
            # shift (pubt2: on the paused world before the window the seats spent a third of Astra's tokens)
            if daily.get('hold_before_window'):
                return ('hold',)
            # (pubt1) launched before the window (a paused launch at 09:40): left alone until the window opens
            return ('idle', 'a launched session waits for the window')
        if not (ws <= now < we):
            return ('end',)
        # a session launch.py started (paused) and daily_run has not recorded: taken over once
        return ('adopt', int((we - now) / 60)) if day not in daily.get('days', {}) else ('watch',)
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
    op = op_dir(run); os.environ.update(read(op/'full-env.json', {}) or {}); pinned(); now = now or time.time()
    dpath = op/'daily.json'
    daily = read(dpath, {}) or {}
    state = read(op/'full-run.json'); assert state, 'no full-run.json'
    if execute and daily.get('hold_pending'):
        pending_hold(op, daily, now); write(dpath, daily)
        state = read(op/'full-run.json')
    if execute:
        did = server_watch(op, run, daily, state['phase'], window_of(now, window, tz)[0], now)
        if did:
            daily['last'] = dict(at=now, action=list(did)); write(dpath, daily); return did
    hits, rooms = rooms_for(state, now)
    action = decide(state, daily, now, window, tz, hits, rooms)
    day = window_of(now, window, tz)[0]
    if not execute:
        return action
    if action[0] == 'start':
        with agents_lock(op):
            state = read(op/'full-run.json')
            state['phase'] = 'running'; state['session_rule'] = True; state.pop('session_stop', None)
            names = list(state['agents'])
            for a in state['agents'].values(): a.pop('hold_reason', None)
            full_run.change(op, state, names, action[1], reason='shift')
            state['max_shifts'] = max(a['shift'] for a in state['agents'].values())
            full_run.indexes(op, state); write(op/'full-run.json', state)
        if not watcher_alive(run): start_watcher(op, run)
        full_run.pause_world(False)
        versions, changed = version_check(op, daily)
        daily.setdefault('days', {})[day] = dict(start=now, minutes=action[1], versions=versions, changed=changed or None)
        daily['paused'] = False
        full_run.event(op, 'session-started', day=day, minutes=action[1])
        stream_launch(op, run, daily, day, 'start')
    elif action[0] == 'adopt':
        with agents_lock(op):
            state = read(op/'full-run.json')
            state['session_rule'] = True
            state['max_shifts'] = max(a['shift'] for a in state['agents'].values())
            end = window_of(now, window, tz)[2]
            for a in state['agents'].values(): full_run.set_deadline(a, end)
            write(op/'full-run.json', state)
        if not watcher_alive(run): start_watcher(op, run)
        full_run.pause_world(False)
        versions, changed = version_check(op, daily)
        daily.setdefault('days', {})[day] = dict(start=now, minutes=action[1], adopted=True, versions=versions, changed=changed or None)
        daily['paused'] = False
        full_run.event(op, 'session-adopted', day=day, minutes=action[1])
        stream_launch(op, run, daily, day, 'start')
    elif action[0] == 'hold':
        with agents_lock(op):
            state = read(op/'full-run.json')
            for a in state['agents'].values():
                full_run.stop_client(a); a['held'] = True; a['hold_reason'] = 'window'; a['completed'] = True
            state['phase'] = 'held-for-window'; write(op/'full-run.json', state)
        full_run.pause_world(True); daily['paused'] = True
        full_run.event(op, 'held-for-window', day=day, seats=sorted(state['agents']))
    elif action[0] == 'watch':
        if not watcher_alive(run):
            start_watcher(op, run); alert(op, 'daily-watch-restarted', f'{run}: the watch was not running in the window')
        stream_check(op, run, daily, day)
    elif action[0] == 'end':
        with agents_lock(op):
            state = read(op/'full-run.json')
            for a in state['agents'].values():
                full_run.stop_client(a); a['held'] = True; a['hold_reason'] = 'window'; a['completed'] = True
            state['phase'] = 'shifts-complete'; write(op/'full-run.json', state)
        full_run.pause_world(True); daily['paused'] = True
        d = daily.setdefault('days', {}).setdefault(day, {}); d.update(end=now, end_why='ended at the window')
        full_run.event(op, 'session-ended', day=day, why='window')
        stall_check(op, run, daily, day)
        announce_day(op, daily, day, window, 'end')
        stream_launch(op, run, daily, day, 'stop')
    elif action[0] == 'pause':
        full_run.pause_world(True); daily['paused'] = True
        why = 'a seat reached its stop' if state['phase'] == 'session-stopped' else 'the shift ended'
        stop = state.get('session_stop') or {}
        sday = window_of(stop.get('at', now), window, tz)[0]
        d = daily.setdefault('days', {}).setdefault(sday, {}); d.setdefault('end', now); d['end_why'] = why
        full_run.event(op, 'session-ended', day=sday, why=why)
        stall_check(op, run, daily, sday)
        announce_day(op, daily, sday, window, 'quota' if state['phase'] == 'session-stopped' else 'end', stop.get('until'))
        stream_launch(op, run, daily, sday, 'stop')   # (z31 answer 2) a quota stop stops the stream too
    elif action[0] == 'wait' and daily.get('waiting') != [day, action[1]]:
        daily['waiting'] = [day, action[1]]; alert(op, 'daily-waiting', action[1])
    # the start line once the public session is live (it starts a minute or two after the session)
    if action[0] in ('watch', 'start', 'adopt') and (daily.get('days', {}).get(day) or {}).get('start'):
        announce_day(op, daily, day, window, 'start')
    daily['last'] = dict(at=now, action=list(action))
    write(dpath, daily)
    return action


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('run'); p.add_argument('--window'); p.add_argument('--tz', default='America/Los_Angeles')
    p.add_argument('--execute', action='store_true'); p.add_argument('--once', action='store_true')
    a = p.parse_args(); tz = ZoneInfo(a.tz)
    a.window = a.window or (read(op_dir(a.run)/'daily.json', {}) or {}).get('window') or '10:00-14:00'
    window_of(time.time(), a.window, tz)
    if not a.execute or a.once:
        print(json.dumps(step(a.run, a.window, tz, a.execute))); return
    while True:
        try: print(time.strftime('%H:%M:%S'), json.dumps(step(a.run, a.window, tz, True)), flush=True)
        except Exception as e: alert(op_dir(a.run), 'daily-error', e)
        time.sleep(POLL_S)


if __name__ == '__main__':
    main()
