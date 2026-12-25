const fs = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const src = fs.readFileSync("backend/app.js","utf8");
for(const demo of [true,false]){
  const elements={},requests=[], drawn=[];
  const ctx=new Proxy({}, {get:(o,k)=>k==='fillText'?s=>drawn.push(s):()=>{}});
  function element(){return {style:{},classList:{add(){}},getContext:()=>ctx,insertRow:()=>({insertCell:()=>({})}),replaceChildren(){},before(node){this.beforeNode=node},append(...items){this.children=items},removeAttribute(){},addEventListener(){}}}
  function get(id){return elements[id]??=element()}
  let now=0;
  const env={window:element(),document:{body:element(),getElementById:get,querySelector:get,createElement:element},
    location:{search:demo?"?demo=1":""},URLSearchParams,AbortController,
    getComputedStyle:()=>({getPropertyValue:()=>"#123"}),setTimeout(){},clearTimeout(){},performance:{now:()=>now},
    fetch:path=>{requests.push(path);return new Promise(()=>{})}};
  vm.createContext(env);
  vm.runInContext(src,env);
  assert.ok(requests[0].startsWith(demo?"/view?":"/combined?"));
  if(!demo)continue;
  assert.equal(get(".recording-controls").hidden,true);
  const r={track_id:1,posture:'standing',motion:'walking',x_m:1,y_m:1,position_source:'ankles'};
  env.s={status:'running',frame_id:10,calibration:{width_m:4,depth_m:4},run_id:'test',detected_people:3,records:[r,{...r,track_id:2,posture:'sitting'},{...r,track_id:3,motion:'stationary'}]};
  function frame(t,a,b){
    env.s.timestamp_ms=t;
    const result=vm.runInContext("updateCamera(s);renderMap();[scene.records.length,scene.ghosts.length]",env);
    assert.deepEqual([...result],[a,b]);
  }
  frame(100,1,0);frame(350,1,0);frame(600,1,Number(vm.runInContext("demoDelayMs(600,1)",env)<=500));
  assert.ok(!drawn.includes('CSI MÔ PHỎNG TỪ CAMERA'));
  assert.equal(get('.legend-csi').textContent,'CSI');
  assert.equal(get('.legend-camera').textContent,'Camera');
  const key=get('map').beforeNode;
  assert.equal(key.children[0],get('.map-legend'));
  assert.equal(key.children[1].textContent,'DEMO');
  const delay=vm.runInContext('demoDelayMs',env);
  for(const id of [1,7,7606,7619]){
    let lo=600,hi=300,prev=-Infinity;
    for(let t=1798181031459;t<1798181091459;t+=20){
      const d=delay(t,id);
      assert.ok(d>=300 && d<=600 && t-d>prev);
      prev=t-d;lo=Math.min(lo,d);hi=Math.max(hi,d);
    }
    assert.ok(hi-lo>200);
  }
  assert.equal(get('count').textContent,'3 / 3 / 1');
  env.s.run_id='different';frame(650,1,0);
  r.motion='stationary';frame(700,0,0);
  r.motion='moving';env.s.people=[{track_id:1,display_posture:'sitting'}];frame(750,0,0);
  env.s.people=[];frame(800,1,0);r.track_id=7;frame(1300,1,0);
  frame(1550,1,0);frame(1800,1,Number(delay(1800,7)<=500));frame(1900,1,1);env.s.status='stale';frame(1900,0,0);
  assert.equal(env.s.records.length,3);
  env.s.status="running";frame(2000,1,0);
  const x=r.x_m;
  r.x_m+=.08;frame(2050,1,0);
  const q=vm.runInContext("tracks.get(7).at(-1)",env);
  assert.ok(q.x>x && q.x<r.x_m);
  assert.equal(r.x_m,x+.08);
  env.s.people=[{track_id:7,reason:"ankles hidden"}];
  env.s.records=[];frame(2150,0,0);
  assert.equal(vm.runInContext("tracks.get(7).length",env),2);
  env.s.records=[r];env.s.people=[];frame(2250,1,0);
  assert.equal(vm.runInContext("tracks.get(7).length",env),3);
  frame(2600,1,0);
  assert.equal(vm.runInContext("tracks.get(7).length",env),1);
  r.x_m+=2;frame(2650,1,0);
  assert.equal(vm.runInContext("tracks.get(7).length",env),1);
  r.x_m=1;env.s.records=[r];env.s.people=[];
  function walk(t){
    env.s.run_id=String(t);
    for(let j=0;j<=6;j++){
      r.x_m=1+j*.05;
      frame(t+j*100,1,j<3?0:Number(j*100>=delay(t+j*100,7)));
    }
  }
  walk(3000);
  now=500;vm.runInContext("forecastDuringGap()",env);
  assert.equal(vm.runInContext("scene.ghosts[0].forecast && scene.records.length===0",env),true);
  assert.equal(key.children[1].textContent,'DEMO');
  assert.ok(key.children[1].title.includes('camera'));
  now=2900;vm.runInContext("forecastDuringGap()",env);assert.equal(vm.runInContext("scene.ghosts.length",env),1);now=3001;vm.runInContext("forecastDuringGap()",env);
  assert.equal(vm.runInContext("scene.ghosts.length",env),0);
  walk(6000);env.s.records=[];frame(6700,0,1);frame(8050,0,1);frame(9500,0,1);frame(9601,0,0);
  env.s.records=[r];walk(9000);env.s.records=[];
  env.s.people=[{track_id:7,reason:"ankles hidden"}];frame(9750,0,1);
  env.s.people[0].display_posture="sitting";frame(9800,0,0);
  env.s.people=[];env.s.records=[r];walk(11000);
  r.motion="stationary";frame(11700,0,0);
  r.motion="walking";walk(13000);env.s.records=[];env.s.source_epoch=2;frame(13700,0,0);

}
console.log("Demo + live map tests passed");
