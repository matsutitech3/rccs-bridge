/* Search, Matchmaking, Schedule (Status) and header search. No innerHTML: everything goes through h() as text nodes. */
const fmtTs=ts=>ts?new Date(ts*1000).toLocaleString([], {year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}):'never';
const stamp=(label,ts)=>h('span',{class:'small mute',title:ts?new Date(ts*1000).toISOString():'never run'},label+' '+fmtTs(ts)+(ts?' ('+ago(ts)+')':''));
const inTime=ts=>{if(!ts)return '–';const s=ts-Date.now()/1000;if(s<=60)return 'due now';return s<5400?'in '+Math.round(s/60)+' min':s<172800?'in '+(s/3600).toFixed(1)+' h':'in '+Math.round(s/86400)+' d'};
const REVIEW_COL={new:'acc',seen:'',starred:'ok',dismissed:'warn'};

/* ---- link a search hit to its page ---- */
function hitTarget(it){const x=it.extra||{};
 if(it.kind==='team')return ['teams',{id:it.ref}];
 if(it.kind==='capability'||it.kind==='paper')return x.team_id?['teams',{id:x.team_id}]:['caps',{}];
 if(it.kind==='company')return ['companies',{id:it.ref}];
 if(it.kind==='press')return ['newsroom',{q:it.title.slice(0,40)}];
 if(it.kind==='need')return ['needs',{}];
 return ['companies',{}]}
function hitSnippet(parts){return h('div',{class:'small',style:'margin:3px 0'},(parts||[]).map(([t,hit])=>hit?h('mark',{},t):t))}
const KIND_TAG={team:'Team / unit',capability:'Card',paper:'Paper',company:'Company',need:'Need',news:'News',press:'R-CCS news'};

VIEWS.search=async m=>{const q=h('input',{class:'q',style:'width:100%;font-size:16px;padding:9px',placeholder:'Search teams, units, cards, papers, companies, needs, news…  (English or 日本語)',value:HP.get('q')||''});
 const kinds=['team','capability','paper','company','need','news','press'],sel=new Set(HP.get('kinds')?HP.get('kinds').split(','):[]);
 const bar=h('div',{class:'row',style:'gap:6px;margin:8px 0'},kinds.map(k=>{const b=h('button',{class:sel.has(k)?'pri':'sec',onclick:()=>{sel.has(k)?sel.delete(k):sel.add(k);b.className=sel.has(k)?'pri':'sec';run()}},KIND_TAG[k]);return b}),h('span',{class:'small mute'},'(none selected = everything)'));
 const out=h('div'),info=h('div',{class:'small mute'});
 async function run(){const t=q.value.trim();history.replaceState(null,'','#'+new URLSearchParams({tab:'search',q:t,...(sel.size?{kinds:[...sel].join(',')}:{})}));
  if(!t){out.replaceChildren(h('div',{class:'mute'},'Type to search. Words are matched as prefixes; Japanese is matched by character pairs, so 気候 finds 気候モデル. If nothing matches all words, any word is accepted.'));info.textContent='';return}
  out.replaceChildren(...skeleton(3));let d;try{d=await api('/api/search?'+new URLSearchParams({q:t,k:120,per_kind:12,...(sel.size?{kinds:[...sel].join(',')}:{})}))}catch(e){out.replaceChildren(h('div',{class:'err'},String(e)));return}
  info.textContent=d.total+' hits · '+d.took_ms+' ms'+(d.relaxed?' · no item contains every word, showing items with any of them':'');
  out.replaceChildren(...(d.groups.length?d.groups.map(g=>h('div',{class:'card'},h('h3',{},g.label+' ('+g.n+')'),g.items.map(it=>{const[tab,p]=hitTarget(it);
   return h('div',{style:'padding:7px 0;border-bottom:1px solid var(--line)'},h('div',{class:'row between'},h('a',{href:'#'+new URLSearchParams({tab,...p}),style:'font-weight:600'},it.title),h('span',{},tag(KIND_TAG[it.kind]),' ',stamp('updated',it.updated))),
    hitSnippet(it.snippet),it.url&&/^https?:/.test(it.url)?h('div',{class:'small'},h('a',{href:it.url,target:'_blank',rel:'noopener noreferrer'},it.url)):null)}),g.n>g.items.length?h('div',{class:'small mute'},'… '+(g.n-g.items.length)+' more in this group; narrow with the filters above'):null)):[h('div',{class:'mute'},'No results.')]))}
 q.addEventListener('input',debounce(run,300));m.append(h('div',{class:'card'},q,bar,info),out);await run();q.focus()};

/* ---- header search box ---- */
function headerSearch(){const i=h('input',{class:'q',placeholder:'Search everything…',style:'width:220px;margin-left:12px',onkeydown:e=>{if(e.key==='Enter'&&i.value.trim())go('search',{q:i.value.trim()})}});const hd=document.querySelector('header');if(hd&&!hd.querySelector('.hs')){i.classList.add('hs');hd.insertBefore(i,document.getElementById('chips'))}}

/* ---- matchmaking ---- */
function pairRow(p,reload,showTeam=true){const d=p.deep;
 /* after an action only this row is refreshed in place: the page, its tab and the scroll position stay where they are */
 const upd=async()=>{try{const L=await api('/api/matchmaking/pairs?company='+encodeURIComponent(p.company_id)+'&k=200');const f=L.find(x=>x.team_id===p.team_id);if(f){card.replaceWith(pairRow(f,reload,showTeam));return}}catch(e){}reload()};
 const card=h('div',{class:'card pairrow',style:'margin:6px 0;padding:10px'},h('div',{class:'row between'},h('div',{class:'row',style:'gap:8px;flex-wrap:nowrap'},h('div',{class:'avpair'},avatar(p.company,p.company_id,'company'),avatar(p.team||p.team_id,p.team_id,'team')),h('div',{},
   h('a',{href:'#tab=companies&id='+encodeURIComponent(p.company_id),style:'font-weight:600'},p.company),' ↔ ',h('a',{href:'#tab=teams&id='+p.team_id,style:'font-weight:600'},p.team||p.team_id),
   p.promising?' ':null,p.promising?tag('promising','ok'):null,' ',tag(p.review,REVIEW_COL[p.review]||''))),h('div',{style:'text-align:right'},h('b',{},(p.light_score*100).toFixed(0)),h('span',{class:'small mute'},' / 100 light'))),
  h('div',{class:'meta'},(p.shared||[]).slice(0,5).map(a=>archChip(a)),tag('coverage '+Math.round((p.coverage||0)*100)+'%'),tag('text '+Math.round((p.text_sim||0)*100)+'%'),tag(p.n_signals+' signals')),
  h('div',{class:'small',style:'margin-top:4px'},stamp('light match',p.light_at),' · ',
   d&&!d.error?h('span',{},tag('AI deep-dive'+(d.mode?' ('+d.mode+')':''),'acc'),d.hypothesis_only?tag('hypothesis only','syn'):null,' quadrant ',h('b',{},d.quadrant||'?'),' · priority ',(d.priority??0).toFixed?d.priority.toFixed(2):d.priority,d.team_rank?' · team rank #'+d.team_rank:'',d.topic?' · '+d.topic:'',' · ',stamp('deep',p.deep_at)):
   d&&d.error?h('span',{class:'err'},'deep-dive failed ('+d.error.slice(0,80)+') · ',stamp('tried',p.deep_at)):p.promising?h('span',{class:'mute'},'deep-dive queued'):h('span',{class:'mute'},'below threshold: no deep-dive')),
  h('div',{class:'row',style:'margin-top:6px;gap:6px'},['starred','seen','dismissed'].map(r=>h('button',{class:p.review===r?'pri':'sec',onclick:async()=>{try{await api('/api/matchmaking/review',{body:{company_id:p.company_id,team_id:p.team_id,review:p.review===r?'new':r}});upd()}catch(e){fail(e)}}},r==='starred'?'★ star':r)),pairActions(p,upd,reload)),
  pairLinks(p));return card}

VIEWS.matchmaking=async m=>{const st=await api('/api/matchmaking');const only=h('select',{},h('option',{value:'1'},'promising only'),h('option',{value:''},'all pairs')),rv=h('select',{},h('option',{value:''},'any review state'),['new','seen','starred','dismissed'].map(x=>h('option',{value:x},x))),
  q=h('input',{class:'q',placeholder:'Filter by team or company id…',value:HP.get('q')||''}),box=h('div');let tm=null;
 const run=async stage=>{try{await api('/api/matchmaking/run',{body:{stage}});toast('Started '+stage+' matchmaking in the background');setTimeout(()=>render(),4000)}catch(e){fail(e)}};
 async function load(){box.replaceChildren(...skeleton(3));const p=new URLSearchParams({k:150});if(only.value)p.set('promising','true');if(rv.value)p.set('review',rv.value);
  const tq=q.value.trim();if(tq){if(/^[A-Z]{2}-/.test(tq))p.set('company',tq);else p.set('team',tq)}
  const d=await api('/api/matchmaking/pairs?'+p);box.replaceChildren(...(d.length?d.map(x=>pairRow(x,load)):[h('div',{class:'mute'},st.pairs?'No pairs match the filter.':'No matches yet. Lightweight matching needs companies with real (non-synthetic) signals and teams with archetypes; run it once from Status or press the button above.')]))}
 [only,rv].forEach(x=>x.addEventListener('change',load));q.addEventListener('input',debounce(load,350));
 const kv=(k,v)=>h('div',{class:'kpi'},h('div',{class:'mute small'},k),h('div',{style:'font-size:20px;font-weight:600'},v));
 m.append(h('div',{class:'card'},h('h2',{},'Matchmaking: teams and units × companies'),
  h('div',{class:'mute small'},'Stage 1 (light, no AI, no network): every company with real signals is scored against every team/unit, the best few teams are kept per company. Stage 2 (deep): pairs at or above the threshold automatically get a full AI match (heuristic if no AI model is configured), within an hourly budget. A pair already dug is skipped as redundant until its team cards or the strongest company signals change significantly, or its refresh interval has passed. Nothing here contacts anyone; starring a pair is the human gate.'),
  h('div',{class:'grid',style:'margin-top:8px'},kv('Pairs',st.pairs),kv('Promising',st.promising+' (≥ '+st.threshold+')'),kv('Deep-dives done',st.deep_done),kv('Deep-dives, last hour',st.deep_hour+' / '+st.deep_budget),kv('Queue',(st.deep_queue.fresh+st.deep_queue.changed+st.deep_queue.retry+st.deep_queue.upgrade+st.deep_queue.stale)+' waiting · '+st.deep_queue.redundant+' redundant'),kv('Companies',st.companies),kv('Teams / units',st.teams)),
  h('div',{style:'margin:8px 0'},h('div',{},stamp('Last light match',st.last_light&&st.last_light.finished||st.last_light&&st.last_light.started)),h('div',{},stamp('Last AI deep-dive',st.last_deep&&st.last_deep.finished||st.last_deep&&st.last_deep.started),h('span',{class:'mute small'},'  · wakes every '+st.deep_interval+' (Settings → Matchmaking) · unchanged pairs skipped for '+st.deep_refresh_days+' days')),
   st.ai_available?null:h('div',{class:'warnbox small'},'No AI model is configured: deep-dives run in heuristic mode and are upgraded automatically once one is available (AI models tab).')),
  h('div',{class:'row',style:'gap:6px'},h('button',{class:'pri',onclick:()=>run('both')},'Run both now'),h('button',{class:'sec',onclick:()=>run('light')},'Light pass only'),h('button',{class:'sec',onclick:()=>run('deep')},'Deep-dive only'))),
  h('div',{class:'card'},h('div',{class:'filters'},only,rv,q),box));await load()};
