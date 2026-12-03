/* v0.5.4: shortcuts everywhere. AI match per pair, per-company / per-team matchmaking, result links, R-CCS newsroom. */
async function copyQuery(t){await copyText(t)}
const extA=(label,url,title,cls='lkc')=>h('a',{class:cls,href:safeUrl(url),target:'_blank',rel:'noopener noreferrer',title:title||url},label,' ↗');
const intA=(label,tab,p,title)=>h('a',{class:'lkc int',href:'#'+new URLSearchParams({tab,...p}),title:title||''},label);
/* a link that also puts text on the clipboard (the Fugaku results navigator documents no query parameters: paste the name there) */
const copyA=(l)=>h('a',{class:'lkc',href:safeUrl(l.url),target:'_blank',rel:'noopener noreferrer',title:(l.hint||l.url),onclick:()=>{if(l.copy)copyQuery(l.copy)}},l.label,' ↗');
const chipRow=(items)=>h('div',{class:'lkrow'},items.filter(Boolean));

let _GL=null;async function globalLinks(){if(!_GL){try{_GL=await api('/api/links')}catch(e){_GL=[]}}return _GL}
const _linkIds=['navigator','achievements','highlights','hpci','press','photos'];
async function resultLinks(ids=_linkIds){const g=await globalLinks();return g.filter(l=>ids.includes(l.id)).map(l=>extA(l.label,l.url,l.hint))}

/* ---- the AI match button on a pair row, plus company-wide actions ---- */
function pairActions(p,upd,reload){
 /* AI match runs as a tracked background job: the button starts it and a progress bar (step, model, seconds, ETA) appears under the row until it ends */
 let host=null;const place=btn=>{if(host&&host.isConnected)return host;host=h('div',{class:'pinline'});const row=btn.closest('.pairrow');const anchor=row&&row.querySelector('.lkrow');anchor?anchor.before(host):btn.parentElement.after(host);return host};
 const track=(btn,id,doneMsg,after)=>{const box=place(btn);btn.disabled=true;watchActivity(id,box,{onDone:async a=>{btn.disabled=false;toast(doneMsg(a));try{await after(a)}catch(e){fail(e)}setTimeout(()=>{if(host&&host.isConnected)host.remove()},5000)},
   onFail:a=>{btn.disabled=false;toast('Failed: '+(a.error||'unknown error'),true);setTimeout(()=>{if(host&&host.isConnected)host.remove()},20000)}})};
 const ai=h('button',{class:'pri',title:'Run the full match for this one pair right now with the AI model routed in the AI models tab (ignores the 14-day skip and the hourly budget). A progress bar shows each step.',onclick:async()=>{
  ai.disabled=true;try{const r=await api('/api/matchmaking/pair/ai',{body:{company_id:p.company_id,team_id:p.team_id,use_llm:true}});pokeActivity();
   track(ai,r.id,a=>{const x=a.result||{};return 'AI match done ('+(x.mode||'?')+'): quadrant '+x.quadrant+', priority '+Number(x.priority).toFixed(2)+(x.team_rank?', team rank #'+x.team_rank:'')+(x.warnings&&x.warnings.length?' — '+x.warnings[0]:'')},async()=>{await upd()})}catch(e){ai.disabled=false;fail(e)}}},'AI match now');
 const light=h('button',{class:'sec',title:'Re-score all pairs of this company without AI (instant)',onclick:async()=>{light.disabled=true;try{await api('/api/matchmaking/for',{body:{company_id:p.company_id,stage:'light'}});toast('Re-scored this company');await upd()}catch(e){fail(e)}light.disabled=false}},'Re-score company');
 const all=h('button',{class:'sec',title:'AI match the best 5 pairs of this company in the background; the progress bar shows pair by pair',onclick:async()=>{all.disabled=true;try{const r=await api('/api/matchmaking/for',{body:{company_id:p.company_id,stage:'deep',limit:5}});pokeActivity();
   track(all,r.id,a=>{const d=(a.result&&a.result.deep)||{};return 'AI matched '+(d.deep_done||0)+' of '+(d.pairs||0)+' pairs of this company'+((d.errors||[]).length?' ('+d.errors.length+' failed)':'')},async()=>{reload()})}catch(e){all.disabled=false;fail(e)}}},'AI match company\'s top 5');
 return [p.deep_match_id?h('a',{class:'btn sec',href:'#'+new URLSearchParams({tab:'match',mid:p.deep_match_id}),title:'Open the stored full match: ranking, composition, proposal'},'Open full match'):null,ai,light,all]}

/* ---- link row of a pair: every place worth a click ---- */
function pairLinks(p){
 const q=[p.team,p.pi].filter(Boolean).join(' ');
 return h('div',{class:'lkrow',style:'margin-top:6px'},
  intA('Team','teams',{id:p.team_id}),intA('Company','companies',{id:p.company_id}),
  p.best_need_id?intA('Need #'+p.best_need_id,'match',{need:p.best_need_id},'Match this need against all teams'):null,
  intA('Team news','newsroom',{team:p.team_id}),
  p.team_url?extA('R-CCS page',p.team_url):null,p.website?extA('Company site',p.website):null,
  copyA({label:'Fugaku results (AI)',url:'https://fugaku2nd.zendesk.com/hc/en-us/p/report_viewer_top',copy:q,hint:'Opens the R-CCS Supercomputer Report Navigator; the team and principal name is copied so you can paste it there'}),
  p.pi?extA('Scholar: '+p.pi,'https://scholar.google.com/scholar?q='+encodeURIComponent(p.pi),'Publications of the principal'):null)}

/* ---- a card with all shortcuts for a team or a company, shown under its header ---- */
async function teamShortcuts(t,tid){
 const [L,N]=await Promise.all([api('/api/links/team/'+encodeURIComponent(tid)).catch(()=>({links:[],query:''})),api('/api/newsroom?team='+encodeURIComponent(tid)+'&k=5').catch(()=>({items:[]}))]);
 const busy=(b,txt,fn)=>async()=>{const old=b.textContent;b.disabled=true;b.textContent=txt;try{await fn()}catch(e){fail(e)}b.disabled=false;b.textContent=old};
 const light=h('button',{class:'sec',title:'Re-score every company against all teams (no AI, instant)'},'Re-score pairs');light.onclick=busy(light,'Scoring…',async()=>{await api('/api/matchmaking/for',{body:{team_id:tid,stage:'light'}});toast('Re-scored');go('matchmaking',{q:tid})});
 const deep=h('button',{class:'pri',title:'AI match this team\'s best 5 pairs now (background)'},'AI match best pairs');const pbox=h('div');deep.onclick=async()=>{deep.disabled=true;try{const r=await api('/api/matchmaking/for',{body:{team_id:tid,stage:'deep',limit:5}});pokeActivity();pbox.className='pinline';watchActivity(r.id,pbox,{onDone:a=>{deep.disabled=false;const d=(a.result&&a.result.deep)||{};toast('AI matched '+(d.deep_done||0)+' of '+(d.pairs||0)+' pairs of this team — see Matchmaking');setTimeout(()=>{pbox.replaceChildren();pbox.className=''},5000)},onFail:a=>{deep.disabled=false;toast('Failed: '+(a.error||''),true);setTimeout(()=>{pbox.replaceChildren();pbox.className=''},20000)}})}catch(e){deep.disabled=false;fail(e)}};
 return h('div',{class:'card'},h('div',{class:'row between'},h('h3',{style:'margin:0'},'Shortcuts, press and results'),h('div',{class:'row',style:'gap:6px'},deep,light,intA('Pairs of this team','matchmaking',{q:tid}))),pbox,
  chipRow(L.links.map(copyA)),
  N.items.length?h('div',{style:'margin-top:8px'},N.items.map(newsRow)):h('div',{class:'small mute',style:'margin-top:6px'},'No R-CCS news entry names this team yet (the newsroom reads the lists every few hours; see the R-CCS news tab).'),
  N.items.length?h('div',{class:'small',style:'margin-top:4px'},intA('All news about this team','newsroom',{team:tid})):null)}
async function companyShortcuts(c){
 const L=await api('/api/links/company/'+encodeURIComponent(c.id)).catch(()=>({links:[]}));
 const busy=(b,txt,fn)=>async()=>{const old=b.textContent;b.disabled=true;b.textContent=txt;try{await fn()}catch(e){fail(e)}b.disabled=false;b.textContent=old};
 const light=h('button',{class:'sec',title:'Re-score this company against every team (no AI, instant)'},'Re-score');light.onclick=busy(light,'Scoring…',async()=>{await api('/api/matchmaking/for',{body:{company_id:c.id,stage:'light'}});toast('Re-scored');go('matchmaking',{q:c.id})});
 const deep=h('button',{class:'pri',title:'AI match this company\'s best 5 pairs now (background)'},'AI match best pairs');const pbox=h('div');deep.onclick=async()=>{deep.disabled=true;try{const r=await api('/api/matchmaking/for',{body:{company_id:c.id,stage:'deep',limit:5}});pokeActivity();pbox.className='pinline';watchActivity(r.id,pbox,{onDone:a=>{deep.disabled=false;const d=(a.result&&a.result.deep)||{};toast('AI matched '+(d.deep_done||0)+' of '+(d.pairs||0)+' pairs of this company — see Matchmaking');setTimeout(()=>{pbox.replaceChildren();pbox.className=''},5000)},onFail:a=>{deep.disabled=false;toast('Failed: '+(a.error||''),true);setTimeout(()=>{pbox.replaceChildren();pbox.className=''},20000)}})}catch(e){deep.disabled=false;fail(e)}};
 return h('div',{class:'card'},h('div',{class:'row between'},h('h3',{style:'margin:0'},'Shortcuts'),h('div',{class:'row',style:'gap:6px'},deep,light,intA('Pairs of this company','matchmaking',{q:c.id}))),pbox,chipRow(L.links.map(copyA)))}

/* host views: add the card right under the header */
const _showTeam=showTeam;showTeam=async function(tid,host,rl){await _showTeam(tid,host,rl);try{const t=(await api('/api/teams/'+tid+'/overview')).team,card=await teamShortcuts(t,tid);if(host.children[0])host.children[0].after(card)}catch(e){}};
const _showCompany=showCompany;showCompany=async function(id,host){await _showCompany(id,host);try{const c=(await api('/api/companies/'+encodeURIComponent(id))).company,card=await companyShortcuts(c);if(host.children[0])host.children[0].after(card)}catch(e){}};

/* ---- R-CCS newsroom ---- */
function newsRow(n){const img=n.has_img?mediaUrl('news',n.id,'hero')||`/api/media/news/${encodeURIComponent(n.id)}/hero`:null;
 return h('div',{class:'newsrow'},img?h('a',{class:'thumb',href:safeUrl(n.url),target:'_blank',rel:'noopener noreferrer'},h('img',{src:img,alt:'',loading:'lazy',onerror:e=>e.target.closest('.thumb').remove()})):h('div',{class:'thumb none'},n.date?n.date.slice(5):'·'),
  h('div',{},h('div',{},h('span',{class:'small mute'},n.date+' '),tag(n.source==='News'?'News':'Fugaku research','acc'),' ',h('a',{href:safeUrl(n.url),target:'_blank',rel:'noopener noreferrer',style:'font-weight:600'},n.title||n.id,' ↗')),
   n.summary?h('div',{class:'small mute',style:'margin:2px 0'},clip(n.summary,220)):null,
   n.teams.length?h('div',{class:'small'},'Teams: ',n.teams.map(t=>h('a',{href:'#tab=teams&id='+t.id,title:t.why,style:'margin-right:8px'},t.name||t.id))):null))}

VIEWS.newsroom=async m=>{
 const teams=await api('/api/teams');
 const q=h('input',{class:'q',placeholder:'Filter news…',value:HP.get('q')||''}),tm=h('select',{},h('option',{value:''},'all teams'),teams.sort((a,b)=>a.name_en.localeCompare(b.name_en)).map(t=>h('option',{value:t.id},t.name_en))),
  sr=h('select',{},h('option',{value:''},'news + research highlights'),h('option',{value:'News'},'news & announcements'),h('option',{value:'Research using Fugaku'},'research using Fugaku'));
 tm.value=HP.get('team')||'';const box=h('div'),info=h('div',{class:'small mute'});
 async function load(){box.replaceChildren(...skeleton(3));const p=new URLSearchParams({k:120});if(q.value)p.set('q',q.value);if(tm.value)p.set('team',tm.value);if(sr.value)p.set('source',sr.value);
  const d=await api('/api/newsroom?'+p),s=d.status;info.textContent=s.entries+' entries collected · '+s.linked_to_teams+' linked to teams'+(s.newest?' · newest '+s.newest:'')+(s.last_read?' · last read '+ago(s.last_read):'');
  box.replaceChildren(...(d.items.length?d.items.map(newsRow):[h('div',{class:'mute'},s.entries?'No entries match the filter.':'Nothing collected yet. The worker reads the R-CCS news and research-highlight lists every 6 hours; press Update now to start it.')]))}
 const upd=h('button',{class:'pri',onclick:async()=>{try{await api('/api/newsroom/run',{body:{}});toast('Reading the R-CCS news lists in the background (rate limited, one page per 5 s)');setTimeout(async()=>{await loadMedia();load()},45000)}catch(e){fail(e)}}},'Update now');
 [tm,sr].forEach(x=>x.addEventListener('change',load));q.addEventListener('input',debounce(load,300));
 m.append(h('div',{class:'card'},h('div',{class:'row between'},h('h2',{style:'margin:0'},'R-CCS news, press releases and research highlights'),upd),
  h('div',{class:'mute small',style:'margin:6px 0'},'Collected from the public R-CCS news list and the Fugaku "Research Highlights" list; each entry is linked to the teams, principals and members it names. Pictures are cached for use inside this tool only; they belong to RIKEN (reuse needs its permission), so always link to the entry.'),
  h('div',{class:'lkrow'},...await resultLinks(['navigator','achievements','highlights','hpci','press','news','photos','assistant'])),
  h('div',{class:'filters',style:'margin-top:8px'},q,tm,sr),info),h('div',{class:'card'},box));await load()};

/* ---- shortcut bar for the front page and the matchmaking tab ---- */
async function quickBar(){
 const run=async(stage)=>{try{await api('/api/matchmaking/run',{body:{stage}});toast('Started '+stage+' matchmaking in the background')}catch(e){fail(e)}};
 return h('div',{class:'card qbar'},h('b',{},'Quick actions'),
  h('button',{class:'pri',onclick:()=>run('both')},'Run matching now'),h('button',{class:'sec',onclick:()=>run('deep')},'AI deep-dives now'),
  intA('Matchmaking','matchmaking',{}),intA('Best pairs (AI done)','matchmaking',{}),intA('Prospects','prospects',{}),intA('R-CCS news','newsroom',{}),intA('Search','search',{}),intA('Status','admin',{}),
  h('span',{class:'qsep'}),...await resultLinks())}

const _match0=VIEWS.match;
VIEWS.match=async m=>{if(HP.get('mid')){const r=await api('/api/matches/'+encodeURIComponent(HP.get('mid')));m.append(h('div',{class:'card'},h('div',{class:'row between'},h('b',{},'Stored match #'+HP.get('mid')),h('a',{href:'#tab=matchmaking'},'← back to matchmaking'))),resultView(r));return}
 await _match0(m);try{const qb=await quickBar(),first=m.querySelector('.heroban');if(first)first.after(qb);else m.prepend(qb)}catch(e){}
 try{const d=await api('/api/newsroom?k=4');if(d.items.length){const ps0=photoStrip();const tail=[...m.children].find(x=>x.querySelector&&x.querySelector('.mosaic'));const card=h('div',{class:'card'},h('div',{class:'row between'},h('h2',{},'Latest from R-CCS'),h('a',{href:'#tab=newsroom'},'all news →')),d.items.map(newsRow));tail?tail.before(card):m.append(card);if(ps0)card.after(ps0)}}catch(e){}};
const _mm0=VIEWS.matchmaking;
VIEWS.matchmaking=async m=>{await _mm0(m);try{m.prepend(await quickBar())}catch(e){}};

/* ---- photographs from the R-CCS photo gallery (cached copies, shown beside a link: RIKEN's permission is needed to reuse them) ---- */
function photoStrip(){
 const ph=Object.entries(MEDIA.site.rccs||{}).filter(([r])=>/^photo\d+$/.test(r)).sort((a,b)=>parseInt(a[0].slice(5))-parseInt(b[0].slice(5)));
 if(!ph.length)return null;
 return h('div',{class:'card'},h('div',{class:'row between'},h('h2',{style:'margin:0'},'R-CCS photo gallery'),extA('Open the gallery','https://www.r-ccs.riken.jp/en/outreach/photos/','Use, reproduction or modification of these photos needs RIKEN\'s permission')),
  h('div',{class:'photos'},ph.map(([r,m])=>h('a',{href:'https://www.r-ccs.riken.jp/en/outreach/photos/',target:'_blank',rel:'noopener noreferrer',title:m.label||''},h('img',{src:`/api/media/site/rccs/${r}?v=${m.v}`,alt:m.label||'',loading:'lazy',onerror:e=>e.target.closest('a').remove()})))),
  h('div',{class:'small mute',style:'margin-top:4px'},'Cached for display inside this tool only. The photographs belong to RIKEN: using or reproducing them elsewhere requires its permission.'))}
const _news0=VIEWS.newsroom;
VIEWS.newsroom=async m=>{await _news0(m);const ps=photoStrip();if(ps)m.append(ps)};
