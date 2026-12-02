-- mt309 (note-mt309-z12): cross-team power is blocked. Run from the harness root: lua tests/mt309_power.lua
-- A build loses its wires to other teams the same tick (copper, red, green; pacts and friendship change nothing);
-- a removed pole's area is read the next tick (the game rewires the neighbours after the event); a sweep reads every
-- team pole, 64 a tick, at once and then every 3600 ticks. Own-team, enemy and neutral wires stay.
local function eq(a,b,m) assert(a==b,(m or 'mismatch')..': '..tostring(a)..' ~= '..tostring(b)) end
defines={events={on_built_entity=1,on_robot_built_entity=2,script_raised_built=3,script_raised_revive=4,on_player_mined_entity=5,
  on_robot_mined_entity=6,on_entity_died=7,script_raised_destroy=8,on_object_destroyed=9},wire_type={copper=1,red=2,green=3},controllers={spectator=4}}
helpers={table_to_json=function() return '{}' end}
local regs={}
script={register_on_object_destroyed=function(e) regs[#regs+1]=e return #regs end}
local forces={}
for _,n in ipairs{'green','blue','enemy','neutral','player'} do forces[n]={name=n,valid=true,friend=false} end
local store={mt={teams={green=true,blue=true},order={'green','blue'}}}
local ents={}
local surface={index=1,name='nauvis'}
surface.find_entities_filtered=function(f)
  local out={}
  local want={}
  for _,t in ipairs(type(f.type)=='table' and f.type or {f.type}) do want[t]=true end
  local fw
  if f.force then fw={} for _,n in ipairs(type(f.force)=='table' and f.force or {f.force}) do fw[n]=true end end
  for _,e in ipairs(ents) do
    if e.valid and want[e.type] and (not fw or fw[e.force.name]) and
      (not f.position or ((e.position.x-f.position[1])^2+(e.position.y-f.position[2])^2)<=f.radius^2) then out[#out+1]=e end
  end
  return out
end
game={tick=100,forces=forces,surfaces={nauvis=surface},get_surface=function(i) return (i==1 or i=='nauvis') and surface or nil end}
-- an entity with wire connectors; connect(a,b,wire) joins two connectors both ways, origin 1 (player) as the game's
local function entity(name,type_,force,x,y,wires)
  units=(units or 0)+1
  local e={name=name,type=type_,force=forces[force],valid=true,position={x=x,y=y},surface=surface,conn={},unit_number=units}
  for _,w in ipairs(wires or {'copper'}) do
    local c={wire_type=defines.wire_type[w],connections={},owner=e}
    c.disconnect_from=function(t,origin)
      for i,x in ipairs(c.connections) do if x.target==t and x.origin==origin then table.remove(c.connections,i)
        for j,y in ipairs(t.connections) do if y.target==c then table.remove(t.connections,j) break end end
        return true end end
      return false
    end
    e.conn[w]=c
  end
  e.get_wire_connectors=function() local out={} for k,c in pairs(e.conn) do out[k]=c end return out end
  ents[#ents+1]=e
  return e
end
local function connect(a,b,w) w=w or 'copper'
  table.insert(a.conn[w].connections,{target=b.conn[w],origin=1}); table.insert(b.conn[w].connections,{target=a.conn[w],origin=1}) end
local function wires(e,w) return #e.conn[w or 'copper'].connections end
local M=dofile('mod/agent-harness_0.1.0/multiteam.lua'){state=function() return store end}
local P=M.power

-- 1. a green pole hand-built beside blue's: its wire to blue goes in the same tick; its wire to green stays
local gp=entity('small-electric-pole','electric-pole','green',0,0)
local bp=entity('small-electric-pole','electric-pole','blue',3,0)
local gp2=entity('small-electric-pole','electric-pole','green',-4,0)
connect(gp,bp); connect(gp,gp2)
forces.green.friend=true; forces.blue.friend=true    -- friendship (or a pact) changes nothing
P.on_event{name=defines.events.on_built_entity,entity=gp,tick=100}
eq(wires(gp),1,'own-team wire kept'); eq(wires(bp),0,'blue end gone too'); eq(gp.conn.copper.connections[1].target.owner,gp2)
eq(P.read().cuts,1); eq(P.read().by.build,1); eq(P.read().queued,1,'the build area is read again next tick')

-- 2. a red wire from a green inserter to a blue chest, made by a robot build: cut; a wire to an enemy entity stays
local ins=entity('inserter','inserter','green',10,10,{'red','green'})
local chest=entity('iron-chest','container','blue',11,10,{'red','green'})
local nest=entity('steel-chest','container','enemy',9,10,{'red','green'})
connect(ins,chest,'red'); connect(ins,nest,'green')
P.on_event{name=defines.events.on_robot_built_entity,entity=ins,tick=100}
eq(wires(ins,'red'),0,'red wire to blue cut'); eq(wires(ins,'green'),1,'a wire to the enemy force is not a team wire')
eq(P.read().by.build,2)

-- 3. a team mines its own pole: the game then rewires the neighbours across teams; the next tick's area read cuts it
P.tick(100)                      -- the first tick: the queued build area, and the first sweep starts (sweeps == 0)
local mined=entity('medium-electric-pole','electric-pole','green',20,0)
local n1=entity('small-electric-pole','electric-pole','green',18,0)
local n2=entity('small-electric-pole','electric-pole','blue',22,0)
P.on_event{name=defines.events.on_player_mined_entity,entity=mined,tick=101}
mined.valid=false; connect(n1,n2)  -- what the game does after the event
game.tick=102; P.tick(102)
eq(wires(n1),0,'rewired neighbour cut the tick after'); eq(P.read().by.rewire,1)

-- 4. the sweep: every team pole, 64 a tick; a cross wire made by no event shown (here: set directly) is found
while P.read().sweeping do game.tick=game.tick+1; P.tick(game.tick) end
local first=P.read().sweeps
for i=1,100 do entity('small-electric-pole','electric-pole',i%2==0 and 'green' or 'blue',1000+i,0) end
connect(ents[#ents-10],ents[#ents-11])   -- one green-blue pair, deep in the list
local t=3600*3+29; game.tick=t; P.tick(t)
eq(P.read().sweeping~=nil,true,'a sweep starts at tick%3600==29')
local ticks=1
while P.read().sweeping do t=t+1; game.tick=t; P.tick(t); ticks=ticks+1 end
eq(P.read().sweeps,first+1); assert(P.read().by.sweep==1,'the sweep cut the hidden wire'); assert(ticks>=2,'batches over ticks')
eq(P.read().last_sweep.poles>=100,true)

-- 5. no teams set up: nothing is read or cut
local saved=store.mt.teams; store.mt.teams=nil
local a=entity('small-electric-pole','electric-pole','green',2000,0); local b=entity('small-electric-pole','electric-pole','blue',2002,0); connect(a,b)
P.on_event{name=defines.events.on_built_entity,entity=a,tick=1}; P.tick(1)
eq(wires(a),1,'no teams: left alone'); store.mt.teams=saved

-- 6. a bot mines a pole (character.mine_entity: no player event): its registration's on_object_destroyed reads the area
local m2=entity('medium-electric-pole','electric-pole','green',3000,0)
local k1=entity('small-electric-pole','electric-pole','green',2998,0)
local k2=entity('small-electric-pole','electric-pole','blue',3002,0)
P.on_event{name=defines.events.on_built_entity,entity=m2,tick=game.tick}     -- registered at its build
local reg
for i,e in ipairs(regs) do if e==m2 then reg=i end end
assert(reg,'a built team pole is registered for on_object_destroyed')
m2.valid=false; connect(k1,k2)                                                -- mined by a bot; the game rewires
local before=P.read().by.rewire or 0
P.on_event{name=defines.events.on_object_destroyed,registration_number=reg,useful_id=m2.unit_number,tick=game.tick}
eq(wires(k1),0,'cut at the destroyed event'); eq(P.read().by.rewire,before+1)
assert(P.read().watched>=1,'the sweep registered the poles it read')

-- 7. the operator read
local r=M.operator.mt_power{}
assert(r.cuts==P.read().cuts and r.last and r.last.from[2] and r.last.to[2],'mt_power reads the counts and the last cut')
print('mt309_power: ok')
