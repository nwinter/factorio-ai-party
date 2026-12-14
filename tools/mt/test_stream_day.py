"""(mt309 cp27e, note-mt309-z30/z31) daily_run starts and stops the stream through stream_day, on stream_auto days."""
import datetime
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
import daily_run
import full_run
import public_broadcast
import run_state
import stream_day

TZ = ZoneInfo('America/Los_Angeles')
_WAKE = tempfile.TemporaryDirectory()


def setUpModule():
    # (operator 15:47) no test reaches the operator's wake feed: alerts go to a temp file, and POG_TEST=1 makes
    # run_state.alert skip the real feed even if a test unsets POG_OPERATOR_WAKE
    import os
    os.environ['POG_OPERATOR_WAKE'] = str(Path(_WAKE.name) / 'wake.jsonl')
    os.environ['POG_TEST'] = '1'


def at(h, m=0, d=7):
    return datetime.datetime(2026, 12, d, h, m, tzinfo=TZ).timestamp()


def receipt(day='2026-12-07', privacy='public', bound=True, bid='V1'):
    start = datetime.datetime.fromisoformat(f'{day}T10:00:00').replace(tzinfo=TZ).astimezone(datetime.timezone.utc)
    return dict(id=bid, stream_id='S', bound=bound, request=dict(snippet=dict(scheduledStartTime=start.isoformat()),
                                                                  status=dict(privacyStatus=privacy)))


class Launches(unittest.TestCase):
    def run_day(self, daily):
        """daily_run's own steps through one day: start at 10:00, watch at 11:00, end at 14:02; Popen recorded."""
        launched = []
        class P:
            def __init__(self, args, **k):
                launched.append(args[2:]); self.pid = 4000 + len(launched)
        with tempfile.TemporaryDirectory() as d:
            op = Path(d)
            run_state.write(op/'full-run.json', {'phase': 'shifts-complete', 'max_shifts': 1, 'agents': {
                'g1': {'name': 'g1', 'shift': 1, 'folder': d}}})
            run_state.write(op/'daily.json', dict(daily, paused=True))
            def change(op_, state, names, minutes, reason):
                for n in names: state['agents'][n]['shift'] += 1
            with patch.object(daily_run, 'op_dir', lambda r: op), patch.object(daily_run, 'pinned', lambda: None),\
                 patch.object(daily_run, 'rooms_for', lambda s, n: ({}, {'g1': 1})), patch.object(full_run, 'change', change),\
                 patch.object(full_run, 'indexes', lambda *x: None), patch.object(full_run, 'pause_world', lambda p=True: None),\
                 patch.object(full_run, 'stop_client', lambda a: None), patch.object(daily_run, 'watcher_alive', lambda r: True),\
                 patch.object(daily_run, 'alert', lambda *x: None), patch.object(daily_run, 'server_watch', lambda *x: None),\
                 patch.object(daily_run, 'stall_check', lambda *x: None), patch.object(daily_run, 'cli_versions', lambda: {}),\
                 patch.object(daily_run, 'stream_check', lambda *x: False), patch.object(daily_run.subprocess, 'Popen', P):
                daily_run.step('r', '10:00-14:00', TZ, True, now=at(10))
                daily_run.step('r', '10:00-14:00', TZ, True, now=at(11))
                # a daily_run restart re-reads daily.json: the day's start is recorded and never launched twice
                daily_run.step('r', '10:00-14:00', TZ, True, now=at(11, 1))
                daily_run.step('r', '10:00-14:00', TZ, True, now=at(14, 2))
                return launched, run_state.read(op/'daily.json')

    def test_off_by_default_changes_nothing(self):
        launched, daily = self.run_day({})
        self.assertEqual(launched, [])
        self.assertNotIn('stream_start', daily['days']['2026-12-07'])
        launched, _ = self.run_day({'stream_auto': ['2026-12-08']})
        self.assertEqual(launched, [])

    def test_a_stream_auto_day_starts_once_and_stops_after_the_start(self):
        for auto in (True, ['2026-12-07'], {'2026-12-07': True}):
            launched, daily = self.run_day({'stream_auto': auto})
            self.assertEqual(launched, [['start', 'r'], ['stop', 'r', '--after-pid', '4001']], auto)
            day = daily['days']['2026-12-07']
            self.assertEqual((day['stream_start']['pid'], day['stream_stop']['pid']), (4001, 4002))

    def test_quota_pause_stops_the_stream(self):
        # (z31 answer 2) a quota stop in mid-session: the pause step launches stream_day stop, after the day's start
        launched = []
        class P:
            def __init__(self, args, **k):
                launched.append(args[2:]); self.pid = 77
        with tempfile.TemporaryDirectory() as d:
            op = Path(d)
            run_state.write(op/'full-run.json', dict(phase='session-stopped', session_stop=dict(at=at(11)), agents={'g1': {'name': 'g1'}}))
            run_state.write(op/'daily.json', dict(stream_auto=True, paused=False, days={'2026-12-07': {'stream_start': {'pid': 4001}}}))
            with patch.object(daily_run, 'op_dir', lambda r: op), patch.object(daily_run, 'pinned', lambda: None),\
                 patch.object(daily_run, 'rooms_for', lambda s, n: ({}, {})), patch.object(full_run, 'pause_world', lambda p=True: None),\
                 patch.object(daily_run, 'server_watch', lambda *x: None), patch.object(daily_run, 'stall_check', lambda *x: None),\
                 patch.object(daily_run, 'announce_day', lambda *a, **k: None), patch.object(full_run, 'event', lambda *a, **k: None),\
                 patch.object(daily_run.subprocess, 'Popen', P):
                self.assertEqual(daily_run.step('r', '10:00-14:00', TZ, True, now=at(11, 1)), ('pause',))
                self.assertEqual(launched, [['stop', 'r', '--after-pid', '4001']])
                daily = run_state.read(op/'daily.json')
                self.assertEqual(daily_run.stream_launch(op, 'r', daily, '2026-12-07', 'stop'), None)   # once a day
                self.assertEqual(len(launched), 1)

    def test_server_hold_stops_the_stream(self):
        # (cp27d, z31 answer 3) the hold after a failed restart launches stream_day stop on a stream_auto day
        launched = []
        with tempfile.TemporaryDirectory() as d, patch.object(daily_run.subprocess, 'Popen',
                                                             lambda args, **k: launched.append(args[2:]) or type('P', (), {'pid': 9})()):
            op = Path(d) / 'pub9' / 'op'; op.mkdir(parents=True)
            run_state.write(op/'full-run.json', dict(phase='running', agents={}))
            with patch.object(daily_run, 'server_status', lambda: 'down'), patch.object(daily_run, 'alert', lambda *a: None),\
                 patch.object(full_run, 'event', lambda *a, **k: None), patch.object(daily_run, 'announce_day', lambda *a, **k: None):
                daily_run.hold_for_server(op, {'stream_auto': True}, '2026-12-07', at(11))
                self.assertEqual(launched, [['stop', 'pub9']])
                launched.clear()
                daily_run.hold_for_server(op, {}, '2026-12-08', at(11, d=8))   # not a stream_auto day
                self.assertEqual(launched, [])

    def test_section_d_alert_when_supervisors_are_gone(self):
        alerts = []
        with tempfile.TemporaryDirectory() as d:
            op = Path(d)
            daily = {'stream_auto': True, 'days': {'2026-12-07': {'stream_start': {'pid': 999999}}}}
            run_state.write(op/'public-session.json', dict(phase='live', pid=999998))
            run_state.write(op/'public-stream.json', dict(phase='ready', pid=999997))
            with patch.object(daily_run, 'alert', lambda op, k, m: alerts.append((k, m))):
                self.assertTrue(daily_run.stream_check(op, 'r', daily, '2026-12-07'))
                self.assertFalse(daily_run.stream_check(op, 'r', daily, '2026-12-07'))   # once
                # not on a day without stream_auto, nor before its start was launched, nor after its stop
                for dl in ({'days': {'2026-12-07': {'stream_start': {'pid': 1}}}}, {'stream_auto': True},
                           {'stream_auto': True, 'days': {'2026-12-07': {'stream_start': {'pid': 999999}, 'stream_stop': {}}}}):
                    self.assertFalse(daily_run.stream_check(op, 'r', dl, '2026-12-07'))
            self.assertEqual(len(alerts), 1)
            self.assertEqual(alerts[0][0], 'stream-needs-section-d')
            self.assertIn('public session and public stream supervisor gone', alerts[0][1])


class Guard(unittest.TestCase):
    def test_only_todays_public_bound_broadcast_that_can_go_live(self):
        with tempfile.TemporaryDirectory() as d:
            op = Path(d)
            self.assertIn('no op/broadcast.json', stream_day.guard(op, '2026-12-07', 'ready'))
            cases = [(receipt(), 'ready', None), (receipt(), 'testing', None),
                     (receipt(day='2026-12-06'), 'ready', 'scheduled for 2026-12-06'),
                     (receipt(privacy='unlisted'), 'ready', 'unlisted, not public'),
                     (receipt(bound=False), 'ready', 'not bound'),
                     (receipt(), 'complete', 'is complete')]
            for r, life, want in cases:
                run_state.write(op/'broadcast.json', r)
                got = stream_day.guard(op, '2026-12-07', life)
                self.assertTrue(got is None if want is None else want in got, (r, life, got))
            # 10:00 PST on Dec 7 is 18:00Z: the date is the local one
            self.assertEqual(stream_day.receipt_day(receipt()), '2026-12-07')


class StartStop(unittest.TestCase):
    def go(self, fn, phases, steps, guard=None, on_sleep=None, files=None):
        alerts, ran = [], []
        with tempfile.TemporaryDirectory() as d:
            op = Path(d); state = {'s': dict(phases)}
            run_state.write(op/'broadcast.json', receipt())
            for k, v in (files or {}).items(): run_state.write(op/k, v)
            def run_step(op_, args, timeout):
                name = Path(str(args[1])).name + ' ' + str(args[2]); ran.append(name)
                rc, after, *out = steps.get(name, (0, {}))
                t = time.time()
                for k, v in after.items(): run_state.write(op/k, dict(phase=v, pid=1, started=t, ended=t))
                return rc, out[0] if out else 'out'
            with patch.object(stream_day, 'op_dir', lambda r: op), patch.object(stream_day, 'phases', lambda op, r: state['s']),\
                 patch.object(stream_day, 'guard', guard if callable(guard) else lambda op, day: guard),\
                 patch.object(stream_day, 'run_step', run_step),\
                 patch.object(stream_day, 'alert', lambda op, k, m: alerts.append((k, m))),\
                 patch.object(stream_day.time, 'sleep', (lambda s: on_sleep(op)) if on_sleep else (lambda s: None)):
                out = fn('r', now=at(10))
                log = run_state.read(op/'stream-day.json')
        return out, ran, alerts, log

    def test_start(self):
        none = dict(stream=None, stream_owned=False, session=None, session_owned=False)
        ok = {'public_stream.py start': (0, {'public-stream.json': 'ready'}),
              'public_session.py start': (0, {'public-session.json': 'live'})}
        out, ran, alerts, log = self.go(stream_day.start, none, ok)
        self.assertEqual((out, ran), ('live', ['public_stream.py start', 'public_session.py start']))
        self.assertEqual([k for k, _ in alerts], ['stream-live']); self.assertIn('V1', alerts[0][1])
        self.assertEqual(log['2026-12-07']['start']['result'], 'live')
        # already live (B by hand): left as it is
        out, ran, alerts, _ = self.go(stream_day.start, dict(none, session='live', session_owned=True), ok)
        self.assertEqual((out, ran, alerts), ('already live', [], []))
        # a staging already ready (B's first half by hand): only the session start
        out, ran, _, _ = self.go(stream_day.start, dict(none, stream='ready', stream_owned=True),
                                 {'public_session.py start': (0, {'public-session.json': 'live'})})
        self.assertEqual((out, ran), ('live', ['public_session.py start']))
        # the guard refuses: no step at all
        out, ran, alerts, _ = self.go(stream_day.start, none, ok, guard='broadcast V1 is complete')
        self.assertEqual((out, ran, [k for k, _ in alerts]), ('refused', [], ['stream-no-receipt']))
        # a failed staging: alert, no session start
        out, ran, alerts, log = self.go(stream_day.start, none, {'public_stream.py start': (1, {'public-stream.json': 'failed'})})
        self.assertEqual((out, ran, [k for k, _ in alerts]), ('failed', ['public_stream.py start'], ['stream-start-failed']))
        self.assertIn('run B by hand', alerts[0][1])

    def test_any_exception_alerts(self):
        # (operator 16:07) a YouTube or network error in the guard's read: stream-start-failed, not a bare traceback
        none = dict(stream=None, stream_owned=False, session=None, session_owned=False)
        def broken(op, day): raise OSError('youtube.googleapis.com: connection reset')
        out, ran, alerts, log = self.go(stream_day.start, none, {}, guard=broken)
        self.assertEqual((out, ran, [k for k, _ in alerts]), ('failed', [], ['stream-start-failed']))
        self.assertIn('connection reset', alerts[0][1]); self.assertIn('run B by hand', alerts[0][1])
        self.assertEqual(log['2026-12-07']['start']['result'], 'failed')
        # the same for stop (here the state read fails)
        alerts = []
        with tempfile.TemporaryDirectory() as d, patch.object(stream_day, 'op_dir', lambda r: Path(d)),\
             patch.object(stream_day, 'phases', side_effect=ValueError('bad json')),\
             patch.object(stream_day, 'alert', lambda op, k, m: alerts.append((k, m))):
            self.assertEqual(stream_day.stop('r', now=at(14)), 'failed')
        self.assertEqual([k for k, _ in alerts], ['stream-stop-failed']); self.assertIn('run C by hand', alerts[0][1])
        # the backstop in main(): whatever escapes still alerts, then the process fails as before
        alerts = []
        with tempfile.TemporaryDirectory() as d, patch.object(stream_day, 'op_dir', lambda r: Path(d)),\
             patch.object(stream_day, 'start', side_effect=ImportError('no module public_session')),\
             patch.object(stream_day, 'alert', lambda op, k, m: alerts.append((k, m))),\
             patch.object(sys, 'argv', ['stream_day', 'start', 'r']), self.assertRaises(ImportError):
            stream_day.main()
        self.assertEqual([k for k, _ in alerts], ['stream-start-failed']); self.assertIn('ImportError', alerts[0][1])

    def test_a_staging_still_starting_is_waited_for(self):
        # (operator 16:07) B's first half started by hand and still 'starting': wait for ready, then the session only
        starting = dict(stream='starting', stream_owned=True, session=None, session_owned=False)
        ticks = {'n': 0}
        def becomes_ready(op):
            ticks['n'] += 1
            if ticks['n'] == 5: run_state.write(op/'public-stream.json', dict(phase='ready', pid=1))
        session = {'public_session.py start': (0, {'public-session.json': 'live'})}
        out, ran, alerts, log = self.go(stream_day.start, starting, session, on_sleep=becomes_ready)
        self.assertEqual((out, ran), ('live', ['public_session.py start']))
        self.assertGreaterEqual(ticks['n'], 5)
        self.assertIn('waited for the staging', [s['step'] for s in log['2026-12-07']['start']['steps']])
        # never ready within 5 min: alert, and no session start
        out, ran, alerts, _ = self.go(stream_day.start, starting, session)
        self.assertEqual((out, ran, [k for k, _ in alerts]), ('failed', [], ['stream-start-failed']))
        self.assertIn('after 5 min', alerts[0][1])

    def test_stop(self):
        live = dict(stream='ready', stream_owned=True, session='live', session_owned=True)
        ok = {'public_session.py stop': (0, {'public-session.json': 'stopped'}),
              'public_stream.py stop': (0, {'public-stream.json': 'stopped'})}
        out, ran, alerts, _ = self.go(lambda r, now: self._stop(r, now), live, ok)
        self.assertEqual((out, ran), ('stopped', ['public_session.py stop', 'public_stream.py stop']))
        self.assertEqual([k for k, _ in alerts], ['stream-stopped'])
        out, ran, alerts, _ = self.go(lambda r, now: self._stop(r, now), dict(live, stream='stopped', session='stopped'), ok)
        self.assertEqual((out, ran, alerts), ('already stopped', [], []))
        out, ran, alerts, _ = self.go(lambda r, now: self._stop(r, now), live, {'public_session.py stop': (1, {})})
        self.assertEqual((out, [k for k, _ in alerts]), ('failed', ['stream-stop-failed']))
        self.assertIn('run C by hand', alerts[0][1])

    def test_a_stale_session_file_is_not_the_new_session(self):
        # (cp30b, note-mt309-z60) Dec 14 10:02:32: public_session start returned before its supervisor wrote
        # 'starting'; Dec 13's 'stopped' read as a failure and alerted 'run B by hand' 28 s before the stream went live
        ready = dict(stream='ready', stream_owned=True, session='stopped', session_owned=False)
        old = time.time() - 86400
        stale = {'public-session.json': dict(phase='stopped', pid=47282, started=old - 14400, ended=old)}
        start = {'public_session.py start': (0, {}, 'supervisor 96523 /op/public-session.log')}
        ticks = {'n': 0}
        def supervisor(op):
            ticks['n'] += 1
            if ticks['n'] == 3:   # the supervisor's first write: its own pid
                run_state.write(op/'public-session.json', dict(phase='starting', pid=96523, started=time.time()))
            if ticks['n'] == 9:
                run_state.write(op/'public-session.json', dict(phase='live', pid=96523, started=time.time(),
                                                               live_at=time.time()))
        out, ran, alerts, log = self.go(stream_day.start, ready, start, on_sleep=supervisor, files=stale)
        self.assertEqual((out, ran, [k for k, _ in alerts]), ('live', ['public_session.py start'], ['stream-live']))
        self.assertGreaterEqual(ticks['n'], 9)
        # the new supervisor's own stop still counts (a session that ended before going live)
        ticks['n'] = 0
        def stops(op):
            ticks['n'] += 1
            if ticks['n'] == 2:
                run_state.write(op/'public-session.json', dict(phase='stopped', pid=96523, started=time.time(),
                                                               ended=time.time()))
        out, _, alerts, _ = self.go(stream_day.start, ready, start, on_sleep=stops, files=stale)
        self.assertEqual((out, [k for k, _ in alerts]), ('failed', ['stream-start-failed']))
        self.assertIn('public session stopped, not live', alerts[0][1])
        # no new supervisor ever writes: the stale file never counts, and the alert says so
        out, _, alerts, _ = self.go(stream_day.start, ready, start, files=stale)
        self.assertEqual((out, [k for k, _ in alerts]), ('failed', ['stream-start-failed']))
        self.assertIn('stopped (stale), not live', alerts[0][1])
        # without a pid in the output, started at or after the step is the test
        out, _, alerts, _ = self.go(stream_day.start, ready, {'public_session.py start': (0, {'public-session.json': 'live'})},
                                    files=stale)
        self.assertEqual(out, 'live')
        self.assertEqual(stream_day.supervisor_pid('supervisor 96523 /x/public-session.log'), 96523)
        self.assertIsNone(stream_day.supervisor_pid('session already running'))
        # stop: a 'stopped' that ended before the stop step is not this stop
        live = dict(stream='ready', stream_owned=True, session='live', session_owned=True)
        out, ran, alerts, _ = self.go(lambda r, now: self._stop(r, now), live, {'public_session.py stop': (0, {})},
                                      files=stale)
        self.assertEqual((out, ran, [k for k, _ in alerts]), ('failed', ['public_session.py stop'], ['stream-stop-failed']))

    def _stop(self, run, now):
        # the stream file the stop reads after the session stop
        op = stream_day.op_dir(run)
        if not (op/'public-stream.json').exists():
            run_state.write(op/'public-stream.json', dict(phase='ready'))
        return stream_day.stop(run, now=now)

    def test_stop_uses_keep_world_and_waits_for_a_late_start(self):
        src = Path(stream_day.__file__).read_text()
        self.assertIn("'stop', run, '--keep-world'", src)
        with patch.object(stream_day, 'alive', side_effect=[True, True, False]) as alive, \
             patch.object(stream_day.time, 'sleep', lambda s: None), patch.object(stream_day, 'op_dir', lambda r: Path('/nonexistent')),\
             patch.object(stream_day, 'log_step', lambda *a, **k: None), \
             patch.object(stream_day, 'phases', lambda op, r: dict(stream=None, session=None)):
            self.assertEqual(stream_day.stop('r', start_pid=123), 'already stopped')
        self.assertEqual(alive.call_count, 3)


class WakeFeed(unittest.TestCase):
    def test_tests_never_reach_the_operator_wake_feed(self):
        # (operator 15:47) a test's alert goes to op/alerts.jsonl and the temp wake file; under POG_TEST=1 the real
        # feed is skipped even with POG_OPERATOR_WAKE unset
        import os
        with tempfile.TemporaryDirectory() as d:
            op = Path(d)/'r'/'op'; op.mkdir(parents=True)
            real = Path(d)/'real-wake.jsonl'
            with patch.object(run_state, 'DEFAULT_WAKE', real):
                run_state.alert(op, 'probe', 'one')
                self.assertTrue(Path(os.environ['POG_OPERATOR_WAKE']).read_text().count('probe') >= 1)
                with patch.dict(os.environ, {'POG_TEST': '1'}):
                    os.environ.pop('POG_OPERATOR_WAKE')
                    try:
                        run_state.alert(op, 'probe', 'two')
                    finally:
                        os.environ['POG_OPERATOR_WAKE'] = str(Path(_WAKE.name) / 'wake.jsonl')
                self.assertFalse(real.exists())
                self.assertEqual(op.joinpath('alerts.jsonl').read_text().count('"event": "probe"'), 2)
                with patch.dict(os.environ, {'POG_TEST': '0'}):
                    os.environ.pop('POG_OPERATOR_WAKE')
                    try:
                        run_state.alert(op, 'probe', 'three')
                    finally:
                        os.environ['POG_OPERATOR_WAKE'] = str(Path(_WAKE.name) / 'wake.jsonl')
                self.assertEqual(real.read_text().count('"event": "probe"'), 1)   # outside tests the feed is the default


class Install(unittest.TestCase):
    def test_install_refusals_and_copy(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); op = root/'runs'/'pub9'/'op'; op.mkdir(parents=True)
            class Read:
                def __init__(s, status): s.status = status
                def call(s, method, url): return {'items': [{'status': {'lifeCycleStatus': s.status}}]}
            with patch.object(public_broadcast, 'ROOT', root):
                self.assertIn('no run directory', public_broadcast.install_refusal('nope', '2026-12-08T18:00:00Z', at(15)))
                self.assertIn('before today', public_broadcast.install_refusal('pub9', '2026-12-06T18:00:00Z', at(15)))
                self.assertIsNone(public_broadcast.install_refusal('pub9', '2026-12-08T18:00:00Z', at(15)))
                run_state.write(op/'broadcast.json', receipt(bid='OLD'))
                for status, refused in (('live', True), ('testing', True), ('complete', False), ('ready', False)):
                    got = public_broadcast.install_refusal('pub9', '2026-12-08T18:00:00Z', at(15), read_api=Read(status))
                    self.assertEqual(got is not None, refused, status)
                self.assertIn('stop the stream (C) first', public_broadcast.install_refusal(
                    'pub9', '2026-12-08T18:00:00Z', at(15), read_api=Read('live')))
                new = root/'day2.json'; new.write_text(json.dumps(receipt(day='2026-12-08', bid='NEW')))
                with patch('builtins.print'):
                    public_broadcast.install('pub9', new)
                self.assertEqual(run_state.read(op/'broadcast.json')['id'], 'NEW')


if __name__ == '__main__':
    unittest.main()
