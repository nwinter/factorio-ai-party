import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parent))
import autosave

_WAKE = tempfile.TemporaryDirectory()


def setUpModule():
    # (operator 15:47) no test reaches the operator's wake feed (run_state.alert skips it under POG_TEST=1)
    import os
    os.environ['POG_OPERATOR_WAKE'] = str(Path(_WAKE.name) / 'wake.jsonl')
    os.environ['POG_TEST'] = '1'


class Saves(unittest.TestCase):
    def test_restore_copy_lock_is_quiet_but_real_copy_failure_alerts(self):
        with tempfile.TemporaryDirectory() as temp:
            stop=unittest.mock.Mock();stop.is_set.side_effect=[False,False,True]
            with patch.object(sys,'argv',['autosave','watch','trial']),patch.object(autosave,'op_dir',return_value=Path(temp)), \
                 patch('threading.Event',return_value=stop),patch.object(autosave.signal,'signal'), \
                 patch.object(autosave,'copy_new',side_effect=[BlockingIOError(35,'busy'),RuntimeError('copy failed')]), \
                 patch.object(autosave,'alert') as alert,patch('builtins.print'):
                autosave.main()
            self.assertEqual(alert.call_count,1)
            self.assertEqual(str(alert.call_args.args[2]),'copy failed')
            self.assertEqual(stop.wait.call_count,2)

    def test_one_slot_rotation_is_quiet_twice_alerts(self):
        # (cp27c, operator z30) one rotation of a slot mid-copy is copied on the next poll: no alert; the same slot
        # twice in a row alerts; any other copy error alerts at once
        def run(results):
            with tempfile.TemporaryDirectory() as temp:
                stop=unittest.mock.Mock();stop.is_set.side_effect=[False]*len(results)+[True]
                with patch.object(sys,'argv',['autosave','watch','trial']),patch.object(autosave,'op_dir',return_value=Path(temp)), \
                     patch('threading.Event',return_value=stop),patch.object(autosave.signal,'signal'), \
                     patch.object(autosave,'copy_new',side_effect=results),patch.object(autosave,'alert') as alert, \
                     patch.object(autosave.time,'time',side_effect=[1000.0+400*i for i in range(50)]),patch('builtins.print'):
                    autosave.main()
                return [str(c.args[2]) for c in alert.call_args_list]
        R=autosave.SlotRotated
        self.assertEqual(run([R('trial-auto-03'),{}]),[])
        self.assertEqual(run([R('trial-auto-03'),{},R('trial-auto-07'),{}]),[])
        self.assertEqual(run([R('trial-auto-03'),R('trial-auto-04')]),[])
        got=run([R('trial-auto-03'),R('trial-auto-03')])
        self.assertEqual(len(got),1);self.assertIn('trial-auto-03',got[0]);self.assertIn('twice in a row',got[0])
        self.assertEqual(run([RuntimeError('save changed during copy; retry next poll')]),['save changed during copy; retry next poll'])

    def test_queued_save_that_never_replaces_old_slot_alerts(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);dest=root/'trial'/'saves';dest.mkdir(parents=True);op=root/'op';op.mkdir()
            name='trial-auto-01';stamp=[5,10]
            run_state.write(dest/'index.json',dict(copies=[dict(file='old.zip',tick=100,copied_at=1)],seen={name:json.dumps([1,100,stamp])}))
            clock=dict(prefix='trial',enabled=True,records={'1':dict(name=name,sequence=2,tick=200)})
            with patch.object(autosave,'ARCHIVE',root),patch.object(autosave,'op_dir',return_value=op),patch.object(autosave,'pinned'), \
                 patch.object(autosave,'rcon',return_value=json.dumps(clock)), \
                 patch.object(autosave,'stat',return_value=stamp),patch.object(autosave.time,'time',return_value=1000):
                index=autosave.copy_new('trial');self.assertEqual(len(index['copies']),1)
                with patch.object(autosave.time,'time',return_value=1121),self.assertRaisesRegex(RuntimeError,'not replaced'):
                    autosave.copy_new('trial')

    def test_retention_keeps_hourly_and_recent_after_rollback(self):
        rows=[dict(file=str(i),tick=i*54000,copied_at=i) for i in range(24)]
        rows.append(dict(file='rollback',tick=1,copied_at=30))
        keep=autosave.retain(rows,3)
        self.assertEqual(keep,{'0','4','8','12','16','20','22','23','rollback'})
    def test_verify_rejects_corruption(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(autosave,'ARCHIVE',Path(temp)):
            root=Path(temp)/'trial'/'saves';root.mkdir(parents=True)
            path=root/'one.zip';path.write_bytes(b'good')
            (root/'index.json').write_text(json.dumps({'copies':[dict(file='one.zip',sha256=autosave.sha(path))]}))
            self.assertEqual(autosave.verified('trial','one.zip')[0],path)
            path.write_bytes(b'bad')
            with self.assertRaises(RuntimeError):autosave.verified('trial','one.zip')
            with self.assertRaises(ValueError):autosave.verified('trial','../one.zip')

import full_run
import public_session
import launch
import restore
import run_state
import stop_helpers
import team_views
import quota_refresh
import rehearsal_metrics

class Shifts(unittest.TestCase):
    def test_handoff_announcement_has_stable_broker_compatible_id(self):
        with tempfile.TemporaryDirectory() as temp:
            op=Path(temp)/'trial/op';op.mkdir(parents=True)
            run_state.write(op/'public-session.json',dict(phase='live'))
            with patch.object(full_run.announce,'token',return_value='test'), \
                 patch.object(full_run.announce,'post',return_value=(True,'seq 1')) as post:
                for key in ('2-ready','2-ready','3-ready'):full_run.say(op,key,'Shift handoff finished.')
            ids=[c.args[3] for c in post.call_args_list]
            self.assertRegex(ids[0],r'^[0-9a-f]{24}$')
            self.assertEqual(ids[0],ids[1]);self.assertNotEqual(ids[0],ids[2])
            run_state.write(op/'public-session.json',dict(phase='stopped'))
            with patch.object(full_run.announce,'post') as post:full_run.say(op,'4-ready','Shift handoff finished.')
            post.assert_not_called()

    def test_unknown_quota_does_not_rest_or_stop_a_playing_agent(self):
        with tempfile.TemporaryDirectory() as temp:
            op=Path(temp);team=op/'team.tsv';team.write_text('a\tgrok\tgrok\tgrok-4.7\n')
            brief=dict(generated_at=1000,profiles=[dict(command='grok',available=False,stale=True,
                windows=[dict(label='Grok · Weekly',percent=100,resets_at=2000)])])
            hits,rooms=full_run.quota(brief,team,1000);self.assertEqual((hits,rooms),({},{}))
            a=dict(name='a',folder=temp,kind='grok',pane='p',started=100,restarts=0)
            panes=unittest.mock.Mock();panes.status.return_value='working';panes.read.return_value='Working [stop]'
            with patch.object(full_run,'live_client',return_value=True),patch.object(full_run,'stop_client') as stop, \
                 patch.object(full_run,'change') as change,patch.object(full_run.quota_rest,'mark') as rest:
                full_run.watch_agent(op,dict(agents={'a':a}),a,1000,panes,hits,rooms)
            stop.assert_not_called();change.assert_not_called();rest.assert_not_called()
            self.assertFalse(a.get('held'));self.assertNotIn('rest_until',a)

    def test_other_hosts_quota_rows_are_ignored(self):
        # (mt308, d49) the brief lists NAME@HOST rows for other Macs; a stale laptop row listed last must not hide
        # this Mac's fresh one (the r308 10:41 alert)
        brief=dict(generated_at=1000,profiles=[dict(id='muse_local',command='muse',observed_at=1000,available=True,stale=False,windows=[]),
                                               dict(id='muse_local@work-laptop',command='muse',observed_at=10,available=False,stale=True,windows=[])])
        self.assertEqual(quota_refresh.unavailable(brief,{'muse'},1100),[])
        with patch.object(rehearsal_metrics,'read',return_value=brief),patch.object(rehearsal_metrics.time,'time',return_value=1100):
            sample=rehearsal_metrics.quota_snapshot()
        self.assertEqual([p['id'] for p in sample['profiles']],['muse_local'])
        import quota_check
        self.assertEqual([p['id'] for p in quota_check.local_profiles(brief)],['muse_local'])

    def test_quota_cache_age_overrides_saved_availability_without_zeroing_windows(self):
        brief=dict(generated_at=1000,profiles=[dict(command='grok',observed_at=1000,available=True,stale=False,windows=[dict(percent=29)])])
        self.assertEqual(quota_refresh.unavailable(brief,{'grok'},1900),[])
        self.assertEqual(quota_refresh.unavailable(brief,{'grok'},1901),['grok'])
        with patch.object(rehearsal_metrics,'read',return_value=brief),patch.object(rehearsal_metrics.time,'time',return_value=1901):
            sample=rehearsal_metrics.quota_snapshot()
        self.assertTrue(sample['stale']);self.assertFalse(sample['profiles'][0]['available'])
        self.assertEqual(sample['profiles'][0]['windows'],[dict(percent=29)])

    def test_quota_cache_is_primary_and_fallback_cooldown_survives_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            op=Path(temp);cache=op/'cache.json'
            run_state.write(op/'full-run.json',dict(phase='running',agents={'a':dict(kind='grok',route='grok')}))
            fresh=dict(generated_at=1000,profiles=[dict(command='grok',observed_at=1000,available=True,stale=False)])
            for brief,cooldown in [(fresh,False),(dict(fresh,generated_at=0),True)]:
                run_state.write(cache,brief)
                if cooldown:run_state.write(op/'quota-fallback.json',dict(at=950,phase='failed'))
                stop=unittest.mock.Mock();stop.is_set.side_effect=[False,True]
                with patch.object(sys,'argv',['quota_refresh','trial']),patch.object(quota_refresh,'op_dir',return_value=op), \
                     patch.object(quota_refresh,'CACHE',cache),patch.object(quota_refresh,'pinned'), \
                     patch.object(quota_refresh.threading,'Event',return_value=stop),patch.object(quota_refresh.signal,'signal'), \
                     patch.object(quota_refresh.time,'time',return_value=1100),patch.object(quota_refresh.subprocess,'run') as run,patch.object(quota_refresh,'alert'):
                    quota_refresh.main()
                run.assert_not_called()
                self.assertEqual(run_state.read(op/'quota-health.json')['stale'],cooldown)

    def test_custom_quota_reader_preserves_unknown_profiles(self):
        with tempfile.TemporaryDirectory() as temp:
            op=Path(temp);cache=op/'cache.json';run_state.write(cache,dict(generated_at=0))
            run_state.write(op/'full-run.json',dict(phase='running',agents={'a':dict(kind='grok',route='grok')}))
            brief=dict(generated_at=1000,profiles=[dict(command='grok',available=False,stale=True,windows=[])])
            stop=unittest.mock.Mock();stop.is_set.side_effect=[False,True]
            result=unittest.mock.Mock(returncode=0,stdout=json.dumps(brief))
            with patch.object(sys,'argv',['quota_refresh','trial','--fallback-every','600','--reader-timeout','300','--reader','ruby','reader.rb']), \
                 patch.object(quota_refresh,'op_dir',return_value=op),patch.object(quota_refresh,'CACHE',cache), \
                 patch.object(quota_refresh,'pinned'),patch.object(quota_refresh.threading,'Event',return_value=stop), \
                 patch.object(quota_refresh.signal,'signal'),patch.object(quota_refresh.time,'time',return_value=1000), \
                 patch.object(quota_refresh.subprocess,'run',return_value=result) as run,patch.object(quota_refresh,'alert') as alert:
                quota_refresh.main()
            self.assertEqual(run.call_args.args[0],['ruby','reader.rb'])
            self.assertEqual(run.call_args.kwargs['timeout'],300)
            self.assertIn("['grok']",run_state.read(op/'quota-health.json')['error'])
            alert.assert_called_once()

    def test_unknown_grok_completion_recovers_without_restarting(self):
        with tempfile.TemporaryDirectory() as temp:
            op=Path(temp);a=dict(name='a',folder=temp,kind='grok',pane='p',started=100,restarts=0)
            path=op/'a/.grok-home/sessions/own/updates.jsonl';path.parent.mkdir(parents=True)
            completion=dict(timestamp=200,method='_x.ai/session/update',params=dict(update=dict(sessionUpdate='turn_completed',stop_reason='end_turn')))
            path.write_text(json.dumps(completion)+'\n')
            panes=unittest.mock.Mock();panes.read.return_value='│ ❯                     │\nShift+Tab:mode'
            panes.status.return_value='unknown';panes.prompt.return_value=('pane send-text',True,'')
            with patch.object(full_run,'live_client',return_value=True),patch.object(full_run,'change') as change,patch.object(full_run,'alert') as alert:
                full_run.watch_agent(op,dict(agents={'a':a}),a,1000,panes,{}, {})
                panes.prompt.assert_called_once_with('p',full_run.NUDGE)
                full_run.watch_agent(op,dict(agents={'a':a}),a,1020,panes,{}, {})
                self.assertEqual(panes.prompt.call_count,1);change.assert_not_called();alert.assert_not_called()
            self.assertTrue(run_state.read(op/'shifts.jsonl')['native_completion'])

    def test_native_idle_requires_completed_current_turn_and_empty_safe_prompt(self):
        with tempfile.TemporaryDirectory() as temp:
            a=dict(name='a',folder=temp,kind='grok',started=100)
            path=Path(temp)/'a/.grok-home/sessions/own/updates.jsonl';path.parent.mkdir(parents=True)
            complete=dict(timestamp=200,method='_x.ai/session/update',params=dict(update=dict(sessionUpdate='turn_completed',stop_reason='end_turn')))
            path.write_text(json.dumps(complete)+'\n')
            ready='│ ❯                │'
            self.assertTrue(full_run.native_idle(a,ready,1000))
            for screen in ('',ready+'\n[stop]',ready+'\nBuy more credits','│ ❯ queued input │'):
                self.assertFalse(full_run.native_idle(a,screen,1000))
            self.assertFalse(full_run.native_idle(a,ready,250))
            self.assertFalse(full_run.native_idle(dict(a,started=300),ready,1000))
            self.assertFalse(full_run.native_idle(dict(a,kind='muse'),ready,1000))
            with path.open('a') as f:f.write(json.dumps(dict(timestamp=300,method='session/update',params=dict(update=dict(sessionUpdate='agent_thought_chunk'))))+'\n')
            self.assertFalse(full_run.native_idle(a,ready,1000))
            complete['params']['update']['stop_reason']='rate_limit';path.write_text(json.dumps(complete)+'\n')
            self.assertFalse(full_run.native_idle(a,ready,1000))

    def test_partial_view_failure_reconnects_next_poll(self):
        with tempfile.TemporaryDirectory() as temp:
            op=Path(temp)/'runs/trial/op';op.mkdir(parents=True)
            readers=[unittest.mock.Mock(),unittest.mock.Mock()]
            views=[dict(t='failed',teams=[],errors={'bots':'Broken pipe'}),dict(t='recovered',teams=[],errors={})]
            with patch.object(sys,'argv',['team_views','trial','--every','5']),patch.object(team_views,'ROOT',temp), \
                 patch.object(team_views,'Reader',side_effect=readers) as factory,patch.object(team_views,'collect',side_effect=views), \
                 patch.object(team_views,'page',return_value='view'),patch.object(team_views.time,'sleep',side_effect=[None,StopIteration]):
                with self.assertRaises(StopIteration):team_views.main()
            self.assertEqual(factory.call_count,2)
            for reader in readers:reader.rcon.sock.close.assert_called_once()
            self.assertEqual(run_state.read(op/'views.json')['t'],'recovered')

    def test_helper_pid_reuse_does_not_stop_another_run(self):
        folders=[Path('/private/run/one')]
        self.assertTrue(stop_helpers.owned(['python3','tools/mt/full_run.py','watch','one'],'one',folders))
        self.assertTrue(stop_helpers.owned(['bash','tools/score-loop.sh','/private/run/one/op/green'],'one',folders))
        self.assertFalse(stop_helpers.owned(['python3','tools/mt/full_run.py','watch','two'],'one',folders))
        self.assertFalse(stop_helpers.owned(['vim','/private/run/one/notes.md'],'one',folders))
        self.assertFalse(stop_helpers.owned(['python3','tools/mt/full_run.py','watch','one-more'],'one',folders))

    def test_bounded_completion_releases_watch_lock_without_sleep(self):
        with tempfile.TemporaryDirectory() as temp:
            op=Path(temp);folder=op/'team';folder.mkdir()
            run_state.write(op/'full-run.json',dict(phase='running',max_shifts=1,agents={'a':dict(name='a',team='green',kind='grok',folder=str(folder),pane='p',deadline=0,shift=1)}))
            stop=unittest.mock.Mock();stop.is_set.side_effect=[False,True]
            with patch.object(full_run,'op_dir',return_value=op),patch.object(full_run,'pinned'),patch.object(full_run,'stop_client'), \
                 patch.object(full_run,'quota',return_value=({},{})),patch.object(full_run.pane_resume,'HerdrPanes'), \
                 patch.object(full_run.signal,'signal'),patch.object(full_run.threading,'Event',return_value=stop),patch.object(full_run,'alert') as alert:
                full_run.watch('test')
            alert.assert_not_called()
            stop.wait.assert_not_called()
            self.assertEqual(run_state.read(op/'full-run.json')['phase'],'shifts-complete')
            with run_state.lock(op/'full-watch.lock'):pass

    def test_quota_reset_after_deadline_starts_next_shift(self):
        a=dict(name='a',deadline=100,shift=1,held=True,hold_reason='quota')
        s=dict(max_shifts=0,agents={'a':a})
        self.assertEqual(full_run.due_agents(s,200,{}),[])
        self.assertEqual(full_run.due_agents(s,200,{'a':'fresh room'}),['a'])
        self.assertFalse(a['held']);self.assertNotIn('hold_reason',a)
        a.update(held=True,hold_reason='quota');s['max_shifts']=1
        self.assertEqual(full_run.due_agents(s,200,{}),['a'])

    def test_foreign_claim_refuses_before_rcon(self):
        with tempfile.TemporaryDirectory() as temp:
            claim=Path(temp,'claim');claim.write_text('another-owner imac2')
            with patch.object(run_state,'CLAIM',claim),patch.object(run_state,'command') as command, \
                 patch.dict('os.environ',{'POG_CLAIM_OWNER':'eng-mt300','MT_DIR':'/Users/owner/pog-mt21','MT_EXPECT_VERSION':'2.1.24'}):
                with self.assertRaises(RuntimeError):run_state.rcon('game.tick_paused=false')
                command.assert_not_called()

    def test_restore_proves_exact_state_before_camera_join_ticks(self):
        with tempfile.TemporaryDirectory() as temp:
            op=Path(temp);run_state.write(op/'full-env.json',{});run_state.write(op/'full-run.json',{'agents':{}})
            before=dict(tick=123,paused=True,forces={'a':1},profiles={'a':'identity'})
            calls=[]
            def rcon(lua):
                calls.append(('rcon',lua))
                if '"yes"' in lua:return 'yes'
                if 'connected=' in lua:return json.dumps(dict(tick=200,connected=True))
                return ''
            def command(args,**kw):calls.append(('command',[str(x) for x in args]));return 'camera joined'
            with patch.object(restore,'op_dir',return_value=op),patch.object(restore,'pinned'), \
                 patch.object(restore,'change'),patch.object(restore,'indexes'),patch.object(restore,'rcon',side_effect=rcon), \
                 patch.object(restore,'fingerprint',return_value=before),patch.object(restore,'checkpoint',return_value=(op/'save.zip',{})), \
                 patch.object(restore,'command',side_effect=command):
                result=restore.drill('test')
            self.assertTrue(all(result['exact'].values()));self.assertEqual(result['after']['tick'],123)
            self.assertEqual(result['camera']['tick'],200)
            commands=[c[1] for c in calls if c[0]=='command']
            self.assertEqual([c[-1] for c in commands],['stop','stop',str(op/'save.zip'),'start'])
            self.assertEqual(calls[-2],('rcon','game.tick_paused=true'))

    def test_resume_environment_keeps_engine_version(self):
        with tempfile.TemporaryDirectory() as temp,patch.dict('os.environ',{'POG_FACTORIO_VERSION':'2.1.24'}):
            full_run.capture_env(Path(temp))
            self.assertEqual(json.loads(Path(temp,'full-env.json').read_text())['POG_FACTORIO_VERSION'],'2.1.24')

    def test_dead_client_restarts_once_then_backs_off(self):
        with tempfile.TemporaryDirectory() as temp:
            a=dict(name='a',folder=temp,kind='grok',pane='p',started=0,restarts=0)
            panes=unittest.mock.Mock();panes.read.return_value='';panes.status.return_value='done'
            state=dict(agents={'a':a})
            with patch.object(full_run,'live_client',return_value=False),patch.object(full_run,'change') as change,patch.object(full_run,'alert'):
                full_run.watch_agent(Path(temp),state,a,10000,panes,{}, {})
                full_run.watch_agent(Path(temp),state,a,10020,panes,{}, {})
                self.assertEqual(change.call_count,1)
                self.assertEqual(a['restarts'],1)
                a['restarts']=4;a['next_retry']=0
                full_run.watch_agent(Path(temp),state,a,11000,panes,{}, {})
                self.assertTrue(a['held']);self.assertEqual(change.call_count,1)

    def test_unknown_limit_holds_without_restart_or_prompt(self):
        with tempfile.TemporaryDirectory() as temp:
            a=dict(name='a',folder=temp,kind='grok',pane='p',started=0,restarts=0)
            panes=unittest.mock.Mock();panes.read.return_value='Weekly limit reached'
            with patch.object(full_run,'live_client',return_value=True),patch.object(full_run,'change') as change, \
                 patch.object(full_run,'stop_client') as stop,patch.object(full_run,'alert'):
                full_run.watch_agent(Path(temp),dict(agents={'a':a}),a,10000,panes,{}, {})
                stop.assert_called_once();change.assert_not_called();panes.prompt.assert_not_called()
                self.assertEqual(a['hold_reason'],'quota');self.assertTrue(a['held'])

    def test_scoped_nudge_ignores_foreign_rows(self):
        a=dict(name='a',team='green',started=0,folder='unused',tree='unused')
        state={'agents':{'a':a,'b':dict(a,name='b',team='blue')}}
        reader=unittest.mock.Mock()
        reader.op.return_value={'agents':[dict(name='a',standing_s=9999,lanes=[]),dict(name='b',standing_s=9999,lanes=[])]}
        with patch.object(full_run,'Reader',return_value=reader),patch.object(full_run,'event'):
            full_run.nudge(Path('/unused'),state,10000)
        tells=[c for c in reader.op.call_args_list if c.args[0]=='tell']
        self.assertEqual(len(tells),2)
        for call in tells:self.assertEqual(call.kwargs['team'],state['agents'][call.args[1]['to']]['team'])
        self.assertNotIn('other team',full_run.NUDGE)

    def test_shift_preserves_unselected_and_has_no_world_teardown(self):
        with tempfile.TemporaryDirectory() as temp:
            op=Path(temp);a=dict(name='a',team='green',shift=1,restarts=0,pane='old',folder=str(op/'g'))
            b=dict(a,name='b',team='blue',folder=str(op/'b'))
            state=dict(serial=0,agents={'a':a,'b':b});calls=[]
            with patch.object(full_run,'stop_client',side_effect=lambda a:calls.append(('stop',a['name']))), \
                 patch.object(full_run,'snapshot',return_value=op/'history'), \
                 patch.object(full_run,'start_client',side_effect=lambda op,a,c:calls.append(('start',a['name'],str(c)))), \
                 patch.object(full_run,'say'),patch.object(full_run,'indexes'),patch.object(full_run,'event'),patch.object(full_run,'set_deadline'):
                full_run.change(op,state,['a'],90)
            self.assertEqual([r[:2] for r in calls],[('stop','a'),('start','a')])
            self.assertEqual(b['pane'],'old');self.assertEqual(b['shift'],1)
            self.assertEqual(a['shift'],2)
            self.assertFalse(a['changing'])

    def test_unknown_quota_never_creates_fabricated_reset(self):
        now=10000
        with tempfile.TemporaryDirectory() as temp:
            team=Path(temp)/'team.tsv';team.write_text('a\tagy\tagy\tgemini-3.8-flash-high\n')
            profile=dict(command='agy',available=True,windows=[dict(label='Gemini · Weekly',percent=100,resets_at=20000)])
            hits,rooms=full_run.quota(dict(generated_at=now-901,profiles=[profile]),team,now)
            self.assertEqual((hits,rooms),({},{}))
            hits,rooms=full_run.quota(dict(generated_at=now,profiles=[profile]),team,now)
            self.assertEqual(hits['a']['reset'],20000)
            profile['observed_at']=now-901
            self.assertEqual(full_run.quota(dict(generated_at=now,profiles=[profile]),team,now),({},{}))
            profile['windows'][0]['percent']=1
            self.assertEqual(full_run.quota(dict(generated_at=now,profiles=[profile]),team,now),({},{}))
            profile['observed_at']=now
            profile['stale']=True
            self.assertEqual(full_run.quota(dict(generated_at=now,profiles=[profile]),team,now),({},{}))

    def test_public_default_rejects_public_without_operator_flag(self):
        api=unittest.mock.Mock();api.call.return_value={'items':[dict(status=dict(privacyStatus='public'),contentDetails=dict(boundStreamId='s'))]}
        receipt=dict(id='v',stream_id='s')
        with self.assertRaises(AssertionError):public_session.broadcast(api,receipt)
        receipt['session_privacy']='public'
        self.assertEqual(public_session.broadcast(api,receipt)['status']['privacyStatus'],'public')

    def test_completed_broadcast_refused_with_one_line(self):
        # (pubck, note-mt309-z26) B on the broadcast C had completed: needs-review with an empty error and alert
        import os
        line='broadcast v is complete on YouTube and cannot go live again: create a new broadcast (command A)'
        row=lambda status:{'items':[dict(status=dict(privacyStatus='unlisted',lifeCycleStatus=status),contentDetails=dict(boundStreamId='s'))]}
        receipt=dict(id='v',stream_id='s')
        self.assertIsNone(public_session.go_live_refusal(row('ready')['items'][0],receipt))
        self.assertEqual(public_session.go_live_refusal(row('complete')['items'][0],receipt),line)
        api=unittest.mock.Mock();api.call.return_value=row('complete')
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);op=root/'runs'/'ck'/'op';op.mkdir(parents=True);wake=root/'wake.jsonl'
            (op/'broadcast.json').write_text(json.dumps(dict(id='v',stream_id='s',bound=True,request=dict(status=dict(privacyStatus='unlisted')))))
            (op/'public-stream.json').write_text(json.dumps(dict(phase='ready',run='ck',root=str(root),overlay='http://127.0.0.1:8790/')))
            (op/'streams.txt').write_text('green x\n');(op/'teams.tsv').write_text('green\tneon\n')
            env=dict(os.environ,POG_OPERATOR_WAKE=str(wake),MT_DIR='/Users/owner/pog-mt21',MT_EXPECT_VERSION='2.1.24')
            obs=unittest.mock.Mock(side_effect=AssertionError('OBS touched'))
            # the start command: refused before the supervisor starts
            with patch.dict(os.environ,env),patch.object(public_session,'ROOT',root),patch.object(public_session,'LiveAPI',return_value=api),\
                 patch.object(public_session,'OBS',obs),patch.object(public_session.subprocess,'Popen',side_effect=AssertionError('supervisor started')),\
                 patch.object(sys,'argv',['public_session','start','ck','--run-mode','full','--execute']):
                with self.assertRaises(SystemExit) as stop:public_session.main()
            self.assertEqual(str(stop.exception),line)
            alerts=[json.loads(l) for l in (op/'alerts.jsonl').read_text().splitlines()]
            self.assertEqual([(a['event'],a['detail']) for a in alerts],[('broadcast-cannot-go-live',line)])
            self.assertIn(line,wake.read_text())
            # the supervisor: the same line, before OBS, in the state and the alert
            with patch.dict(os.environ,env),patch.object(public_session,'ROOT',root),patch.object(public_session,'LiveAPI',return_value=api),\
                 patch.object(public_session,'OBS',obs),patch.object(public_session,'pinned'),patch.object(public_session.fcntl,'flock'),\
                 patch.object(public_session,'site_state',return_value={}),patch('builtins.print'):
                public_session.supervise('ck',40,'full')
            obs.assert_not_called()
            state=json.loads((op/'public-session.json').read_text())
            self.assertEqual((state['phase'],state['errors']),('needs-review',[line]))
            alerts=[json.loads(l) for l in (op/'alerts.jsonl').read_text().splitlines()]
            self.assertEqual((alerts[-1]['event'],alerts[-1]['detail']),('broadcast-failed-world-retained',line))

    def test_stops_handle_a_dead_supervisor(self):
        # (note-mt309-z27) after a chonk crash in a session both supervisors and their tunnel are gone: the two stops
        # complete the broadcast, stop OBS streaming and recording, restore OBS, stop the camera and archive
        import contextlib,os,public_stream
        class FakeOBS:
            def __init__(self,streaming=True,recording=True):
                self.s={'stream':streaming,'record':recording,'scene':'mt-stream'};self.calls=[]
            def call(self,name,data=None):
                self.calls.append((name,data))
                if name=='GetStreamStatus':return {'outputActive':self.s['stream']}
                if name=='GetRecordStatus':return {'outputActive':self.s['record']}
                if name=='GetCurrentProgramScene':return {'currentProgramSceneName':self.s['scene']}
                if name=='StopStream':self.s['stream']=False
                if name=='StopRecord':self.s['record']=False;return {'outputPath':'D:/x.mkv'}
                if name=='SetCurrentProgramScene':self.s['scene']=data['sceneName']
                return {}
        status={'v':'live'}
        def youtube(method,url,*a,**k):
            if method=='POST':status['v']='complete';return {}
            if 'liveStreams' in url:return {'items':[{'status':{'streamStatus':'active'}}]}
            return {'items':[dict(status=dict(privacyStatus='unlisted',lifeCycleStatus=status['v']),contentDetails=dict(boundStreamId='s'))]}
        api=unittest.mock.Mock();api.call.side_effect=youtube
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);op=root/'runs'/'ck'/'op';op.mkdir(parents=True)
            (op/'broadcast.json').write_text(json.dumps(dict(id='v',stream_id='s',bound=True)))
            (op/'public-session.json').write_text(json.dumps(dict(pid=999999,run='ck',video='v',phase='live',privacy='unlisted',publisher_pid=None)))
            (op/'public-stream.json').write_text(json.dumps(dict(pid=999999,run='ck',root=str(root),phase='ready',record_started=True,
                previous_scene='stream',previous_record_directory='D:/pog/recordings',record_directory='D:/pog/mt-stream21/recordings/ck',
                previous_split_settings={'RecSplitFileTime':'15'},tunnel_pid=None,relay_pid=None,archivist_pid=None,memory_pid=None)))
            obs=FakeOBS()
            link=contextlib.contextmanager(lambda:(yield obs))
            ran=[]
            with patch.object(public_session,'ROOT',root),patch.object(public_session,'LiveAPI',return_value=api),\
                 patch.object(public_session,'owned_pid',return_value=False),patch.object(public_stream,'obs_link',link),patch.object(public_session,'site_state',return_value={'mode':'team-tests','stream':{'youtube_video_id':'v'}}),\
                 patch.object(public_session.subprocess,'run',side_effect=lambda cmd,**k:ran.append(cmd)),patch('builtins.print'):
                with patch.object(sys,'argv',['public_session','stop','ck']),self.assertRaises(SystemExit) as refused:public_session.main()
                self.assertIn('--keep-world',str(refused.exception))
                with patch.object(sys,'argv',['public_session','stop','ck','--keep-world']):public_session.main()
            state=json.loads((op/'public-session.json').read_text())
            self.assertEqual((state['phase'],state['errors'],state['lifecycle']),('stopped',[],'complete'))
            self.assertIn(('StopStream',None),obs.calls);self.assertFalse(obs.s['stream'])
            self.assertTrue(any('--team-tests-off' in c for c in ran))
            self.assertTrue(json.loads((op/'stream-hold.json').read_text())['keep_world'])
            # the stream stop: refused while OBS streams, then the staging's own cleanup
            camera,archive=unittest.mock.Mock(),unittest.mock.Mock()
            # (cp27b) the pogwin watchdog: its status (here: it fired after chonk's silence) is kept, then it stops
            watchdog=unittest.mock.Mock(return_value=unittest.mock.Mock(stdout='{"task":"Ready","heartbeat_age":1000,"fired":true}'))
            def stream_stop(o):
                with patch.object(public_stream,'ROOT',root),patch.object(public_stream,'LOCK',root/'lock'),patch.object(public_stream,'pinned'),\
                     patch.object(public_stream,'obs_link',contextlib.contextmanager(lambda:(yield o))),\
                     patch.object(public_stream,'remote_camera',camera),patch.object(public_stream,'remote_watchdog',watchdog),\
                     patch('stream_recordings.archive',archive),patch.object(sys,'argv',['public_stream','stop','ck']),patch('builtins.print'):
                    public_stream.main()
            with self.assertRaises(SystemExit) as live:stream_stop(FakeOBS(streaming=True))
            self.assertIn('public_session.py stop ck --keep-world',str(live.exception))
            stream_stop(obs)
            final=json.loads((op/'public-stream.json').read_text())
            self.assertEqual(final['phase'],'stopped');self.assertIn('recovered',final)
            self.assertFalse([k for k in final if k.startswith('cleanup_')])
            self.assertFalse(obs.s['record']);self.assertEqual(obs.s['scene'],'stream')
            self.assertIn(('SetRecordDirectory',{'recordDirectory':'D:/pog/recordings'}),obs.calls)
            camera.assert_called_once_with('stop');archive.assert_called_once_with(op,'ck')
            self.assertEqual([c.args for c in watchdog.call_args_list],[('status',),('stop',)])
            self.assertTrue(final['recovered']['watchdog']['fired'])
            # a stopped staging is left alone
            camera.reset_mock();stream_stop(obs);camera.assert_not_called()
        # leftovers are stopped by pid only when the command line still matches
        with patch.object(public_stream.subprocess,'run',return_value=unittest.mock.Mock(stdout='/usr/bin/python3 stream_recordings.py /runs/ck/op\n')):
            self.assertTrue(public_stream.process_is(1234,'stream_recordings.py','/runs/ck/op'))
            self.assertFalse(public_stream.process_is(1234,'stream_memory.py'))
            self.assertFalse(public_stream.process_is(None,'x'))

    def test_watchdog_heartbeat_and_silence(self):
        # (cp27b, note-mt309-z29) the heartbeat and watchdog calls never wait on stdin; the heartbeat carries no
        # clock (the watchdog reads the file time on pogwin); a failed install or failed heartbeats alert and never
        # stop the stream; the silence is 15 min unless set, within bounds
        import base64,os,threading,public_stream
        with patch.dict(os.environ,{},clear=False):
            os.environ.pop('POG_MT_SILENCE',None);self.assertEqual(public_stream.silence(),900)
        for bad in ('30','90000'):
            with patch.dict(os.environ,{'POG_MT_SILENCE':bad}),self.assertRaises(ValueError):public_stream.silence()
        calls=[]
        def run(cmd,**k):calls.append((cmd,k));return unittest.mock.Mock(stdout='watchdog running, silence 180 s')
        with patch.dict(os.environ,{'POG_MT_SILENCE':'180','MT_EXPECT_VERSION':'2.1.24'}),patch.object(public_stream.subprocess,'run',run):
            public_stream.remote_watchdog('start');public_stream.heartbeat()
        for cmd,k in calls:
            self.assertEqual(cmd[:2],['ssh','-n']);self.assertIn('BatchMode=yes',cmd);self.assertIn('ConnectTimeout=10',cmd)
            self.assertIn('-NonInteractive',cmd[-1]);self.assertEqual(k['stdin'],public_stream.subprocess.DEVNULL)
            self.assertLessEqual(k['timeout'],90);self.assertTrue(k['check'])
            self.assertEqual(len(cmd[-1].splitlines()),1)
        script=[base64.b64decode(c[-1].split()[-1]).decode('utf-16le') for c,_ in calls]
        self.assertIn("stream-watchdog.ps1' -Action start -SilenceSec 180 -Version 2.1.24",script[0])
        self.assertIn("chonk-heartbeat.txt' -Value chonk",script[1]);self.assertNotIn('UnixTime',script[1])
        # a failed install: one alert, the receipt says so, nothing raised
        alerts=[]
        with tempfile.TemporaryDirectory() as d,patch.object(public_stream,'alert',lambda op,ev,det:alerts.append((ev,det))),\
             patch.object(public_stream,'remote_watchdog',side_effect=RuntimeError('task did not start')),patch('builtins.print'):
            receipt={};self.assertFalse(public_stream.start_watchdog(Path(d),receipt))
        self.assertEqual((receipt['watchdog'],alerts[0][0]),('failed','stream-watchdog-failed'))
        self.assertIn('goes on without it',alerts[0][1])
        # heartbeats: heartbeat-failed once at the third miss in a row, a success resets the count
        alerts.clear();results=iter([1,0,0,1,0,0,0,0,0])
        stop=threading.Event();n={'i':0}
        def beat():
            n['i']+=1
            if n['i']>=9:stop.set()
            if not next(results):raise RuntimeError('ssh timed out')
        with patch.object(public_stream,'alert',lambda op,ev,det:alerts.append((ev,det))),patch('builtins.print'):
            public_stream.heartbeat_loop(Path('/x'),stop,beat=beat,every=0)
        self.assertEqual([e for e,_ in alerts],['heartbeat-failed'])
        # the script: staged; trigger-free and one at a time; stops only OBS's outputs; never logs OBS's password
        self.assertIn('stream-watchdog.ps1',open(public_stream.__file__).read().split('def stage')[1].split('def ')[0])
        ps=(Path(public_stream.__file__).parent/'stream-watchdog.ps1').read_text()
        for word in ('StopStream','StopRecord','[ValidateRange(60, 86400)][int]$SilenceSec = 900','LastWriteTimeUtc',
                     '-MultipleInstances IgnoreNew','Remove-Watchdog      # one instance at a time'):
            self.assertIn(word,ps)
        for word in ('New-ScheduledTaskTrigger','-Trigger','AtLogOn','AtStartup','Restart-Computer','obs-restart','liveBroadcasts'):
            self.assertNotIn(word,ps)
        self.assertEqual([l for l in ps.splitlines() if 'Stop-Process' in l and '-Id $_.ProcessId' not in l],[])
        self.assertEqual([l for l in ps.splitlines() if 'server_password' in l and ('Log' in l or 'Write-Output' in l)],[])

    def test_launch_bounds(self):
        with patch.object(sys,'argv',['launch','test','91']),self.assertRaises(AssertionError):launch.main()
        with patch.object(sys,'argv',['public_session','start','test','--minutes','91']),self.assertRaises(AssertionError):public_session.main()
        with patch.object(sys,'argv',['public_session','start','test','--minutes','91','--run-mode','full']),patch('builtins.print') as output:
            public_session.main()
            self.assertIn('until explicit stop',output.call_args.args[0])

class FullRunCodexClaude(unittest.TestCase):
    """(note-mt309-x) full runs for the Codex and Claude arms."""
    def roster(self,temp,rows):
        op=Path(temp)/'runs'/'fr1'/'op';op.mkdir(parents=True);ws={}
        for team in {r[0] for r in rows}:
            tree=Path(temp)/f'play-{team}';(tree/'runs'/'fr1').mkdir(parents=True);ws[team]=dict(tree=str(tree),dir=str(tree/'runs'/'fr1'))
        run_state.write(op/'workspaces.json',ws)
        (op/'teams.tsv').write_text(''.join('\t'.join(r)+'\n' for r in rows))
        return op

    def test_members_admit_codex_and_claude_never_gray_swan(self):
        ok=[('green','neon','agy','-','gemini-4-neon-medium','-','Neon','agy'),('yellow','astra','codex','codex','gpt-6.2-astra','low','Astra','Codex'),
            ('blue','opus','claude','claude','opus','high','Opus','Claude Code')]
        with tempfile.TemporaryDirectory() as temp:
            m=full_run.members(self.roster(temp,ok))
            self.assertEqual({n:a['kind'] for n,a in m.items()},{'neon':'agy','astra':'codex','opus':'claude'})
        for bad in [('blue','opus','claude','claude-b','opus','high','O','C'),('yellow','astra','codex','codex-b','gpt','low','A','C'),
                    ('yellow','astra','codex','claude','gpt','low','A','C'),('blue','x','claude','gsopenrouter','opus','high','O','C')]:
            with tempfile.TemporaryDirectory() as temp,self.assertRaises(AssertionError):
                full_run.members(self.roster(temp,[bad]))

    def test_start_mt_full_run_route_check_matches(self):
        import re,subprocess
        sh=(Path(__file__).resolve().parent/'start-mt.sh').read_text()
        code=re.search(r"python3 - \"\$teams_file\" <<'PY'\n(.*?)\nPY",sh,re.S).group(1)
        with tempfile.TemporaryDirectory() as temp:
            t=Path(temp)/'teams.tsv'
            for row,good in ((['astra','codex','codex'],True),(['opus','claude','claude'],True),(['neon','agy','-'],True),
                             (['opus','claude','claude-b'],False),(['astra','codex','codex-b'],False)):
                t.write_text('green\t'+'\t'.join(row)+'\tm\te\tl\th\n')
                r=subprocess.run([sys.executable,'-',str(t)],input=code,capture_output=True,text=True)
                self.assertEqual(r.returncode==0,good,(row,r.stderr[-200:]))

    def test_twenty_second_nudge_and_gap(self):
        with tempfile.TemporaryDirectory() as temp:
            op=Path(temp);a=dict(name='opus',folder=temp,kind='claude',pane='p',started=100,restarts=0,nudge_s=20)
            panes=unittest.mock.Mock();panes.read.return_value='> ';panes.status.return_value='idle';panes.prompt.return_value=('agent prompt',True,'')
            with patch.object(full_run,'live_client',return_value=True),patch.object(full_run,'change'),patch.object(full_run,'alert'):
                for now in (120,129,131,150,162):
                    full_run.watch_agent(op,dict(agents={'opus':a}),a,now,panes,{},{})
            # first prompt at 131 (30 s after the start), the next 30 s later at 162; none at 120, 129 or 150
            self.assertEqual(panes.prompt.call_count,2)
            self.assertEqual(full_run.NUDGE_S,20)

    def test_codex_rollouts_archived_per_shift_unless_another_codex_is_live(self):
        with tempfile.TemporaryDirectory() as temp:
            home=Path(temp)/'home';(home/'sessions'/'2026').mkdir(parents=True);(home/'sessions'/'2026'/'rollout-1.jsonl').write_text('{}')
            op=Path(temp)/'op';op.mkdir()
            a=dict(name='astra',kind='codex');b=dict(name='sol',kind='codex');c=dict(name='opus',kind='claude')
            with patch.dict('os.environ',{'POG_CODEX_HOME':str(home)}),patch.object(full_run,'event'),patch.object(full_run,'alert') as alert:
                with patch.object(full_run,'live_client',side_effect=lambda x:x is b):
                    self.assertIsNone(full_run.archive_codex(op,dict(agents={'astra':a,'sol':b}),a,3))
                    alert.assert_called_once()
                with patch.object(full_run,'live_client',return_value=False):
                    self.assertIsNone(full_run.archive_codex(op,dict(agents={'opus':c}),c,3))
                    out=full_run.archive_codex(op,dict(agents={'astra':a,'opus':c}),a,3)
            self.assertEqual(out['moved'],['2026'])
            self.assertTrue((op/'codex-sessions'/'serial-3'/'2026'/'rollout-1.jsonl').exists())
            self.assertFalse((home/'sessions'/'2026').exists())

    def test_one_codex_archive_per_change(self):
        # (cp27c, operator z30) a whole-session start stops, archives and starts the seats in turn: the first Codex
        # seat's archive moves the shared home, the second finds the first restarted and skips without an alert
        with tempfile.TemporaryDirectory() as temp:
            home=Path(temp)/'home';(home/'sessions'/'2026').mkdir(parents=True);(home/'sessions'/'2026'/'r.jsonl').write_text('{}')
            op=Path(temp)/'op';op.mkdir()
            a=dict(name='astra',kind='codex');b=dict(name='astra2',kind='codex')
            state=dict(agents={'astra':a,'astra2':b})
            events=[]
            with patch.dict('os.environ',{'POG_CODEX_HOME':str(home)}),patch.object(full_run,'event',lambda op,k,**kw:events.append(k)),\
                 patch.object(full_run,'alert') as alert:
                with patch.object(full_run,'live_client',return_value=False):
                    self.assertEqual(full_run.archive_codex(op,state,a,7)['moved'],['2026'])
                with patch.object(full_run,'live_client',side_effect=lambda x:x is a):   # astra restarted
                    self.assertIsNone(full_run.archive_codex(op,state,b,7))
                alert.assert_not_called()
                self.assertEqual(events,['codex-archive','codex-archive-once'])
                # a later change archives again; a live Codex client outside it still alerts
                with patch.object(full_run,'live_client',side_effect=lambda x:x is a):
                    self.assertIsNone(full_run.archive_codex(op,state,b,8))
                alert.assert_called_once()

    def test_change_archives_a_codex_client_after_it_stops(self):
        with tempfile.TemporaryDirectory() as temp:
            op=Path(temp);a=dict(name='astra',team='yellow',kind='codex',shift=1,restarts=0,pane='old',folder=str(op/'y'))
            state=dict(serial=0,agents={'astra':a});calls=[]
            with patch.object(full_run,'stop_client',side_effect=lambda a:calls.append('stop')), \
                 patch.object(full_run,'archive_codex',side_effect=lambda op,st,a,n:calls.append(('archive',n))), \
                 patch.object(full_run,'snapshot',return_value=op/'history'), \
                 patch.object(full_run,'start_client',side_effect=lambda op,a,c:calls.append('start')), \
                 patch.object(full_run,'say'),patch.object(full_run,'indexes'),patch.object(full_run,'event'),patch.object(full_run,'set_deadline'):
                full_run.change(op,state,['astra'],90)
            self.assertEqual(calls,['stop',('archive',1),'start'])

    def test_codex_restart_refused_without_isolation(self):
        with tempfile.TemporaryDirectory() as temp:
            op=Path(temp);run_state.write(op/'full-env.json',{'POG_ISOLATED':'0'})
            a=dict(name='astra',kind='codex',route='codex',deadline=10**10,folder=temp,tree=temp)
            with self.assertRaises(RuntimeError):full_run.start_client(op,a,op)
            run_state.write(op/'full-env.json',{'POG_ISOLATED':'1'})
            with self.assertRaises(RuntimeError):full_run.start_client(op,dict(a,kind='claude',route='claude-b'),op)

    def test_daily_window_decides_from_the_clock_and_state(self):
        # (note-mt309-z20) one session a day 10:00-14:00 PST for every seat; a stop waits for room in a later window
        import daily_run
        from zoneinfo import ZoneInfo
        tz=ZoneInfo('America/Los_Angeles');at=lambda h,m=0,d=7:__import__('datetime').datetime(2026,12,d,h,m,tzinfo=tz).timestamp()
        st=lambda phase:{'phase':phase,'agents':{'g1':{},'g2':{}}}
        room={'g1':'ok','g2':'ok'}
        D=lambda s,d,now,hits={},rooms=room:daily_run.decide(s,d,now,'10:00-14:00',tz,hits,rooms)
        self.assertEqual(D(st('running'),{},at(11)),('adopt',180))
        self.assertEqual(D(st('running'),{'days':{'2026-12-07':{}}},at(11)),('watch',))
        self.assertEqual(D(st('running'),{},at(14,1)),('end',))
        self.assertEqual(D(st('running'),{},at(9,40))[0],'idle')         # a paused launch before the window: left alone
        self.assertEqual(D(st('running'),{'hold_before_window':True},at(9,40)),('hold',))   # (z23) resume_run --hold
        self.assertEqual(D(st('running'),{'hold_before_window':True},at(11)),('adopt',180))  # opened before the hold ran
        self.assertEqual(D(st('held-for-window'),{'hold_before_window':True,'paused':True},at(9,50))[0],'idle')
        self.assertEqual(D(st('held-for-window'),{'hold_before_window':True,'paused':True},at(10)),('start',240))
        self.assertEqual(D(st('running'),{'days':{'2026-12-07':{}}},at(16)),('end',))
        self.assertEqual(D(st('shifts-complete'),{},at(14,1)),('pause',))
        self.assertEqual(D(st('shifts-complete'),{'paused':True},at(9,59))[0],'idle')
        self.assertEqual(D(st('shifts-complete'),{'paused':True},at(10)),('start',240))
        self.assertEqual(D(st('shifts-complete'),{'paused':True},at(13,0)),('start',60))
        self.assertEqual(D(st('shifts-complete'),{'paused':True},at(13,40))[0],'idle')       # under 30 min left
        self.assertEqual(D(st('session-stopped'),{'paused':True,'days':{'2026-12-07':{'end_why':'a seat reached its stop'}}},at(12))[0],'idle')
        w=D(st('session-stopped'),{'paused':True,'days':{'2026-12-07':{}}},at(10,d=8),hits={'g2':{}},rooms={'g1':'ok'})
        self.assertEqual(w[0],'wait');self.assertIn('g2',w[1])
        self.assertEqual(D(st('session-stopped'),{'paused':True,'days':{'2026-12-07':{}}},at(10,d=8)),('start',240))
        self.assertEqual(D(st('stopped'),{},at(11))[0],'idle')

    def test_daily_step_starts_ends_and_pauses(self):
        import daily_run
        from zoneinfo import ZoneInfo
        tz=ZoneInfo('America/Los_Angeles');at=lambda h,m=0:__import__('datetime').datetime(2026,12,7,h,m,tzinfo=tz).timestamp()
        calls=[]
        with tempfile.TemporaryDirectory() as d:
            op=Path(d)
            run_state.write(op/'full-run.json',{'phase':'shifts-complete','max_shifts':1,'agents':{'g1':{'name':'g1','shift':1,'folder':d},'g2':{'name':'g2','shift':1,'folder':d}}})
            run_state.write(op/'daily.json',{'paused':True})
            def change(op_,state,names,minutes,reason):
                calls.append(('change',tuple(names),minutes))
                for n in names:state['agents'][n]['shift']+=1
            with patch.object(daily_run,'op_dir',lambda r:op),patch.object(daily_run,'pinned',lambda:None),\
                 patch.object(daily_run,'rooms_for',lambda s,n:({}, {'g1':1,'g2':1})),patch.object(full_run,'change',change),\
                 patch.object(full_run,'indexes',lambda *x:None),patch.object(full_run,'pause_world',lambda p=True:calls.append(('pause',p))),\
                 patch.object(full_run,'stop_client',lambda a:calls.append(('stop',a['name']))),\
                 patch.object(daily_run,'watcher_alive',lambda r:False),patch.object(daily_run,'start_watcher',lambda o,r:calls.append(('watcher',))),\
                 patch.object(daily_run,'alert',lambda *x:None),patch.object(daily_run,'server_watch',lambda *x:None),patch.object(daily_run,'stall_check',lambda *x:None),\
                 patch.object(daily_run,'cli_versions',lambda:{'claude':'2.1.333'}):
                self.assertEqual(daily_run.step('r','10:00-14:00',tz,True,now=at(10)),('start',240))
                st=run_state.read(op/'full-run.json');self.assertEqual((st['phase'],st['max_shifts'],st['session_rule']),('running',2,True))
                self.assertEqual(calls,[('change',('g1','g2'),240),('watcher',),('pause',False)])
                calls.clear();self.assertEqual(daily_run.step('r','10:00-14:00',tz,True,now=at(14,2)),('end',))
                self.assertEqual(calls,[('stop','g1'),('stop','g2'),('pause',True)])
                self.assertEqual(run_state.read(op/'daily.json')['days']['2026-12-07']['end_why'],'ended at the window')
                self.assertEqual(daily_run.step('r','10:00-14:00',tz,True,now=at(14,3))[0],'idle')
                # (note-mt309-z23) a launched session held until its window, then all six start a fresh shift there
                run_state.write(op/'full-run.json',{'phase':'running','max_shifts':1,'agents':{'g1':{'name':'g1','shift':1,'folder':d},'g2':{'name':'g2','shift':1,'folder':d}}})
                run_state.write(op/'daily.json',{'hold_before_window':True})
                calls.clear();self.assertEqual(daily_run.step('r','10:00-14:00',tz,True,now=at(9,45)),('hold',))
                st=run_state.read(op/'full-run.json');self.assertEqual(st['phase'],'held-for-window')
                self.assertTrue(all(a['held'] and a['completed'] for a in st['agents'].values()))
                self.assertEqual(calls,[('stop','g1'),('stop','g2'),('pause',True)])
                self.assertEqual(daily_run.step('r','10:00-14:00',tz,True,now=at(9,55))[0],'idle')
                calls.clear();self.assertEqual(daily_run.step('r','10:00-14:00',tz,True,now=at(10)),('start',240))
                self.assertEqual(calls,[('change',('g1','g2'),240),('watcher',),('pause',False)])
                st=run_state.read(op/'full-run.json');self.assertEqual(st['phase'],'running')
                self.assertTrue(all('hold_reason' not in a for a in st['agents'].values()))

    def test_daily_end_waits_for_the_watch_lock(self):
        """(cp30a, note-mt309-z56) at 14:00 the watch holds agents.lock while it stops the same seats: the end waits for
        the gap (Dec 13: [Errno 35] and the end a poll later); past STEP_LOCK_S, a clear error and nothing changed."""
        import daily_run, fcntl, threading, time
        from zoneinfo import ZoneInfo
        tz=ZoneInfo('America/Los_Angeles');at=lambda h,m=0:__import__('datetime').datetime(2026,12,7,h,m,tzinfo=tz).timestamp()
        calls=[]
        with tempfile.TemporaryDirectory() as d:
            op=Path(d)
            agents={'g1':{'name':'g1','shift':2,'folder':d},'g2':{'name':'g2','shift':2,'folder':d}}
            ready=threading.Event()
            def busy(seconds):
                with open(op/'agents.lock','a+') as h:
                    fcntl.flock(h,fcntl.LOCK_EX);ready.set();time.sleep(seconds)
            with patch.object(daily_run,'op_dir',lambda r:op),patch.object(daily_run,'pinned',lambda:None),\
                 patch.object(daily_run,'rooms_for',lambda s,n:({}, {'g1':1,'g2':1})),\
                 patch.object(full_run,'indexes',lambda *x:None),patch.object(full_run,'pause_world',lambda p=True:calls.append(('pause',p))),\
                 patch.object(full_run,'stop_client',lambda a:calls.append(('stop',a['name']))),\
                 patch.object(daily_run,'alert',lambda *x:None),patch.object(daily_run,'server_watch',lambda *x:None),\
                 patch.object(daily_run,'stall_check',lambda *x:None):
                run_state.write(op/'full-run.json',{'phase':'running','max_shifts':2,'agents':agents})
                run_state.write(op/'daily.json',{'days':{'2026-12-07':{'start':at(10)}}})
                t=threading.Thread(target=busy,args=(1.5,));t.start();ready.wait(5);t0=time.monotonic()
                self.assertEqual(daily_run.step('r','10:00-14:00',tz,True,now=at(14,0)+8),('end',))
                t.join();self.assertGreater(time.monotonic()-t0,1.0)
                self.assertEqual(calls,[('stop','g1'),('stop','g2'),('pause',True)])
                self.assertEqual(run_state.read(op/'full-run.json')['phase'],'shifts-complete')
                # past the bound: nothing changed, the next step retries
                calls.clear();run_state.write(op/'full-run.json',{'phase':'running','max_shifts':2,'agents':agents})
                ready.clear();t=threading.Thread(target=busy,args=(1.5,));t.start();ready.wait(5)
                with patch.object(daily_run,'STEP_LOCK_S',0.3):
                    with self.assertRaises(RuntimeError) as e:daily_run.step('r','10:00-14:00',tz,True,now=at(14,0)+8)
                t.join()
                self.assertIn('agents.lock stayed busy for 0.3 s',str(e.exception));self.assertEqual(calls,[])
                self.assertEqual(run_state.read(op/'full-run.json')['phase'],'running')

    def test_server_watchdog_restarts_from_the_newest_save(self):
        import daily_run
        runs,alerts,pauses=[],[],[]
        status=['down']
        class R:
            def __init__(s,rc=0):s.returncode=rc;s.stdout='';s.stderr=''
        with tempfile.TemporaryDirectory() as d,patch.object(daily_run,'server_status',lambda:status[0]),\
             patch.object(daily_run,'newest_save',lambda r:['/x/r-auto-03.zip',1000.0]),\
             patch.object(daily_run.subprocess,'run',lambda args,**k:(runs.append(args[1:]),R())[1]),\
             patch.object(daily_run,'alert',lambda op,k,m:alerts.append(k)),patch.object(full_run,'event',lambda *a,**k:None),\
             patch.object(full_run,'pause_world',lambda p=True:pauses.append(p)),patch.object(daily_run,'restart_notice',lambda op,m:['g1']),\
             patch.object(daily_run,'stall_check',lambda op,r,dl,day,before_restart=False:runs.append(['stalls',day,before_restart])):
            daily={}
            self.assertEqual(daily_run.server_watch(Path(d),'r',daily,'shifts-complete','2026-12-07',2000.0),('server','down',1))
            self.assertEqual(runs,[])
            self.assertEqual(daily_run.server_watch(Path(d),'r',daily,'shifts-complete','2026-12-07',2030.0),('server','down','restarted'))
            self.assertEqual(runs,[['start','imac:/x/r-auto-03.zip']]);self.assertEqual(pauses,[True]);self.assertEqual(alerts,['server-restarted'])
            status[0]='hung';runs.clear()
            for i in range(9):daily_run.server_watch(Path(d),'r',daily,'running','2026-12-07',3000.0+i)
            self.assertEqual(runs,[])
            daily_run.server_watch(Path(d),'r',daily,'running','2026-12-07',3100.0)
            # (z23) a running session's stalls are read from the dead server's log before the restart replaces it
            self.assertEqual(runs,[['stalls','2026-12-07',True],['stop'],['start','imac:/x/r-auto-03.zip']]);self.assertEqual(pauses,[True])
            daily['restarts'].append(dict(day='2026-12-07'))
            status[0]='down';runs.clear()
            for i in range(3):r=daily_run.server_watch(Path(d),'r',daily,'running','2026-12-07',4000.0+i)
            self.assertEqual(r,('server','down','no restarts left today'));self.assertEqual(runs,[]);self.assertIn('server-restart-budget',alerts)
            status[0]='up';self.assertIsNone(daily_run.server_watch(Path(d),'r',daily,'running','2026-12-07',5000.0))

    def test_failed_restart_in_a_session_holds_every_seat(self):
        # (cp27d, note-mt309-z30/z31) the throwaway run: no Factorio server; the restart script fails; six stand-in
        # clients (a wrapper and its child, as agent-watch-run.py leaves them) are stopped by the real stop_client
        import daily_run,os,signal,subprocess,time
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);op=root/'op';op.mkdir();folder=root/'team'
            (root/'fail.sh').write_text('#!/bin/sh\necho imac2 unreachable;exit 1\n');os.chmod(root/'fail.sh',0o755)
            wrapper=root/'agent-watch-run.py'
            wrapper.write_text('import json,os,signal,subprocess,sys,time\n'
                'c=subprocess.Popen(["sleep","600"],start_new_session=True)\n'
                'def bye(*a):\n    os.killpg(c.pid,signal.SIGTERM);sys.exit(0)\n'
                'signal.signal(signal.SIGTERM,bye)\n'
                'json.dump(dict(phase="running",pid=os.getpid(),child=c.pid),open(sys.argv[1]+"/.client-state.json","w"))\n'
                'time.sleep(600)\n')
            names=['neon','neon2','astra','astra2','opus','opus2']
            kinds=dict(neon='agy',neon2='agy',astra='codex',astra2='codex',opus='claude',opus2='claude')
            procs={}
            for n in names:
                (folder/n).mkdir(parents=True)
                procs[n]=subprocess.Popen([sys.executable,str(wrapper),str(folder/n)])
            for _ in range(100):
                if all((folder/n/'.client-state.json').exists() for n in names):break
                time.sleep(.05)
            agents={n:dict(name=n,team='t',kind=kinds[n],folder=str(folder),pane=None,deadline=9e9) for n in names}
            run_state.write(op/'full-run.json',dict(phase='running',agents=agents))
            children={n:json.loads((folder/n/'.client-state.json').read_text())['child'] for n in names}
            self.assertTrue(all(full_run.live_client(a) for a in agents.values()))
            alerts,events,lines=[],[],[]
            real_stop=full_run.stop_client
            def stop(a):
                if a['name']=='astra2':raise RuntimeError('pane gone')
                real_stop(a)
            daily={'window':'10:00-14:00'}
            try:
                with patch.object(daily_run,'IMAC_MT',root/'fail.sh'),patch.object(daily_run,'server_status',lambda:'down'),\
                     patch.object(daily_run,'newest_save',lambda r:['/x/r-auto-03.zip',1000.0]),\
                     patch.object(daily_run,'stall_check',lambda *a,**k:None),patch.object(full_run,'stop_client',stop),\
                     patch.object(daily_run,'alert',lambda op,k,m:alerts.append((k,m))),\
                     patch.object(full_run,'event',lambda op,k,**kw:events.append((k,kw))),\
                     patch.object(daily_run,'announce_day',lambda op,dl,day,w,kind,until=None:lines.append((w,kind))):
                    self.assertEqual(daily_run.server_watch(op,'r',daily,'running','2026-12-08',2000.0),('server','down',1))
                    self.assertEqual(daily_run.server_watch(op,'r',daily,'running','2026-12-08',2030.0),('server','down','restart failed'))
                state=run_state.read(op/'full-run.json')
                self.assertEqual(state['phase'],'server-held')
                self.assertTrue(all(a['held'] and a['hold_reason']=='server' and a['completed'] for a in state['agents'].values()))
                for n in names:
                    if n=='astra2':continue
                    self.assertIsNotNone(procs[n].poll(),n)
                    self.assertRaises(ProcessLookupError,os.kill,children[n],0)
                self.assertIsNone(procs['astra2'].poll())   # its stop failed: alerted, still marked held
                self.assertEqual([k for k,_ in alerts],['server-restart-failed','seat-hold-failed','seats-held-server'])
                self.assertIn('astra2: pane gone',alerts[1][1])
                self.assertEqual(daily['days']['2026-12-08']['end_why'],'server failed');self.assertTrue(daily['paused'])
                self.assertEqual(lines,[('10:00-14:00','server')])
                self.assertIn(('session-ended',dict(day='2026-12-08',why='server',seats=sorted(names))),events)
            finally:
                for p in procs.values():
                    if p.poll() is None:p.terminate();p.wait()
                for c in children.values():
                    try:os.killpg(c,signal.SIGKILL)
                    except (ProcessLookupError,PermissionError):pass
        # a restart that failed while the server still answers holds nothing; outside a session nothing is held
        with tempfile.TemporaryDirectory() as d:
            op=Path(d);run_state.write(op/'full-run.json',dict(phase='running',agents={}))
            alerts=[]
            with patch.object(daily_run,'server_status',lambda:'up'),patch.object(daily_run,'alert',lambda op,k,m:alerts.append(k)):
                self.assertEqual(daily_run.hold_for_server(op,{},'2026-12-08',1.0),[])
            self.assertEqual(alerts,['server-restart-failed-but-up'])
            self.assertEqual(run_state.read(op/'full-run.json')['phase'],'running')
        # the site line, exactly, with no team facts
        self.assertEqual(daily_run.LINES['server'].format(start='10:00',end='14:00',when=''),
                         "Today's session stopped early: the game server failed. Play resumes at the next daily session, 10:00-14:00 PST.")

    def test_hold_lock_wait_is_bounded_and_retried(self):
        # (operator 16:21) a watch hung holding agents.lock: the hold waits HOLD_LOCK_S, alerts 'lock busy' once a day,
        # leaves hold_pending, and the next step's retry holds once the lock is free
        import daily_run,fcntl,time
        with tempfile.TemporaryDirectory() as d:
            op=Path(d);run_state.write(op/'full-run.json',dict(phase='running',agents={'g1':{'name':'g1'}}))
            alerts=[];daily={}
            busy=open(op/'agents.lock','a+');fcntl.flock(busy,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with patch.object(daily_run,'HOLD_LOCK_S',0.3),patch.object(daily_run,'server_status',lambda:'down'),\
                 patch.object(daily_run,'alert',lambda op,k,m:alerts.append((k,m))),patch.object(full_run,'stop_client',lambda a:None),\
                 patch.object(full_run,'event',lambda *a,**k:None),patch.object(daily_run,'announce_day',lambda *a,**k:None):
                t0=time.monotonic()
                self.assertEqual(daily_run.hold_for_server(op,daily,'2026-12-08',1.0),[])
                self.assertLess(time.monotonic()-t0,5)
                self.assertEqual(daily['hold_pending'],'2026-12-08')
                self.assertEqual(daily_run.pending_hold(op,daily,2.0),[])          # still busy: no second alert
                self.assertEqual([k for k,_ in alerts],['seat-hold-failed']);self.assertIn('lock busy',alerts[0][1])
                self.assertEqual(run_state.read(op/'full-run.json')['phase'],'running')
                busy.close()
                self.assertEqual(daily_run.pending_hold(op,daily,3.0),['g1'])
                self.assertNotIn('hold_pending',daily)
                self.assertEqual(run_state.read(op/'full-run.json')['phase'],'server-held')
                self.assertIsNone(daily_run.pending_hold(op,daily,4.0))
            # a pending hold whose server reads up again is dropped
            run_state.write(op/'full-run.json',dict(phase='running',agents={}));daily={'hold_pending':'2026-12-08'}
            with patch.object(daily_run,'server_status',lambda:'up'),patch.object(daily_run,'alert',lambda *a:None):
                self.assertEqual(daily_run.pending_hold(op,daily,5.0),[]);self.assertNotIn('hold_pending',daily)
        # step() retries a pending hold before its server watch
        src=Path(daily_run.__file__).read_text().split('def step(')[1]
        self.assertLess(src.index('pending_hold(op, daily, now)'),src.index('server_watch('))

    def test_server_held_day_ends_and_next_day_starts(self):
        # (cp27d) phase server-held through decide(): idle for the rest of that day, a fresh start the next day
        import daily_run
        from zoneinfo import ZoneInfo
        import datetime
        tz=ZoneInfo('America/Los_Angeles')
        at=lambda day,hm:datetime.datetime.fromisoformat(f'{day}T{hm}:00').replace(tzinfo=tz).timestamp()
        state=dict(phase='server-held',agents={'g1':{},'b1':{}})
        daily=dict(paused=True,days={'2026-12-08':dict(start=1,end=2,end_why='server failed')})
        rooms={'g1':1,'b1':1}
        self.assertEqual(daily_run.decide(state,daily,at('2026-12-08','11:30'),'10:00-14:00',tz,{},rooms)[0],'idle')
        self.assertEqual(daily_run.decide(state,daily,at('2026-12-08','15:00'),'10:00-14:00',tz,{},rooms)[0],'idle')
        self.assertEqual(daily_run.decide(state,daily,at('2026-12-09','10:00'),'10:00-14:00',tz,{},rooms),('start',240))

    def test_resume_starts_only_recorded_helpers_that_are_gone(self):
        import resume_run
        with tempfile.TemporaryDirectory() as d:
            op=Path(d)
            rows=[{'cwd':'/r','log':'/r/a.log','argv':['python3','tools/mt/autosave.py','watch','pub1']},
                  {'cwd':'/r','log':'/dev/null','argv':['POG_FORCE=green','tools/score-loop.sh','/r/op/green','120','imac2']},
                  {'cwd':'/r','log':'/r/b.log','argv':['python3','tools/mt/team_views.py','pub1','--every','5']}]
            (op/'helpers.jsonl').write_text('\n'.join(json.dumps(r) for r in rows+[rows[0]])+'\nnot json\n')
            run_state.write(op/'full-run.json',{'phase':'running'})
            ps=['/opt/homebrew/bin/python3 tools/mt/autosave.py watch pub1','/bin/bash tools/score-loop.sh /r/op/green 120 imac2']
            with patch.object(resume_run,'op_dir',lambda r:op),patch.object(resume_run,'running_commands',lambda:ps):
                todo=resume_run.plan('pub1')
            self.assertEqual([t['argv'][1] for t in todo],['tools/mt/team_views.py',str(resume_run.ROOT/'tools/mt/daily_run.py')])
            self.assertEqual(resume_run.command_words(rows[1]['argv'])[0],'tools/score-loop.sh')
            ws=json.dumps({'result':{'workspaces':[{'workspace_id':'w9','label':'player-of-games'},{'workspace_id':'w2','label':'x'}]}})
            run_state.write(op/'full-env.json',{'HERDR_WORKSPACE_ID':'w5'})
            class R:stdout=ws
            with patch.object(resume_run.subprocess,'run',lambda *a,**k:R()):
                self.assertEqual(resume_run.herdr_workspace(op,False)[0],True);self.assertEqual(run_state.read(op/'full-env.json')['HERDR_WORKSPACE_ID'],'w5')
                ok,note=resume_run.herdr_workspace(op,True);self.assertTrue(ok);self.assertIn('w9',note)
                self.assertEqual(run_state.read(op/'full-env.json')['HERDR_WORKSPACE_ID'],'w9')
                self.assertIn('kept',resume_run.herdr_workspace(op,True)[1])
            R.stdout=json.dumps({'result':{'workspaces':[{'workspace_id':'w2','label':'x'}]}});run_state.write(op/'full-env.json',{'HERDR_WORKSPACE_ID':'w5'})
            with patch.object(resume_run.subprocess,'run',lambda *a,**k:R()):self.assertFalse(resume_run.herdr_workspace(op,True)[0])

    def test_cli_versions_pinned_at_the_first_session(self):
        import daily_run
        alerts=[];v=[{'claude':'1','codex':'2'}]
        with patch.object(daily_run,'cli_versions',lambda:v[0]),patch.object(daily_run,'alert',lambda op,k,m:alerts.append(m)):
            daily={};self.assertEqual(daily_run.version_check(None,daily)[1],{});self.assertEqual(daily['pins'],{'claude':'1','codex':'2'})
            v[0]={'claude':'1.1','codex':'2'};self.assertEqual(daily_run.version_check(None,daily)[1],{'claude':['1','1.1']})
            self.assertEqual(alerts,['claude: 1 -> 1.1']);self.assertEqual(daily['pins']['claude'],'1')

    def test_codex_binary_is_a_setting(self):
        # (cp29a, note-mt309-z52) POG_CODEX_BIN names the run's Codex copy: the seat's launch line, the version pin, the
        # smoke test and the hook trust use it; resume_run carries it; unset keeps /opt/homebrew/bin/codex
        import os,daily_run,full_run
        self.assertIn('POG_CODEX_BIN',full_run.ENV_KEYS)
        ran=[]
        class R: stdout='codex-cli 0.177.4\n'
        with patch.object(daily_run.subprocess,'run',lambda cmd,**k:(ran.append(cmd),R())[1]):
            with patch.dict(os.environ,{'POG_CODEX_BIN':'/x/.pog-codex/bin/codex'}):
                self.assertEqual(daily_run.cli_versions()['codex'],'codex-cli 0.177.4')
            with patch.dict(os.environ,{}):
                os.environ.pop('POG_CODEX_BIN',None);daily_run.cli_versions()
        codex_runs=[c for c in ran if c[-1]=='--version' and 'codex' in c[0]]
        self.assertEqual([c[0] for c in codex_runs],['/x/.pog-codex/bin/codex','codex'])
        tools=Path(__file__).resolve().parents[1]
        launch=(tools/'launch-agent.sh').read_text()
        self.assertIn('codex_bin=${POG_CODEX_BIN:-/opt/homebrew/bin/codex}',launch)
        self.assertIn(""""exec '$codex_bin' -C '$dir'""",launch)
        self.assertNotIn('exec /opt/homebrew/bin/codex',launch)
        for f in ('mt/harness_smoke.py','mt/codex_scope_smoke.py','codex_hooks.py','profile-probe.sh','sleepcap/probe.sh'):
            self.assertIn('POG_CODEX_BIN',(tools/f).read_text(),f)

    def test_save_stalls_from_the_server_log(self):
        log=("   4.496 Info MainLoop.cpp:447: Saving map as /x/saves/mt.zip\n   4.525 Info MainLoop.cpp:458: Saving progress: 0.02%\n"
             "   4.553 Info MainLoop.cpp:458: Saving progress: 100.000000%\n 300.100 Info MainLoop.cpp:447: Saving map as /x/data/saves/pubt1-auto-01.zip\n"
             " 300.900 Info MainLoop.cpp:458: Saving progress: 50%\n 301.350 Info MainLoop.cpp:458: Saving progress: 100.000000%\n")
        self.assertEqual(autosave.stalls(log),[['mt.zip',0.057],['pubt1-auto-01.zip',1.25]])
        self.assertEqual(autosave.stalls(log,'pubt1'),[['pubt1-auto-01.zip',1.25]])
        game=("1778.138 Info AppManager.cpp:424: Saving game as /x/data/saves/pubt1-auto-02\n"
              "1778.306 Info AppManagerStates.cpp:2131: Saving finished\n")
        self.assertEqual(autosave.stalls(game,'pubt1'),[['pubt1-auto-02.zip',0.168]])

    def test_liveness_sees_a_dead_agent_behind_a_live_wrapper(self):
        # (pubt1) both Neon seats exited at launch while agy's loop (the wrapper's child) retried every 30 s
        with tempfile.TemporaryDirectory() as d:
            for name in ('neon','astra'):
                (Path(d)/name).mkdir(); run_state.write(Path(d)/name/'.client-state.json',{'phase':'running','pid':100 if name=='neon' else 200})
            neon={'name':'neon','kind':'agy','folder':d,'started':1000.0}; astra={'name':'astra','kind':'codex','folder':d,'started':1000.0}
            healthy=[(101,100,'bash /x/neon/.agy-loop.sh'),(102,101,'bash /x/neon/.agy-loop.sh'),(103,102,'python3 /x/tools/agy-local.py -p go'),
                     (104,103,'/Users/owner/.local/bin/agy --output-format stream-json -p go'),
                     (201,200,'/opt/homebrew/bin/codex -C /x/astra'),(202,201,'/opt/homebrew/Caskroom/codex/0.172.0/bin/codex-code-mode-host')]
            crash=[(101,100,'bash /x/neon/.agy-loop.sh'),(105,101,'sleep 30'),(200,1,'python3 agent-watch-run.py'),(206,200,'bash /x/astra/.codex-watch.sh')]
            quota=[(101,100,'bash /x/neon/.agy-loop.sh'),(106,101,'sleep 3600')]
            self.assertEqual(full_run.inner_state(neon,healthy),'present');self.assertEqual(full_run.inner_state(astra,healthy),'present')
            self.assertEqual(full_run.inner_state(neon,crash),'missing');self.assertEqual(full_run.inner_state(astra,crash),'missing')
            self.assertEqual(full_run.inner_state(neon,quota),'waiting')
            self.assertFalse(full_run.inner_dead(neon,healthy,1100.0))
            self.assertFalse(full_run.inner_dead(neon,crash,1200.0))        # 100 s missing: within the grace
            self.assertTrue(full_run.inner_dead(neon,crash,1281.0))         # 181 s since last seen
            self.assertFalse(full_run.inner_dead(neon,quota,1300.0))       # a quota wait resets it
            self.assertIsNone(full_run.inner_state({'name':'opus','kind':'claude','folder':d},healthy))  # no wrapper: claude_client decides
            # (pubt2) the run's pinned agy copy is the agent too; agy-local.py and the loop script are not
            pinned=[(101,100,'bash /x/neon/.agy-loop.sh'),(103,101,'python3 /x/tools/agy-local.py -p go'),
                    (104,103,'/Users/owner/.pog-agy/bin/agy-1.5.25 --output-format stream-json -p go')]
            self.assertEqual(full_run.inner_state(neon,pinned),'present')
            self.assertEqual(full_run.inner_state(neon,pinned[:2]),'missing')
            for cmd in ('/x/bin/agy-1.5.25','agy-2.0.1 -p x','/x/agy'):self.assertTrue(full_run.INNER['agy'].search(cmd),cmd)
            for cmd in ('python3 /x/tools/agy-local.py -p go','bash /x/neon/.agy-loop.sh','/x/agy-team/home'):
                self.assertFalse(full_run.INNER['agy'].search(cmd),cmd)
            calls=[]
            st={'agents':{'neon':dict(neon,pane='p1',restarts=0,held=False)},'nudge_s':20}
            class P:
                def read(s,p):return ''
                def status(s,p):return 'working'
            with patch.object(full_run,'live_client',lambda a:True),patch.object(full_run,'change',lambda op,s,n,reason=None,**k:calls.append((n,reason))),\
                 patch.object(full_run,'alert',lambda *x:None):
                st['agents']['neon']['inner_seen']=1000.0
                full_run.watch_agent(Path(d),st,st['agents']['neon'],1300.0,P(),{},{},crash)
            self.assertEqual(calls,[(['neon'],'restart')])

    def test_restart_notice_tells_every_seat_the_same_line(self):
        import daily_run, team_views
        sent=[]
        class R:
            def op(self,action,args,team=None):sent.append((action,args['to'],args['text'],team))
        with tempfile.TemporaryDirectory() as d,patch.object(team_views,'Reader',R):
            run_state.write(Path(d)/'full-run.json',{'agents':{'g1':{'name':'g1','team':'green'},'b1':{'name':'b1','team':'blue'}}})
            self.assertEqual(sorted(daily_run.restart_notice(Path(d),5.4)),['b1','g1'])
        self.assertEqual({s[2] for s in sent},{daily_run.RESTART_NOTICE.format(m='5 minutes',last='those last 5 minutes')})
        self.assertIn('in those last 5 minutes did not happen',sent[0][2])
        self.assertEqual({(s[1],s[3]) for s in sent},{('g1','green'),('b1','blue')})
        self.assertNotIn('green',sent[0][2]);self.assertNotIn('blue',sent[0][2])
        sent.clear()
        with tempfile.TemporaryDirectory() as d,patch.object(team_views,'Reader',R):
            run_state.write(Path(d)/'full-run.json',{'agents':{'g1':{'name':'g1','team':'green'}}})
            daily_run.restart_notice(Path(d),0.6)
        self.assertIn('about 1 minute ago',sent[0][2]);self.assertNotIn('minutes',sent[0][2])   # (pubt2) not '1 minutes'
        self.assertIn('in that last minute did not happen',sent[0][2])   # (cp27c) not 'in those last 1 minute'

    def test_stall_check_records_and_alerts_over_a_second(self):
        import daily_run
        alerts=[];rows=[[['pubt1-auto-01.zip',0.32],['pubt1-auto-02.zip',0.43]]]
        with patch.object(daily_run,'save_stalls',lambda r:rows[0]),patch.object(daily_run,'alert',lambda op,k,m:alerts.append(k)):
            daily={};self.assertEqual(daily_run.stall_check(None,'pubt1',daily,'d1'),0.43)
            self.assertEqual((daily['days']['d1']['save_stall_max'],alerts),(0.43,[]))
            rows[0]=[['pubt1-auto-03.zip',1.2]];daily_run.stall_check(None,'pubt1',daily,'d1')
            self.assertEqual((daily['days']['d1']['save_stall_max'],alerts),(1.2,['save-stall-over-1s']))
            # (note-mt309-z23) across a server restart: the earlier server's saves stay in the day's record
            daily={};rows[0]=[['a',0.3],['b',0.5]];daily_run.stall_check(None,'pubt2',daily,'d2',before_restart=True)
            rows[0]=[['c',0.27]];daily_run.stall_check(None,'pubt2',daily,'d2')
            self.assertEqual((daily['days']['d2']['save_stall_max'],daily['days']['d2']['save_stall_saves']),(0.5,3))

    def test_daily_site_lines_once_while_live(self):
        import daily_run
        said=[]
        with tempfile.TemporaryDirectory() as d,patch.object(full_run,'say',lambda op,key,text:said.append((key,text))):
            op=Path(d);daily={}
            self.assertFalse(daily_run.announce_day(op,daily,'d1','10:00-14:00','start'))   # session not live: nothing
            run_state.write(op/'public-session.json',{'phase':'live','privacy':'unlisted'})
            self.assertFalse(daily_run.announce_day(op,daily,'d1','10:00-14:00','start'))  # an unlisted test posts nothing
            run_state.write(op/'public-session.json',{'phase':'live','privacy':'public'})
            self.assertTrue(daily_run.announce_day(op,daily,'d1','10:00-14:00','start'))
            self.assertFalse(daily_run.announce_day(op,daily,'d1','10:00-14:00','start'))  # once a day
            daily_run.announce_day(op,daily,'d1','10:00-14:00','quota',1797184800.0)
        self.assertEqual([k for k,_ in said],['daily-d1-start','daily-d1-quota'])
        self.assertIn('14:00 PST',said[0][1]);self.assertIn('usage limit',said[1][1])
        import announce
        self.assertFalse(any(announce.PRIVATE.search(t) for _,t in said))

    def test_session_rule_stops_every_seat_and_pauses(self):
        calls=[]
        state={'phase':'running','agents':{'g1':{'name':'g1'},'g2':{'name':'g2'}}}
        with tempfile.TemporaryDirectory() as d,patch.object(full_run,'stop_client',lambda a:calls.append(('stop',a['name']))),\
             patch.object(full_run,'pause_world',lambda p=True:calls.append(('pause',p))),patch.object(full_run,'alert',lambda *x:None):
            full_run.session_stop(Path(d),state,{'g2':{'reset':123.0}},100.0)
        self.assertEqual(state['phase'],'session-stopped');self.assertEqual(state['session_stop']['until'],123.0)
        self.assertTrue(all(a['held'] and a['completed'] and a['hold_reason']=='session' for a in state['agents'].values()))
        self.assertEqual(calls,[('stop','g1'),('stop','g2'),('pause',True)])

    def test_quiet_watch_beats_alerts_once_and_resumes_when_clients_are_up(self):
        # (note-mt309-z17) the heartbeat each pass; a quiet pause alerts once; resume only with every unheld client live
        calls,alerts=[],[]
        paused={'tick':900,'why':'controller'}
        state={'agents':{'green':{'team':'green'},'blue':{'team':'blue','held':True}}}
        def op_call(action,args=None):
            calls.append((action,args))
            if action=='mt_heartbeat':return {'paused':paused if calls_paused[0] else None}
            return {'resumed':True}
        calls_paused=[False]
        with tempfile.TemporaryDirectory() as d,patch.object(full_run,'operator_call',op_call),\
             patch.object(full_run,'alert',lambda op,k,m:alerts.append(k)),patch.object(full_run,'live_client',lambda a:live[0]):
            live=[False]
            self.assertIsNone(full_run.quiet_watch(Path(d),state));self.assertEqual(calls,[('mt_heartbeat',None)])
            calls_paused[0]=True
            full_run.quiet_watch(Path(d),state);full_run.quiet_watch(Path(d),state)
            self.assertEqual(alerts,['world-paused-quiet']);self.assertNotIn('mt_quiet',[c[0] for c in calls])
            live[0]=True
            self.assertEqual(full_run.quiet_watch(Path(d),state),{'resumed':True})
            self.assertEqual(calls[-1],('mt_quiet',{'resume':True}));self.assertEqual(alerts,['world-paused-quiet','world-resumed'])

    def test_agy_relaunch_keeps_its_team_home(self):
        # (note-mt309-z16) start-mt.sh gives green's agy seat its signed-in home; a supervisor relaunch must too
        with tempfile.TemporaryDirectory() as temp:
            op=Path(temp);run_state.write(op/'full-env.json',{'POG_ISOLATED':'1','POG_AGY_HOMES':'green=/h/green yellow=/h/yellow'})
            (op/'netgate.tsv').write_text('neon 18102\nastra 18101\n')
            seen={}
            def fake(cmd,env=None,cwd=None,timeout=None):
                if str(cmd[0]).endswith('launch-agent.sh'):seen[cmd[3]]=env.get('POG_AGY_HOME')
                return 'w1:p1 t1\n'
            with patch.object(full_run,'command',side_effect=fake):
                full_run.start_client(op,dict(name='neon',team='green',kind='agy',route='-',model='m',effort='-',label='L',harness='H',
                                              deadline=10**10,folder=temp,tree=temp),op)
                full_run.start_client(op,dict(name='astra',team='yellow',kind='codex',route='codex',model='m',effort='low',label='L',
                                              harness='H',deadline=10**10,folder=temp,tree=temp),op)
            self.assertEqual(seen,{'neon':'/h/green','astra':''})

    def test_restore_fingerprint_reads_the_runs_own_agents(self):
        reader=unittest.mock.Mock();reader.bots.return_value=[];reader.profiles.side_effect=lambda n:{'name':n}
        with patch.object(restore,'rcon',return_value=json.dumps(dict(tick=1,paused=True,forces={}))),patch.object(restore,'Reader',return_value=reader):
            f=restore.fingerprint({'astra':{'team':'yellow'},'opus':{'team':'blue'},'neon':{'team':'green'}})
        self.assertEqual(f['profiles'],{'blue/opus':{'name':'opus'},'green/neon':{'name':'neon'},'yellow/astra':{'name':'astra'}})

    def test_full_mode_has_no_minute_cap_test_mode_keeps_its_caps(self):
        with patch.object(sys,'argv',['launch','fr9','600','--run-mode','full']),patch.object(launch.subprocess,'run') as run:
            launch.main()   # dry run: start-mt.sh with POG_DRY_RUN
            self.assertEqual(run.call_args.kwargs['env']['POG_RUN_MODE'],'full')
        for mins,cap,refused in (('121','120',True),('240','240',False),('241','240',True),('91','90',True)):
            argv=['launch','fr9',mins,'--max-minutes',cap]
            with patch.object(sys,'argv',argv),patch.object(launch.subprocess,'run'):
                if refused:
                    with self.assertRaises(AssertionError):launch.main()
                else:launch.main()

    def test_netgate_config_gives_claude_its_own_port(self):
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]));import full_tools
        with tempfile.TemporaryDirectory() as temp:
            t=Path(temp)/'team.tsv';t.write_text('opus\tclaude\tclaude\topus\nastra\tcodex\tcodex\tgpt\n')
            agents=full_tools.netgate_config([str(t)],str(Path(temp)/'n.json'),str(Path(temp)/'n.tsv'))
        self.assertIn('api.anthropic.com',agents['opus']['allow']);self.assertIn('platform.claude.com',agents['opus']['allow'])
        self.assertNotEqual(agents['opus']['port'],agents['astra']['port'])

class ClaudeClient(unittest.TestCase):
    """(note-mt309-z2) a Claude arm has no .client-state.json: its client is the player Claude in its folder"""
    def test_found_by_process_and_folder(self):
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d)/'opus';folder.mkdir();a=dict(kind='claude',folder=d,name='opus')
            ps=('11 /Users/owner/.local/bin/claude --dangerously-skip-permissions\n'
                '12 /Users/owner/.local/bin/claude --model opus --permission-mode dontAsk --tools Bash\n')
            def cmd(args,**k):
                if args[0]=='ps':return ps
                return 'p12\nfcwd\nn'+(str(folder) if args[3]=='12' else '/elsewhere')+'\n'
            with patch.object(full_run,'command',side_effect=cmd):
                self.assertEqual(full_run.claude_client(folder),12);self.assertTrue(full_run.live_client(a))
            with patch.object(full_run,'command',side_effect=lambda args,**k:ps if args[0]=='ps' else 'n/elsewhere\n'):
                self.assertFalse(full_run.live_client(a))
            # an arm of another kind still needs its wrapper's state file
            with patch.object(full_run,'command',side_effect=cmd):
                self.assertFalse(full_run.live_client(dict(a,kind='codex')))


class Unreachable(unittest.TestCase):
    """(cp28c, note-mt309-z42/z44) Dec 9: the iMac went dark at 12:38; server_status raised TimeoutExpired, so nothing
    counted or held, and the operator's hold needed a retry loop for agents.lock."""

    def test_status_timeout_and_ssh_failure_read_unreachable(self):
        import daily_run, subprocess
        class R:
            def __init__(s,out):s.stdout=out;s.stderr='';s.returncode=0
        def timeout(*a,**k):raise subprocess.TimeoutExpired('imac_mt.sh',180)
        with patch.object(daily_run.subprocess,'run',timeout):self.assertEqual(daily_run.server_status(),'unreachable')
        for out,want in (('unreachable: ssh to imac.local failed','unreachable'),('not running','down'),
                         ('running pid 7: tick 5','up'),('running pid 7: RCON does not answer','hung')):
            with patch.object(daily_run.subprocess,'run',lambda *a,**k:R(out)):self.assertEqual(daily_run.server_status(),want)
        # imac_mt.sh status: ssh's own failure (255) reads unreachable, a missing pid file reads not running
        import os, stat
        with tempfile.TemporaryDirectory() as d:
            for rc,want in ((255,'unreachable'),(1,'not running')):
                fake=Path(d)/'ssh';fake.write_text(f'#!/bin/sh\nexit {rc}\n');fake.chmod(fake.stat().st_mode|stat.S_IEXEC)
                env=dict(os.environ,PATH=d+':'+os.environ['PATH']);env.pop('POG_CLAIM_OWNER',None)
                out=subprocess.run([str(daily_run.IMAC_MT),'status'],capture_output=True,text=True,env=env,timeout=60).stdout
                self.assertTrue(out.startswith(want),out)

    def test_unreachable_in_a_session_holds_then_a_later_restart_pauses(self):
        import daily_run
        reads,alerts,events,lines,stops,runs,pauses,notices=[],[],[],[],[],[],[],[]
        status=['up']
        def sv():reads.append(status[0]);return status[0]
        def no_save(r):raise AssertionError('newest_save needs the iMac')
        class R:
            returncode=0;stdout='';stderr=''
        with tempfile.TemporaryDirectory() as d:
            op=Path(d)
            agents={n:dict(name=n,team='t',deadline=9e9) for n in ('g1','b1')}
            run_state.write(op/'full-run.json',dict(phase='running',agents=agents))
            daily={'window':'10:00-14:00'}
            with patch.object(daily_run,'server_status',sv),patch.object(daily_run,'newest_save',no_save),\
                 patch.object(daily_run.subprocess,'run',lambda args,**k:(runs.append(args[1:]),R())[1]),\
                 patch.object(daily_run,'stall_check',lambda *a,**k:None),patch.object(full_run,'stop_client',lambda a:stops.append(a['name'])),\
                 patch.object(daily_run,'alert',lambda op,k,m:alerts.append((k,str(m)))),\
                 patch.object(full_run,'event',lambda op,k,**kw:events.append(k)),\
                 patch.object(daily_run,'announce_day',lambda op,dl,day,w,kind,until=None:lines.append(kind)),\
                 patch.object(daily_run,'stream_launch',lambda op,r,dl,day,action:lines.append('stream-'+action)),\
                 patch.object(full_run,'pause_world',lambda p=True:pauses.append(p)),\
                 patch.object(daily_run,'restart_notice',lambda op,m:notices.append(m) or ['g1']):
                self.assertIsNone(daily_run.server_watch(op,'r',daily,'running','2026-12-09',1900.0))
                self.assertEqual(daily['server_last_up'],1900.0)
                status[0]='unreachable'
                self.assertEqual(daily_run.server_watch(op,'r',daily,'running','2026-12-09',2000.0),('server','unreachable',1))
                self.assertEqual(daily_run.server_watch(op,'r',daily,'running','2026-12-09',2210.0),('server','unreachable','held'))
                self.assertEqual(runs,[]);self.assertEqual(reads,['up','unreachable','unreachable'])   # not read again by the hold
                state=run_state.read(op/'full-run.json');self.assertEqual(state['phase'],'server-held')
                self.assertTrue(all(a['held'] and a['hold_reason']=='server' and a['completed'] for a in state['agents'].values()))
                self.assertEqual(sorted(stops),['b1','g1']);self.assertEqual(lines,['server','stream-stop'])
                self.assertEqual([k for k,_ in alerts],['seats-held-server']);self.assertIn('the iMac is unreachable: 2 seats held',alerts[0][1])
                self.assertEqual(daily['days']['2026-12-09']['end_why'],'server failed');self.assertTrue(daily['paused'])
                # held now: later unreachable steps change nothing and alert once a day
                for i in range(3):r=daily_run.server_watch(op,'r',daily,'server-held','2026-12-09',2500.0+i)
                self.assertEqual(r,('server','unreachable',5));self.assertEqual([k for k,_ in alerts].count('server-unreachable'),1)
                self.assertEqual(runs,[]);self.assertEqual(pauses,[])
                # the iMac answers, the server is down: restarted from the newest save, the world paused (phase not
                # running), and the notice counts from the save to the outage's start (1900), not to now
                status[0]='down'
                with patch.object(daily_run,'newest_save',lambda r:['/x/r-auto-03.zip',1000.0]):
                    self.assertEqual(daily_run.server_watch(op,'r',daily,'server-held','2026-12-09',9000.0),('server','down','restarted'))
                self.assertEqual(runs,[['start','imac:/x/r-auto-03.zip']]);self.assertEqual(pauses,[True]);self.assertEqual(notices,[15.0])
                # no read-up before the outage (or a save after it): no number
                daily.pop('server_last_up');daily['restarts']=[];runs.clear()
                with patch.object(daily_run,'newest_save',lambda r:['/x/r-auto-03.zip',1000.0]):
                    for i in range(2):daily_run.server_watch(op,'r',daily,'server-held','2026-12-09',9100.0+i)
                self.assertEqual(notices,[15.0,None])

    def test_restart_notice_without_the_outage_start_has_no_number(self):
        import daily_run, team_views
        sent=[]
        class R:
            def op(self,action,args,team=None):sent.append(args['text'])
        with tempfile.TemporaryDirectory() as d,patch.object(team_views,'Reader',R):
            run_state.write(Path(d)/'full-run.json',{'agents':{'g1':{'name':'g1','team':'green'}}})
            self.assertEqual(daily_run.restart_notice(Path(d),None),['g1'])
        self.assertEqual(sent,[daily_run.RESTART_NOTICE_UNKNOWN]);self.assertIn('a save from before the outage',sent[0])
        self.assertFalse(any(c.isdigit() for c in sent[0]))

    def test_unreachable_step_at_the_window_start_starts_nothing(self):
        import daily_run
        from zoneinfo import ZoneInfo
        tz=ZoneInfo('America/Los_Angeles');at=lambda h,m=0:__import__('datetime').datetime(2026,12,10,h,m,tzinfo=tz).timestamp()
        def never(*a,**k):raise AssertionError('no session while the iMac is unreachable')
        with tempfile.TemporaryDirectory() as d:
            op=Path(d)
            run_state.write(op/'full-run.json',{'phase':'shifts-complete','max_shifts':4,'agents':{'g1':{'name':'g1','shift':4,'folder':d,'held':True,'completed':True}}})
            run_state.write(op/'daily.json',{'paused':True,'days':{'2026-12-09':{'end_why':'ended at the window'}}})
            with patch.object(daily_run,'op_dir',lambda r:op),patch.object(daily_run,'pinned',lambda:None),\
                 patch.object(daily_run,'server_status',lambda:'unreachable'),patch.object(daily_run,'rooms_for',lambda s,n:({},{'g1':1})),\
                 patch.object(full_run,'change',never),patch.object(full_run,'pause_world',never),patch.object(daily_run,'newest_save',never),\
                 patch.object(daily_run,'alert',lambda *a:None):
                self.assertEqual(daily_run.step('r','10:00-14:00',tz,True,now=at(10)),('server','unreachable',1))
                self.assertEqual(daily_run.step('r','10:00-14:00',tz,True,now=at(10,0)+30),('server','unreachable',2))
            daily=run_state.read(op/'daily.json');self.assertNotIn('2026-12-10',daily['days'])
            self.assertEqual(run_state.read(op/'full-run.json')['phase'],'shifts-complete')
        # and with no unreachable iMac the same step starts the day (the guard above is the status, not the state)
        self.assertEqual(daily_run.decide({'phase':'shifts-complete','agents':{'g1':{}}},{'paused':True,'days':{}},at(10),'10:00-14:00',tz,{},{'g1':1}),('start',240))

    def test_operator_hold_waits_for_the_lock_and_keeps_deadlines(self):
        import fcntl, threading, time
        calls=[]
        def change(op,state,names,minutes=None,reason='shift',hold=False):calls.append((tuple(names),minutes,reason,hold))
        with tempfile.TemporaryDirectory() as d:
            op=Path(d)
            run_state.write(op/'full-run.json',{'phase':'running','agents':{'g1':{'name':'g1','team':'green','deadline':123.0}}})
            run_state.write(op/'full-env.json',{})
            ready=threading.Event()
            def busy(seconds):
                with open(op/'agents.lock','a+') as h:
                    fcntl.flock(h,fcntl.LOCK_EX);ready.set();time.sleep(seconds)
            with patch.object(full_run,'op_dir',lambda r:op),patch.object(full_run,'pinned',lambda:None),\
                 patch.object(full_run,'change',change),patch.object(full_run,'indexes',lambda *a:None):
                t=threading.Thread(target=busy,args=(2,));t.start();ready.wait(5)
                t0=time.monotonic()
                with patch.object(sys,'argv',['full_run.py','hold','r','--execute']):full_run.main()
                waited=time.monotonic()-t0;t.join()
                self.assertGreater(waited,1.0);self.assertLess(waited,10)
                self.assertEqual(calls,[(('g1',),None,'hold',True)])   # a hold keeps the deadline
                # past the bound: a clear error, nothing changed
                calls.clear();ready.clear()
                t=threading.Thread(target=busy,args=(2,));t.start();ready.wait(5)
                with patch.object(full_run,'OPERATOR_LOCK_S',0.3),patch.object(sys,'argv',['full_run.py','hold','r','--execute']):
                    with self.assertRaises(SystemExit) as e:full_run.main()
                t.join()
                self.assertIn('agents.lock stayed busy for 0.3 s',str(e.exception));self.assertEqual(calls,[])
                # a shift still passes its minutes
                with patch.object(sys,'argv',['full_run.py','shift','r','--minutes','30','--execute']):full_run.main()
                self.assertEqual(calls,[(('g1',),30,'shift',False)])

    def test_nudge_opens_no_reader_when_every_seat_is_held(self):
        a=dict(name='a',team='green',started=0,folder='unused',tree='unused',held=True)
        state={'agents':{'a':a,'b':dict(a,name='b',team='blue',held=False,rest_until=20000)}}
        reader=unittest.mock.Mock(side_effect=AssertionError('no RCON for a held run'))
        with patch.object(full_run,'Reader',reader):full_run.nudge(Path('/unused'),state,10000)
        reader.assert_not_called()
        state['agents']['b']['rest_until']=0
        r=unittest.mock.Mock();r.op.return_value={'agents':[]}
        with patch.object(full_run,'Reader',return_value=r) as made:full_run.nudge(Path('/unused'),state,10000)
        made.assert_called_once();self.assertEqual([c.kwargs['team'] for c in r.op.call_args_list],['blue'])



FAKE_FACTORIO = r"""#!/usr/bin/env python3
import socket, struct, sys
args = sys.argv[1:]
open(sys.argv[0] + '.argv', 'a').write(' '.join(args) + '\n')
port = int(args[args.index('--rcon-bind') + 1].rsplit(':', 1)[1]); pw = args[args.index('--rcon-password') + 1]
srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); srv.bind(('127.0.0.1', port)); srv.listen(4)
def packet(c):
    head = b''
    while len(head) < 4:
        b = c.recv(4 - len(head))
        if not b: return None
        head += b
    n = struct.unpack('<i', head)[0]; body = b''
    while len(body) < n:
        b = c.recv(n - len(body))
        if not b: return None
        body += b
    rid, kind = struct.unpack('<ii', body[:8]); return rid, kind, body[8:-2].decode()
def reply(c, rid, text): d = text.encode(); c.sendall(struct.pack('<iii', len(d) + 10, rid, 2) + d + b'\0\0')
while True:
    c, _ = srv.accept()
    while True:
        got = packet(c)
        if not got: break
        rid, kind, body = got
        if kind == 3: reply(c, rid if body == pw else -1, '')
        elif body == '/quit': reply(c, rid, ''); sys.exit(0)
        else: reply(c, rid, 'tick 5')
    c.close()
"""


class ServerHost(unittest.TestCase):
    """(cp28d, note-mt309-z47) The game server's host is a setting: with no IMAC_* variable every place addresses
    imac.local as before; with the move's environment (IMAC_HOST=127.0.0.1) every place addresses this machine, and
    imac_mt.sh runs its steps here with no ssh."""
    UNSET = ('IMAC_HOST', 'IMAC_RCON_HOST', 'IMAC_PYTHON', 'MT_BIND')

    def env(self, **kv):
        import os
        e = {k: v for k, v in os.environ.items() if k not in self.UNSET}; e.update(kv)
        return patch.dict(os.environ, e, clear=True)

    def places(self, d):
        """What each place addresses: [run_state, bridge, autosave.remote, autosave.server_out, save_stalls, the mods
        scp, imac_cam, mt_map.ssh] (argv seen, or what ran)."""
        import importlib, os, subprocess
        import daily_run, public_stream, udp_bridge, mt_map, imac_cam
        seen = {}
        seen['host_path'] = run_state.host_path('/x/saves/a.zip')
        b = udp_bridge.Bridge(port=0); seen['bridge'] = b.target; b.server_close()
        real_command = autosave.command
        def cmd(argv, **k):
            if argv[0] == 'ssh': seen.setdefault('ssh', []).append(argv); return 'ssh-out\n'
            return real_command(argv, **k)
        with patch.object(autosave, 'command', cmd):
            seen['remote'] = autosave.remote('import sys; print(sys.argv[1])', 'arg').strip()
            seen['server_out'] = autosave.server_out()
        real_run = subprocess.run
        def run(argv, **k):
            if argv[0] == 'ssh':
                seen.setdefault('ssh', []).append(argv)
                class R: returncode = 0; stdout = ''; stderr = ''
                return R()
            return real_run(argv, **k)
        with patch.object(daily_run.subprocess, 'run', run):
            seen['stalls'] = daily_run.save_stalls('pub1')
        scps = []
        with patch.object(public_stream, 'checked', lambda argv, **k: scps.append(argv)), \
             patch.object(public_stream, 'powershell', lambda *a, **k: ['true']):
            public_stream.stage()
        seen['mods_scp'] = [a for a in scps if a[:3] == ['scp', '-q', '-r'] and a[3].endswith('/mods')][0][3]
        seen['imac_cam'] = (importlib.reload(imac_cam).HOST, imac_cam.GAME_PORT)
        with patch.object(mt_map.subprocess, 'run', run):
            mt_map.ssh(imac_cam.HOST, 'true', check=False)
        seen['mt_map_local'] = mt_map.ssh('127.0.0.1', 'echo here').strip()
        return seen

    def test_no_imac_variable_addresses_imac_local_as_today(self):
        with tempfile.TemporaryDirectory() as d, self.env(MT_DIR=d, MT_GAME_PORT='34475'):
            s = self.places(d)
        self.assertEqual(s['host_path'], 'imac.local:/x/saves/a.zip')
        self.assertEqual(s['bridge'], ('imac.local', 34475))
        self.assertEqual(s['remote'], 'ssh-out'); self.assertEqual(s['server_out'], 'ssh-out\n')
        self.assertEqual(s['mods_scp'], f'imac.local:{d}/mods')
        self.assertEqual(s['imac_cam'], ('imac.local', 34475))
        hosts = [a[-2] for a in s['ssh']]   # ssh ... HOST COMMAND
        self.assertEqual(set(hosts), {'imac.local'}); self.assertEqual(len(s['ssh']), 4)   # remote, server_out, stalls, mt_map
        self.assertIn('/usr/local/bin/python3', s['ssh'][0][-1])
        self.assertEqual(s['mt_map_local'], 'here')

    def test_the_moves_environment_addresses_this_machine_without_ssh(self):
        with tempfile.TemporaryDirectory() as d, self.env(MT_DIR=d, MT_GAME_PORT='34475', IMAC_HOST='127.0.0.1',
                                                          IMAC_RCON_HOST='127.0.0.1'):
            Path(d, 'server.out').write_text(' 10.000 Info AppManager.cpp:1: Saving game as /x/pub1-auto-01.zip\n'
                                             ' 10.400 Info AppManagerStates.cpp:2: Saving finished\n')
            s = self.places(d)
        self.assertNotIn('ssh', s)
        self.assertEqual(s['host_path'], '/x/saves/a.zip')
        self.assertEqual(s['bridge'], ('127.0.0.1', 34475))
        self.assertEqual(s['remote'], 'arg')                      # this machine's Python, IMAC_PYTHON unset
        self.assertIn('Saving finished', s['server_out'])
        self.assertEqual(s['stalls'], [['pub1-auto-01.zip', 0.4]])
        self.assertEqual(s['mods_scp'], f'{d}/mods')
        self.assertEqual(s['imac_cam'], ('127.0.0.1', 34475))

    def test_imac_mt_on_this_machine_starts_reads_and_stops_a_fake_app_with_no_ssh(self):
        import os, socket, stat, subprocess, daily_run
        def free():
            with socket.socket() as so: so.bind(('127.0.0.1', 0)); return so.getsockname()[1]
        with tempfile.TemporaryDirectory() as d:
            d = Path(d); app = d/'fake.app'; (app/'Contents/MacOS').mkdir(parents=True); (app/'Contents/data/base').mkdir(parents=True)
            (app/'Contents/data/base/info.json').write_text('{"version": "2.1.24"}')
            fac = app/'Contents/MacOS/factorio'; fac.write_text(FAKE_FACTORIO); fac.chmod(0o755)
            bin_ = d/'bin'; bin_.mkdir()
            (bin_/'ssh').write_text(f'#!/bin/sh\necho "$@" >> {d}/ssh-used\nexit 255\n')
            (bin_/'codesign').write_text('#!/bin/sh\nexit 0\n')
            for f in bin_.iterdir(): f.chmod(f.stat().st_mode | stat.S_IEXEC)
            (d/'mods.tsv').write_text(''); (d/'save.zip').write_bytes(b'PK fake save')
            rport, gport = free(), free()
            env = {k: v for k, v in os.environ.items() if k not in self.UNSET + ('POG_CLAIM_OWNER', 'POG_MT_HUMANS', 'POG_MT_CLIENT_MOD')}
            env.update(PATH=f'{bin_}:{env["PATH"]}', IMAC_HOST='127.0.0.1', MT_DIR=str(d/'mt'), MT_FACTORIO_APP=str(app),
                       MT_EXPECT_VERSION='2.1.24', MT_RCON_PORT=str(rport), MT_GAME_PORT=str(gport),
                       MT_PASSWORD_FILE=str(d/'pw'), MT_MODS_FILE=str(d/'mods.tsv'))
            def mt(*a, **extra):
                r = subprocess.run([str(daily_run.IMAC_MT), *a], capture_output=True, text=True, env=dict(env, **extra), timeout=120)
                return (r.stdout + r.stderr).strip()
            try:
                self.assertEqual(mt('status'), 'not running')
                out = mt('start', str(d/'save.zip')); self.assertIn('up: tick 5', out)
                self.assertTrue((d/'mt/saves/mt.zip').read_bytes() == b'PK fake save')
                self.assertTrue((d/'mt/mods/agent-harness_0.1.0/info.json').exists())
                self.assertRegex(mt('status'), r'^running pid \d+: tick 5')
                self.assertIn('stopped pid', mt('stop')); self.assertEqual(mt('status'), 'not running')
                self.assertIn('up: tick 5', mt('start', str(d/'save.zip'), MT_BIND='127.0.0.1'))
                self.assertIn('stopped pid', mt('stop'))
                runs = Path(str(fac) + '.argv').read_text().splitlines()
                self.assertEqual(len(runs), 2)
                self.assertNotIn('--bind', runs[0]); self.assertIn("--bind 127.0.0.1", runs[1])
                self.assertIn(f'--port {gport}', runs[1])
                self.assertFalse((d/'ssh-used').exists())
            finally:
                pid = (d/'mt/server.pid').read_text().strip() if (d/'mt/server.pid').exists() else ''
                if pid.isdigit():
                    try: os.kill(int(pid), 15)
                    except ProcessLookupError: pass

    def test_resume_run_carries_imac_rcon_host_to_a_helper(self):
        import os, time, full_run, resume_run
        self.assertIn('IMAC_RCON_HOST', full_run.ENV_KEYS)
        with tempfile.TemporaryDirectory() as d:
            op = Path(d)
            with self.env(IMAC_RCON_HOST='127.0.0.1'):
                full_run.capture_env(op)
            self.assertEqual(run_state.read(op/'full-env.json')['IMAC_RCON_HOST'], '127.0.0.1')
            log = op/'helper.log'
            with self.env(), patch.object(resume_run, 'op_dir', lambda run: op):
                resume_run.start('pub1', [dict(cwd=d, log=str(log), argv=[sys.executable, '-c',
                                 'import os; print("rcon host", os.environ.get("IMAC_RCON_HOST"))'])])
            for _ in range(100):
                if 'rcon host' in (log.read_text() if log.exists() else ''): break
                time.sleep(.1)
            self.assertIn('rcon host 127.0.0.1', log.read_text())


if __name__=='__main__':unittest.main()
