// A deterministic DOM and clock for the actual M1.2 phone renderer.
// The tests check row identities and styles, not browser pixel rasterization.
import assert from 'node:assert/strict';
import {Prompter} from '../web/prompter-presentation.js';
import {PhoneRows} from '../web/phone-rows.js';

let now = 1000, uid = 0, height = 720, width = 360;
const tasks = new Map();
Object.defineProperty(globalThis, 'performance', {value:{now:()=>now}});
globalThis.setTimeout = (fn, wait) => {
  const id=++uid;
  tasks.set(id,{fn, due:now+wait});
  return id;
};
globalThis.clearTimeout = id=>tasks.delete(id);
globalThis.requestAnimationFrame = fn=>setTimeout(fn,16);
globalThis.cancelAnimationFrame = clearTimeout;
function tick(ms) {
  const end = now+ms;
  while (tasks.size) {
    const [id,task]=[...tasks].sort((a,b)=>a[1].due-b[1].due)[0];
    if(task.due>end)break;
    tasks.delete(id);
    now=Math.max(now,task.due);
    task.fn();
  }
  now=end;
}
class Node {
  children=[]; classes=new Set(); resets=0;
  style={setProperty(k,v){this[k]=v;},removeProperty(k){delete this[k];}};
  classList={add:k=>this.classes.add(k),contains:k=>this.classes.has(k),
    toggle:(k,b)=>b?this.classes.add(k):this.classes.delete(k)};
  setAttribute(){} addEventListener(){}
  append(...items){for(const x of items){x.parentElement=this;this.children.push(x);}}
  prepend(x){x.parentElement=this;this.children.unshift(x);}
  remove(){const a=this.parentElement.children;a.splice(a.indexOf(this),1);this.parentElement=null;}
  replaceChildren(...items){this.resets++;this.children=[];this.append(...items);}
  get firstElementChild(){return this.children[0];}
  get lastElementChild(){return this.children.at(-1);}
  get clientHeight(){return height;}
  get clientWidth(){return width;}
  get offsetHeight(){return 50;}
  get offsetTop(){return this.parentElement.children.indexOf(this)*50;}
}
globalThis.document={createElement:()=>new Node(),fullscreenElement:null,
  addEventListener(){},removeEventListener(){}};
globalThis.ResizeObserver=class{observe(){}disconnect(){}};
const screen={matches:true};
const source=Array.from({length:240},(_,i)=>'这是第'+(i+1)+'行。').join('\n');
const emitted=[];
const p=new Prompter(new Node(),{rowView:new PhoneRows(screen),onChange:s=>emitted.push(s.index)});
p.measureProfile=()=>({key:'phone'});
p.measureGeometry=()=>({width,size:p.options.fontSize,profile:{key:'phone'}});
p.measuredText=(s,size)=>s.length*size;
const snapshot=()=>p.snapshot().layout.rowViewport;
function inspect(expected) {
  const m=snapshot();
  const rows=p.reel.children, pitch=Number.parseFloat(p.reel.style['--row-step']);
  const motion=Number(p.mover.style.transform.match(/translateY\((-?[\d.]+)px\)/)[1]);
  const top=Number.parseFloat(p.reel.style.top)+motion;
  assert.equal(m.visibleCue,expected);
  assert.equal(m.firstVisible,Math.max(0,expected-1));
  assert.equal(m.rowsAboveGuide,Math.min(2,p.lines.length));
  assert.equal(m.guideY,m.rowsAboveGuide*pitch);
  assert.ok(m.guideY<height);
  assert.equal(p.marker.style.top,m.guideY+'px');
  assert.equal(rows.filter(x=>x.classes.has('is-current')).length,1);
  assert.ok(rows.length<=Math.ceil(height/pitch)+2);
  for (let i=0;i<rows.length;i++) {
    const r=rows[i],y=top+i*pitch;
    assert.equal(r.cueIndex,p.first+i);
    assert.equal(y,(r.cueIndex-m.firstVisible)*pitch);
    assert.equal(r.children.map(ch=>ch.textContent).join(''),p.lines[r.cueIndex]);
    assert.equal(r.classes.has('is-current'),r.cueIndex===expected);
  }
  const visible=rows.filter((r,i)=>top+i*pitch>=0&&top+i*pitch<height);
  assert.equal(visible[0].cueIndex,m.firstVisible);
  assert.equal(visible.length,Math.min(Math.ceil(height/pitch),p.lines.length-m.firstVisible));
  assert.equal(visible.filter(r=>(r.cueIndex-m.firstVisible)*pitch<m.guideY).length,m.rowsAboveGuide);
}
p.setOptions({mode:'manual',fontSize:30,lineHeight:1.5});
p.setScript(source);
assert.equal(p.lines.length,240);
for(const h of [78,156,231,380,720,896]) {
  height=h;p.refreshLayout();p.seek(0,false);
  const resets=p.reel.resets;
  inspect(0);
  for(const dir of [1,-1]) {
    for(let n=1;n<240;n++) {
      const before=p.reel.children.slice(),previous=snapshot();
      p.step(dir);
      inspect(dir>0?n:239-n);
      const after=p.reel.children;
      assert.ok(before.filter(r=>!after.includes(r)).length<=1);
      assert.ok(after.filter(r=>!before.includes(r)).length<=1);
      assert.equal(resets,p.reel.resets);
      if(previous.firstVisible!==snapshot().firstVisible)
        assert.equal(p.mover.style.transitionDuration,'150ms');
      tick(250);
    }
  }
}
console.log('PASS 2868 manual steps, continuous fill, stable nodes, 2 rows at top, fixed guide');
p.setOptions({mode:'speech'});p.setPlaying(true);
const lease=p.acquireLayout('speech-session'),lines=p.lines,revision=p.seekRevision;
const start=emitted.length;
p.follow(7);
inspect(1);
tick(16);inspect(2);tick(65);inspect(3);
tick(20);p.refreshLayout();inspect(3);tick(45);inspect(4);
for (let i=5;i<=7;i++){tick(65);inspect(i);}
assert.deepEqual(emitted.slice(start),[7]);
assert.equal(p.seekRevision,revision);
tick(200);
p.follow(8);p.follow(9);p.follow(10);inspect(8);
tick(150);inspect(9);tick(65);inspect(10);
assert.equal(p.seekRevision,revision);
height=218;width=216;p.refreshLayout();inspect(10);assert.equal(p.lines,lines);
p.setOptions({fontSize:64,mirror:true,guide:false,lineHeight:2.4});inspect(10);
assert.ok(p.marker.hidden);
assert.ok(snapshot().fontSize<p.options.fontSize);
assert.equal(p.lines,lines);
// A confirmed re-read from an earlier row traverses each previous row.
// super.seek(target,true,true) is used after validation in followPresentation.
tick(200);
const rewindStart=emitted.length;
p.seek(3,true,true);inspect(9);
for (let i=8;i>=3;i--){tick(65);inspect(i);}
assert.deepEqual(emitted.slice(rewindStart),[3]);
assert.equal(p.seekRevision,revision);
tick(200);
p.follow(10);tick(650);inspect(10);
console.log('PASS single-row reverse slides, no intermediate seek or change echo');
p.follow(15);inspect(11);height=360;p.refreshLayout();inspect(12);
p.seek(30);inspect(30);tick(1000);inspect(30);
p.setPlaying(false);p.releaseLayout(lease);
console.log('PASS burst and batched turns, no synthetic seeks, locked rotation, explicit reposition');
height=440;width=375;
p.setOptions({mode:'auto',fontSize:30,guide:true,lineHeight:1.5,speed:240});
p.setScript(source);
p.setPlaying(true);
const duration=p.duration();
tick(duration*.7);inspect(0);
tick(duration*.3);inspect(1);
now+=duration*8;
tick(1);inspect(2);
p.setPlaying(false);tick(5000);inspect(2);
p.setScript('第一行。');inspect(0);
screen.matches=false;p.refreshLayout();
assert.equal(snapshot(),undefined);
assert.equal(p.reel.style.top,undefined);
assert.ok(p.marker.style.top.includes('40%'));
screen.matches=true;p.refreshLayout();inspect(0);
// Phone and desktop can use the same available width. Reuse the pinned
// layout throughout recording. Remap the reading cursor only on release.
width=319;
p.setOptions({mode:'speech'});
const Native = Intl.Segmenter;
Intl.Segmenter=class extends Native {
  segment(text) {
    if (this.resolvedOptions().granularity!=='word') return super.segment(text);
    return Array.from(text,(segment,index)=>({segment,index,isWordLike:/\p{L}/u.test(segment)}));
  }
};
try {
  p.setScript('仔细对齐字幕与口播节奏。');
  const compactLines=p.lines;
  assert.deepEqual(compactLines,['仔细对齐字幕','与口播节奏。']);
  const lock=p.acquireLayout('recording'), beforeRevision=p.seekRevision;
  screen.matches=false;p.refreshLayout();
  assert.equal(p.lines,compactLines);
  assert.equal(p.snapshot().layout.pending,true);
  p.readingProgress={line_index:1,raw_char_count:3,raw_line_length:6,cursor:9};
  p.releaseLayout(lock);
  assert.deepEqual(p.lines,['仔细对齐字幕与口','播节奏。']);
  assert.equal(p.rawStarts[p.readingProgress.line_index]+p.readingProgress.raw_char_count,9);
  screen.matches=true;p.refreshLayout();
  assert.deepEqual(p.lines,compactLines);
  assert.equal(p.rawStarts[p.readingProgress.line_index]+p.readingProgress.raw_char_count,9);
  assert.equal(p.seekRevision,beforeRevision);
  inspect(0);
} finally {Intl.Segmenter=Native}
console.log('PASS measured compact switch at same width, recording lock and raw cursor preservation');
p.setScript(source);p.setPlaying(true);
p.follow(1);p.follow(2);inspect(1);
tick(17);inspect(1);tick(17);inspect(2);
tick(200);inspect(2);
console.log('PASS two distinct speech cues when replies arrive simultaneously');
p.setScript('精选金句，规划分镜。');
p.setPlaying(true);
const confirm = n=>p.followProgress({epoch:'take:0:0',cursor:n,line_index:0,raw_char_count:n,
  raw_line_length:Array.from(p.lines[0]).length,advanced:n>0,fresh:n>0,reset:!n,source:n?'committed':'hold'});
const greens = ()=>p.reel.children[0].children.filter(x=>x.classes.has('is-read')).length;
assert.ok(confirm(0));assert.ok(confirm(4));assert.equal(p.readingProgress.cursor,4);
assert.equal(greens(),1);tick(46);assert.equal(greens(),2);
p.paintReading();assert.equal(greens(),2);tick(88);assert.equal(greens(),4);
p.seek(0);confirm(0);confirm(3);p.seek(0);tick(200);assert.equal(greens(),0);
p.setScript('三百二十五个。');p.setPlaying(true);confirm(0);confirm(5);assert.equal(greens(),5);
p.setScript('精选金句。');p.setPlaying(true);confirm(0);confirm(3);confirm(4);
tick(200);assert.equal(greens(),4);
globalThis.matchMedia=()=>({matches:true});
p.seek(0);confirm(0);confirm(4);assert.equal(greens(),4);delete globalThis.matchMedia;
console.log('PASS bounded confirmed-only paint, interruption, numeric and reduced motion');
p.setScript('');
assert.equal(p.reel.children.length,0);assert.ok(p.marker.hidden);
p.dispose();assert.equal(tasks.size,0);
console.log('PASS timed steps, late clock, pause, single/empty scripts and desktop restoration');
