"""Offline acceptance of rehearsal planning and measurement boundaries."""
import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent))
import mt_map
import rehearse
import stop_helpers
import map_probe
import rehearsal_stream
import run_state


class Planning(unittest.TestCase):
    def test_stream_restore_refuses_public_before_observing_or_mutating(self):
        with tempfile.TemporaryDirectory() as d:
            op=Path(d)
            run_state.write(op/'public-session.json',dict(run='r307',privacy='public',phase='live'))
            with patch.object(rehearsal_stream,'op_dir',return_value=op),patch('stream_drill.snapshot') as snapshot:
                with self.assertRaisesRegex(AssertionError,'unlisted owned session required'):
                    rehearsal_stream.before_restore('r307')
                snapshot.assert_not_called()

    def test_stream_recovery_requires_continuous_tick_and_output_progress(self):
        after=dict(session=dict(privacy='unlisted'),youtube=dict(privacyStatus='unlisted'),
                   camera=dict(ProcessId=10),staging=dict(tunnel_pid=20),video='v',
                   game=dict(tick=100),output=dict(outputBytes=100))
        with tempfile.TemporaryDirectory() as d,patch.object(rehearsal_stream,'op_dir',return_value=Path(d)), \
             patch('stream_drill.snapshot',return_value=after),patch('stream_drill.healthy',return_value=True), \
             patch.object(rehearsal_stream.time,'time',return_value=0) as clock:
            proof=rehearsal_stream.RecoveryProof('r307',dict(game=dict(tick=1)))
            self.assertFalse(proof())
            clock.return_value=61
            self.assertFalse(proof())  # healthy receipts alone cannot certify frozen output
            clock.return_value=100;after['game']['tick']=200;after['output']['outputBytes']=200
            self.assertFalse(proof())
            clock.return_value=122;after['game']['tick']=300;after['output']['outputBytes']=300
            self.assertTrue(proof())

    def test_timer_fallback_fails_map_acceptance_and_pauses(self):
        teams={n:dict(post=dict(x=i*1300,y=0),iron=0) for i,n in enumerate(['green','yellow'])}
        before=dict(teams=teams,legs=[])
        fallback=dict(teams=teams,legs=[dict(mode='timer',state='in_transit',id=1,**{'from':'green','to':'yellow'})])
        with tempfile.TemporaryDirectory() as d,patch.object(map_probe,'pinned'),patch.object(map_probe,'setup',return_value={}), \
             patch.object(map_probe,'native_path',return_value={'result':{'points':100}}),patch.object(map_probe,'call'), \
             patch.object(map_probe,'lua') as lua,patch.object(map_probe,'state',side_effect=[before,fallback]):
            with self.assertRaisesRegex(AssertionError,'no connected native freight path'):
                map_probe.probe(['green','yellow'],Path(d))
            self.assertFalse((Path(d)/'freight-proof.json').exists())
            self.assertIn('game.tick_paused=true',lua.call_args.args[0])

    def test_metrics_cleanup_checks_exact_run(self):
        self.assertTrue(stop_helpers.owned(['python3','tools/mt/rehearsal_metrics.py','r307'],'r307',[]))
        self.assertFalse(stop_helpers.owned(['python3','tools/mt/rehearsal_metrics.py','r307a'],'r307',[]))

    def test_roster_names_keep_symmetric_resources_and_all_planets(self):
        names=['green','yellow','blue']
        layout=mt_map.layout(3,1300,600,names)
        self.assertEqual([t['name'] for t in layout['teams']],names)
        spawns=[t['spawns']['nauvis'] for t in layout['teams']]
        distances=[math.dist(a,b) for i,a in enumerate(spawns) for b in spawns[i+1:]]
        self.assertLess(max(distances)-min(distances),2)
        for t in layout['teams']:
            own=[p for p in layout['patches'] if p['site']=='start '+t['name']]
            self.assertEqual({p['name']:p['amount'] for p in own},{p['name']:p['amount'] for p in mt_map.PRIMARY})
            self.assertEqual(set(t['spawns']),{'nauvis',*mt_map.PLANETS})
        self.assertEqual({s['name'] for s in layout['sites'] if s['kind']=='second'},
                         {'second green-yellow','second yellow-blue','second blue-green'})
        for names in (['blue','blue','green'],['green','blue'],['green','blue','op']):
            with self.assertRaises(AssertionError):mt_map.layout(3,1300,600,names)

    def test_stream_roster_takes_one_agent_a_team(self):
        # (mt309 rh1) public_session refused a three-team, one-agent-a-team rehearsal ("missing paired stream roster")
        import public_session
        with tempfile.TemporaryDirectory() as d:
            op=Path(d)
            (op/'streams.txt').write_text('green 8791\nyellow 8792\nblue 8793\n')
            (op/'teams.tsv').write_text('# team\tname\ngreen\tneon\tagy\nyellow\tastra\tcodex\nblue\topus\tclaude\n')
            self.assertEqual(public_session.roster_of(op),{'green':{'neon'},'yellow':{'astra'},'blue':{'opus'}})
            (op/'teams.tsv').write_text('green\tneon\tagy\n')
            with self.assertRaises(AssertionError):public_session.roster_of(op)   # a streamed team with nobody

    def test_rehearse_takes_a_full_mode_launch(self):
        # (mt309 rh1) a full-mode launch writes max_shifts 0; rehearse.py set 1 for shift 1 instead of failing its preflight
        src=Path(rehearse.__file__).read_text()
        self.assertIn("first['max_shifts'] in (0,1)",src)
        self.assertIn("first=read(op/'full-run.json');first['max_shifts']=1",src)

    def test_disk_check_reads_df(self):
        import disk_check
        out="Filesystem 1024-blocks Used Available Capacity Mounted on\n/dev/disk3s5 1662000000 800000000 837000000 49% /System/Volumes/Data\nmap auto_home 0 0 0 100% /System/Volumes/Data/home\n/dev/disk4s2 291800000 106500000 185300000 37% /Volumes/BOOT CAMP\n"
        rows=disk_check.df_lines(out)
        self.assertEqual(sorted(rows),['/System/Volumes/Data','/Volumes/BOOT CAMP']);self.assertEqual(rows['/System/Volumes/Data']['free_gb'],798.2)

    def test_natural_build_factors_acceptance_and_lua(self):
        # (note-mt309-z20) the build's factors go to the middle start; acceptance catches a cut patch or a missed target
        import shutil,subprocess
        ore=lambda a,t=100:dict(near=50,tiles150=t,amount150=a)
        st=lambda iron,cop=100000,t=100:{'iron-ore':ore(iron,t),'copper-ore':ore(cop),'coal':ore(1),'stone':ore(1),'uranium-ore':dict(tiles150=0,amount150=0)}
        before=[st(100000),st(200000),st(150000)]
        f=mt_map.build_factors(before)
        self.assertEqual(f,{'iron-ore':[1.5,0.75,1.0]})
        after=[st(150000),st(150000),st(150000)]
        self.assertEqual(mt_map.build_acceptance(before,after,f),[])
        self.assertTrue(any('tiles within 150' in x for x in mt_map.build_acceptance(before,[st(150000,t=90),st(150000),st(150000)],f)))
        self.assertTrue(any('wanted about' in x for x in mt_map.build_acceptance(before,[st(100000),st(150000),st(150000)],f)))
        if shutil.which('luac'):
            for name,code in (('build',mt_map.LUA_BUILD),('natural',mt_map.LUA_NATURAL)):
                one=' '.join(l.strip() for l in (code % '[==[{}]==]').splitlines() if l.strip())
                r=subprocess.run(['luac','-p','-'],input=one,capture_output=True,text=True)
                self.assertEqual(r.returncode,0,name+': '+r.stderr)

    def test_natural_build_clear_distance_and_picture(self):
        # (note-mt309-z25) the clear distance D: chunks and the oil read reach ring + D + 64, so every direction is covered
        import os,shutil,subprocess,tempfile,importlib.util
        spawns=[(173.5,300.5),(-345.5,0.5),(173.5,-299.5)];c=(0.5,0.5)
        d,reach=mt_map.oil_reach(spawns,c);self.assertEqual(round(d),554);self.assertEqual(reach,mt_map.OIL_R)   # as before
        d,reach=mt_map.oil_reach(spawns,c,1000);self.assertEqual(d,1000);self.assertEqual(reach,1411)
        self.assertEqual(mt_map.oil_reach([(100,0),(-100,0),(0,1)],(0,0),300)[1],mt_map.OIL_R)
        for sp in spawns: self.assertGreaterEqual(reach-math.dist(sp,c),1000+63)
        import map_picture
        # one field touching 554 from a start goes whole; a field beyond it stays; the shared field is kept as built
        before=[(-345+560,0),(-345+590,0),(-345+620,0),(1300,0),(1310,5)]
        build=dict(seed=1,oil_clear=554,oil_before=before,oil_after=[(1300,0),(1310,5),(0.5,0.5),(6.5,0.5)],
                   built=dict(shared_oil=dict(centre=dict(x=0.5,y=0.5))))
        left,removed,shared,nf=map_picture.oil_at(build,spawns,554)
        self.assertEqual((len(left),len(removed),len(shared),nf),(2,3,2,1))
        left,removed,_,nf=map_picture.oil_at(build,spawns,1000)
        self.assertEqual((len(left),nf),(2,1))
        self.assertEqual(map_picture.nearest([(10,0)],[(0,0)]),[(10,(10,0))])
        if shutil.which('luac'):
            for name,code in (('grid',mt_map.LUA_GRID),('nests',mt_map.LUA_NESTS)):
                one=' '.join(l.strip() for l in (code % '[==[{}]==]').splitlines() if l.strip())
                r=subprocess.run(['luac','-p','-'],input=one,capture_output=True,text=True)
                self.assertEqual(r.returncode,0,name+': '+r.stderr)
        if importlib.util.find_spec('matplotlib') and importlib.util.find_spec('numpy'):
            grid=dict(x0=-64,y0=-64,size=128,water=dict(block=8,rows=['0'*16]*15+['9'*16]),ore=dict(block=32,rows=['i...','.c..','..k.','...u']),nests=[(40,40)])
            lay=dict(teams=[dict(name=n,spawns=dict(nauvis=list(sp))) for n,sp in zip(('green','yellow','blue'),[(20,30),(-30,0),(20,-30)])])
            with tempfile.TemporaryDirectory() as td:
                out=map_picture.draw(build,grid,lay,os.path.join(td,'m.png'),clear=30,generated=50)
                self.assertTrue(os.path.getsize(os.path.join(td,'m.png'))>1000);self.assertEqual(out['shared_wells'],2)

    def test_natural_map_fairness(self):
        # (note-mt309-z16) the public map's seed search: hard bounds pick the seed, the build evens the rest
        def start(iron=200000,near=60,water=800,nest=300,n4=3,cliffs=10):
            ore=lambda a,n:dict(near=n,tiles150=100,amount150=a)
            return {'iron-ore':ore(iron,near),'copper-ore':ore(180000,70),'coal':ore(150000,80),'stone':ore(90000,90),
                    'uranium-ore':dict(tiles150=0,amount150=0),'water100':water,'cliffs150':cliffs,'nest_near':nest,'nests400':n4}
        spawns=[(173.5,300.5),(-345.5,0.5),(173.5,-299.5)]
        oil=[(0,0),(700,700),(-900,0),(700,-700)]            # one in the middle (cleared), one far beyond each start
        ok,why,worst,near,adj=mt_map.natural_verdict([start(),start(),start()],oil,spawns,554)
        self.assertTrue(ok,why);self.assertEqual(adj,[])
        ok,why,_,_,adj=mt_map.natural_verdict([start(),start(iron=150000),start(nest=180,n4=9)],oil,spawns,554)
        self.assertTrue(ok,why);self.assertTrue(any('iron-ore' in x for x in adj) and any('within 250' in x for x in adj) and any('within 400' in x for x in adj))
        ok,why,_,_,adj=mt_map.natural_verdict([start(),start(iron=50000),start(water=50)],oil,spawns,554)
        self.assertTrue(any('water' in w for w in why) and any('iron-ore: amounts' in x for x in adj))
        ok,why,_,_,_=mt_map.natural_verdict([start(),start(near=140),start()],oil,spawns,554)
        self.assertTrue(any('iron-ore nearest' in w for w in why))
        ok,why,_,_,adj=mt_map.natural_verdict([start(),start(),start()],[(0,0)],spawns,554)
        self.assertTrue(ok and any('other oil: none' in x for x in adj))

    def test_quota_never_treats_unknown_or_other_profile_as_room(self):
        b=dict(generated_at=1000,profiles=[dict(command='codex',windows=[dict(duration_minutes=10080,percent=99)]),
            dict(command='codex-b',observed_at=1000,windows=[dict(duration_minutes=10080,percent=71)])])
        with patch.object(rehearse.time,'time',return_value=1000),patch.object(rehearse,'read',return_value=b):
            self.assertEqual(rehearse.weekly_usage('codex-b'),71)
            self.assertIsNone(rehearse.weekly_usage('missing'))
            b['profiles'][1]['stale']=True
            self.assertIsNone(rehearse.weekly_usage('codex-b'))
            b['profiles'][1]['stale']=False;b['profiles'][1]['windows']=[]
            self.assertIsNone(rehearse.weekly_usage('codex-b'))
            b['generated_at']=2000
            self.assertIsNone(rehearse.weekly_usage('codex-b'))



if __name__=='__main__':unittest.main()
