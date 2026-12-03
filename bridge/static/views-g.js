/* v0.5.8: live progress for everything that runs in the background.
   The server keeps one row per running action (AI match of a pair, deep-dive cycle, news run, enrichment ...) with the step it is on, the model
   working on it, items done of total and how long the step normally takes. This file draws it: an inline bar next to the button that was pressed,
   and a panel in the bottom-left corner that lists every running action of the API and of the worker. */
const fmtS=s=>{s=Math.max(0,Math.round(s));return s<60?s+' s':Math.floor(s/60)+' min '+String(s%60).padStart(2,'0')+' s'};
let CLOCK_SKEW=0;  /* server clock minus browser clock, learnt from every poll so the bar does not depend on the two clocks agreeing */
/* where the bar stands now: from `pct` towards `pct_to` over the step's usual duration, never reaching the end until the server says so */
function barPct(a){if(a.state==='done')return 100;if(a.state==='failed')return Math.max(2,a.pct||2);
 const t=Date.now()/1000+CLOCK_SKEW,from=a.pct||0,to=a.pct_to??from,exp=a.expected_s||0;
 if(!(to>from)||!exp)return from;const f=Math.min(0.97,Math.max(0,(t-(a.step_started||t))/exp));return from+(to-from)*f}
function progressView(a){
 const fill=h('div',{class:'pfill'}),bar=h('div',{class:'pbar'},fill),
  title=h('div',{class:'ptitle'}),sub=h('div',{class:'psub small mute'});
 const root=h('div',{class:'pview'},title,bar,sub);
 root.paint=a=>{const pct=barPct(a),indet=a.state==='running'&&!(a.total||a.expected_s);bar.classList.toggle('indet',indet);fill.style.width=(indet?35:pct)+'%';root.className='pview '+a.state+(a.stalled?' stalled':'');
  const nm=a.total?` (${a.done||0} of ${a.total})`:'';
  title.replaceChildren(h('span',{class:'pstate'},a.state==='done'?'✓':a.state==='failed'?'✗':'⏳'),' ',a.label||a.id,nm);
  const bits=[];
  if(a.state==='running'){bits.push(a.step||'Working');if(a.message)bits.push(a.message);bits.push(fmtS(Date.now()/1000+CLOCK_SKEW-a.started)+' elapsed');
   if(a.expected_s&&a.pct_to>a.pct){const left=Math.max(0,a.expected_s-((Date.now()/1000+CLOCK_SKEW)-(a.step_started||0)));bits.push(left>0?'this step ~'+fmtS(left)+' left':'taking longer than usual…')}
   if(a.stalled)bits.push('⚠ no sign of life for '+fmtS(a.idle_s)+' — the model may be stuck or queued; it ends by itself at the time-out')}
  else if(a.state==='done')bits.push('finished in '+fmtS(a.elapsed_s)+(a.result&&a.result.mode?' · '+a.result.mode:''));
  else bits.push('failed after '+fmtS(a.elapsed_s)+': '+(a.error||'unknown error'));
  sub.replaceChildren(a.model&&a.state==='running'&&!(a.step||'').includes(a.model)?h('span',{class:'tag'},a.model):null,bits.join(' · '))};
 root.paint(a);return root}

/* ---- ONE poller for the whole page (v0.5.10). Every bar, inline or floating, is fed from the same /api/activity answer; before this a poll chain
   was added per click, and a dozen chains used up the browser's connections so the bars froze. ---- */
const ACT={dismissed:new Set(),open:true,timer:null,items:[],byId:{},watchers:new Set(),busy:false,again:false,seen:0};
function watchActivity(id,host,{onDone,onFail,first}={}){
 let last=first||{id,label:id,state:'running',step:'Starting',started:Date.now()/1000+CLOCK_SKEW,elapsed_s:0,idle_s:0},pv=progressView(last);host.replaceChildren(pv);
 const w={id,pv,onDone,onFail,t0:Date.now(),lastDirect:0,gone:false,paint:a=>{last=a;pv.paint(a)},stop(){ACT.watchers.delete(w);clearInterval(w.tick)}};
 w.tick=setInterval(()=>{if(last.state==='running'){last={...last,elapsed_s:(Date.now()/1000+CLOCK_SKEW)-last.started};pv.paint(last)}},250);
 ACT.watchers.add(w);pokeActivity();return w}
function pokeActivity(){if(ACT.busy){ACT.again=true;return}clearTimeout(ACT.timer);pollActivity()}
async function directFetch(w){w.lastDirect=Date.now();try{return await api('/api/activity/'+encodeURIComponent(w.id))}catch(e){return null}}
async function pollActivity(){ACT.busy=true;
 try{const d=await api('/api/activity?recent=120');CLOCK_SKEW=d.now-Date.now()/1000;ACT.items=d.items;ACT.byId=Object.fromEntries(d.items.map(x=>[x.id,x]));
  for(const w of [...ACT.watchers]){let a=ACT.byId[w.id];
   if(!a&&Date.now()-w.lastDirect>2500&&Date.now()-w.t0>1500)a=await directFetch(w);   /* not in the list (yet, or older than the window): ask for it by id */
   if(a){w.paint(a);if(a.state!=='running'){w.stop();const f=a.state==='done'?w.onDone:w.onFail;f&&f(a)}}
   else if(Date.now()-w.t0>20000){w.stop();w.pv.paint({id:w.id,label:w.id,state:'failed',error:'lost contact with the service',elapsed_s:20});w.onFail&&w.onFail({error:'lost contact with the service'})}}
  drawActivity()}catch(e){}
 ACT.busy=false;const running=ACT.items.some(x=>x.state==='running')||ACT.watchers.size>0;
 ACT.timer=setTimeout(pollActivity,ACT.again?50:document.hidden?10000:running?1000:6000);ACT.again=false}
function drawActivity(){let box=document.getElementById('activity');if(!box){box=h('div',{id:'activity'});document.body.append(box)}
 const nowS=Date.now()/1000+CLOCK_SKEW,items=ACT.items.filter(x=>x.state==='running'||(!ACT.dismissed.has(x.id+':'+x.finished)&&nowS-(x.finished||0)<(x.state==='failed'?25:4)));
 if(!items.length){box.style.display='none';return}box.style.display='';
 const run=items.filter(x=>x.state==='running').length;
 box.replaceChildren(h('div',{class:'ahead',onclick:()=>{ACT.open=!ACT.open;drawActivity()}},h('b',{},run?'Running in the background: '+run:'Background activity'),h('span',{class:'mute small'},ACT.open?' ▾':' ▴')),
  ACT.open?h('div',{class:'abody'},items.map(a=>{const v=progressView(a);if(a.state!=='running')v.append(h('button',{class:'ghost small',onclick:()=>{ACT.dismissed.add(a.id+':'+a.finished);drawActivity()}},'dismiss'));return v})):null)}
setInterval(()=>{if(ACT.items.length)drawActivity()},1000);   /* repaint only: the floating panel's seconds and finished items leaving it */
addEventListener('load',()=>setTimeout(pollActivity,500));
