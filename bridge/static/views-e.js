/* Front page: banner with the R-CCS pictures, live figures, the best matches drawn as a network, and the organisation as a mosaic of principals. */
function sv(tag,attrs={},...kids){const e=document.createElementNS(SVGNS,tag);for(const[k,v]of Object.entries(attrs||{}))if(v!=null&&v!==false)e.setAttribute(k,v);for(const c of kids.flat(3)){if(c==null||c===false)continue;e.append(c.nodeType?c:document.createTextNode(String(c)))}return e}
const clip=(s,n)=>{s=String(s||'');return s.length>n?s.slice(0,n-1)+'…':s};

/* abstract interconnect lattice (the look of a torus/mesh network): three offset layers of nodes, a few of them pulsing; pure SVG + CSS, no network needed */
function heroArt(){
 const W=1200,H=330,svg=sv('svg',{viewBox:`0 0 ${W} ${H}`,preserveAspectRatio:'xMidYMid slice',class:'heroart','aria-hidden':'true'});
 svg.append(sv('defs',{},
  sv('linearGradient',{id:'hg',x1:0,y1:0,x2:1,y2:1},sv('stop',{offset:'0','stop-color':'#08112b'}),sv('stop',{offset:'.55','stop-color':'#13307a'}),sv('stop',{offset:'1','stop-color':'#2f5bff'})),
  sv('radialGradient',{id:'hglow',cx:'.78',cy:'.2',r:'.7'},sv('stop',{offset:'0','stop-color':'#8fb0ff','stop-opacity':'.55'}),sv('stop',{offset:'1','stop-color':'#8fb0ff','stop-opacity':'0'}))));
 svg.append(sv('rect',{width:W,height:H,fill:'url(#hg)'}),sv('rect',{width:W,height:H,fill:'url(#hglow)'}));
 const L=[],cols=15,rows=5;
 for(let k=0;k<3;k++){const pts=[];for(let j=0;j<rows;j++)for(let i=0;i<cols;i++)pts.push([60+i*80+k*26,52+j*58+k*17+Math.sin(i*.55+k*1.7+j*.3)*9]);L.push(pts)}
 const g=sv('g',{class:'lattice'});
 L.forEach((pts,k)=>{const op=[.22,.15,.1][k];
  for(let j=0;j<rows;j++)for(let i=0;i<cols;i++){const a=pts[j*cols+i];
   if(i<cols-1){const b=pts[j*cols+i+1];g.append(sv('line',{x1:a[0],y1:a[1],x2:b[0],y2:b[1],stroke:'#cfe0ff','stroke-opacity':op}))}
   if(j<rows-1){const b=pts[(j+1)*cols+i];g.append(sv('line',{x1:a[0],y1:a[1],x2:b[0],y2:b[1],stroke:'#cfe0ff','stroke-opacity':op}))}
   if(k<2&&(i+j)%3===0){const b=L[k+1][j*cols+i];g.append(sv('line',{x1:a[0],y1:a[1],x2:b[0],y2:b[1],stroke:'#9db8ff','stroke-opacity':.12,'stroke-dasharray':'2 4'}))}
   g.append(sv('circle',{cx:a[0],cy:a[1],r:k===0?2.2:1.6,fill:'#e6efff','fill-opacity':op*2.2,class:(i*7+j*3+k)%11===0?'pulse p'+((i+j)%4):null}))}});
 svg.append(g);
 [[980,60,170],[980,60,120],[980,60,70]].forEach(([x,y,r],n)=>svg.append(sv('ellipse',{cx:x,cy:y+120,rx:r*1.9,ry:r*.55,fill:'none',stroke:'#cfe0ff','stroke-opacity':.18-n*.04,class:'orbit o'+n})));
 return svg}

function slideshow(){
 const heroes=Object.entries(MEDIA.site.rccs||{}).filter(([r])=>/^hero\d+$/.test(r)).sort((a,b)=>parseInt(a[0].slice(4))-parseInt(b[0].slice(4)));
 if(!heroes.length)return null;
 const box=h('div',{class:'slides'}),cap=h('div',{class:'cap2'}),dots=h('div',{class:'dots'});let n=0,timer=null;
 const imgs=heroes.map(([r,m],i)=>{const im=h('img',{src:`/api/media/site/rccs/${r}?v=${m.v}`,alt:m.label||'',class:i?'':'on'});im.addEventListener('error',()=>im.remove());return im});
 const dotEls=heroes.map((_,i)=>h('button',{class:'dot'+(i?'':' on'),title:'picture '+(i+1),onclick:()=>show(i,true)}));
 function show(i,manual){n=(i+imgs.length)%imgs.length;imgs.forEach((x,k)=>x.classList.toggle('on',k===n));dotEls.forEach((x,k)=>x.classList.toggle('on',k===n));cap.textContent=heroes[n][1].label||'';if(manual){clearInterval(timer);timer=setInterval(()=>show(n+1),7000)}}
 box.append(imgs,h('div',{class:'shade'}),cap,dots);dots.append(dotEls);cap.textContent=heroes[0][1].label||'';
 if(imgs.length>1){timer=setInterval(()=>{if(!document.body.contains(box)){clearInterval(timer);return}show(n+1)},7000)}
 return box}

function stat(v,l){return h('div',{class:'hstat'},h('b',{},v),h('span',{},l))}

/* the best promising pairs as a bipartite network: teams (principal portrait) on the left, companies (logo) on the right */
function matchNetwork(pairs){
 const top=pairs.filter(p=>p.light_score>0).slice(0,14),tIds=[],cIds=[];top.forEach(p=>{if(!tIds.includes(p.team_id))tIds.push(p.team_id);if(!cIds.includes(p.company_id))cIds.push(p.company_id)});
 const T=tIds.slice(0,8),C=cIds.slice(0,8),W=900,H=Math.max(T.length,C.length)*46+30,y=(i,n)=>20+(H-40)*(n<2?.5:i/(n-1)),tx=262,cx=618;
 const svg=sv('svg',{viewBox:`0 0 ${W} ${H}`,class:'net',role:'img','aria-label':'Best matches between R-CCS teams and companies'});
 const tName={},cName={};top.forEach(p=>{tName[p.team_id]=p.team||p.team_id;cName[p.company_id]=p.company});
 const defs=sv('defs');svg.append(defs);
 top.filter(p=>T.includes(p.team_id)&&C.includes(p.company_id)).forEach(p=>{const a=y(T.indexOf(p.team_id),T.length),b=y(C.indexOf(p.company_id),C.length),done=p.deep&&!p.deep.error;
  svg.append(sv('path',{d:`M${tx+22},${a} C${W/2},${a} ${W/2},${b} ${cx-44},${b}`,fill:'none',class:'edge'+(done?' deep':''),'stroke-width':1.2+p.light_score*6},sv('title',{},`${p.company} ↔ ${p.team||p.team_id}: ${Math.round(p.light_score*100)}/100${done?' · AI deep-dive done':''}`)))});
 const node=(kind,id,name,x,yy,left)=>{const cid='c'+kind+x+Math.round(yy),u=mediaUrl(kind,id,mediaRole(kind));
  defs.append(sv('clipPath',{id:cid},sv('circle',{cx:x,cy:yy,r:20})));
  const gEl=sv('g',{class:'nd',tabindex:0});gEl.addEventListener('click',()=>go(kind==='team'?'teams':'companies',{id}));
  if(kind==='team'){gEl.append(sv('circle',{cx:x,cy:yy,r:22,fill:u?'#fff':`hsl(${hue(id)} 55% 42%)`,stroke:'#fff','stroke-width':2}));
   if(u)gEl.append(sv('image',{href:u,x:x-20,y:yy-20,width:40,height:40,'clip-path':`url(#${cid})`,preserveAspectRatio:'xMidYMid slice'}));else gEl.append(sv('text',{x,y:yy+5,'text-anchor':'middle',class:'ini'},initialOf(name)))}
  else{gEl.append(sv('rect',{x:x-44,y:yy-20,width:88,height:40,rx:9,fill:u?'#fff':`hsl(${hue(id)} 55% 42%)`,stroke:'#fff','stroke-width':2}));
   if(u)gEl.append(sv('image',{href:u,x:x-40,y:yy-17,width:80,height:34,preserveAspectRatio:'xMidYMid meet'}));else gEl.append(sv('text',{x,y:yy+5,'text-anchor':'middle',class:'ini'},initialOf(name)))}
  gEl.append(sv('text',{x:left?x-32:x+54,y:yy+4,'text-anchor':left?'end':'start',class:'lbl'},clip(name,left?30:26)),sv('title',{},name));svg.append(gEl)};
 T.forEach((id,i)=>node('team',id,tName[id],tx,y(i,T.length),true));C.forEach((id,i)=>node('company',id,cName[id],cx,y(i,C.length),false));
 return svg}

/* the organisation as a mosaic: each division with the portraits of its team principals */
function orgMosaic(tree){
 return h('div',{class:'mosaic'},tree.filter(d=>d.teams.length).map(d=>h('div',{class:'mdiv'},h('div',{class:'mt'},d.name_en,h('span',{class:'mute small'},' · '+d.teams.length)),
  h('div',{class:'mfaces'},d.teams.slice(0,14).map(t=>h('a',{href:'#tab=teams&id='+t.id,title:mdash(t.name_en,t.pi)},avatar(t.pi||t.name_en,t.id,'team'))),d.teams.length>14?h('span',{class:'mute small'},'+'+(d.teams.length-14)):null))))}

async function heroBanner(){
 const [st,pairs,tree]=await Promise.all([api('/api/matchmaking'),api('/api/matchmaking/pairs?promising=true&k=40'),api('/api/org')]);
 const lm=MEDIA.site.rccs&&MEDIA.site.rccs.logo,nT=tree.reduce((a,d)=>a+d.teams.length,0),slides=slideshow();
 const left=h('div',{class:'hl'},lm?h('div',{class:'hlogo'},h('img',{src:`/api/media/site/rccs/logo?v=${lm.v}`,alt:'RIKEN R-CCS',onerror:e=>e.target.remove()})):null,
  h('h1',{},'R-CCS Bridge'),h('div',{class:'tag1'},'Matching the research of RIKEN R-CCS with what industry needs'),
  h('div',{class:'hstats'},stat(nT,'teams & units'),stat(st.companies,'companies matched'),stat(st.promising,'promising pairs'),stat(st.deep_done,'AI deep-dives'),stat(st.deep_hour+'/'+st.deep_budget,'dives this hour')),
  h('div',{class:'hs small'},st.last_light?'Last light match '+ago(st.last_light.finished||st.last_light.started):'No match run yet',st.last_deep?' · last deep-dive '+ago(st.last_deep.finished||st.last_deep.started):''));
 const banner=h('div',{class:'heroban'},heroArt(),h('div',{class:'hgrid'},left,slides?h('div',{class:'hr'},slides):null));
 const netCard=h('div',{class:'card'},h('div',{class:'row between'},h('h2',{},'Best matches right now'),h('a',{href:'#tab=matchmaking'},'all matches →')),
  pairs.length?[matchNetwork(pairs),h('div',{class:'mute small'},'Line width = light-match score; blue lines have an AI deep-dive. Click a team or company to open it.')]:h('div',{class:'mute'},'No promising pairs yet. The scheduler runs the light match daily and the deep-dive every few minutes; or press “Run both now” on the Matchmaking tab.'));
 const org=h('div',{class:'card'},h('h2',{},'R-CCS at a glance'),orgMosaic(tree),Object.keys(MEDIA.team).length?null:h('div',{class:'mute small',style:'margin-top:6px'},'Principal portraits appear here as the worker reads the team pages (hourly, rate limited).'));
 return [banner,netCard,org]}

const _matchView=VIEWS.match;
VIEWS.match=async m=>{try{m.append(...await heroBanner())}catch(e){}await _matchView(m)};
