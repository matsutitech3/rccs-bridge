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

/* poll one activity until it ends; `view` is repainted every 250 ms from the last server state */
function watchActivity(id,host,{onDone,onFail,first}={}){
 let last=first||{id,label:id,state:'running',step:'Starting',started:Date.now()/1000+CLOCK_SKEW,elapsed_s:0,idle_s:0},pv=progressView(last);host.replaceChildren(pv);
 let stop=false,miss=0;const t0=Date.now();
 const tick=setInterval(()=>{if(last.state==='running')last={...last,elapsed_s:(Date.now()/1000+CLOCK_SKEW)-last.started};pv.paint(last)},250);
 const poll=async()=>{if(stop)return;try{const a=await api('/api/activity/'+encodeURIComponent(id));CLOCK_SKEW=a.now-Date.now()/1000;last=a;miss=0;pv.paint(a);
   if(a.state!=='running'){clearInterval(tick);stop=true;pokeActivity();(a.state==='done'?onDone:onFail)&&(a.state==='done'?onDone:onFail)(a);return}}
  catch(e){if(++miss>20){clearInterval(tick);stop=true;pv.paint({...last,state:'failed',error:'lost contact with the service: '+e});onFail&&onFail({...last,error:String(e)});return}}
  setTimeout(poll,Date.now()-t0<30000?800:1500)};
 setTimeout(poll,400);return{stop:()=>{stop=true;clearInterval(tick)}}}

/* ---- the panel: every running action of the service, wherever it was started ---- */
const ACT={dismissed:new Set(),open:true,timer:null,items:[]};
function pokeActivity(){clearTimeout(ACT.timer);pollActivity()}
async function pollActivity(){let busy=false;
 try{const d=await api('/api/activity?recent=90');CLOCK_SKEW=d.now-Date.now()/1000;ACT.items=d.items;busy=d.items.some(x=>x.state==='running');drawActivity()}catch(e){}
 ACT.timer=setTimeout(pollActivity,busy?1500:6000)}
function drawActivity(){let box=document.getElementById('activity');if(!box){box=h('div',{id:'activity'});document.body.append(box)}
 const nowS=Date.now()/1000+CLOCK_SKEW,items=ACT.items.filter(x=>x.state==='running'||(!ACT.dismissed.has(x.id+':'+x.finished)&&nowS-(x.finished||0)<(x.state==='failed'?25:4)));
 if(!items.length){box.style.display='none';return}box.style.display='';
 const run=items.filter(x=>x.state==='running').length;
 box.replaceChildren(h('div',{class:'ahead',onclick:()=>{ACT.open=!ACT.open;drawActivity()}},h('b',{},run?'Running in the background: '+run:'Background activity'),h('span',{class:'mute small'},ACT.open?' ▾':' ▴')),
  ACT.open?h('div',{class:'abody'},items.map(a=>{const v=progressView(a);if(a.state!=='running')v.append(h('button',{class:'ghost small',onclick:()=>{ACT.dismissed.add(a.id+':'+a.finished);drawActivity()}},'dismiss'));return v})):null)}
setInterval(()=>{if(ACT.items.length)drawActivity()},1000);
addEventListener('load',()=>setTimeout(pollActivity,800));
