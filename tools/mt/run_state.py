"""Private run ownership, atomic receipts and operator-only alerts."""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
CLAIM = Path('/Users/owner/code/pog-operator/server-claim.txt')
DEFAULT_WAKE = Path('/Users/owner/code/pog-operator/mt300-wake.jsonl')
# (d46 Nov 16) Team-run archives (saves, metrics, recordings) live in an ordinary folder on the Mac's internal
# disk, ~/pog-media; until then they were on the external "POG Media" volume. POG_MEDIA names another folder.
# The tools write only when TEAM_RUNS exists and never create it: a missing one means the wrong machine or path.
MEDIA = Path(os.environ.get('POG_MEDIA') or Path.home()/'pog-media')
TEAM_RUNS = MEDIA/'pog-runs'/'team-runs'

# (cp28d, note-mt309-z47) The game server's host is a setting: IMAC_HOST (default imac.local). A host that is this
# machine runs each "remote" command here directly (no ssh, so nothing in ~/.ssh changes); imac_mt.sh does the same.
LOCAL_HOSTS = ('127.0.0.1', 'localhost', '::1')

def server_host():
    return os.environ.get('IMAC_HOST') or 'imac.local'

def is_local(host=None):
    return (host or server_host()) in LOCAL_HOSTS

def host_path(path, host=None):
    """An scp/rsync operand for PATH on the server's host: HOST:PATH, or PATH itself on this machine."""
    host = host or server_host()
    return path if is_local(host) else f'{host}:{path}'

def read(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        return default

def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f'.{os.getpid()}.tmp')
    with tmp.open('w') as out:
        json.dump(value, out, indent=2)
        out.write('\n'); out.flush(); os.fsync(out.fileno())
    tmp.replace(path)

def op_dir(run):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,16}', run):
        raise ValueError('plain run ID, 1..16 characters required')
    return ROOT/'runs'/run/'op'

def claim():
    owner = os.environ.get('POG_CLAIM_OWNER', 'eng-mt300')
    if not CLAIM.exists() or owner not in CLAIM.read_text().split():
        raise RuntimeError(f'{owner} must hold {CLAIM}')

def pinned():
    if os.environ.get('MT_DIR') != '/Users/owner/pog-mt21' or os.environ.get('MT_EXPECT_VERSION') != '2.1.24':
        raise RuntimeError('isolated 2.1.24 pins required')
    claim()

def command(args, **kwargs):
    return subprocess.run([str(x) for x in args], check=True, text=True, capture_output=True,
                          timeout=kwargs.pop('timeout', 30), **kwargs).stdout

def rcon(lua):
    pinned()
    return command([sys.executable, ROOT/'tools/pog.py', '--world', 'imac2', 'rcon', '/silent-command '+lua])

def alert(op, event, detail):
    now=time.time()
    row = dict(at=now,t=now,run=op.parent.name,event=event,detail=str(detail),
               **{'from':'run-supervisor','text':f'{op.parent.name}: {event}: {detail}'})
    wake = os.environ.get('POG_OPERATOR_WAKE')
    if not wake and os.environ.get('POG_TEST') != '1':
        wake = DEFAULT_WAKE   # (operator 15:47) a test (POG_TEST=1) never reaches the operator's real wake feed
    for path in [op/'alerts.jsonl'] + ([Path(wake)] if wake else []):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a') as out:
            fcntl.flock(out, fcntl.LOCK_EX)
            out.write(json.dumps(row)+'\n'); out.flush()

def lock_within(path, seconds):
    """(cp28c, from daily_run's agents_lock_within) The open, locked file within `seconds` (closing it releases), else
    None: a watch hung on a dead server holds agents.lock for a minute at a time, with short gaps."""
    end = time.monotonic() + seconds
    handle = open(path, 'a+')
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB); return handle
        except BlockingIOError:
            if time.monotonic() >= end:
                handle.close(); return None
            time.sleep(min(1, max(0.05, end - time.monotonic())))

@contextlib.contextmanager
def lock(path, blocking=False):
    with Path(path).open('a+') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        yield
