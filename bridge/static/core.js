/* R-CCS Bridge UI core: DOM helper (no innerHTML anywhere: all text is inserted as text nodes), API client, shared components. */
const $=s=>document.querySelector(s);
/* append/replaceChildren must ignore null/false (a bare null would otherwise be inserted as the text "null") */
for(const n of ['append','replaceChildren']){const o=Element.prototype[n];Element.prototype[n]=function(...k){return o.apply(this,k.flat(3).filter(x=>x!=null&&x!==false))}}
function h(tag,attrs={},...kids){const e=document.createElement(tag);for(const[k,v]of Object.entries(attrs||{})){if(k==='class')e.className=v;else if(k.startsWith('on'))e.addEventListener(k.slice(2),v);else if(v!==false&&v!=null)e.setAttribute(k,v===true?'':v)}
 for(const c of kids.flat(3)){if(c==null||c===false)continue;e.append(c.nodeType?c:document.createTextNode(String(c)))}return e}
async function api(path,opt){const o=opt&&opt.body!==undefined?{method:opt.method||'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(opt.body)}:(opt||{});
 const ctl=new AbortController(),to=setTimeout(()=>ctl.abort(),180000);o.signal=ctl.signal;let r;
 try{r=await fetch(path,o)}catch(e){throw new Error(e.name==='AbortError'?'The service did not answer within 3 minutes ('+path+'). It may be busy or restarting; the progress panel shows what is running.':'Cannot reach the service ('+e.message+')')}finally{clearTimeout(to)}
 if(o.method==='POST'&&typeof pokeActivity==='function'&&!path.startsWith('/api/activity'))setTimeout(pokeActivity,700);
 if(!r.ok){let t=await r.text();try{t=JSON.parse(t).detail||t}catch(e){}throw new Error(typeof t==='string'?t:JSON.stringify(t))}
 const ct=r.headers.get('content-type')||'';return ct.includes('json')?r.json():r.text()}
function toast(msg,bad){const t=h('div',{class:bad?'bad':''},msg);$('#toast').append(t);setTimeout(()=>t.remove(),bad?9000:Math.min(15000,Math.max(4000,String(msg).length*70)))}
const fail=e=>toast(String(e.message||e),true);
const fmtDate=ts=>ts?new Date(ts*1000).toLocaleDateString():'never';
const ago=ts=>{if(!ts)return 'never';const d=(Date.now()/1000-ts)/86400;return d<1?'today':d<2?'yesterday':Math.round(d)+' days ago'};
const num=n=>n==null?'':Math.round(n).toLocaleString();
const tag=(t,c='')=>h('span',{class:'tag '+c},t);
const gradeBadge=g=>h('span',{class:'g g'+(g||'-'),title:{A:'A: direct company inquiry/meeting',B:'B: company-stated challenge (IR)',C:'C: indirect (R&D direction, patents, publications)',D:'D: web/news/manual',E:'E: synthesized hypothesis, not evidence'}[g]||''},g||'–');
const bar=v=>h('span',{class:'bar'},h('i',{style:'width:'+Math.max(0,Math.min(100,v))+'%'}));
const hue=s=>{let x=0;for(const c of String(s||'?'))x=(x*31+c.codePointAt(0))%360;return x};
/* pictures (R-CCS banners, team portraits, company logos) are cached by the worker; MEDIA says which exist, everything else falls back to the initial */
let MEDIA={team:{},company:{},site:{},news:{}};async function loadMedia(){try{MEDIA=await api('/api/media/index')}catch(e){}}
const mediaRole=kind=>kind==='team'?'portrait':'logo';
const mediaUrl=(kind,id,role)=>{const m=MEDIA[kind]&&MEDIA[kind][id]&&MEDIA[kind][id][role];return m?`/api/media/${kind}/${encodeURIComponent(id)}/${role}?v=${m.v}`:null};
const initialOf=name=>[...String(name||'?').replace(/^[\s株式会社()（）]+/,'')][0]||'?';
const avatar=(name,key,kind)=>{const u=kind&&mediaUrl(kind,key,mediaRole(kind)),el=h('div',{class:'av'+(u?' img '+mediaRole(kind):''),style:`background:hsl(${hue(key||name)} 55% 42%)`},initialOf(name));
 if(u){const im=h('img',{src:u,alt:'',loading:'lazy'});im.addEventListener('error',()=>{im.remove();el.className='av';el.textContent=initialOf(name)});el.textContent='';el.append(im)}return el};
const mdash=(...a)=>a.filter(Boolean).join(' · ');
const debounce=(f,ms=250)=>{let t;return(...a)=>{clearTimeout(t);t=setTimeout(()=>f(...a),ms)}};
const skeleton=n=>Array.from({length:n},()=>h('div',{class:'skel'}));
const copyText=async t=>{try{await navigator.clipboard.writeText(t);toast('Copied')}catch(e){toast('Copy failed',true)}};

/* ---- archetype vocabulary (names instead of ids) ---- */
let ARCH={};async function loadArch(){if(Object.keys(ARCH).length)return;try{(await api('/api/archetypes')).forEach(a=>ARCH[a.id]=a)}catch(e){}}
const archName=id=>(ARCH[id]&&ARCH[id].name_en)||id;
const archChip=(id,extra)=>h('span',{class:'tag acc',title:(ARCH[id]&&ARCH[id].name_ja)||id},archName(id)+(extra!=null?' '+extra:''));
function weightBars(obj,max=8){const es=Object.entries(obj||{}).slice(0,max);if(!es.length)return h('div',{class:'mute'},'none detected');const mx=Math.max(...es.map(e=>e[1]),1e-9);
 return h('div',{},es.map(([a,w])=>h('div',{class:'hbar'},h('span',{},archName(a)),bar(100*w/mx),h('span',{class:'mute small'},Number.isInteger(w)?w:w.toFixed(2)))))}
/* ---- small SVG charts ---- */
const CN=new Intl.NumberFormat('en',{notation:'compact',maximumFractionDigits:1});
const SVGNS='http://www.w3.org/2000/svg';
function svg(tag,attrs={},...kids){const e=document.createElementNS(SVGNS,tag);for(const[k,v]of Object.entries(attrs))e.setAttribute(k,v);kids.flat().forEach(c=>c&&e.append(c.nodeType?c:document.createTextNode(c)));return e}
function barChart(data,{w=420,hgt=110,color='var(--acc)'}={}){const es=Object.entries(data);if(!es.length)return h('div',{class:'mute'},'no data');const mx=Math.max(...es.map(e=>e[1]),1),bw=Math.min(36,(w-10)/es.length-4);
 return svg('svg',{viewBox:`0 0 ${w} ${hgt}`,width:'100%',style:`max-width:${w}px`},es.map(([k,v],i)=>{const x=6+i*(bw+4),bh=(hgt-30)*v/mx;return svg('g',{},svg('rect',{x,y:hgt-18-bh,width:bw,height:Math.max(bh,1),rx:3,fill:color},svg('title',{},k+': '+v)),svg('text',{x:x+bw/2,y:hgt-5,'text-anchor':'middle','font-size':9,fill:'currentColor',opacity:.65},String(k).slice(-2)),svg('text',{x:x+bw/2,y:hgt-22-bh,'text-anchor':'middle','font-size':9,fill:'currentColor'},CN.format(v)))}))}
function signedBars(data,{w=300,hgt=120,color='var(--acc)',neg='#a8321f',fmt=v=>CN.format(v)}={}){const es=Object.entries(data);if(!es.length)return h('div',{class:'mute'},'no data');
 const mx=Math.max(...es.map(e=>e[1]),0),mn=Math.min(...es.map(e=>e[1]),0),rng=(mx-mn)||1,top=16,bot=hgt-30,bw=Math.min(34,(w-10)/es.length-4),y0=top+(bot-top)*mx/rng;
 return svg('svg',{viewBox:`0 0 ${w} ${hgt}`,width:'100%',style:`max-width:${w}px`},svg('line',{x1:0,x2:w,y1:y0,y2:y0,stroke:'currentColor',opacity:.25}),es.map(([k,v],i)=>{const x=6+i*(bw+4),bh=Math.max(Math.abs(v)/rng*(bot-top),1),y=v>=0?y0-bh:y0;
  return svg('g',{},svg('rect',{x,y,width:bw,height:bh,rx:2,fill:v>=0?color:neg},svg('title',{},k+': '+fmt(v))),svg('text',{x:x+bw/2,y:hgt-5,'text-anchor':'middle','font-size':9,fill:'currentColor',opacity:.65},String(k).slice(-2)),
   svg('text',{x:x+bw/2,y:v>=0?y-2:y+bh+9,'text-anchor':'middle','font-size':8,fill:'currentColor',opacity:.8},fmt(v)))}))}
function sparkline(data,{w=300,hgt=90,color='var(--acc)'}={}){const es=Object.entries(data);if(es.length<2)return h('div',{class:'mute'},'not enough data');const vs=es.map(e=>e[1]),mx=Math.max(...vs),mn=Math.min(...vs),rng=(mx-mn)||1,px=i=>6+i*(w-12)/(es.length-1),py=v=>8+(hgt-26)*(1-(v-mn)/rng);
 return svg('svg',{viewBox:`0 0 ${w} ${hgt}`,width:'100%',style:`max-width:${w}px`},svg('polyline',{points:es.map(([k,v],i)=>px(i)+','+py(v)).join(' '),fill:'none',stroke:color,'stroke-width':2}),
  es.map(([k,v],i)=>svg('circle',{cx:px(i),cy:py(v),r:2.5,fill:color},svg('title',{},k+': '+CN.format(v)))),svg('text',{x:6,y:hgt-4,'font-size':9,fill:'currentColor',opacity:.65},es[0][0]),svg('text',{x:w-6,y:hgt-4,'text-anchor':'end','font-size':9,fill:'currentColor',opacity:.65},es[es.length-1][0]+': '+CN.format(vs[vs.length-1])))}
const safeUrl=u=>/^https?:\/\//i.test(u||'')?u:'#';
function fmtYen(v){if(v==null)return '';const a=Math.abs(v);return (v<0?'-':'')+'¥'+(a>=1e12?(a/1e12).toFixed(2)+' tn':a>=1e9?(a/1e9).toFixed(1)+' bn':(a/1e6).toFixed(0)+' M')}
const GCOL={A:'#0b7a53',B:'#2f7d32',C:'#6a8a1b',D:'#b7791f',E:'#a8321f'};
function gradeStack(counts){const t=Object.values(counts||{}).reduce((a,b)=>a+b,0);if(!t)return h('div',{class:'mute'},'no signals yet');
 return h('div',{},h('div',{class:'stack'},['A','B','C','D','E'].filter(g=>counts[g]).map(g=>h('i',{style:`width:${100*counts[g]/t}%;background:${GCOL[g]}`,title:g+': '+counts[g]}))),
  h('div',{class:'small mute',style:'margin-top:3px'},['A','B','C','D','E'].filter(g=>counts[g]).map(g=>g+' '+counts[g]).join('  ·  ')))}
const trl=n=>h('span',{class:'trl',title:'TRL '+n},Array.from({length:9},(_,i)=>h('i',{class:i<n?'f':''})));

/* ---- master/detail scaffold ---- */
function split(){const list=h('div',{class:'list'}),detail=h('div',{class:'detail'});return{el:h('div',{class:'split'},list,detail),list,detail}}
let LAST_TAB=null,KEEP_TAB=null;  /* a re-render that sets KEEP_TAB=LAST_TAB reopens the same tab instead of the first one */
function tabbed(defs,start){const body=h('div'),bar=h('div',{class:'tabs'});let cur=start||(KEEP_TAB&&defs.some(d=>d[0]===KEEP_TAB)?KEEP_TAB:defs[0][0]);KEEP_TAB=null;
 const draw=async()=>{LAST_TAB=cur;bar.replaceChildren(...defs.map(([k,l])=>h('button',{class:k===cur?'on':'',onclick:()=>{cur=k;draw()}},l)));body.replaceChildren(...skeleton(1));try{const d=defs.find(x=>x[0]===cur);body.replaceChildren(await d[2]())}catch(e){body.replaceChildren(h('div',{class:'err'},String(e)))}};
 draw();return h('div',{},bar,body)}

/* ---- routing: #tab=companies&id=JP-7203 ---- */
const TABS={match:'Match',prospects:'Prospects',search:'Search',newsroom:'R-CCS news',matchmaking:'Matchmaking',companies:'Companies',teams:'Research teams',caps:'Capabilities',needs:'Needs',ai:'AI models',settings:'Settings',admin:'Status',manual:'Manual'};
const VIEWS={};let cur='match',health={},HP=new URLSearchParams();
function parseHash(){HP=new URLSearchParams(location.hash.slice(1));cur=TABS[HP.get('tab')]?HP.get('tab'):'match'}
function go(tab,params={}){const p=new URLSearchParams({tab,...params}).toString();if(location.hash.slice(1)===p){parseHash();render()}else location.hash=p}  /* same address = refresh the view (no hashchange fires) */
function nav(){$('#nav').replaceChildren(...Object.entries(TABS).map(([k,v])=>h('button',{class:k===cur?'on':'',onclick:()=>go(k)},v)))}
/* the chip names the model that really does the matching: the provider a task is routed to wins over the .env model */
function llmChip(){const L=health.llm||{},m=L.match||{},e=L.env||{};
 if(!L.any_available)return h('span',{class:'chip',onclick:()=>go('ai'),title:'No AI model is set up: matching uses the transparent heuristic. Add one in the AI models tab.'},'heuristic mode');
 const routed=Object.entries(L.tasks||{}).filter(([k,v])=>v.source==='routed');
 const txt=m.source==='routed'?'AI matching: '+m.name:'AI: '+(e.name||m.name);
 const tip=Object.entries(L.tasks||{}).map(([k,v])=>k+' → '+v.name+(v.external?' (external)':'')).join('\n')+'\n(.env default: '+(e.name||'none')+')';
 return h('span',{class:'chip',onclick:()=>go('ai'),title:tip},txt+(routed.length&&m.source==='routed'&&e.source!=='none'?' · others: '+(e.model||'default'):''))}
async function chips(){try{health=await api('/api/health')}catch(e){return}const c=health.counts;$('#ver').textContent='v'+health.version;
 const need=[];if(!health.openalex_key_set)need.push('OpenAlex key');if(!health.edinet_key_set)need.push('EDINET key');
 $('#chips').replaceChildren(...[h('span',{class:'chip'},c.teams+' teams · '+c.capabilities+' cards ('+health.approved_capabilities+' approved)'),h('span',{class:'chip'},c.needs+' needs · '+c.evidence+' research items'),
  llmChip(),health.ai_providers?h('span',{class:'chip',onclick:()=>go('ai')},health.ai_providers+' AI provider'+(health.ai_providers>1?'s':'')):null,
  need.length?h('span',{class:'chip alert',title:'Open Settings',onclick:()=>go('settings')},'⚠ missing: '+need.join(', ')):null].filter(Boolean))}
async function render(){const m=$('#main');nav();m.replaceChildren(...skeleton(2));try{const el=h('div');await VIEWS[cur](el);m.replaceChildren(...el.childNodes)}catch(e){m.replaceChildren(h('div',{class:'card err'},String(e)))}window.scrollTo(0,0)}
async function boot(){parseHash();addEventListener('hashchange',()=>{parseHash();render()});addEventListener('keydown',e=>{if(e.key==='/'&&!/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)){const q=document.querySelector('input.q');if(q){e.preventDefault();q.focus()}}});
 await Promise.all([chips(),loadArch(),loadMedia()]);if(typeof headerSearch==='function')headerSearch();render()}
/* ---- Ask AI panel (used on companies, teams, matches): the person sees and edits exactly what will be sent ---- */

/* Model picker: a <select> fed by the provider's own model list (name, context size, release date, price shown underneath). */
function fmtCtx(n){return n?(n>=1e6?(n/1e6).toFixed(n%1e6?1:0)+'M':Math.round(n/1000)+'k')+' context':''}
function modelInfo(m){return m?[m.name,fmtCtx(m.context),m.created&&'released '+m.created,m.price,m.owner&&m.owner!=='system'?m.owner:'',m.description].filter(Boolean).join(' · '):''}
function modelPicker({load,value='',onChange,compact=false,autopick=false}){
 const sel=h('select',{class:compact?'sm':''}),other=h('input',{placeholder:'type the model name',style:'display:none;margin-top:4px'}),info=h('div',{class:'small mute',style:'margin-top:3px;height:3.3em;line-height:1.6em;overflow:hidden'});
 let list=[],cur=value||'';
 const val=()=>sel.value==='__other__'?other.value.trim():(sel.value==='__none__'?'':sel.value);
 const setInfo=(...n)=>{info.replaceChildren(...n);info.title=info.textContent};
 const showInfo=()=>{const v=val();if(v&&list.length&&!list.find(m=>m.id===v))return setInfo(h('span',{class:'err'},'"'+v+'" is not a model name this provider lists: pick one from the list.'));setInfo(modelInfo(list.find(m=>m.id===v))||(list.length?list.length+' models offered by this provider':''))};
 const render=()=>{const known=new Set(list.map(m=>m.id)),chat=list.filter(m=>m.chat),oth=list.filter(m=>!m.chat),opt=m=>h('option',{value:m.id},m.id+(m.name?'  —  '+m.name:''));
  sel.replaceChildren(h('option',{value:'__none__'},list.length?'— select a model —':(cur?cur:'— no list loaded —')),
   cur&&!known.has(cur)&&list.length?h('option',{value:cur},cur+'  (current)'):null,
   chat.length?h('optgroup',{label:'Chat models ('+chat.length+')'},chat.map(opt)):null,
   oth.length?h('optgroup',{label:'Other: embedding, audio, image…'},oth.map(opt)):null,
   h('option',{value:'__other__'},'Other… (type a name)'));
  if(!list.length&&cur){sel.replaceChildren(h('option',{value:cur},cur),h('option',{value:'__other__'},'Other… (type a name)'))}
  sel.value=cur||'__none__';other.style.display='none';showInfo()};
 sel.onchange=()=>{if(sel.value==='__other__'){other.style.display='';other.focus()}else{other.style.display='none';cur=val()}showInfo();onChange&&onChange(val())};
 other.oninput=()=>onChange&&onChange(val());
 const api_={el:h('div',{},sel,other,info),value:val,set(v){cur=v||'';render()},list:()=>list,
  async reload(force){sel.style.opacity='.55';
   try{const r=await load(force);sel.style.opacity='';
    if(r.ok){list=r.models;if(autopick&&!val()){const f=list.find(m=>m.chat);if(f)cur=f.id}render();showInfo();if(autopick)onChange&&onChange(val())}
    else{list=[];render();setInfo(h('span',{class:'err'},'Could not list models: '+r.error+' — choose "Other…" to type a name.'))}
   }catch(e){sel.style.opacity='';list=[];render();setInfo(h('span',{class:'err'},String(e)))}}};
 render();return api_}
function askPanel(buildPrompt,title='Ask other AI models about this'){const d=h('details',{class:'ask'}),host=h('div');let loaded=false;
 d.append(h('summary',{},title),host);
 d.addEventListener('toggle',async()=>{if(!d.open||loaded)return;loaded=true;host.replaceChildren(...skeleton(1));
  try{const r=await api('/api/ai/providers');const ps=r.providers.filter(p=>p.enabled&&(p.key_set||!p.external));
   if(!ps.length){host.replaceChildren(h('div',{class:'mute'},'No AI provider is registered yet. '),h('a',{href:'#tab=ai'},'Register one (API key) →'));return}
   const ta=h('textarea',{style:'min-height:150px'},);ta.value=buildPrompt();const out=h('div',{class:'grid wide',style:'margin-top:10px'});
   const checks=ps.map(p=>{const ms=h('select',{class:'sm',title:'model to use'},h('option',{value:p.model||''},p.model||'(default model)'));    if(!p.builtin)(async()=>{try{const t=await api('/api/ai/providers/'+p.id+'/models');if(t.ok){const ids=t.models.filter(m=>m.chat||m.id===p.model).map(m=>m.id);if(p.model&&!ids.includes(p.model))ids.unshift(p.model);ms.replaceChildren(...ids.map(x=>h('option',{value:x,title:modelInfo(t.models.find(m=>m.id===x))},x)));ms.value=p.model||ids[0]}}catch(e){}})();
    return{p,ms,cb:h('input',{type:'checkbox'})}});if(checks[0])checks[0].cb.checked=true;
   const note=h('div',{class:'small mute'});const upd=()=>{const ext=checks.filter(c=>c.cb.checked&&c.p.external).map(c=>c.p.label);note.textContent=ext.length?'⚠ Sends the text above to external service(s): '+ext.join(', '):'Stays on this PC / local network.'};checks.forEach(c=>c.cb.addEventListener('change',upd));upd();
   const go_=h('button',{class:'pri',onclick:async e=>{const ids=checks.filter(c=>c.cb.checked).map(c=>c.p.id);if(!ids.length)return toast('Pick at least one model',true);e.target.disabled=true;out.replaceChildren(...skeleton(ids.length));
     try{const res=(await api('/api/ai/ask',{body:{prompt:ta.value,providers:ids,models:Object.fromEntries(checks.filter(c=>c.cb.checked&&!c.p.builtin&&c.ms.value).map(c=>[c.p.id,c.ms.value]))}})).results;out.replaceChildren(...res.map(aiResult))}catch(x){out.replaceChildren(h('div',{class:'err'},String(x)))}e.target.disabled=false}},'Send');
   host.replaceChildren(h('div',{class:'row',style:'margin:6px 0'},checks.map(c=>h('label',{class:'row',style:'gap:4px'},c.cb,c.p.label,c.p.builtin?(c.p.model?h('span',{class:'mute small'},c.p.model):null):c.ms,c.p.external?tag('external','warn'):tag('local','ok')))),ta,h('div',{class:'row',style:'margin-top:6px'},go_,note),out)
  }catch(e){host.replaceChildren(h('div',{class:'err'},String(e)))}});return d}
function aiResult(r){return h('div',{class:'ai-res'},h('div',{class:'row between'},h('b',{},r.label),h('span',{class:'mute small'},[r.model,r.seconds!=null?r.seconds+' s':'',r.usage&&(r.usage.output_tokens||r.usage.completion_tokens)?((r.usage.output_tokens||r.usage.completion_tokens)+' tok'):''].filter(Boolean).join(' · '))),
 r.ok?h('div',{},h('pre',{},r.text||'(empty reply)'),h('button',{class:'ghost',onclick:()=>copyText(r.text)},'Copy')):h('div',{class:'err'},r.error))}
