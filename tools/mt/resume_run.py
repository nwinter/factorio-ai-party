#!/usr/bin/env python3
"""(mt309 note-mt309-z18) The resume command after a chonk restart (a crash, a power cut, FileVault's unlock screen):
  tools/mt/resume_run.py RUN [--window HH:MM-HH:MM] [--hold] [--execute]
--window: the run's daily window, kept in op/daily.json (daily_run.py reads it there).
--hold: (note-mt309-z23) a session launched before its window has every seat held at daily_run's first step; the window's
  start then gives all six a fresh shift (kept in op/daily.json as hold_before_window).
- every helper start-mt.sh recorded (op/helpers.jsonl: argv, cwd, log) that is not running is started again, with the
  run's environment (op/full-env.json) and its log appended;
- the run's herdr workspace (full-env.json's HERDR_WORKSPACE_ID, where relaunched clients open their tabs) is checked
  first: when herdr no longer has it, the workspace labelled HERDR_LABEL is written there instead, and with none, nothing
  starts (open herdr first);
- daily_run.py's loop is started when it is not running; its first step restarts the full_run watch in a session (the
  watch restarts clients that are gone) or keeps the world paused outside one, and its server watchdog restarts a
  server that is down.
Without --execute it lists what it would start. Nothing already running is touched."""
import argparse
import json
import os
import re
import subprocess
import sys

from run_state import ROOT, op_dir, read, write

HERDR = os.path.expanduser('~/.local/bin/herdr')
HERDR_LABEL = 'player-of-games'


def herdr_workspace(op, execute):
    """(ok, note): the run's saved workspace if herdr has it, else the one labelled HERDR_LABEL (saved when executing)."""
    env = read(op/'full-env.json', {}) or {}
    try:
        out = subprocess.run([HERDR, 'workspace', 'list'], capture_output=True, text=True, timeout=20).stdout
        ws = json.loads(out)['result']['workspaces']
    except Exception as e:
        return False, f'herdr does not answer ({e}); open it first'
    ids = {w['workspace_id'] for w in ws}
    if env.get('HERDR_WORKSPACE_ID') in ids:
        return True, f"workspace {env['HERDR_WORKSPACE_ID']} kept"
    named = [w['workspace_id'] for w in ws if w.get('label') == HERDR_LABEL]
    if not named:
        return False, f"herdr has no workspace {env.get('HERDR_WORKSPACE_ID')} and none labelled {HERDR_LABEL}"
    old = env.get('HERDR_WORKSPACE_ID')
    if execute:
        env['HERDR_WORKSPACE_ID'] = named[0]; write(op/'full-env.json', env); (op/'full-env.json').chmod(0o600)
    return True, f"workspace {old} gone: {named[0]} ({HERDR_LABEL}) instead"


def running_commands():
    out = subprocess.run(['ps', '-axww', '-o', 'command='], capture_output=True, text=True).stdout
    return [l.strip() for l in out.splitlines() if l.strip()]


def command_words(argv):
    """The argv without its leading VAR=value words (env's own), as ps shows the command."""
    i = 0
    while i < len(argv) and '=' in argv[i] and not argv[i].startswith(('-', '/', '.')) and argv[i].split('=', 1)[0].isidentifier():
        i += 1
    return argv[i:]


def is_running(argv, cmds):
    want = ' '.join(command_words(argv)[1:])   # the interpreter's path differs between ps and the record
    return bool(want) and any(c.endswith(want) or (' ' + want + ' ') in (c + ' ') for c in cmds)


def helpers(op):
    rows, seen = [], set()
    path = op/'helpers.jsonl'
    if not path.exists():
        return rows
    for line in path.read_text().splitlines():
        try: r = json.loads(line)
        except ValueError: continue
        key = (r['cwd'], tuple(r['argv']))
        if key not in seen:
            seen.add(key); rows.append(r)
    return rows


def plan(run):
    op = op_dir(run); cmds = running_commands()
    todo = [r for r in helpers(op) if not is_running(r['argv'], cmds)]
    daily = ['python3', str(ROOT/'tools/mt/daily_run.py'), run, '--execute']
    if (op/'full-run.json').exists() and not is_running(daily, cmds):
        todo.append(dict(cwd=str(ROOT), log=str(op/'daily-run.log'), argv=daily))
    return todo


def start(run, rows):
    op = op_dir(run)
    env = dict(os.environ); env.update(read(op/'full-env.json', {}) or {})
    pids = []
    for r in rows:
        with open(r['log'], 'a') as log:
            p = subprocess.Popen(['nohup', 'env', *r['argv']], cwd=r['cwd'], env=env, stdout=log, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL, start_new_session=True)
        pids.append(p.pid)
        with (op/'helpers.pid').open('a') as out: out.write(str(p.pid) + '\n')
    return pids


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('run'); p.add_argument('--execute', action='store_true'); p.add_argument('--window')
    p.add_argument('--hold', action='store_true', help='hold every seat of a launched session until its window opens')
    a = p.parse_args()
    if a.hold and a.execute:
        d = read(op_dir(a.run)/'daily.json', {}) or {}; d['hold_before_window'] = True; write(op_dir(a.run)/'daily.json', d)
    if a.window:
        assert re.fullmatch(r'\d\d:\d\d-\d\d:\d\d', a.window), 'window: HH:MM-HH:MM'
        if a.execute:
            d = read(op_dir(a.run)/'daily.json', {}) or {}; d['window'] = a.window; write(op_dir(a.run)/'daily.json', d)
    ok, note = herdr_workspace(op_dir(a.run), a.execute)
    rows = plan(a.run)
    out = dict(run=a.run, herdr=note, start=[' '.join(r['argv']) for r in rows])
    if not ok:
        out['started'] = False; print(json.dumps(out, indent=1)); sys.exit(1)
    if a.execute and rows:
        out['pids'] = start(a.run, rows)
    print(json.dumps(out, indent=1))


if __name__ == '__main__':
    main()
