#!/usr/bin/env python3
"""Arm a server tick clock and copy completed rotating saves into the media folder (run_state.TEAM_RUNS)."""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import shlex
import signal
import sys
import time
import zipfile

from run_state import TEAM_RUNS, alert, command, host_path, is_local, lock, op_dir, pinned, read, rcon, server_host, write

ARCHIVE = TEAM_RUNS
REMOTE = '/Users/owner/pog-mt21/data/saves'

def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1024*1024), b''): h.update(block)
    return h.hexdigest()

def arm(run, minutes=15, slots=12):
    op_dir(run); pinned()
    assert 1 <= minutes <= 60 and 2 <= slots <= 96
    # Re-arming the same world is idempotent. Another run cannot inherit its names.
    lua = f'rcon.print(remote.call("agent_harness","autosave_arm",{json.dumps(run)},{minutes*3600},{slots}))'
    return json.loads(rcon(lua))

def remote(code, *args):
    if is_local():   # (cp28d) the server on this machine: its Python here, no ssh
        return command([os.environ.get('IMAC_PYTHON') or sys.executable, '-c', code, *map(str,args)], timeout=120)
    return command(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', server_host(),
                    shlex.join([os.environ.get('IMAC_PYTHON','/usr/local/bin/python3'), '-c', code, *map(str,args)])], timeout=120)

def server_out():
    """The server's own log (MT_DIR/server.out) on its host."""
    path = os.environ.get('MT_DIR','/Users/owner/pog-mt21')+'/server.out'
    if is_local():
        return Path(path).read_text(errors='replace')
    return command(['ssh','-o','BatchMode=yes',server_host(),'cat '+shlex.quote(path)],timeout=60)

def stat(path):
    return json.loads(remote('import os,json,sys; s=os.stat(sys.argv[1]); print(json.dumps([s.st_size,s.st_mtime_ns]))',path))

def retain(rows, keep):
    """Latest N copies plus the first verified copy in each game hour, across restores."""
    recent = sorted(rows, key=lambda r:r['copied_at'])[-keep:]
    hourly = {}
    for row in sorted(rows, key=lambda r:(r['tick'],r['copied_at'])):
        hourly.setdefault(row['tick']//216000, row)
    return {r['file'] for r in recent+list(hourly.values())}

class SlotRotated(RuntimeError):
    """The server reused a save slot while it was being copied; the next poll copies the new save."""
    def __init__(self,slot):
        super().__init__(f'save slot {slot} rotated during copy; retry next poll');self.slot=slot


def copy_new(run, keep=12):
    pinned(); op = op_dir(run)
    assert ARCHIVE.is_dir(), f'archive folder {ARCHIVE} is missing'
    dest = ARCHIVE/run/'saves'; dest.mkdir(parents=True,exist_ok=True)
    with lock(dest/'.copy.lock'):
        index = read(dest/'index.json', {'copies':[], 'seen':{}})
        pending=index.setdefault('pending',{});stalled=[]
        clock = json.loads(rcon('rcon.print(remote.call("agent_harness","autosave_status"))'))
        assert clock.get('prefix') == run and clock.get('enabled'), 'wrong/unarmed save clock'
        if clock.get('error'): raise RuntimeError(clock['error'])
        records=clock.get('records') or {}
        if not isinstance(records,dict): records={str(i):r for i,r in enumerate(records)}
        for row in records.values():
            name=row['name']; assert name.startswith(run+'-auto-') and '/' not in name
            path=REMOTE+'/'+name+'.zip'
            stamp=stat(path)
            key=json.dumps([row['sequence'],row['tick'],stamp])
            if index['seen'].get(name)==key: continue
            # server_save queues its write. A new tick record can briefly name the
            # previous contents of a reused slot; do not mislabel that old ZIP.
            previous=index['seen'].get(name)
            if previous and json.loads(previous)[2]==stamp:
                if pending.get(name,{}).get('key')!=key:pending[name]=dict(key=key,since=time.time())
                if time.time()-pending[name]['since']>=120:stalled.append(name)
                continue
            digest=remote('import hashlib,sys; h=hashlib.sha256(); f=open(sys.argv[1],"rb"); '
                          '[h.update(b) for b in iter(lambda:f.read(1048576),b"")]; print(h.hexdigest())',path).strip()
            partial=dest/(name+'.partial')
            command(['scp','-q',host_path(path),partial],timeout=120)
            if stat(path)!=stamp or sha(partial)!=digest:
                partial.unlink(missing_ok=True)
                raise RuntimeError('save changed during copy; retry next poll')
            latest=json.loads(rcon('rcon.print(remote.call("agent_harness","autosave_status"))'))
            latest_records=latest.get('records') or {}
            if not isinstance(latest_records,dict):latest_records={str(i):r for i,r in enumerate(latest_records)}
            if latest.get('prefix')!=run or row not in latest_records.values():
                partial.unlink(missing_ok=True)
                raise SlotRotated(name)
            with zipfile.ZipFile(partial) as z:
                if z.testzip(): raise RuntimeError('save ZIP CRC failed')
            filename=f"{row['tick']:012d}-{digest[:16]}.zip"
            partial.replace(dest/filename)
            if not any(r['file']==filename for r in index['copies']):
                index['copies'].append(dict(row,file=filename,sha256=digest,bytes=stamp[0],copied_at=time.time()))
            index['seen'][name]=key
            pending.pop(name,None)
            # Commit proof before deleting any old archive. Remote rotating slots are never deleted here.
            write(dest/'index.json',index)
        survivors=retain(index['copies'],keep)
        for row in index['copies']:
            if row['file'] not in survivors: (dest/row['file']).unlink(missing_ok=True)
        index['copies']=[r for r in index['copies'] if r['file'] in survivors]
        write(dest/'index.json',index)
        write(op/'autosave-copy.json',dict(at=time.time(),clock=clock,copies=len(index['copies']),archive=str(dest),pending=pending))
        if stalled:raise RuntimeError('save slots were not replaced within 120 seconds: '+','.join(stalled))
        return index

def verified(run, filename):
    dest=ARCHIVE/run/'saves'
    if Path(filename).name!=filename: raise ValueError('archive filename only')
    rows=read(dest/'index.json',{})['copies']
    row=next(r for r in rows if r['file']==filename)
    if sha(dest/filename)!=row['sha256']: raise RuntimeError('archive hash mismatch')
    return dest/filename,row

SAVING = re.compile(r'^\s*([0-9.]+) Info MainLoop\.cpp:\d+: Saving map as (\S+)')
PROGRESS = re.compile(r'^\s*([0-9.]+) Info MainLoop\.cpp:\d+: Saving progress: ([0-9.]+)%')
# (pubt1) game.server_save logs this pair instead: "AppManager.cpp: Saving game as PATH" ... "Saving finished"
SAVING_GAME = re.compile(r'^\s*([0-9.]+) Info AppManager\.cpp:\d+: Saving game as (\S+)')
FINISHED = re.compile(r'^\s*([0-9.]+) Info AppManagerStates\.cpp:\d+: Saving finished')


def stalls(text, run=None):
    """(mt309 note-mt309-z21) Each save the server log shows: [file, seconds from 'Saving map as' to 100%] (the
    macOS server saves on its main loop, so the world stops for that long). run: only that run's rotating saves."""
    out, cur = [], None
    for line in text.splitlines():
        m = SAVING.match(line) or SAVING_GAME.match(line)
        if m:
            name = m[2].rsplit('/', 1)[-1]
            cur = [name if name.endswith('.zip') else name + '.zip', float(m[1])]; continue
        m = PROGRESS.match(line)
        done = (m and float(m[2]) >= 100) or FINISHED.match(line)
        m = m or FINISHED.match(line)
        if done and cur:
            if run is None or cur[0].startswith(run + '-auto-'):
                out.append([cur[0], round(float(m[1]) - cur[1], 3)])
            cur = None
    return out


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['arm','once','watch','verify','stalls']);p.add_argument('run')
    p.add_argument('--minutes',type=int,default=15);p.add_argument('--slots',type=int,default=12)
    p.add_argument('--keep',type=int,default=12);p.add_argument('--file')
    a=p.parse_args();assert a.keep>=1;op=op_dir(a.run);op.mkdir(parents=True,exist_ok=True)
    if a.action=='arm': print(json.dumps(arm(a.run,a.minutes,a.slots)));return
    if a.action=='verify': print(verified(a.run,a.file)[0]);return
    if a.action=='stalls':
        rows=stalls(server_out(),a.run);print(json.dumps(dict(saves=rows,max_s=max((r[1] for r in rows),default=None))));return
    if a.action=='once': print(json.dumps(copy_new(a.run,a.keep)));return
    import threading
    stop=threading.Event()
    rotated={}  # (cp27c) slot -> rotations in a row; one is routine, the next poll copies it
    for sig in (signal.SIGINT,signal.SIGTERM):signal.signal(sig,lambda *_:stop.set())
    with lock(op/'autosave-watch.lock'):
        last_alert=0
        while not stop.is_set():
            try:
                copy_new(a.run,a.keep);rotated.clear()
            except BlockingIOError:
                pass # A restore checkpoint or explicit copier already owns this pass.
            except SlotRotated as e:
                # (cp27c, operator z30) a slot the server reused mid-copy is copied on the next poll (pub1 Dec 7:
                # 11:26 and 13:46, each 30 s later): alert only when the same slot rotates twice in a row
                print(str(e),flush=True)
                rotated={e.slot:rotated.get(e.slot,0)+1}
                if rotated[e.slot]==2:alert(op,'save-copy-failed',f'{e} (twice in a row)')
            except Exception as e:
                rotated.clear()
                print(str(e),flush=True)
                if time.time()-last_alert>=300:alert(op,'save-copy-failed',e);last_alert=time.time()
            stop.wait(30)

if __name__=='__main__':main()
