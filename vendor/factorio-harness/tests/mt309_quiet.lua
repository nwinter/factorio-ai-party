-- mt309 (note-mt309-z17): the world pauses itself when the run's controller or every player goes quiet for 5 minutes
-- of game time, and resumes only its own pause, once the controller is back and a player has asked something since.
-- Run from the harness root: lua tests/mt309_quiet.lua
local function eq(a,b,m) assert(a==b,(m or 'mismatch')..': '..tostring(a)..' ~= '..tostring(b)) end
helpers={table_to_json=function() return '{}' end}
log=function() end
local store={mt={teams={green=true,blue=true},order={'green','blue'}}}
game={tick=0,tick_paused=false,forces={},surfaces={},get_surface=function() return nil end}
local M=dofile('mod/agent-harness_0.1.0/multiteam.lua'){state=function() return store end}
local Q=M.quiet
local function at(t) game.tick=t; Q.tick(t) end

-- not armed before the first heartbeat: nothing pauses however long it runs
at(100000); eq(game.tick_paused,false,'unarmed')
-- armed; players and controller talking: no pause
Q.heartbeat(); Q.on_request()
at(100000+3600*4); eq(game.tick_paused,false)
-- the controller goes quiet (chonk down) while a player was last heard 5 minutes ago too: paused, by the controller
at(100000+3600*5); eq(game.tick_paused,true,'paused after 5 min'); eq(Q.read().paused.why,'controller')
-- a resume before the controller is back refuses; a heartbeat alone is not enough either
local r=Q.resume(); eq(r.resumed,false); assert(r.why:find('controller'))
Q.heartbeat(); r=Q.resume(); eq(r.resumed,false); assert(r.why:find('player'))
eq(game.tick_paused,true)
-- a player asks again: resumed
Q.on_request(); r=Q.resume(); eq(r.resumed,true); eq(game.tick_paused,false); eq(Q.read().pauses,1)
-- players quiet while the controller beats on (a provider outage): paused by the players
local t=game.tick
for i=1,5 do at(t+3600*i); Q.heartbeat() end
eq(game.tick_paused,true); eq(Q.read().paused.why,'players')
-- an operator's own pause is never undone: after a resume refusal it stays, and a world paused by hand is not touched
store.mt.quiet.paused=nil; game.tick_paused=true
eq(Q.resume().resumed,false,'no quiet pause to undo'); eq(game.tick_paused,true)
at(game.tick+3600*10); eq(Q.read().paused,nil,'no quiet pause recorded while the world is paused by hand')
-- the operator read
local o=M.operator.mt_quiet{}; assert(o.armed and o.pauses==2 and o.quiet_ticks==18000)
print('mt309_quiet: ok')
