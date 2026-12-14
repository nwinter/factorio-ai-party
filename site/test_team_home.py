#!/usr/bin/env python3
"""(cp29, note-mt309-z51) The homepage leads with the team run: the outage snapshot rule, the day rules (which day
plays offline, the next shift), the built homepage and status.json, and the player in Chromium (offline with a
finished day, live, no finished day, and ?demo=1)."""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import team_days as td
import team_runs as tr
from test_archive import make
from test_maptoolbar import playwright
from test_team_runs import fixture

SITE = Path(__file__).resolve().parent
NOW = 1797140000  # Sat Dec 12 2026, evening Pacific


def day(n, video, status='complete', privacy='public', start=None, end=None, scheduled=None):
    return {'day': n, 'video': video, 'title': f'Day {n}', 'scheduled': scheduled or f'2026-12-{6 + n:02d}T18:00:00Z',
            'start': start, 'end': end, 'status': status, 'privacy': privacy}


DAYS = {'schema': 1, 'run': 'days', 'days': [
    day(1, 'AAAAAAAAAA1', start='2026-12-07T18:02:37Z', end='2026-12-07T22:02:35Z'),
    day(2, 'BBBBBBBBBB2', start='2026-12-08T18:02:22Z', end='2026-12-08T22:01:52Z'),
    day(3, 'CCCCCCCCCC3', status='ready', start=None),                          # never ran: skipped
    day(4, 'DDDDDDDDDD4', privacy='unlisted', start='2026-12-10T18:00:00Z'),   # not public: skipped
    day(5, 'EEEEEEEEEE5', status='ready', scheduled='2026-12-13T18:00:00Z')]}


class Archive(unittest.TestCase):
    def test_outage_snapshot_is_skipped_and_a_restore_adds_no_copies(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d) / 'days/op/public-site'
            raw = fixture(100)
            arc = tr.Archive(folder, 'days')
            self.assertTrue(arc.save(tr.project(raw, 'days', 100)))
            before = (folder / 'state.json').read_text()
            # the iMac unreachable: every team stale at tick 0, no events
            dark = {'now': 200, 'teams': [{'team': t['team'], 'tick': 0, 'stale': True, 'agents': t['agents']} for t in raw['teams']]}
            self.assertFalse(arc.save(tr.project(dark, 'days', 200)))
            self.assertEqual((folder / 'state.json').read_text(), before)
            meta = dict(arc.db.execute('SELECT key, value FROM meta'))
            self.assertEqual((meta['epoch'], float(meta['tick'])), ('0', raw['teams'][0]['tick']))
            n = arc.db.execute('SELECT count(*) FROM events').fetchone()[0]
            # a world restored from a save: one restore marker, and the events before the save are not kept twice
            for t in raw['teams']:
                t['tick'] -= 3600
            self.assertTrue(arc.save(tr.project(raw, 'days', 300)))
            rows = [r[0] for r in arc.db.execute('SELECT id FROM events')]
            self.assertEqual(len(rows), n + 1)
            self.assertEqual([r for r in rows if r.startswith('restore:')], ['restore:1'])
            arc.close()


class Days(unittest.TestCase):
    def test_finished_days_and_the_next_shift(self):
        self.assertEqual([d['day'] for d in td.finished(DAYS)], [2, 1])
        self.assertEqual(td.day_date(td.finished(DAYS)[0]), 'Tue Dec 8')
        f = td.status_fields(DAYS, NOW)
        self.assertEqual(f['replay'], {'youtube_video_id': 'BBBBBBBBBB2', 'day': 2, 'label': 'Not live. Last shift: Day 2, Tue Dec 8.'})
        self.assertEqual(f['next'], {'title': 'Day 5 of the team race', 'when': '2026-12-13T18:00:00Z'})
        # no finished day: no replay (the player keeps its placeholder); a day long past is not "next"
        none = {'run': 'days', 'days': [day(1, 'AAAAAAAAAA1', status='ready', scheduled='2026-12-01T18:00:00Z')]}
        self.assertEqual(td.status_fields(none, NOW), {})

    def test_a_past_hand_set_next_is_dropped(self):
        # (cp30d) no team day upcoming: status.json's own next stays only while it is ahead; upcoming()'s next stays
        hand = {'title': 'Day 4 of the team race', 'when': '2026-12-13T10:00:00-08:00'}
        at = td.stamp(hand['when'])
        self.assertNotIn('next', td.drop_past_next({'next': dict(hand)}, {}, at + 1))
        self.assertEqual(td.drop_past_next({'next': dict(hand)}, {}, at - 1)['next'], hand)
        shift = {'title': 'Day 5 of the team race', 'when': '2026-12-13T18:00:00Z'}
        self.assertEqual(td.drop_past_next({'next': shift}, {'next': shift}, td.stamp(shift['when']) + 3600)['next'], shift)
        odd = {'next': {'title': 'Soon', 'when': 'soon'}}
        self.assertEqual(td.drop_past_next(dict(odd), {}, at)['next'], odd['next'])
        self.assertEqual(td.drop_past_next({}, {}, at), {})

    def test_refresh_writes_public_fields_only(self):
        class Api:
            def call(self, method, url):
                assert method == 'GET' and 'part=id%2Csnippet%2Cstatus' in url
                return {'items': [{'id': 'AAAAAAAAAA1', 'snippet': {'title': 'Day 1', 'scheduledStartTime': '2026-12-07T18:00:00Z',
                                   'actualStartTime': '2026-12-07T18:02:37Z', 'actualEndTime': '2026-12-07T22:02:35Z',
                                   'description': 'DO NOT COPY'}, 'status': {'lifeCycleStatus': 'complete', 'privacyStatus': 'public'}}]}
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / 'broadcasts').mkdir()
            (d / 'broadcasts/day1.json').write_text(json.dumps({'id': 'AAAAAAAAAA1', 'stream_id': 'KEY DO NOT COPY',
                                                                'request': {'snippet': {'title': 'Day 1'}}}))
            (d / 'broadcasts/notes.json').write_text('{}')
            (d / 'site.json').write_text(json.dumps({'run': 'days', 'runs_dir': '/somewhere/runs'}))
            self.assertEqual(td.refresh(d / 'site.json', Api()), '/somewhere/runs')
            out = json.loads((d / 'days.json').read_text())
            self.assertEqual(out['run'], 'days')
            self.assertEqual(out['days'][0]['status'], 'complete')
            self.assertNotIn('DO NOT COPY', json.dumps(out))
            self.assertNotIn('somewhere', json.dumps(out))


def build(d, days, now=NOW):
    """A build with the long run's fixture, the team run 'days' archived, and DAYS as days.json."""
    runs = d / 'runs'
    runs.mkdir(exist_ok=True)
    if not (runs / 'days').exists():
        make(runs)
        raw = fixture(NOW)
        arc = tr.Archive(runs / 'days/op/public-site', 'days')
        arc.save(tr.project(raw, 'days', NOW))
        arc.close()
    content = dict(json.loads((SITE / 'content/site.json').read_text()), archive=False, run_start='pub1')
    (d / 'content.json').write_text(json.dumps(content))
    (d / 'days.json').write_text(json.dumps(days))
    out = d / ('dist-' + str(len(list(d.glob('dist-*')))))
    p = subprocess.run([sys.executable, str(SITE / 'build.py'), '--out', str(out), '--runs-dir', str(runs),
                        '--content', str(d / 'content.json'), '--team-days', str(d / 'days.json'),
                        '--team-runs-dir', str(runs)], capture_output=True, text=True,
                       env=dict(os.environ, POG_TEST='1', POG_SITE_NOW=str(now)))   # (cp30c) the fixture's clock
    assert p.returncode == 0, p.stderr[-2000:]
    return out


class Home(unittest.TestCase):
    def test_home_leads_with_the_team_run(self):
        with tempfile.TemporaryDirectory() as d:
            out = build(Path(d), DAYS)
            home = (out / 'index.html').read_text()
            self.assertIn('id="team-run"', home)
            self.assertIn('data-snapshot="/teams/days/state.json"', home)
            self.assertIn('/static/team-runs.js', home)
            self.assertNotIn('id="run-summary"', home)        # the long run's summary is gone from the homepage
            self.assertNotIn('Watch the shifts', home)        # and its shift strip
            strip = home[home.index('Watch the days'):home.index('</section>', home.index('Watch the days'))]
            self.assertLess(strip.index('Day 2'), strip.index('Day 1'))  # newest first
            self.assertNotIn('Day 3', strip)
            self.assertNotIn('Day 4', strip)
            self.assertIn('<summary>The long run</summary>', home)  # the nav's group for it
            self.assertIn('href="/runs/long/"', home)         # and its card
            self.assertIn('Three teams of two AI agents', home)
            self.assertTrue((out / 'teams/days/state.json').exists())
            st = json.loads((out / 'live/status.json').read_text())
            self.assertEqual(st['replay']['youtube_video_id'], 'BBBBBBBBBB2')
            self.assertEqual(st['next']['when'], '2026-12-13T18:00:00Z')
            # (cp30c) the build's clock is POG_SITE_NOW: ten years on, Day 5 has fallen out of the next shift
            later = json.loads((build(Path(d), DAYS, now=NOW + 3650 * 86400) / 'live/status.json').read_text())
            self.assertNotIn('next', later)                  # (cp30d) nor the hand-set next, long past by then
            self.assertEqual(later['replay']['youtube_video_id'], 'BBBBBBBBBB2')
            self.assertEqual(st['team_run'], {'id': 'days', 'over': False})
            self.assertNotIn('stream', st)
            self.assertNotIn('shift', st)                     # the long run's shift facts give way
            self.assertNotIn('/somewhere', home)
            # (cp29, note-mt309-z52) About leads with the team race; the long run is its own finished section
            about = (out / 'about/index.html').read_text()
            self.assertLess(about.index('How the race works'), about.index('<h2>The long run (finished)</h2>'))
            self.assertIn('Green: Gemini Flash', about)        # the teams and models from the run's snapshot
            self.assertIn('milestones in order', about)
            self.assertIn('id="talk"', about)
            self.assertIn('do not receive viewer messages', about)
            self.assertIn('Shattered Planet', about)
            self.assertIn('class="long-strip how-note"', (out / 'how/index.html').read_text())
            self.assertIn('race to the edge of the solar system', home[:home.index('</head>')])  # the site description
            teams = (out / 'teams/index.html').read_text()
            self.assertIn('<h1>The team race</h1>', teams)

    def test_browser(self):
        found = playwright()
        if not found:
            if os.environ.get('POG_REQUIRE_BROWSER') == '1':
                self.fail('Playwright and cached Chromium are required')
            self.skipTest('no cached Playwright/Chromium; set PLAYWRIGHT to the module directory')
        with tempfile.TemporaryDirectory() as temp:
            d = Path(temp)
            done = build(d, DAYS)
            none = build(d, {'schema': 1, 'run': 'days', 'days': [day(1, 'AAAAAAAAAA1', status='ready', scheduled='2026-12-13T18:00:00Z')]})
            live = json.loads((done / 'teams/days/state.json').read_text())
            (d / 'live.json').write_text(json.dumps(live))
            servers = []
            try:
                urls = []
                for root in (done, none):
                    class Quiet(SimpleHTTPRequestHandler):
                        def log_message(self, *args): pass
                    s = ThreadingHTTPServer(('127.0.0.1', 0), partial(Quiet, directory=str(root)))
                    threading.Thread(target=s.serve_forever, daemon=True).start()
                    servers.append(s)
                    urls.append(f'http://127.0.0.1:{s.server_port}')
                (d / 'browser.cjs').write_text(BROWSER)
                r = subprocess.run(['node', str(d / 'browser.cjs'), found[0], found[1], urls[0], urls[1], str(d / 'live.json'),
                                    os.environ.get('MT304_ARTIFACTS', '')], capture_output=True, text=True, timeout=120)
                self.assertEqual(r.returncode, 0, r.stdout + '\n' + r.stderr)
                print(r.stdout)
            finally:
                for s in servers:
                    s.shutdown(); s.server_close()


BROWSER = r'''
const fs=require('fs'), assert=require('assert'), pw=require(process.argv[2]);
const [exe,base,bare,file,art]=process.argv.slice(3);
(async()=>{
 const browser=await pw.chromium.launch({executablePath:exe});
 const snap=JSON.parse(fs.readFileSync(file));
 let mode='offline';
 const live=()=>{const now=Date.now()/1000;return {state:{mode:'team-tests',active:true,now,schema:1,teams:[],stream:{youtube_video_id:'LIVELIVE123'}},
   age_s:1,received:now,team_run:Object.assign({},snap,{now,status:'live'})};};
 const offline=()=>({state:{mode:'team-tests',active:false,now:Date.now()/1000-86400,schema:1,teams:[]},age_s:86400,received:Date.now()/1000-86400});
 const page=await browser.newPage({viewport:{width:1280,height:1000}});
 const errors=[];page.on('pageerror',e=>errors.push(String(e)));
 await page.route('**/*',route=>{const u=route.request().url();
   if(u.includes('/v1/state')) return route.fulfill({json:mode==='live'?live():offline()});
   if(u.includes('workers.dev')) return route.fulfill({json:{}});
   if(u.startsWith(base)||u.startsWith(bare)) return route.continue();
   return route.abort();});
 // offline with a finished day: the newest finished day as a replay, no autoplay, no live chat; the next shift
 await page.goto(base+'/');
 await page.waitForSelector('#player iframe');
 const src=await page.locator('#player iframe').getAttribute('src');
 assert(src.includes('/embed/BBBBBBBBBB2') && !src.includes('autoplay'), src);
 assert((await page.locator('#offline').innerText()).includes('Not live. Last shift: Day 2, Tue Dec 8.'));
 assert((await page.locator('#offline').innerText()).includes('Day 5 of the team race'));
 assert(await page.locator('[data-pane="yt"] iframe').count()===0);
 await page.waitForFunction(()=>document.getElementById('live-badge').textContent.startsWith('Next shift'));
 await page.waitForFunction(()=>document.getElementById('team-run-status').textContent.startsWith('Between shifts'));
 assert(await page.locator('#team-run .team-run-card').count()===3);
 assert(await page.locator('#run-summary').count()===0);
 assert((await page.locator('#run-title').innerText())==='Between shifts');
 assert((await page.locator('#run-sub').innerText()).startsWith('The race goes on. Next shift:'));
 assert(await page.locator('#team-test-chat-help').isVisible() && !(await page.locator('#vchat-game-help').isVisible()));
 assert(!(await page.locator('#vchat-replies-label').isVisible()));
 if(art) await page.screenshot({path:art+'/home-offline.png',fullPage:true});
 await page.setViewportSize({width:390,height:900});
 assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
 if(art) await page.screenshot({path:art+'/home-offline-mobile.png',fullPage:true});
 await page.setViewportSize({width:1280,height:1000});
 // a shift starts: the live embed replaces the replay, the race reads live
 mode='live';
 await page.reload();
 await page.waitForFunction(()=>{const f=document.querySelector('#player iframe');return f&&f.src.includes('LIVELIVE123');});
 assert((await page.locator('#player iframe').getAttribute('src')).includes('autoplay=1'));
 await page.waitForFunction(()=>document.getElementById('team-run-status').textContent.startsWith('Live'));
 if(art) await page.screenshot({path:art+'/home-live.png',fullPage:true});
 // the shift ends: back to the newest finished day
 mode='offline';
 await page.waitForFunction(()=>{const f=document.querySelector('#player iframe');return f&&f.src.includes('BBBBBBBBBB2');},null,{timeout:60000});
 assert(!(await page.locator('#live-badge').innerText()).includes('Run is over'));
 // no finished day: the placeholder stays
 await page.goto(bare+'/');
 await page.waitForFunction(()=>document.getElementById('live-badge').textContent.startsWith('Next shift'));
 assert(await page.locator('#player iframe').count()===0);
 assert((await page.locator('#player').innerText()).includes('Not live right now'));
 // the sample dashboard still works
 await page.goto(base+'/?demo=1');
 await page.waitForFunction(()=>document.getElementById('live-badge').textContent==='Sample');
 if(art) await page.screenshot({path:art+'/home-demo.png',fullPage:true});
 assert.deepEqual(errors,[]);await browser.close();
 console.log('Playwright: home offline replay, live embed, back to the replay, no finished day, demo passed');
})().catch(e=>{console.error(e);process.exit(1)});
'''

if __name__ == '__main__':
    unittest.main()
