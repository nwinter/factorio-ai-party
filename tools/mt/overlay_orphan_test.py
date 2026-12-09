#!/usr/bin/env python3
"""(mt309 cp28a, note-mt309-z35) Does B and C's program switch leave an orphaned 'mt overlay' page in OBS?
  tools/mt/overlay_orphan_test.py --settings old|new [--cycles 20] [--execute]
Each cycle does what B and C do to the overlay, without YouTube, the camera or a recording: the overlay's settings
writes (old: setup_obs's shutdown off and refresh on activate, then setup_audio's shutdown on; new: cp28a's one write,
only when something differs), the program switch to mt-stream, a few seconds on air, and the switch back to 'stream'.
A page served from chonk (a canvas animation and a poll a second, through a reverse forward of 127.0.0.1:8790) stands
in for the overlay. Before and after: OBS's browser renderers; after, with the forward closed, public_stream's read-only
orphan check. Without --execute it prints the plan and touches nothing. Refused while a public staging holds the lock,
or while OBS streams or records, or when the program scene is not 'stream'."""
import argparse
import fcntl
import http.server
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / 'stream')]
import public_stream as ps
from obsws import OBS
from run_state import pinned

PORT = 8790
URL = f'http://127.0.0.1:{PORT}/?audio=1'
PAGE = b"""<!doctype html><html><body style="margin:0;background:#201810"><canvas id=c width=1920 height=1080></canvas>
<script>const c=document.getElementById('c').getContext('2d');let n=0;
function f(t){c.fillStyle='#201810';c.fillRect(0,0,1920,1080);c.fillStyle='#e0a040';c.fillRect((t/4)%1920,500,80,80);
requestAnimationFrame(f)}requestAnimationFrame(f);
setInterval(()=>fetch('/poll?'+(n++)).catch(()=>{}),1000);</script></body></html>"""

CENSUS = r"""@(Get-CimInstance Win32_Process -Filter "Name='obs-browser-page.exe'" | Where-Object { $_.CommandLine -match '--type=renderer' } |
  ForEach-Object { [pscustomobject]@{ pid = $_.ProcessId; started = $_.CreationDate.ToString('yyyy-MM-dd HH:mm:ss');
  private_mb = [math]::Round($_.PrivatePageCount / 1MB) } }) | ConvertTo-Json -Compress"""


def writes(variant, url, have):
    """The overlay settings writes one B makes: old = before cp28a (setup_obs, then setup_audio), new = cp28a's."""
    if variant == 'old':
        return [{'url': url, 'width': 1920, 'height': 1080, 'fps': 30, 'shutdown': False, 'restart_when_active': True},
                {'reroute_audio': True, 'shutdown': True}]
    differ = {k: v for k, v in dict(ps.OVERLAY_SETTINGS, url=url).items() if have.get(k) != v}
    return [differ] if differ else []


def census():
    out = json.loads(ps.pogwin_quiet(CENSUS, timeout=60).stdout or '[]')
    return [out] if isinstance(out, dict) else out


class Page(http.server.BaseHTTPRequestHandler):
    polls = 0
    def do_GET(self):
        body = PAGE if not self.path.startswith('/poll') else b'{}'
        if self.path.startswith('/poll'): Page.polls += 1
        self.send_response(200); self.send_header('Content-Type', 'text/html' if body is PAGE else 'application/json')
        self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
    def log_message(self, *a): pass


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--settings', choices=['old', 'new'], required=True)
    p.add_argument('--cycles', type=int, default=20); p.add_argument('--show', type=float, default=8)
    p.add_argument('--gap', type=float, default=5); p.add_argument('--execute', action='store_true')
    a = p.parse_args()
    assert 1 <= a.cycles <= 50 and 2 <= a.show <= 60 and 2 <= a.gap <= 60
    plan = dict(settings=a.settings, cycles=a.cycles, show_s=a.show, gap_s=a.gap, url=URL,
                writes_per_cycle=writes(a.settings, URL, {}) if a.settings == 'old' else 'cp28a: one write, only keys that differ',
                each_cycle=['overlay settings writes', 'SetCurrentProgramScene mt-stream', f'{a.show} s',
                            "SetCurrentProgramScene stream", f'{a.gap} s'],
                after=['10 s', 'close the page and its forward', 'renderer census', 'orphan_check (read-only)'])
    if not a.execute:
        print(json.dumps(dict(plan, dry_run='nothing touched'), indent=1)); return
    pinned()
    ps.LOCK.parent.mkdir(parents=True, exist_ok=True)
    lock = ps.LOCK.open('a+'); fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)   # no public staging meanwhile
    server = http.server.ThreadingHTTPServer(('127.0.0.1', PORT), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    tunnel = subprocess.Popen(ps.SSH + ['-N', '-o', 'ExitOnForwardFailure=yes', '-R', f'127.0.0.1:{PORT}:127.0.0.1:{PORT}',
                                        '-L', '127.0.0.1:4458:127.0.0.1:4455', 'pogwin'])
    obs, before, log = None, census(), []
    try:
        obs = OBS(port=4458)
        for _ in range(60):
            if tunnel.poll() is not None: raise RuntimeError('tunnel exited (is 127.0.0.1:4458 or pogwin 8790 held?)')
            try: obs.call('GetVersion'); break
            except Exception: time.sleep(.5)
        if obs.call('GetStreamStatus')['outputActive'] or obs.call('GetRecordStatus')['outputActive']:
            raise SystemExit('OBS is streaming or recording: refused')
        if obs.call('GetCurrentProgramScene')['currentProgramSceneName'] != 'stream':
            raise SystemExit("the program scene is not 'stream': refused")
        for i in range(a.cycles):
            have = obs.call('GetInputSettings', {'inputName': ps.OVERLAY}).get('inputSettings', {})
            for w in writes(a.settings, URL, have):
                obs.call('SetInputSettings', {'inputName': ps.OVERLAY, 'inputSettings': w, 'overlay': True})
            obs.call('SetCurrentProgramScene', {'sceneName': ps.SCENE}); time.sleep(a.show)
            obs.call('SetCurrentProgramScene', {'sceneName': 'stream'}); time.sleep(a.gap)
            log.append(dict(cycle=i + 1, at=time.time(), polls=Page.polls))
        time.sleep(10)
    finally:
        if obs:
            try:
                if obs.call('GetCurrentProgramScene')['currentProgramSceneName'] != 'stream':
                    obs.call('SetCurrentProgramScene', {'sceneName': 'stream'})
            finally:
                obs.close()
        tunnel.terminate(); tunnel.wait(10)
        server.shutdown(); server.server_close()
    after = census(); old = {r['pid'] for r in before}
    result = dict(plan, before=before, after=after, new_renderers=[r for r in after if r['pid'] not in old],
                  orphans=ps.orphan_check(PORT), polls=Page.polls, cycles_done=len(log))
    print(json.dumps(result, indent=1))


if __name__ == '__main__':
    main()
