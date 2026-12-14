#!/usr/bin/env python3
"""(mt309 cp27e, note-mt309-z30/z31) The day's stream start and stop, as commands B and C, for daily_run.
  tools/mt/stream_day.py start RUN    B: the receipt guard, public_stream start, then public_session start --public
  tools/mt/stream_day.py stop RUN     C: public_session stop --keep-world, then public_stream stop
daily_run launches it detached at the window's start and end, at a quota stop and at a server hold, only on a day
daily.json's stream_auto names (absent = off). Each step goes to op/stream-day.json; stream-start-failed,
stream-stop-failed and stream-no-receipt alert at once, and a plain row says when the stream is live and when it
stops. A stream already started or stopped (by hand) is left as it is. It never touches the world or the seats."""
import argparse
import datetime
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from run_state import ROOT, alert, op_dir, read, write

TZ = ZoneInfo('America/Los_Angeles')
APP_PYTHON = ROOT / '.venv/bin/python'   # public_stream's services need the app venv (Pillow, numpy), as in B


def today(now=None):
    return datetime.datetime.fromtimestamp(now or time.time(), TZ).date().isoformat()


def receipt_day(receipt):
    start = receipt['request']['snippet']['scheduledStartTime']
    return datetime.datetime.fromisoformat(start.replace('Z', '+00:00')).astimezone(TZ).date().isoformat()


def guard(op, day, lifecycle=None):
    """None when op/broadcast.json may go live today; else why not. Scheduled for today's local date, public, and a
    lifecycle YouTube takes live (yesterday's completed broadcast, a test receipt or an unlisted one never)."""
    receipt = read(op/'broadcast.json', None)
    if not receipt:
        return 'no op/broadcast.json'
    try:
        if receipt_day(receipt) != day:
            return f"op/broadcast.json {receipt.get('id')} is scheduled for {receipt_day(receipt)}, not {day}"
        privacy = receipt['request']['status']['privacyStatus']
    except (KeyError, ValueError) as e:
        return f'op/broadcast.json unreadable: {e}'
    if privacy != 'public':
        return f"op/broadcast.json {receipt['id']} is {privacy}, not public"
    if not receipt.get('bound'):
        return f"op/broadcast.json {receipt['id']} is not bound to the stream"
    if lifecycle is None:
        import public_session
        from broadcast_rotation import LiveAPI
        row = public_session.broadcast(LiveAPI(), dict(receipt, session_privacy='public'))
        return public_session.go_live_refusal(row, receipt)
    return None if lifecycle in ('ready', 'created', 'testing') else f"broadcast {receipt['id']} is {lifecycle}"


def phases(op, run):
    import public_session, public_stream
    stream = read(op/'public-stream.json', {}) or {}
    session = read(op/'public-session.json', {}) or {}
    return dict(stream=stream.get('phase'), stream_owned=public_stream.owned(stream, run),
                session=session.get('phase'), session_owned=public_session.owned_pid(session.get('pid'), run))


def log_step(op, day, action, **row):
    path = op/'stream-day.json'
    state = read(path, {}) or {}
    rec = state.setdefault(day, {}).setdefault(action, {'steps': []})
    rec['steps'].append(dict(at=time.time(), **row))
    rec.update({k: v for k, v in row.items() if k in ('result', 'error')})
    write(path, state)


def run_step(op, args, timeout):
    p = subprocess.run([str(a) for a in args], cwd=ROOT, capture_output=True, text=True, timeout=timeout,
                       stdin=subprocess.DEVNULL)
    return p.returncode, (p.stdout + p.stderr).strip()[-400:]


def wait_for(op, key, want, seconds, step=3, fresh=None):
    """The file's phase once it is in want, else its phase after seconds. With fresh(state) (cp30b), a phase counts
    only from a state fresh accepts; any other reads '<phase> (stale)' and the wait goes on."""
    def phase():
        s = read(op/key, {}) or {}
        p = s.get('phase')
        return p if fresh is None or p is None or fresh(s) else f'{p} (stale)'
    for _ in range(int(seconds / step)):
        if phase() in want:
            return phase()
        time.sleep(step)
    return phase()


def supervisor_pid(out):
    """The pid in public_session start's 'supervisor PID LOG' line, or None."""
    m = re.search(r'supervisor (\d+) ', out or '')
    return int(m.group(1)) if m else None


def new_session(pid, since):
    """(cp30b, note-mt309-z60) a public-session.json the session start just made: its supervisor's pid, or started at
    or after the step. Dec 14 10:02:32: public_session start returned before its supervisor wrote 'starting', the wait
    read Dec 13's 'stopped', and stream-start-failed said 'run B by hand' 28 s before the stream went live."""
    return lambda s: (pid is not None and s.get('pid') == pid) or (s.get('started') or 0) >= since


def start(run, now=None):
    """(operator 16:07) any exception, also in the guard's YouTube read, alerts stream-start-failed"""
    op = op_dir(run); day = today(now)
    try:
        return _start(op, run, day)
    except Exception as e:
        failed(op, day, 'start', e)
        return 'failed'


def stop(run, now=None, start_pid=None):
    """(operator 16:07) any exception alerts stream-stop-failed"""
    op = op_dir(run); day = today(now)
    try:
        return _stop(op, run, day, start_pid)
    except Exception as e:
        failed(op, day, 'stop', e)
        return 'failed'


def failed(op, day, action, e):
    detail = str(e) or type(e).__name__
    try:
        log_step(op, day, action, step='failed', result='failed', error=detail)
    finally:
        alert(op, f'stream-{action}-failed', f"{detail}; run {'B' if action == 'start' else 'C'} by hand"
              + (' (play goes on)' if action == 'start' else ''))


def _start(op, run, day):
    log_step(op, day, 'start', step='begin')
    p = phases(op, run)
    if p['session'] == 'live' and p['session_owned']:
        log_step(op, day, 'start', step='already live', result='left as it is'); return 'already live'
    why = guard(op, day)
    if why:
        log_step(op, day, 'start', step='guard', result='refused', error=why)
        alert(op, 'stream-no-receipt', f'{why}: no stream today until A (--install) and B; play goes on'); return 'refused'
    try:
        if p['stream'] == 'starting' and p['stream_owned']:
            # (operator 16:07) a staging started by hand and still starting: wait for it before the session start
            phase = wait_for(op, 'public-stream.json', ('ready', 'failed', 'stopped'), 300)
            log_step(op, day, 'start', step='waited for the staging', phase=phase)
            if phase != 'ready':
                raise RuntimeError(f'the staging started by hand reads {phase}, not ready, after 5 min')
        elif not (p['stream'] == 'ready' and p['stream_owned']):
            rc, out = run_step(op, [APP_PYTHON, HERE/'public_stream.py', 'start', run], timeout=420)
            log_step(op, day, 'start', step='public_stream start', rc=rc, out=out[-200:])
            if rc != 0 or (read(op/'public-stream.json', {}) or {}).get('phase') != 'ready':
                raise RuntimeError(f'public_stream start: rc {rc}: {out[-200:]}')
        since = time.time()
        rc, out = run_step(op, [sys.executable, HERE/'public_session.py', 'start', run, '--run-mode', 'full',
                                '--public', '--execute'], timeout=120)
        log_step(op, day, 'start', step='public_session start', rc=rc, out=out[-200:])
        if rc != 0:
            raise RuntimeError(f'public_session start: rc {rc}: {out[-200:]}')
        phase = wait_for(op, 'public-session.json', ('live', 'needs-review', 'stopped'), 120,
                         fresh=new_session(supervisor_pid(out), since))
        if phase != 'live':
            raise RuntimeError(f'public session {phase}, not live')
    except Exception as e:
        failed(op, day, 'start', e); return 'failed'
    video = (read(op/'broadcast.json', {}) or {}).get('id')
    log_step(op, day, 'start', step='live', result='live')
    alert(op, 'stream-live', f'{run}: the public stream is live (YouTube {video})'); return 'live'


def _stop(op, run, day, start_pid):
    log_step(op, day, 'stop', step='begin')
    # a late start still running: let it end first, then stop what it started
    for _ in range(100):
        if not start_pid or not alive(start_pid):
            break
        time.sleep(3)
    p = phases(op, run)
    if p['session'] not in ('live', 'starting') and p['stream'] not in ('starting', 'ready'):
        log_step(op, day, 'stop', step='already stopped', result='left as it is'); return 'already stopped'
    try:
        if p['session'] in ('live', 'starting'):
            since = time.time()
            rc, out = run_step(op, [sys.executable, HERE/'public_session.py', 'stop', run, '--keep-world'], timeout=300)
            log_step(op, day, 'stop', step='public_session stop', rc=rc, out=out[-200:])
            # (cp30b) only a stop that ended at or after this step counts
            if wait_for(op, 'public-session.json', ('stopped',), 90,
                        fresh=lambda s: (s.get('ended') or 0) >= since) != 'stopped':
                raise RuntimeError(f'public_session stop: rc {rc}: {out[-200:]}')
        if (read(op/'public-stream.json', {}) or {}).get('phase') in ('starting', 'ready'):
            rc, out = run_step(op, [APP_PYTHON, HERE/'public_stream.py', 'stop', run], timeout=900)
            log_step(op, day, 'stop', step='public_stream stop', rc=rc, out=out[-200:])
            if rc != 0:
                raise RuntimeError(f'public_stream stop: rc {rc}: {out[-200:]}')
    except Exception as e:
        failed(op, day, 'stop', e); return 'failed'
    log_step(op, day, 'stop', step='stopped', result='stopped')
    alert(op, 'stream-stopped', f'{run}: the public stream stopped (the broadcast is complete; the world is kept)')
    return 'stopped'


def alive(pid):
    try:
        os.kill(int(pid), 0); return True
    except (OSError, ValueError, TypeError):
        return False


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('action', choices=['start', 'stop']); p.add_argument('run'); p.add_argument('--after-pid', type=int)
    a = p.parse_args()
    try:
        print(start(a.run) if a.action == 'start' else stop(a.run, start_pid=a.after_pid), flush=True)
    except BaseException as e:
        # the backstop: whatever escapes (an import, a log write) still wakes the operator
        try:
            alert(op_dir(a.run), f'stream-{a.action}-failed', f'{type(e).__name__}: {e}; run '
                  f"{'B' if a.action == 'start' else 'C'} by hand")
        finally:
            raise


if __name__ == '__main__':
    main()
