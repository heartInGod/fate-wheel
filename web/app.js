/* fate-wheel 控制台页面逻辑（入口 web/console.html）。 */
/* 数据全部经网页服务 fw-web 的接口按页签读取：GET /api/console/<portfolio|watch|core|logs|operations>，
   后端每次请求现读台账 / 数据库 / 缓存（src/fw/console.py）。各页签返回的字段合并进全局 D。
   切换页签和每分钟会带 If-None-Match 重新请求当前页签用到的数据，返回 304（没变化）就不重画。 */
const D = {};
const DATA_TAGS = {};
const SECTIONS = ['portfolio', 'watch', 'core', 'logs', 'operations'];
let dataAt = null;
async function fetchSections(names){
  const changed = [];
  await Promise.all(names.map(async n => {
    const r = await fetch('/api/console/' + n, {cache: 'no-store', headers: DATA_TAGS[n] ? {'If-None-Match': DATA_TAGS[n]} : {}});
    if(r.status === 304) return;
    if(!r.ok) throw new Error(n + '：HTTP ' + r.status);
    const body = await r.json();
    DATA_TAGS[n] = r.headers.get('ETag');
    Object.assign(D, body);
    changed.push(n);
  }));
  dataAt = new Date();
  return changed;
}
async function loadConsoleData(){
  const view = document.getElementById('view');
  if(location.protocol === 'file:'){
    view.innerHTML = '<div class="card empty"><b>需要通过网页服务打开</b>控制台数据由网页服务 fw-web 按请求读取。请在 WSL 里运行 <code>fw start</code>，再用 <code>fw view</code> 打开（http://localhost:8765/web/console.html）。</div>';
    return false;
  }
  view.innerHTML = '<div class="card section empty">读取中…</div>';
  try{
    await fetchSections(SECTIONS);
    return true;
  }catch(e){
    view.innerHTML = '<div class="card empty"><b>数据加载失败</b>' + String(e && e.message || e) +
      '<br>请确认网页服务在运行（<code>fw start</code>），服务日志：<code>journalctl -u fw-web -n 50</code>。</div>';
    return false;
  }
}

(async function(){
"use strict";
if(!(await loadConsoleData()))return;

/* ---------------- utils ---------------- */
const $=s=>document.querySelector(s);
function thTags(t){if(!t)return '';let o='';
  if(t.proposal)o+=`<span class="tag warn" title="${esc('建议：'+t.proposal.stance+'｜'+t.proposal.reason)}">📌待确认</span>`;
  if(t.invalid&&t.invalid.length)o+=`<span class="tag warn" title="前提存疑/失效：${esc(t.invalid.join(','))}">前提${t.premises.some(p=>t.invalid.includes(p.id)&&p.status==='失效')?'失效':'存疑'}</span>`;
  else if(t.stale&&t.stale.length)o+=`<span class="tag" title="超期或未核实：${esc(t.stale.join(','))}">待核实</span>`;
  return o}
function thBox(t,code){if(!t)return '';
  const st={'成立':'ok','失效':'new','存疑':'warn','待核实':''};
  const ps=(t.premises||[]).map(p=>`<div class="pr"><b>${esc(p.id)}</b><span class="tag ${st[p.status]||''}">${esc(p.status||'待核实')}</span><span style="flex:1">[${esc(p.kind||'-')}] ${esc(p.text)}${p.evidence?` <span class="ev">— ${esc(p.evidence)}</span>`:''}</span><span class="small muted">${p.age_days==null?'未核实':p.age_days+' 天前'}${p.stale?' ⚠':''}</span></div>`).join('');
  const ch=t.changed;const rv=t.reverted;
  const pr=(ch?`<div class="prop">📌 定位已自动调整（${esc((ch.date||'').slice(5))}，${esc(ch.by||'')}）：${esc(ch.from||'-')} → <b>${esc(ch.stance)}</b>${ch.reason?`<br><span class="small">${esc(ch.reason)}</span>`:''}<br><span class="small muted">不同意可撤回：python3 thesis.py revert ${esc(code||'代码')}</span></div>`:'')
    +(rv?`<div class="prop">↩ 已撤回自动调整（${esc((rv.date||'').slice(5))}）：恢复为 <b>${esc(rv.restored||'-')}</b>${rv.reason?`｜${esc(rv.reason)}`:''}</div>`:'')
    +(t.proposal?`<div class="prop">📌 未执行的建议：→ <b>${esc(t.proposal.stance)}</b>（${esc(t.proposal.date||'')}）${esc(t.proposal.reason||'')}</div>`:'');
  return `<div class="thesis">${ps||'<span class="muted">（未登记前提）</span>'}${pr}</div>`}
function cmBox(rows){if(!rows||!rows.length)return '';
  const pc=v=>isNum(v)?`<span class="${cls(v)}">${sign(v)}${v.toFixed(2)}%</span>`:'-';
  return `<div class="thesis"><div class="small muted" style="margin-bottom:4px">关联商品价格（盘前快照缓存）</div>${rows.map(r=>`<div class="pr"><b style="min-width:9em">${esc(r.name)}</b><span class="num">${esc(r.last)}</span><span class="small muted">${esc(r.unit)} · ${esc((r.date||'').slice(5))}</span><span style="flex:1"></span><span class="small">1日 ${pc(r.chg_1d)} · 1周 ${pc(r.chg_1w)} · 1月 ${pc(r.chg_1m)} · 30日区间 ${esc(r.lo_1m)}~${esc(r.hi_1m)}</span></div>`).join('')}</div>`}

const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const nstat=x=>(x&&(x.notify||x.feishu))||'';  // 日志段 / 提醒的通知状态（兼容旧字段 feishu）；分析日志、操作日志、个股详情共用
const isNum=v=>typeof v==='number'&&isFinite(v);
const cls=v=>!isNum(v)||v===0?'flat':v>0?'up':'down';
const sign=v=>isNum(v)&&v>0?'+':'';
const fx=(v,d=2)=>isNum(v)?v.toFixed(d):'-';
const pct=(v,d=2)=>isNum(v)?sign(v)+v.toFixed(d)+'%':'-';
const money=(v,d=2)=>{if(!isNum(v))return'-';const a=Math.abs(v);return a>=1e8?(v/1e8).toFixed(2)+'亿':a>=1e4?(v/1e4).toFixed(d)+'万':v.toFixed(d)};
const yuan=v=>isNum(v)?v.toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2}):'-';
const priceDigits=s=>s.market!=='hk'&&s.snap&&s.snap.is_etf?3:(s.code[0]==='1'||s.code[0]==='5')&&s.market!=='hk'?3:2;
const today=new Date(Date.now()-new Date().getTimezoneOffset()*6e4).toISOString().slice(0,10);
const num=v=>{const n=parseFloat(v);return isFinite(n)?n:null};

/* ---------------- mini markdown ---------------- */
function inline(s){
  s=esc(s);
  s=s.replace(/`([^`]+)`/g,'<code>$1</code>');
  s=s.replace(/\*\*([^*]+)\*\*/g,'<strong>$1</strong>');
  s=s.replace(/\[([^\]]+)\]\((https?:[^)\s]+)\)/g,'<a href="$2" target="_blank" rel="noopener">$1</a>');
  s=s.replace(/(^|[\s（(])(https?:\/\/[^\s<）)]+)/g,'$1<a href="$2" target="_blank" rel="noopener">$2</a>');
  return s;
}
function mdList(lines){
  const root={children:[],indent:-1},stack=[root];
  for(const l of lines){
    const m=l.match(/^(\s*)([-*]|\d+\.)\s+(.*)$/);
    if(!m){const last=stack[stack.length-1];if(last.text!==undefined)last.text+=' '+l.trim();continue}
    const node={indent:m[1].length,text:m[3],ordered:/\d/.test(m[2]),children:[]};
    while(stack.length>1&&stack[stack.length-1].indent>=node.indent)stack.pop();
    stack[stack.length-1].children.push(node);stack.push(node);
  }
  const render=ns=>{if(!ns.length)return'';const t=ns[0].ordered?'ol':'ul';return `<${t}>`+ns.map(n=>`<li>${inline(n.text)}${render(n.children)}</li>`).join('')+`</${t}>`};
  return render(root.children);
}
function md(src){
  const L=String(src||'').replace(/\r/g,'').split('\n');let h='',i=0;
  const isList=l=>/^\s*([-*]|\d+\.)\s+/.test(l);
  while(i<L.length){
    const l=L[i];
    if(/^\s*```/.test(l)){const b=[];i++;while(i<L.length&&!/^\s*```/.test(L[i]))b.push(L[i++]);i++;h+=`<pre><code>${esc(b.join('\n'))}</code></pre>`;continue}
    const hm=l.match(/^(#{1,6})\s+(.*)/);
    if(hm){const n=Math.min(hm[1].length+1,6);h+=`<h${n}>${inline(hm[2])}</h${n}>`;i++;continue}
    if(/^\s*\|/.test(l)){
      const rows=[];while(i<L.length&&/^\s*\|/.test(L[i]))rows.push(L[i++]);
      const cells=r=>r.trim().replace(/^\|/,'').replace(/\|$/,'').split('|').map(c=>c.trim());
      const body=rows.slice(1).filter(r=>!/^\s*\|[\s:|-]+\|?\s*$/.test(r));
      h+='<div class="tbl-wrap"><table class="md-table"><thead><tr>'+cells(rows[0]).map(c=>`<th>${inline(c)}</th>`).join('')+'</tr></thead><tbody>'+
        body.map(r=>'<tr>'+cells(r).map(c=>`<td>${inline(c)}</td>`).join('')+'</tr>').join('')+'</tbody></table></div>';continue}
    if(/^>\s?/.test(l)){const b=[];while(i<L.length&&/^>\s?/.test(L[i]))b.push(L[i++].replace(/^>\s?/,''));h+=`<blockquote>${inline(b.join(' '))}</blockquote>`;continue}
    if(isList(l)){const b=[];while(i<L.length&&(isList(L[i])||(/^\s{2,}\S/.test(L[i])&&!/^\s*```/.test(L[i]))))b.push(L[i++]);h+=mdList(b);continue}
    if(!l.trim()){i++;continue}
    const b=[];while(i<L.length&&L[i].trim()&&!/^(#{1,6}\s|\s*\||>|\s*```)/.test(L[i])&&!isList(L[i]))b.push(L[i++]);
    h+=`<p>${inline(b.join(' '))}</p>`;
  }
  return h;
}

/* ---------------- state ---------------- */
const S={live:{},liveIdx:{},rate:D.hkd_cny||0.85,liveAt:null,liveOk:false,auto:true,timer:null,sort:{k:'mv',asc:false},klines:{},hf:'all',sf:'all'};
const IDX_NAMES={sh000001:'上证指数',sz399001:'深证成指',sz399006:'创业板指',sh000688:'科创50',hkHSI:'恒生指数',hkHSTECH:'恒生科技',usNDX:'纳斯达克100',usIXIC:'纳斯达克',usINX:'标普500',usDJI:'道琼斯'};
let stocks=[],cands=[],allS=[],byCode={},idxSyms=[];
/* portfolio 数据到达（首次或有变化）时重建派生列表；浏览器已实时拉到的更长日 K 保留 */
function applyPortfolio(){
  stocks=D.stocks||[];
  cands=(D.cands||[]).filter(c=>!stocks.some(s=>s.code===c.code));
  allS=[...stocks,...cands];   /* 个股详情：持仓 + 候选区 */
  byCode=Object.fromEntries(allS.map(s=>[s.code,s]));
  allS.forEach(s=>{const k=s.kline||[];if(!S.klines[s.code]||S.klines[s.code].length<=k.length)S.klines[s.code]=k});
  idxSyms=((D.indices||[]).length?D.indices.map(x=>x.symbol):Object.keys(IDX_NAMES)).filter(Boolean);
  if(!S.liveOk&&D.hkd_cny)S.rate=D.hkd_cny;
}
applyPortfolio();
const findS=code=>byCode[code]||allS.find(s=>String(s.code).replace(/\D/g,'')===String(code||'').replace(/\D/g,''));

function quoteOf(s){
  const L=S.live[s.code]||(s.cand?S.live['w:'+s.code]:null),sn=s.snap||{};
  const q=Object.assign({},{price:sn.price,prev:sn.prev_close,open:sn.open,high:sn.high,low:sn.low,chg:sn.change,pct:sn.pct,
    amount:sn.amount_wan,turnover:sn.turnover_rate,pe:sn.pe_ttm,amp:sn.amplitude,time:sn.quote_time,premium:sn.premium_pct,iopv:sn.iopv,
    limitUp:sn.limit_up,limitDown:sn.limit_down,volRatio:sn.volume_ratio,mv:sn.total_mv_yi},L||{});
  const rate=s.currency==='HKD'?S.rate:1;
  q.rate=rate;
  if(s.cand&&L&&isNum(q.price)&&isNum(q.prev))q.chg=q.price-q.prev;
  if(/^\d{14}$/.test(q.time||''))q.time=q.time.replace(/^(\d{4})(\d\d)(\d\d)(\d\d)(\d\d)(\d\d)$/,'$1-$2-$3 $4:$5:$6');
  if(isNum(q.price)&&s.shares){
    q.mvCny=s.shares*q.price*rate;
    if(isNum(s.cost)){q.pnl=s.shares*(q.price-s.cost)*rate;q.pnlPct=(q.price/s.cost-1)*100}
    if(isNum(q.prev))q.dayPnl=s.shares*(q.price-q.prev)*rate;
  }
  return q;
}
function totals(){
  let mv=0,pnl=0,day=0;
  stocks.forEach(s=>{const q=quoteOf(s);mv+=q.mvCny||0;pnl+=q.pnl||0;day+=q.dayPnl||0});
  const cash=num(D.account.cash_available)||0;
  return {mv,pnl,day,cash,total:mv+cash,ratio:mv/(mv+cash)*100};
}

/* ---------------- live data (JSONP via <script>) ---------------- */
function loadScript(url,charset){
  return new Promise((res,rej)=>{
    const el=document.createElement('script');if(charset)el.charset=charset;
    const t=setTimeout(()=>{el.remove();rej(new Error('timeout'))},9000);
    el.onload=()=>{clearTimeout(t);el.remove();res()};
    el.onerror=()=>{clearTimeout(t);el.remove();rej(new Error('load error'))};
    el.src=url;document.head.appendChild(el);
  });
}
async function refreshLive(){
  setStatus('loading');
  const syms=[...stocks.map(s=>s.tencent),...(D.watch||[]).map(w=>w.tencent),...idxSyms,'whHKDCNY'];
  try{
    await loadScript('https://qt.gtimg.cn/q='+syms.join(',')+'&_='+Date.now(),'gbk');
    let got=0;
    stocks.forEach(s=>{
      const raw=window['v_'+s.tencent];if(!raw)return;const f=raw.split('~');if(f.length<35)return;got++;
      const q={price:num(f[3]),prev:num(f[4]),open:num(f[5]),chg:num(f[31]),pct:num(f[32]),high:num(f[33]),low:num(f[34]),
        amount:num(f[37]),turnover:num(f[38]),pe:num(f[39]),amp:num(f[43]),time:f[30]};
      if(s.market!=='hk'){q.mv=num(f[45]);q.limitUp=num(f[47]);q.limitDown=num(f[48]);q.volRatio=num(f[49]);
        if((f[61]||'').trim()==='ETF'||(f[61]||'').startsWith('LOF')){q.premium=num(f[77]);q.iopv=num(f[78])}}
      S.live[s.code]=q;
    });
    (D.watch||[]).forEach(w=>{const raw=window['v_'+w.tencent];if(!raw)return;const f=raw.split('~');if(f.length<50)return;
      S.live['w:'+w.code]={price:num(f[3]),prev:num(f[4]),pct:num(f[32]),high:num(f[33]),low:num(f[34]),amount:num(f[37]),volRatio:num(f[49]),time:f[30]}});
    idxSyms.forEach(sym=>{const raw=window['v_'+sym];if(!raw)return;const f=raw.split('~');
      S.liveIdx[sym]={symbol:sym,name:IDX_NAMES[sym]||f[1],price:num(f[3]),change:num(f[31]),pct:num(f[32])}});
    const r=window.v_whHKDCNY;if(r){const v=num(r.split('~')[3]);if(v)S.rate=v}
    if(!got)throw new Error('empty');
    S.liveOk=true;S.liveAt=new Date();setStatus('live');
  }catch(e){S.liveOk=false;setStatus('err')}
  render(true);
}
async function refreshKline(s){
  const v='kl_'+s.tencent.replace(/\W/g,'');
  for(const host of ['https://ifzq.gtimg.cn','https://web.ifzq.gtimg.cn','https://proxy.finance.qq.com/ifzqgtimg']){
    try{
      await loadScript(`${host}/appstock/app/fqkline/get?_var=${v}&param=${s.tencent},day,,,120,qfq&_=${Date.now()}`);
      const j=window[v];const node=j&&j.data&&j.data[s.tencent];const rows=node&&(node.qfqday||node.day);
      if(rows&&rows.length){S.klines[s.code]=rows.map(r=>[r[0],+r[1],+r[2],+r[3],+r[4],+r[5]]);return true}
    }catch(e){}
  }
  return false;
}
function setStatus(st){
  const dot=$('#dot'),t=$('#statusText');dot.className='dot'+(st==='live'?' live':st==='err'?' err':'');
  if(st==='loading')t.textContent='刷新中…';
  else if(st==='live')t.textContent='实时 '+S.liveAt.toTimeString().slice(0,8);
  else if(st==='err')t.textContent='实时行情不可用，显示快照 '+(D.snapshot_at||'');
  else t.textContent='快照 '+(D.snapshot_at||'');
}
function setAuto(on){
  S.auto=on;$('#btnAuto').classList.toggle('on',on);clearInterval(S.timer);
  if(on)S.timer=setInterval(()=>{if(!document.hidden)refreshLive()},30000);
}

/* ---------------- renderers ---------------- */
function renderIndices(){
  const list=idxSyms.map(sym=>S.liveIdx[sym]||D.indices.find(x=>x.symbol===sym)).filter(Boolean);
  const hk=stocks.some(s=>s.currency==='HKD');
  $('#indices').innerHTML=list.map(x=>`<div class="idx"><div class="n">${esc(x.name||IDX_NAMES[x.symbol])}</div>
    <div class="p num ${cls(x.pct)}">${fx(x.price)}</div><div class="c num ${cls(x.pct)}">${sign(x.change)}${fx(x.change)} ${pct(x.pct)}</div></div>`).join('')+
    (hk?`<div class="idx"><div class="n">港元/人民币</div><div class="p num">${fx(S.rate,4)}</div><div class="c muted">港股市值折算</div></div>`:'');
}

function pulseCard(){
  const P=D.pulse;if(!P)return '';
  const color={strong:'#dc2626',watch:'#f59e0b',normal:'#64748b',none:'#94a3b8'}[P.level]||'#94a3b8';
  const gname={hs300:'沪深300',sz50:'上证50',a500:'A500',small:'中小盘',growth:'科创创业'};
  const gr=P.group_ratios||{};
  const bars=Object.keys(gname).filter(k=>gr[k]!=null).map(k=>{const v=gr[k];return `<div class="row"><span class="t">${gname[k]}ETF</span><div class="track"><i style="width:${Math.min(100,v/6*100)}%;background:${v>=3?'#dc2626':v>=2?'#f59e0b':'#3a63f3'}"></i></div><span class="num small" style="text-align:right">${fx(v,2)}x</span></div>`}).join('');
  const SH=P.shares;let shares='';
  if(SH&&SH.groups){
    const sc={strong:'#dc2626',watch:'#f59e0b'}[SH.level]||'#64748b';
    const cells=Object.keys(gname).filter(k=>SH.groups[k]!=null).map(k=>`<span style="margin-right:10px">${gname[k]} <b class="num ${cls(SH.groups[k])}">${pct(SH.groups[k])}</b></span>`).join('');
    shares=`<div class="small muted" style="margin:10px 0 4px">ETF 份额日变化（沪市，净申购）· ${esc((SH.date||'').slice(5))}${SH.level==='strong'||SH.level==='watch'?` · <b style="color:${sc}">${esc(SH.label||'')}</b>`:''}</div>
    <div class="small">${cells}</div>
    ${SH.cum!=null&&SH.days>1?`<div class="small muted" style="margin-top:2px">沪深300ETF 近 ${SH.days} 日累计 ${pct(SH.cum)}${SH.hs300_yi!=null?`，上一交易日 ${sign(SH.hs300_yi)}${fx(SH.hs300_yi,1)} 亿份`:''}</div>`:''}`;
  }
  const news=(P.news||[]).map(n=>`<li><span class="d">${esc((n.time||'').slice(5,16))}</span><span>${esc((n.text||'').slice(0,90))}</span></li>`).join('');
  return `<div class="card alloc"><h3>大盘脉搏 <span class="hint">宽基 ETF 同时刻量比（相对前 5 日）${P.as_of?' · '+esc(P.as_of.slice(4,6)+'-'+P.as_of.slice(6,8)+' '+P.as_of.slice(9,11)+':'+P.as_of.slice(11,13)):''}</span></h3>
    <div style="margin:2px 0 8px"><b style="color:${color}">${P.level==='strong'?'🏛 ':''}${esc(P.label||'')}</b> <span class="small muted">${esc((P.reasons||[]).join('；'))}</span></div>
    ${bars||'<div class="empty">快照里没有宽基 ETF 量能数据</div>'}
    ${shares}
    ${news?`<div class="small muted" style="margin:8px 0 4px">政策 / 国家队快讯</div><ul class="list">${news}</ul>`:''}</div>`;
}

function overview(){
  const T=totals(),A=D.account;
  const rows=stocks.map(s=>{const q=quoteOf(s);return {s,q,mv:q.mvCny,pct:q.pct,day:q.dayPnl,pnl:q.pnl,pnlPct:q.pnlPct,w:q.mvCny/T.total*100,
    ma20:s.snap&&s.snap.tech?s.snap.tech.vs_ma20_pct:null,name:s.name}});
  const k=S.sort.k,dir=S.sort.asc?1:-1;
  const fRows=S.hf==='all'?rows:rows.filter(r=>grpOf(r.s)===S.hf);
  const sg={core:{mv:0,day:0,pnl:0,n:0},trade:{mv:0,day:0,pnl:0,n:0}};
  rows.forEach(r=>{const g=sg[sleeveOf(r.s)];g.mv+=r.mv||0;g.day+=r.day||0;g.pnl+=r.pnl||0;g.n++});
  const so=r=>S.hf==='all'?(sleeveOf(r.s)==='core'?0:1):0;   // 全部视图先按仓分组，组内按所选列排序
  const cmp=(a,b)=>{const x=a[k],y=b[k];if(typeof x==='string')return dir*String(x).localeCompare(y,'zh');return dir*((isNum(x)?x:-Infinity)-(isNum(y)?y:-Infinity))};
  fRows.sort((a,b)=>so(a)-so(b)||cmp(a,b));
  const th=(key,label,l)=>`<th class="sortable ${l?'l':''} ${S.sort.k===key?'sorted'+(S.sort.asc?' asc':''):''}" data-sort="${key}">${label}</th>`;
  const kpi=(l,v,s,c='')=>`<div class="card kpi"><div class="l">${l}</div><div class="v num ${c}">${v}</div><div class="s">${s}</div></div>`;
  const csvNote=A.updated?`账户表 ${esc(A.updated)}：${yuan(num(A.total_assets))}`:'';
  let h=`<div class="grid kpis">
    ${kpi('总资产（估算）',yuan(T.total),`<span class="muted">${csvNote}</span>`)}
    ${kpi('持仓市值',yuan(T.mv),`<span class="muted">${stocks.length} 只持仓</span>`)}
    ${kpi('可用资金',yuan(T.cash),`<span class="muted">来自 account.csv</span>`)}
    ${kpi('仓位',fx(T.ratio,1)+'%',`<div class="bar" style="margin-top:6px"><i style="width:${Math.min(100,T.ratio)}%"></i></div>`)}
    ${kpi('今日盈亏',sign(T.day)+yuan(T.day),`<span class="${cls(T.day)}">${pct(T.day/(T.mv-T.day)*100)}</span>`,cls(T.day))}
    ${kpi('浮动盈亏',sign(T.pnl)+yuan(T.pnl),`<span class="${cls(T.pnl)}">${pct(T.pnl/(T.mv-T.pnl)*100)}</span>`,cls(T.pnl))}
  </div>`;
  const frac=(D.sleeves&&D.sleeves.frac)||{};
  const sleeveCard=key=>{const g=sg[key],m=SL[key],f=num(frac[key]),budget=isNum(f)?f*T.total:null,used=budget?g.mv/budget*100:null,room=budget!=null?budget-g.mv:null;
    return `<div class="card sleeve s-${key}"><div class="sl-h"><span class="tag g-${key}">${m.name}</span><span class="muted small">${m.horizon}${isNum(f)?` · 额度 ${fx(f*100,0)}%`:''}</span><span class="small muted" style="margin-left:auto">${g.n} 只</span></div>
      <div class="sl-v"><span class="num v">${yuan(g.mv)}</span><span class="small muted">占总资产 ${fx(g.mv/T.total*100,1)}%</span></div>
      <div class="bar sl-bar"><i style="width:${Math.min(100,used||0)}%;background:${used>100?'#ef4444':m.color}"></i></div>
      <div class="sl-f small">${budget!=null?`<span class="muted">额度 ${yuan(budget)} · 已用 ${fx(used,0)}%</span><span class="${room<0?'warn-t':''}">${room<0?'超出 '+yuan(-room)+'，只卖不买':'剩余 '+yuan(room)}</span>`:'<span class="muted">额度未配置（rules_params.json sleeves）</span>'}</div>
      <div class="sl-f small"><span>今日 <span class="num ${cls(g.day)}">${sign(g.day)}${yuan(g.day)}</span></span><span>浮动盈亏 <span class="num ${cls(g.pnl)}">${sign(g.pnl)}${yuan(g.pnl)}</span> <span class="${cls(g.pnl)}">${pct(g.pnl/(g.mv-g.pnl)*100)}</span></span></div></div>`};
  h+=`<div class="grid sleeves section">${sleeveCard('core')}${sleeveCard('trade')}</div>`;
  h+=`<div class="card section" style="padding:0"><div style="padding:16px 18px 4px"><h3>持仓明细 <span class="hint">点击行查看个股详情；市值与盈亏已按汇率折算为人民币${S.hf!=='all'?' · 上方汇总仍按全部持仓':''}</span></h3>${grpBar(S.hf,'hf')}</div>
  <div class="tbl-wrap"><table class="hold"><thead><tr>
    ${th('name','名称',1)}<th>现价</th>${th('pct','涨跌幅')}${th('day','今日盈亏')}<th>持仓 / 可用</th><th>成本</th>
    ${th('mv','市值(¥)')}${th('w','占比')}${th('pnl','浮动盈亏')}${th('pnlPct','盈亏%')}${th('ma20','距MA20')}<th class="l">系统建议 · 当前定位</th>
  </tr></thead><tbody>`+(fRows.length?'':`<tr><td colspan="12" class="empty">没有「${GL[S.hf]}」持仓</td></tr>`)+fRows.map(({s,q,w,ma20},i)=>{
    const d=priceDigits(s),sk=sleeveOf(s),g=sg[sk];
    const head=S.hf==='all'&&(i===0||sleeveOf(fRows[i-1].s)!==sk)?`<tr class="grp-row s-${sk}"><td class="l" colspan="12"><span class="tag g-${sk}">${SL[sk].name}</span><span class="small">${g.n} 只 · 市值 <b class="num">${yuan(g.mv)}</b> · 占总资产 ${fx(g.mv/T.total*100,1)}% · 今日 <span class="num ${cls(g.day)}">${sign(g.day)}${yuan(g.day)}</span> · 浮动盈亏 <span class="num ${cls(g.pnl)}">${sign(g.pnl)}${yuan(g.pnl)}</span></span></td></tr>`:'';
    const tags=(s.currency==='HKD'?'<span class="tag hk">港</span>':'')+(q.premium!=null&&isNum(q.premium)?`<span class="tag ${Math.abs(q.premium)>3?'warn':'etf'}" title="ETF 溢价率">溢价 ${fx(q.premium,2)}%</span>`:'')+
      ((s.snap&&s.snap.announcements_new&&s.snap.announcements_new.length)?'<span class="tag new">新公告</span>':'');
    const cr=coreRow(s.code),cv=cr&&advParts(cr.advice).verb;
    return head+`<tr data-code="${s.code}">
      <td class="l name"><b>${esc(s.name)}</b><span class="code">${esc(s.key)}</span>${grpTag(grpOf(s))}${tags}</td>
      <td class="num ${cls(q.pct)}">${fx(q.price,d)}</td><td class="num ${cls(q.pct)}">${pct(q.pct)}</td>
      <td class="num ${cls(q.dayPnl)}">${sign(q.dayPnl)}${yuan(q.dayPnl)}</td>
      <td class="num">${s.shares??'-'} / ${s.available??'-'}</td><td class="num">${fx(s.cost,3)}</td>
      <td class="num">${yuan(q.mvCny)}</td>
      <td><div style="display:flex;gap:8px;align-items:center;justify-content:flex-end"><span class="num small">${fx(w,1)}%</span><div class="bar" style="width:60px"><i style="width:${Math.min(100,w*3)}%"></i></div></div></td>
      <td class="num ${cls(q.pnl)}">${sign(q.pnl)}${yuan(q.pnl)}</td><td class="num ${cls(q.pnlPct)}">${pct(q.pnlPct)}</td>
      <td class="num ${cls(ma20)}">${pct(ma20,1)}</td>
      <td class="l"><div class="stance" title="${esc(s.stance)}">${cr?`<span class="tag ${advCls(cv)}" style="margin:0 6px 0 0" title="${esc(cr.who+'：'+cr.advice)}">${esc(cr.who.replace('持仓-',''))}·${esc(cv)}</span>`:''}${thTags(s.thesis)}${esc(s.stance)}</div></td></tr>`}).join('')+
  `</tbody></table></div></div>`;

  // allocation + news
  const palette=['#3a63f3','#7c5cf6','#0ea5e9','#14b8a6','#f59e0b','#ef4444','#ec4899','#8b5cf6','#22c55e','#64748b','#f97316','#06b6d4'];
  const allocHtml=['core','trade'].map(key=>{const list=rows.filter(r=>sleeveOf(r.s)===key).sort((a,b)=>(b.mv||0)-(a.mv||0));if(!list.length)return '';
    return `<div class="row grp"><span class="t"><span class="tag g-${key}">${SL[key].name}</span></span><div class="track"><i style="width:${Math.max(.5,sg[key].mv/T.total*100)}%;background:${SL[key].color}"></i></div><span class="num small" style="text-align:right"><b>${fx(sg[key].mv/T.total*100,1)}%</b></span></div>`+
      list.map(r=>`<div class="row"><span class="t" style="padding-left:12px">${esc(r.s.name)}</span><div class="track"><i style="width:${Math.max(.5,r.w||0)}%;background:${SL[key].color};opacity:.55"></i></div><span class="num small" style="text-align:right">${fx(r.w,1)}%</span></div>`).join('')}).join('')+
    `<div class="row"><span class="t muted">可用资金</span><div class="track"><i style="width:${T.cash/T.total*100}%;background:#cbd5e1"></i></div><span class="num small" style="text-align:right">${fx(T.cash/T.total*100,1)}%</span></div>`;
  const recent=[];stocks.forEach(s=>(s.announcements||[]).forEach(a=>recent.push({s,a})));
  recent.sort((x,y)=>(y.a.date||'').localeCompare(x.a.date||''));
  const annHtml=recent.slice(0,12).map(({s,a})=>`<li><span class="d">${esc((a.date||'').slice(5,16))}</span><span><b style="font-weight:600">${esc(s.name)}</b> · <a href="${esc(a.url)}" target="_blank" rel="noopener">${esc(a.title)}</a>${(a.seen||'').slice(0,10)===today&&a.date.slice(0,10)>=today?' <span class="tag new">今日</span>':''}</span></li>`).join('');
  h+=`<div class="grid two section">
    <div class="card"><h3>近期公告 <span class="hint">来自 data/announcements/ 档案，按公告日期倒序</span></h3>${annHtml?`<ul class="list">${annHtml}</ul>`:'<div class="empty">暂无公告</div>'}</div>
    <div class="grid" style="align-content:start">
      ${pulseCard()}
      <div class="card alloc"><h3>仓位分布 <span class="hint">占总资产，按长线 / 交易仓分组</span></h3>${allocHtml}</div>
    </div></div>`;
  h+=sectorFlowCard();
  if(D.snapshot_errors.length)h+=`<div class="errs">快照中有 ${D.snapshot_errors.length} 项数据获取失败：${D.snapshot_errors.map(esc).join('；')}</div>`;
  $('#view').innerHTML=h;
  document.querySelectorAll('th[data-sort]').forEach(el=>el.onclick=()=>{const k=el.dataset.sort;S.sort=S.sort.k===k?{k,asc:!S.sort.asc}:{k,asc:k==='name'};render(true)});
  document.querySelectorAll('[data-hf]').forEach(el=>el.onclick=e=>{e.stopPropagation();S.hf=el.dataset.hf;render(true)});
  document.querySelectorAll('tr[data-code]').forEach(el=>el.onclick=()=>{location.hash='#track/stock/'+el.dataset.code});
}

/* ---------- K line chart ---------- */
function klineSvg(s){
  const all=S.klines[s.code]||[];
  if(all.length<2)return '<div class="empty">暂无 K 线数据</div>';
  const ma=p=>all.map((_,i)=>i+1>=p?all.slice(i+1-p,i+1).reduce((a,r)=>a+r[2],0)/p:null);
  const m5=ma(5),m20=ma(20),m60=ma(60);const N=Math.min(70,all.length),off=all.length-N,rows=all.slice(off);
  const W=880,H=330,pl=8,pr=58,pt=10,ph=226,vt=250,vh=62,cw=(W-pl-pr)/N;
  let hi=Math.max(...rows.map(r=>r[3])),lo=Math.min(...rows.map(r=>r[4]));
  [m5,m20,m60].forEach(m=>m.slice(off).forEach(v=>{if(v!=null){hi=Math.max(hi,v);lo=Math.min(lo,v)}}));
  const cost=s.cost,costIn=isNum(cost)&&cost<=hi*1.15&&cost>=lo*0.85;
  if(costIn){hi=Math.max(hi,cost);lo=Math.min(lo,cost)}
  const pad=(hi-lo)*0.06||hi*0.01;hi+=pad;lo-=pad;
  const y=v=>pt+(hi-v)/(hi-lo)*ph,x=i=>pl+i*cw+cw/2;
  const vmax=Math.max(...rows.map(r=>r[5]))||1;
  const d=priceDigits(s);
  let g='';
  for(let k=0;k<=4;k++){const v=lo+(hi-lo)*k/4,yy=y(v);g+=`<line x1="${pl}" x2="${W-pr}" y1="${yy}" y2="${yy}" stroke="#eef0f5"/><text x="${W-pr+6}" y="${yy+4}">${v.toFixed(d)}</text>`}
  const step=Math.ceil(N/6);rows.forEach((r,i)=>{if(i%step===0)g+=`<text x="${x(i)}" y="${H-2}" text-anchor="${i===0?'start':(i>N-step/2?'end':'middle')}">${r[0].slice(5)}</text>`});
  let c='';
  rows.forEach((r,i)=>{const [_,o,cl,h,l,v]=r,up=cl>=o,col=up?'#e5484d':'#13a35d',bw=Math.max(1.5,cw*0.62);
    c+=`<line x1="${x(i)}" x2="${x(i)}" y1="${y(h)}" y2="${y(l)}" stroke="${col}" stroke-width="1"/>`;
    const top=y(Math.max(o,cl)),hh=Math.max(1,Math.abs(y(o)-y(cl)));
    c+=up?`<rect x="${x(i)-bw/2}" y="${top}" width="${bw}" height="${hh}" fill="#fff" stroke="${col}" stroke-width="1"/>`:`<rect x="${x(i)-bw/2}" y="${top}" width="${bw}" height="${hh}" fill="${col}"/>`;
    const vhh=v/vmax*vh;c+=`<rect x="${x(i)-bw/2}" y="${vt+vh-vhh}" width="${bw}" height="${vhh}" fill="${col}" opacity=".45"/>`});
  const line=(m,col)=>{const pts=m.slice(off).map((v,i)=>v==null?null:`${x(i).toFixed(1)},${y(v).toFixed(1)}`).filter(Boolean);return pts.length>1?`<polyline points="${pts.join(' ')}" fill="none" stroke="${col}" stroke-width="1.4"/>`:''};
  let ov=line(m5,'#f59e0b')+line(m20,'#3a63f3')+line(m60,'#9b5cf6');
  if(costIn)ov+=`<line x1="${pl}" x2="${W-pr}" y1="${y(cost)}" y2="${y(cost)}" stroke="#111827" stroke-dasharray="5 4" stroke-width="1"/><text x="${pl+4}" y="${y(cost)-4}" style="fill:#111827">成本 ${fx(cost,3)}</text>`;
  const q=quoteOf(s);if(isNum(q.price)&&q.price<=hi&&q.price>=lo)ov+=`<line x1="${pl}" x2="${W-pr}" y1="${y(q.price)}" y2="${y(q.price)}" stroke="${q.pct>=0?'#e5484d':'#13a35d'}" stroke-dasharray="2 3" opacity=".7"/><rect x="${W-pr+1}" y="${y(q.price)-8}" width="${pr-2}" height="16" rx="3" fill="${q.pct>=0?'#e5484d':'#13a35d'}"/><text x="${W-pr+6}" y="${y(q.price)+4}" style="fill:#fff">${fx(q.price,d)}</text>`;
  let hit='';rows.forEach((r,i)=>{hit+=`<rect class="kh" data-i="${i}" x="${pl+i*cw}" y="${pt}" width="${cw}" height="${vt+vh-pt}" fill="transparent"/>`});
  const note=costIn?'':(isNum(cost)?`<span>成本 ${fx(cost,3)}（不在图示区间内）</span>`:'');
  return `<div class="chart-legend"><span><i style="background:#f59e0b"></i>MA5</span><span><i style="background:#3a63f3"></i>MA20</span><span><i style="background:#9b5cf6"></i>MA60</span>${costIn?'<span><i style="background:#111827"></i>成本价</span>':''}${note}<span style="margin-left:auto">近 ${N} 个交易日 · 前复权</span></div>
  <svg viewBox="0 0 ${W} ${H}" width="100%" style="display:block" id="ksvg" data-off="${off}">${g}${c}${ov}<line id="kcross" x1="0" x2="0" y1="${pt}" y2="${vt+vh}" stroke="#94a3b8" stroke-dasharray="3 3" style="display:none"/>${hit}</svg>
  <div class="kinfo" id="kinfo">将鼠标移到 K 线上查看当日数据</div>`;
}
function bindKline(s){
  const svg=$('#ksvg');if(!svg)return;const all=S.klines[s.code],off=+svg.dataset.off,d=priceDigits(s);
  svg.addEventListener('mousemove',e=>{const t=e.target.closest('.kh');if(!t)return;const i=+t.dataset.i,r=all[off+i],p=all[off+i-1];
    const cr=$('#kcross');const xx=+t.getAttribute('x')+(+t.getAttribute('width'))/2;cr.setAttribute('x1',xx);cr.setAttribute('x2',xx);cr.style.display='';
    const chg=p?(r[2]/p[2]-1)*100:null;
    $('#kinfo').innerHTML=`${r[0]}　开 ${r[1].toFixed(d)}　高 ${r[3].toFixed(d)}　低 ${r[4].toFixed(d)}　收 <span class="${cls(chg)}">${r[2].toFixed(d)} ${pct(chg)}</span>　量 ${money(r[5],1)}`});
  svg.addEventListener('mouseleave',()=>{$('#kcross').style.display='none'});
}

function stockView(code){
  const s=findS(code)||allS[0];if(!s){$('#view').innerHTML='<div class="empty">无持仓</div>';return}
  const q=quoteOf(s),d=priceDigits(s),t=(s.snap&&s.snap.tech)||{},ff=s.snap&&s.snap.fund_flow_today;
  const plist=S.sf==='all'?allS:allS.filter(x=>grpOf(x)===S.sf);
  const picker=grpBar(S.sf,'sf')+(plist.length?'':`<div class="small muted" style="padding:8px">没有「${GL[S.sf]}」标的</div>`)+plist.map(x=>{const xq=quoteOf(x),g=grpOf(x);return `<a href="#track/stock/${x.code}" class="${x.code===s.code?'on':''}"><span>${esc(x.name)}</span>${S.sf==='all'?grpTag(g,'g'):''}<span class="num small ${cls(xq.pct)}">${pct(xq.pct)}</span></a>`}).join('');
  const sg=grpOf(s),dt=detailOf(s.code);
  const clsCard=dt?(()=>{const ck=(dt.checks||[]).map(c=>`<tr><td>${esc(c.k)}</td><td class="r">${esc(c.v??'-')}</td><td class="r ${c.ok===true?'y':c.ok===false?'x':'q'}">${c.ok===true?'✓':c.ok===false?'✗':'?'}</td></tr>`).join('');
    const nPass=(dt.checks||[]).filter(c=>c.ok===true).length,nAll=(dt.checks||[]).length;
    const kv=(l,v)=>v!=null&&v!==''?`<div class="stat"><div class="l">${l}</div><div class="v" style="font-size:14px">${v}</div></div>`:'';
    return `<div class="card"><h3>分类与归属 <span class="hint">来自 core_auto.json（${esc(((D.core&&(D.core.generated_at||D.core.asof))||'').slice(0,16))} 复查）</span></h3>
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap"><span class="small muted">类型</span><b>${esc(dt.type||'-')}</b><span class="small muted" style="margin-left:12px">归属</span>${grpTag(sg)}${dt.tier?`<span class="small muted" style="margin-left:12px">行业景气</span><span class="tag">${esc(dt.tier)}</span>`:''}</div>
      <div class="why-box">${sg==='trade'?tradeWhy(s,dt):sg==='cand'?`<b>为什么在候选区：</b>${esc(dt.why||'-')}<div class="small muted" style="margin-top:4px">候选区 = 自选股里通过长线准入条件、且处于买入区（或有政策分 / 景气档位变化）的股票；长线仓有空位或轮换时从这里挑。${s.source?`来源：${esc(s.source)}${s.added?`（${esc(s.added)} 加入）`:''}`:''}</div>`:`<b>为什么归到「${GL[sg]}」：</b>${esc(dt.why||'-')}`}${sg==='watch'?'<div class="small muted" style="margin-top:4px">待观察 = 仍在长线仓，但本次复查未通过长线条件或触发了逻辑复查，下次复查决定去留。</div>':''}${dt.industry_note?`<div class="small muted" style="margin-top:6px">行业：${esc(dt.industry_note)}</div>`:''}</div>
      ${(dt.review||[]).map(r=>`<div class="rv">⚠ ${esc(r)}</div>`).join('')}
      <div class="grid two" style="margin-top:12px;align-items:start"><div>${nAll?`<div class="small muted" style="margin-bottom:4px">${sg==='trade'?'为什么没进长线 · ':''}长线准入条件 · 通过 ${nPass}/${nAll}${dt.screen_ok?' <span class="tag ok">全部满足</span>':''}</div><table class="chk"><tbody>${ck}</tbody></table>`:`<div class="small muted">为什么没进长线：${esc(dt.why||'不适用长线准入条件')}（港股 / 非个股固定归交易仓）</div>`}</div>
      <div><div class="stats" style="grid-template-columns:repeat(2,1fr)">${kv('估值分区',esc(ZN[dt.zone]||dt.zone||'-'))}${kv('目标价',isNum(dt.target)?fx(dt.target,d):'-')}${kv('距目标空间',isNum(dt.upside_pct)?`<span class="${cls(dt.upside_pct)}">${pct(dt.upside_pct,1)}</span>`:'-')}${kv('系统动作',esc(dt.action||'无'))}</div>
      ${dt.buy_block?`<div class="small" style="margin-top:8px"><b>买入限制：</b>${esc(dt.buy_block)}</div>`:''}${dt.sell_block?`<div class="small" style="margin-top:8px"><b>卖出限制：</b>${esc(dt.sell_block)}</div>`:''}</div></div></div>`})()
    :`<div class="card"><h3>分类与归属</h3><div class="empty">core_auto.json 里没有这只标的的复查结果，运行 fw core review 后重新生成控制台。</div></div>`;
  const st=(l,v,c='')=>`<div class="stat"><div class="l">${l}</div><div class="v num ${c}">${v}</div></div>`;
  const ccy=s.currency==='HKD'?' HKD':'';
  const stats=(s.cand?[
    st('来源',esc(s.source||'-')),st('加入日期',esc(s.added||'-')),st('总市值',isNum(q.mv)?fx(q.mv,0)+' 亿':'-'),
    st('目标价',dt&&isNum(dt.target)?fx(dt.target,d):'-'),st('距目标空间',dt&&isNum(dt.upside_pct)&&isNum(q.price)?pct((dt.target/q.price-1)*100,1):'-',dt&&isNum(dt.target)&&isNum(q.price)?cls(dt.target/q.price-1):''),
  ]:[
    st('持仓 / 可用',`${s.shares??'-'} / ${s.available??'-'}`),st('成本价',fx(s.cost,3)+ccy),st('市值(¥)',yuan(q.mvCny)),
    st('浮动盈亏',sign(q.pnl)+yuan(q.pnl)+` <span class="small">${pct(q.pnlPct)}</span>`,cls(q.pnl)),st('今日盈亏',sign(q.dayPnl)+yuan(q.dayPnl),cls(q.dayPnl))]).concat([
    st('今开 / 昨收',`${fx(q.open,d)} / ${fx(q.prev,d)}`),st('最高 / 最低',`${fx(q.high,d)} / ${fx(q.low,d)}`),st('振幅',pct(q.amp).replace('+','')),
    st('换手率',isNum(q.turnover)&&!(s.currency==='HKD'&&!q.turnover)?q.turnover.toFixed(2)+'%':'-'),st('成交额',isNum(q.amount)?money(s.currency==='HKD'?q.amount:q.amount*1e4)+(s.currency==='HKD'?' HKD':''):'-'),
    q.premium!=null&&isNum(q.premium)?st('ETF 溢价率',pct(q.premium),Math.abs(q.premium)>3?'up':''):st('市盈率 TTM',fx(q.pe)),
    q.iopv?st('IOPV 参考净值',fx(q.iopv,4)):st('量比',fx(q.volRatio)),
  ]).join('');
  const tech=t.ma5!=null?`<div class="tbl-wrap"><table><thead><tr><th class="l">技术位</th><th>数值</th><th>现价相对</th></tr></thead><tbody>${
    [['MA5',t.ma5],['MA10',t.ma10],['MA20',t.ma20],['MA60',t.ma60],['近20日高',t.high20],['近20日低',t.low20],['近60日高',t.high60],['近60日低',t.low60],['昨日高',t.prev_high],['昨日低',t.prev_low]]
    .map(([l,v])=>{const r=isNum(q.price)&&isNum(v)?(q.price/v-1)*100:null;return `<tr><td class="l">${l}</td><td class="num">${fx(v,d)}</td><td class="num ${cls(r)}">${pct(r,1)}</td></tr>`}).join('')}
    <tr><td class="l">近5日涨跌</td><td class="num ${cls(t.chg5_pct)}">${pct(t.chg5_pct)}</td><td></td></tr></tbody></table></div><div class="small muted" style="margin-top:6px">技术位基于快照（${esc(t.date||'')}）计算</div>`:'<div class="empty">暂无技术位</div>';
  const flow=ff?`<ul class="list">${[['主力净流入','main_net'],['超大单','super_net'],['大单','large_net'],['中单','medium_net'],['小单','small_net']].filter(([,k])=>ff[k]!=null)
     .map(([l,k])=>`<li><span style="flex:1">${l}</span><span class="num ${cls(ff[k])}">${money(ff[k])}</span></li>`).join('')}${ff.main_net_pct!=null?`<li><span style="flex:1">主力净占比</span><span class="num ${cls(ff.main_net_pct)}">${pct(ff.main_net_pct)}</span></li>`:''}</ul><div class="small muted">来源：${esc(ff.source||'')}（快照时点）</div>`:'<div class="empty">暂无资金流数据</div>';
  const anns=s.announcements||[];
  const annHtml=anns.length?`<ul class="list">${anns.slice(0,40).map(a=>`<li><span class="d">${esc((a.date||'').slice(0,16))}</span><span style="flex:1"><a href="${esc(a.url)}" target="_blank" rel="noopener">${esc(a.title)}</a>
    ${a.category&&a.category!=='-'?`<span class="tag">${esc(a.category.length>18?a.category.slice(0,18)+'…':a.category)}</span>`:''}${(a.seen||'').slice(0,10)===today&&(a.date||'').slice(0,10)>=today?'<span class="tag new">今日</span>':''}</span><span class="small muted">${esc(a.source)}</span></li>`).join('')}</ul>`:'<div class="empty">近 90 天没有公告</div>';
  const related=[];D.logs.forEach(day=>day.sections.forEach(sec=>{if(sec.body.includes(s.name)||sec.body.includes(s.key)){
    const lines=sec.body.split('\n').filter(l=>l.includes(s.name)||l.includes(s.key)).slice(0,3);related.push({date:day.date,sec,lines})}}));
  const relHtml=related.length?related.slice(0,12).map(r=>`<div class="tl ${nstat(r.sec).startsWith('已发送')?'sent':''}"><div class="h">${r.date} ${r.sec.time} · ${esc(r.sec.title)}</div><div class="md">${md(r.lines.join('\n'))}</div></div>`).join(''):'<div class="empty">分析日志里还没有提到这只标的</div>';
  $('#view').innerHTML=`<div class="stock-layout"><nav class="card picker">${picker}</nav><div class="grid" style="align-content:start">
    <div class="card"><div class="sh"><div><div class="t">${esc(s.name)} <span class="muted small num">${esc(s.key)}</span>${s.currency==='HKD'?'<span class="tag hk">港股</span>':''}${s.snap&&s.snap.is_etf?'<span class="tag etf">ETF</span>':''}${grpTag(sg)}</div>
      <div class="small muted">${esc(s.type||'')} · 行情时间 ${esc(q.time||'')}</div></div>
      <div class="p num ${cls(q.pct)}">${fx(q.price,d)}</div><div class="num ${cls(q.pct)}" style="font-size:16px">${sign(q.chg)}${fx(q.chg,d)}　${pct(q.pct)}</div></div>
      <div class="stance-box"><b>${s.cand?'关注要点':'当前定位'}：</b>${thTags(s.thesis)}${esc(s.stance||'-')}${s.cand?'':thBox(s.thesis,s.code)}${s.cand?'':cmBox(s.commodity)}</div>
      <div class="stats">${stats}</div></div>
    ${clsCard}
    <div class="card"><h3>日 K 线 <span class="hint" id="klStatus"></span></h3>${klineSvg(s)}</div>
    <div class="grid two"><div class="card"><h3>技术位</h3>${tech}</div><div class="card"><h3>当日资金流</h3>${flow}</div></div>
    <div class="grid two"><div class="card"><h3>公告 <span class="hint">近 90 天 · ${anns.length} 条</span></h3><div style="max-height:460px;overflow:auto">${annHtml}</div></div>
      <div class="card"><h3>日志提及 <span class="hint">分析日志中与本标的相关的记录</span></h3><div class="timeline" style="max-height:460px;overflow:auto">${relHtml}</div></div></div>
    <div class="card"><h3>公司 / 基金资料 <span class="hint">profiles/${esc(s.key)}.md</span></h3>${s.profile_md?`<div class="md">${md(s.profile_md.replace(/^#[^\n]*\n/,''))}</div>`:'<div class="empty">暂无资料档案</div>'}</div>
  </div></div>`;
  bindKline(s);
  document.querySelectorAll('[data-sf]').forEach(el=>el.onclick=e=>{e.preventDefault();e.stopPropagation();S.sf=el.dataset.sf;
    const l=S.sf==='all'?allS:allS.filter(x=>grpOf(x)===S.sf);
    if(l.length&&!l.includes(s)){location.hash='#track/stock/'+l[0].code}else render(true)});
  if(!S.klines['_fresh_'+s.code]&&S.liveOk!==false){S.klines['_fresh_'+s.code]=true;
    refreshKline(s).then(ok=>{if(ok&&currentRoute().code===s.code&&currentRoute().sub==='stock'){const box=$('#ksvg').closest('.card');box.innerHTML=`<h3>日 K 线 <span class="hint">已更新为最新数据</span></h3>${klineSvg(s)}`;bindKline(s)}})}
}

/* ---------- logs ---------- */
const LF={kind:'all'};
function logsView(date){
  if(!D.logs.length){$('#view').innerHTML=`<div class="card section empty"><b>还没有分析日志</b>盘前 flow 每个交易日、交易时段每 15 分钟运行一次，结论写入 data/report/yyyyMMdd.md 后会自动显示在这里。</div>`;return}
  const day=D.logs.find(x=>x.date===date)||D.logs[0];
  const nav=D.logs.map(x=>{const n=x.sections.reduce((a,s)=>a+s.signals.length,0),sent=x.sections.filter(s=>nstat(s).startsWith('已发送')).length;
    return `<a href="#logs/${x.date}" class="${x.date===day.date?'on':''}"><span>${x.date}</span><span class="small muted">${x.sections.length} 次${sent?` · <span class="up">提醒${sent}</span>`:''}</span></a>`}).join('');
  const kinds=[['all','全部'],['premarket','盘前'],['intraday','盘中'],['close','收盘'],['signal','仅有信号']];
  const secs=day.sections.filter(s=>LF.kind==='all'||(LF.kind==='signal'?s.signals.length:s.kind===LF.kind));
  const fs=f=>!f?'':f.startsWith('已发送')?'<span class="tag new">通知已发送</span>':f.startsWith('发送失败')?'<span class="tag warn">通知发送失败</span>':'<span class="tag">未发送</span>';
  const body=secs.length?secs.map(s=>`<div class="sec kind-${s.kind}"><div class="sec-h"><span class="tm">${s.time}</span><span class="ti">${esc(s.title)}</span><span class="r">${s.signals.length?`<span class="tag warn">${s.signals.length} 条信号</span>`:''}${fs(nstat(s))}</span></div><div class="sec-b md">${md(s.body)}</div></div>`).join(''):'<div class="empty">该筛选条件下没有记录</div>';
  $('#view').innerHTML=`<div class="log-layout"><nav class="card picker">${nav}</nav><div>
    <div class="card"><div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:10px"><h3 style="margin:0">${day.date} 分析日志</h3><span class="small muted">data/report/${day.date.replace(/-/g,'')}.md · ${day.sections.length} 次分析</span></div>
    <div class="filters">${kinds.map(([k,l])=>`<button class="btn ${LF.kind===k?'on':''}" data-kind="${k}">${l}</button>`).join('')}</div>${body}
    <details class="fold"><summary>查看日志原文</summary><pre style="white-space:pre-wrap;font-size:12px;background:var(--soft);padding:12px;border-radius:8px">${esc(day.markdown)}</pre></details></div></div></div>`;
  document.querySelectorAll('[data-kind]').forEach(b=>b.onclick=()=>{LF.kind=b.dataset.kind;logsView(day.date)});
}

/* ---------- ops ---------- */
function opsView(){
  const al=D.alerts,ops=D.operations;
  const kindName={premarket:'盘前',intraday:'盘中',close:'收盘'};
  const alHtml=al.length?`<div class="timeline">${al.map(a=>`<div class="tl ${nstat(a).startsWith('已发送')?'sent':''}"><div class="h"><b class="num">${a.date} ${a.time}</b> · ${kindName[a.kind]||''} · ${nstat(a)?esc(nstat(a)):'通知状态未记录'}</div>${a.signals.map(x=>`<div class="sig">${inline(x)}</div>`).join('')}</div>`).join('')}</div>`
    :'<div class="empty"><b>暂无操作建议</b>分析日志中出现「信号」或「建议」时会自动汇总到这里。</div>';
  const cols=ops.length?Object.keys(ops[0]):['日期','时间','操作','名称','代码','数量','价格','备注'];
  const opHtml=ops.length?`<div class="tbl-wrap"><table><thead><tr>${cols.map(c=>`<th class="${/数量|价格|金额/.test(c)?'':'l'}">${esc(c)}</th>`).join('')}</tr></thead><tbody>${ops.map(r=>`<tr>${cols.map(c=>{const v=r[c]||'';const buy=/买|加/.test(v),sell=/卖|减|清/.test(v);
      return `<td class="${/数量|价格|金额/.test(c)?'num':'l'} ${c==='操作'?(buy?'up':sell?'down':''):''}">${esc(v)}</td>`}).join('')}</tr>`).join('')}</tbody></table></div>`
    :`<div class="empty"><b>暂无成交记录</b>在 operations.csv 中按「日期,时间,操作,名称,代码,数量,价格,备注」每笔一行记录实际成交（如：2026-10-30,10:15,卖出,旭光电子,600353,500,21.30,减仓），重新生成控制台后显示。</div>`;
  const sent=al.filter(a=>nstat(a).startsWith('已发送')).length;
  $('#view').innerHTML=`<div class="grid two section">
    <div class="card"><h3>操作建议与提醒 <span class="hint">从分析日志提取 · 共 ${al.length} 次，通知已发送 ${sent} 次</span></h3>${alHtml}</div>
    <div class="card"><h3>实际成交记录 <span class="hint">operations.csv · ${ops.length} 笔</span></h3>${opHtml}</div></div>`;
}

/* ---------- watchlist ---------- */
const SW={k:'pct',asc:false};
function wq(w){const L=S.live['w:'+w.code],sn=w.snap||{};
  return Object.assign({price:sn.price,prev:sn.prev_close,pct:sn.pct,high:sn.high,low:sn.low,volRatio:sn.volume_ratio,amount:sn.amount_wan,time:sn.quote_time},L||{})}
/* 点击截断文字弹出全文（.pop[data-full]）；点空白处 / Esc / 滚动关闭，不触发所在行的跳转 */
function closePop(){const p=document.getElementById('pop');if(p)p.remove()}
function bindPop(){
  closePop();
  document.querySelectorAll('.pop[data-full]').forEach(el=>el.onclick=e=>{
    e.stopPropagation();
    const open=document.getElementById('pop'),same=open&&open._src===el;closePop();if(same)return;
    const p=document.createElement('div');p.id='pop';p.className='popover';p._src=el;p.textContent=el.dataset.full;
    p.onclick=ev=>ev.stopPropagation();document.body.appendChild(p);
    const r=el.getBoundingClientRect(),w=p.offsetWidth,h=p.offsetHeight;
    let y=r.bottom+6;if(y+h>innerHeight-8)y=Math.max(8,r.top-h-6);
    p.style.left=Math.max(8,Math.min(r.left,document.documentElement.clientWidth-w-12))+'px';p.style.top=y+'px';
  });
}
document.addEventListener('click',closePop);
document.addEventListener('keydown',e=>{if(e.key==='Escape')closePop()});
addEventListener('scroll',e=>{if(!(e.target.closest&&e.target.closest('#pop')))closePop()},true);
function watchView(){
  const W=D.watch||[];
  if(!W.length){$('#view').innerHTML='<div class="card section empty"><b>还没有自选股</b>在 watchlist.csv 中按「代码,名称,行业,加入日期,来源,关注要点」每只一行，重新生成控制台后显示。</div>';return}
  const rel=(p,v)=>isNum(p)&&isNum(v)&&v?(p/v-1)*100:null;
  const rows=W.map(w=>{const q=wq(w),t=w.tech||{},sg=(w.signals||[])[0];
    return {w,q,t,sg,name:w.name,pct:q.pct,vr:q.volRatio,ma20:rel(q.price,t.ma20),ma60:rel(q.price,t.ma60),h20:rel(q.price,t.high20),l20:rel(q.price,t.low20),c20:t.chg20_pct,
      sig:sg?sg.date+(sg.time||''):''}});
  const k=SW.k,dir=SW.asc?1:-1;
  rows.sort((a,b)=>{const x=a[k],y=b[k];if(typeof x==='string'||typeof y==='string')return dir*String(x||'').localeCompare(String(y||''),'zh');return dir*((isNum(x)?x:-Infinity)-(isNum(y)?y:-Infinity))});
  const th=(key,label,l)=>`<th class="sortable ${l?'l':''} ${SW.k===key?'sorted'+(SW.asc?' asc':''):''}" data-wsort="${key}">${label}</th>`;
  const decTag=s=>s.decision==='accept'?(s.sent?'<span class="tag new">已提醒</span>':'<span class="tag new">采纳</span>'):s.decision==='reject'?'<span class="tag">否决</span>':'<span class="tag warn">待判断</span>';
  const tbl=`<div class="tbl-wrap"><table class="hold"><thead><tr>${th('name','名称',1)}<th>现价</th>${th('pct','涨跌幅')}${th('vr','量比')}${th('ma20','距MA20')}${th('ma60','距MA60')}${th('h20','距前20日高')}${th('l20','距前20日低')}${th('c20','近20日')}${th('sig','最近信号',1)}<th class="l">关注要点</th></tr></thead><tbody>`+
    rows.map(({w,q,t,sg,ma20,ma60,h20,l20})=>{const d=2,newAnn=w.snap&&w.snap.announcements_new&&w.snap.announcements_new.length;
      const isC=cands.some(c=>c.code===w.code);
      return `<tr${isC?` data-code="${esc(w.code)}" style="cursor:pointer" title="点击查看个股详情"`:''}><td class="l name"><b>${esc(w.name)}</b>${isC?grpTag('cand'):''}<span class="code">${esc(w.code)} · ${esc(w.industry)}</span>${newAnn?'<span class="tag new">新公告</span>':''}</td>
      <td class="num ${cls(q.pct)}">${fx(q.price,d)}</td><td class="num ${cls(q.pct)}">${pct(q.pct)}</td><td class="num">${fx(q.volRatio)}</td>
      <td class="num ${cls(ma20)}">${pct(ma20,1)}</td><td class="num ${cls(ma60)}">${pct(ma60,1)}</td><td class="num ${cls(h20)}">${pct(h20,1)}</td><td class="num ${cls(l20)}">${pct(l20,1)}</td>
      <td class="num ${cls(t.chg20_pct)}">${pct(t.chg20_pct,1)}</td>
      <td class="l small">${sg?`${esc(sg.date.slice(4,6)+'-'+sg.date.slice(6))} ${esc(sg.time||'')} ${esc(sg.label)} ${decTag(sg)}`:'<span class="muted">-</span>'}</td>
      <td class="l"><div class="stance pop" data-full="${esc(w.focus)}" title="点击查看全文">${esc(w.focus)}</div></td></tr>`}).join('')+'</tbody></table></div>';
  const allSig=[];W.forEach(w=>(w.signals||[]).forEach(s=>allSig.push({w,s})));allSig.sort((a,b)=>(b.s.date+(b.s.time||'')).localeCompare(a.s.date+(a.s.time||'')));
  const sigHtml=allSig.length?`<div class="timeline">${allSig.slice(0,30).map(({w,s})=>`<div class="tl ${s.sent?'sent':''}"><div class="h"><b class="num">${esc(s.date.slice(4,6)+'-'+s.date.slice(6))} ${esc(s.time||'')}</b> · ${esc(s.label)} · <b>${esc(w.name)}</b> ${decTag(s)}</div>
    <div class="sig">${esc(s.price)}${s.zone?` 区间 ${esc(s.zone.join('~'))}`:''}${s.qty?` · ${esc(s.qty)} 股`:''} — ${esc(s.reason||'')}${s.note?`<div class="small muted">判断：${esc(s.note)}</div>`:''}</div></div>`).join('')}</div>`
    :'<div class="empty">近 10 天没有自选股信号</div>';
  const anns=[];W.forEach(w=>(w.announcements||[]).forEach(a=>anns.push({w,a})));anns.sort((x,y)=>(y.a.date||'').localeCompare(x.a.date||''));
  const annHtml=anns.length?`<ul class="list">${anns.slice(0,20).map(({w,a})=>`<li><span class="d">${esc((a.date||'').slice(5,16))}</span><span><b style="font-weight:600">${esc(w.name)}</b> · <a href="${esc(a.url)}" target="_blank" rel="noopener">${esc(a.title)}</a></span></li>`).join('')}</ul>`:'<div class="empty">近 30 天没有公告</div>';
  const src=[...new Set(W.map(w=>w.source).filter(Boolean))].join('、');
  $('#view').innerHTML=`<div class="card section" style="padding:0"><div style="padding:16px 18px 4px"><h3>自选股 <span class="hint">${W.length} 只 · ${esc(src)} · 只找买点（👀自选低吸 / 👀自选突破），技术位为前一交易日及以前</span></h3></div>${tbl}</div>
    <div class="grid two section"><div class="card"><h3>自选股信号 <span class="hint">近 10 天 · data/report/signals/</span></h3><div style="max-height:520px;overflow:auto">${sigHtml}</div></div>
    <div class="card"><h3>自选股公告 <span class="hint">近 30 天 · data/announcements/</span></h3><div style="max-height:520px;overflow:auto">${annHtml}</div></div></div>`;
  document.querySelectorAll('th[data-wsort]').forEach(el=>el.onclick=()=>{const k=el.dataset.wsort;if(SW.k===k)SW.asc=!SW.asc;else{SW.k=k;SW.asc=k==='name'}render(true)});
  document.querySelectorAll('tr[data-code]').forEach(el=>el.onclick=()=>{location.hash='#track/stock/'+el.dataset.code});
  bindPop();
}

/* ---------- 长线 & 政策（core_auto.json） ---------- */
const CF={f:'all',k:null,asc:false};
const TIER={hot:'高景气',neutral:'中性',cold:'低景气'},TIER_R={cold:0,neutral:1,hot:2};
const PTYPE={speech:'讲话',presser:'发布会',regulation:'监管规则',document:'政策文件',funding:'资金落地'};
const ckey=c=>String(c||'').replace(/\D/g,'').replace(/^0+/,'');
const coreRow=code=>D.core&&(D.core.advice||[]).find(r=>ckey(r.code)===ckey(code));
const stockOf=code=>stocks.find(s=>ckey(s.code)===ckey(code));
const detailOf=code=>{const d=D.core&&D.core.detail;if(!d)return null;const k=Object.keys(d).find(c=>ckey(c)===ckey(code));return k?d[k]:null};
const GL={core:'长线',trade:'交易',watch:'待观察',cand:'候选'};
const ZN={buy:'买入区',hold:'持有区',sell_half:'卖出区（卖一半）',sell_all:'清仓区',na:'无法定价'};
function planOf(code){const P=(D.sleeves&&D.sleeves.plans)||{};const k=Object.keys(P).find(c=>ckey(c)===ckey(code));return k?P[k]:null}
/* 两仓归属：执行计划（holding_horizon.json）为准；没有计划的回退到长线复查分类 */
function grpOf(s){if(s.cand)return 'cand';const pl=planOf(s.code);if(pl)return pl.sleeve;const d=detailOf(s.code);if(d)return d.group;const sl=D.core&&D.core.sleeve;if(sl){const k=Object.keys(sl).find(c=>ckey(c)===ckey(s.code));if(k)return sl[k]==='core'?'core':'trade'}return 'trade'}
const sleeveOf=s=>grpOf(s)==='trade'?'trade':'core';   // 待观察仍计入长线仓
const SL={core:{name:'长线仓',horizon:'6–12 个月分批兑现',color:'#3a63f3'},trade:{name:'交易仓',horizon:'3 个月内分批兑现',color:'#ea580c'}};
const grpTag=(g,cl='')=>`<span class="tag g-${g} ${cl}">${GL[g]||g}</span>`;
function grpBar(cur,attr){const L=attr==='sf'?allS:stocks,n={all:L.length,core:0,trade:0,watch:0,cand:0};L.forEach(s=>n[grpOf(s)]++);
  const opts=[['all','全部'],['core','长线'],['trade','交易'],['watch','待观察']].concat(attr==='sf'&&cands.length?[['cand','候选']]:[]);
  return `<div class="fbar">${opts.map(([k,l])=>`<button class="btn ${cur===k?'on':''}" data-${attr}="${k}" title="${k==='watch'?'长线仓里归属待定：触发逻辑复查，或本次没过长线条件、只因上次已归长线仓留着':k==='cand'?'候选区：未持有、通过长线条件且在买入区（或有政策分 / 档位变化）的自选股':''}">${l}<span class="n">${n[k]}</span></button>`).join('')}</div>`}
/* 交易仓：为什么适合短期持有 / 做T（用实时价 + 快照技术位 + ATR + 复查估值景气拼出来） */
function tradeWhy(s,dt){
  const q=quoteOf(s),t=(s.snap&&s.snap.tech)||{},px=q.price,mv=dt.min_move_pct||3,hd=dt.hold_days||5,out=[];
  const it=(k,v,tone='')=>out.push(`<li><b>${k}</b>：<span class="${tone}">${v}</span></li>`);
  let a=dt.atr,aSrc='';const med=dt.median_atr;let verdict='';
  if(!isNum(a)){const k=S.klines[s.code]||[];if(k.length>21){let sum=0;for(let i=k.length-20;i<k.length;i++){const [,,,h,l]=k[i],pc=k[i-1][2];sum+=Math.max(h-l,Math.abs(h-pc),Math.abs(l-pc))/pc*100}a=sum/20;aSrc='（按日 K 现算）'}}
  if(isNum(a)){if(a>=mv){verdict='适合做T';it('做T空间',`近 20 日日均真实波幅 ${fx(a,1)}%${aSrc}，够做T两腿 ≥ ${mv}% 的价差${isNum(med)&&a>=med*1.15?`，比持仓/自选中位 ${fx(med,1)}% 更活跃，日内高抛低吸机会多`:isNum(med)&&a<med*0.85?`，在持仓/自选里偏温和（中位 ${fx(med,1)}%），价差要等`:''}`)}
    else{verdict='适合短线波段持有';it('做T空间',`日均波幅 ${fx(a,1)}%${aSrc}，不到 ${mv}%，日内价差凑不够手续费，以 ≤ ${hd} 个交易日的波段持有为主`)}}
  if(isNum(px)&&isNum(t.high20)&&isNum(t.low20)&&t.high20>t.low20){const pos=(px-t.low20)/(t.high20-t.low20)*100,toH=(t.high20/px-1)*100,toL=(px/t.low20-1)*100;
    const p0=`现价在近 20 日区间 ${fx(t.low20,priceDigits(s))}–${fx(t.high20,priceDigits(s))} 的 ${fx(Math.max(0,Math.min(100,pos)),0)}% 位置`;
    if(toH>=mv)it('短线空间',`${p0}，距 20 日高点还有 ${fx(toH,1)}%，买入后 +${mv}% 止盈位落在区间内${pos<=30?`；靠近下沿（距 20 日低 ${fx(toL,1)}%），低吸一腿风险小`:''}`,pos<=30?'up':'');
    else it('短线空间',`${p0}，距 20 日高点只剩 ${fx(Math.max(0,toH),1)}%，按规则不新买，冲高先卖一腿、回落再接`,'warn-t')}
  if(isNum(px)&&isNum(t.ma20)){const r=(px/t.ma20-1)*100;
    it('趋势',`${r>=0?'站上':'跌破'} MA20 ${fx(Math.abs(r),1)}%${isNum(t.chg5_pct)?`，近 5 日 ${pct(t.chg5_pct)}`:''}，${isNum(t.chg5_pct)&&t.chg5_pct>=8?'近几天急涨，追高风险大，冲高先卖一腿':isNum(t.chg5_pct)&&t.chg5_pct<=-8?'近几天急跌，等企稳再接低吸那一腿':r>=2?'短线偏强，持有等冲高兑现':r<=-2?'短线偏弱，只做反弹T、不追加':'贴着 MA20 震荡，适合区间来回做'}`)}
  if(dt.tier||isNum(dt.policy_pts)&&dt.policy_pts){const pp=isNum(dt.policy_pts)&&dt.policy_pts?`，政策加分 ${sign(dt.policy_pts)}${fx(dt.policy_pts,1)}（会随时间衰减）`:'';
    it('景气 / 题材',`${dt.etf_industry?esc(dt.etf_industry)+' ':''}行业${esc(dt.tier||'')}${isNum(dt.industry_score)?`（${fx(dt.industry_score,1)} 分）`:''}${pp}，${dt.tier==='高景气'||(dt.policy_pts||0)>=3?'短期有资金和催化，波动里有上行弹性':dt.tier==='低景气'?'缺少中期驱动，不宜长拿':'没有强催化，靠波动赚钱'}`)}
  const Z={buy:'估值在买入区，跌下来有估值托底，敢接低吸那一腿',hold:'估值合理',sell_half:'估值进入卖出区，只做T不加仓，冲高减仓',sell_all:'估值在清仓区，只做T、反弹分批减，不再买回'};
  if(dt.zone&&Z[dt.zone])it('估值',`${Z[dt.zone]}${isNum(dt.upside_pct)?`（距目标价 ${pct(dt.upside_pct,1)}）`:''}`,dt.zone==='buy'?'up':/sell/.test(dt.zone)?'warn-t':'');
  if(isNum(q.amount)&&q.amount>0){const hk=s.currency==='HKD',am=hk?q.amount/1e8:q.amount/1e4;it('流动性',`今日成交额 ${fx(am,2)} 亿${hk?'港元':''}${isNum(q.turnover)&&q.turnover>0?`、换手 ${fx(q.turnover,2)}%`:''}，${am>=1?'进出顺畅，做T不会被盘口卡住':am>=0.3?'够用，单笔别太大':'偏小，挂单要耐心'}`)}
  if(isNum(q.premium)&&Math.abs(q.premium)>3)it('溢价',`场内溢价 ${fx(q.premium,2)}%，价格偏离净值，追高要付溢价，做T优先卖出溢价、等收敛再接`,'warn-t');
  if(isNum(q.pnlPct)){if(q.pnlPct<=-15)it('成本',`浮亏 ${pct(q.pnlPct)}，靠做T一点点摊薄成本，不一次性补仓摊平`,'warn-t');else if(q.pnlPct>=10)it('成本',`浮盈 ${pct(q.pnlPct)}，冲高可分批止盈锁定`,'up')}
  const cr=coreRow(s.code);
  return `<b>为什么建议交易${verdict?`（${verdict}）`:''}：</b><ul class="tw">${out.join('')||'<li class="muted">缺少波幅和技术位数据，按交易仓盘中规则执行</li>'}</ul>
    ${cr?`<div style="margin-top:6px"><b>系统当前建议：</b>${esc(cr.advice)}</div>`:''}
    <div class="small muted" style="margin-top:6px">交易仓规则：每笔目标价差 ≥ ${mv}%，买入带 +${mv}% 止盈位、最多持有 ${hd} 个交易日；上方距 20 日高点不足 ${mv}% 不买；交易仓超预算只卖不买。</div>`}
function livePx(code){const s=stockOf(code);if(s){const q=quoteOf(s);if(isNum(q.price)&&s.market!=='hk')return q.price}
  const L=S.live['w:'+code];return L&&isNum(L.price)?L.price:null}
function advParts(a){a=String(a||'');const i=a.search(/[：｜]/);const verb=(i>0?a.slice(0,i):a).replace(/\s*\d+\s*股.*$/,m=>m);return {verb:i>0?a.slice(0,i):a,rest:i>0?a.slice(i+1):''}}
function advCls(v){return /^(买入|补仓)/.test(v)?'new':/^(卖一半|清仓)/.test(v)?'ok':/^只做T/.test(v)?'warn':/^(候补|观察)/.test(v)?'etf':''}
function pbar(v,max){if(!isNum(v)||!v)return '<div class="pbar"><b></b></div>';const w=Math.min(50,Math.abs(v)/(max||10)*50);
  return `<div class="pbar"><b></b><i style="${v>0?`left:50%;width:${w}%;background:var(--up)`:`right:50%;width:${w}%;background:var(--down)`}"></i></div>`}
function coreView(){
  const C=D.core;
  if(!C){$('#view').innerHTML='<div class="card section empty"><b>还没有长线仓复查结果</b>运行 fw core review 生成 core_auto.json 后，重新生成控制台。</div>';return}
  const sm=C.summary||{},P=C.policy||{},pp=P.params||{},maxp=pp.max_points||10,hl=pp.half_life_days||{};
  const kpi=(l,v,s,c='')=>`<div class="card kpi"><div class="l">${l}</div><div class="v num ${c}">${v}</div><div class="s">${s}</div></div>`;
  const upInd=(P.industries||[]).filter(x=>(TIER_R[x.tier]??1)!==(TIER_R[x.tier_base]??1));
  let h=`<div class="grid kpis">
    ${kpi('复查日期',esc((C.generated_at||C.asof||'-').slice(0,16)),'<span class="muted">core_auto.json · 每周五复查</span>')}
    ${kpi('长线仓',`${sm.n_core??'-'} / ${sm.max_positions??'-'} 只`,`<span class="muted">市值 ${yuan(sm.core_value)} · 预算 ${yuan(sm.core_budget)}</span>`)}
    ${kpi('长线剩余可买',yuan(sm.core_room_left),'<span class="muted">按目标仓位分批</span>')}
    ${kpi('交易仓',yuan(sm.trade_value),sm.trade_over?`<span class="up">超预算 ${yuan(sm.trade_over)}，只卖不买</span>`:`<span class="muted">预算 ${yuan(sm.trade_budget)}</span>`,sm.trade_over?'up':'')}
    ${kpi('有效政策事件',(P.active||[]).length+' 个',`<span class="muted">${P.enabled===false?'政策加分已关闭':'按 '+esc(P.asof||'')+' 衰减'}</span>`)}
    ${kpi('因政策跨档行业',upInd.length+' 个',`<span class="muted">${esc(upInd.map(x=>x.name).join('、')||'无')}</span>`)}
  </div>`;
  // 个股建议总表
  let rows=(C.advice||[]).map(r=>{const lp=livePx(r.code),px=isNum(lp)?lp:r.price;
    return Object.assign({},r,{px,live:isNum(lp),up:isNum(px)&&isNum(r.target)&&px?(r.target/px-1)*100:r.upside})});
  const F={all:()=>true,held:r=>r.held,buy:r=>/^(买入|补仓)/.test(r.advice),policy:r=>r.pp,left:r=>/左侧/.test(r.advice)};
  rows=rows.filter(F[CF.f]||F.all);
  if(CF.k){const dir=CF.asc?1:-1;rows.sort((a,b)=>dir*((isNum(a[CF.k])?a[CF.k]:-Infinity)-(isNum(b[CF.k])?b[CF.k]:-Infinity)))}
  const th=(k,l,cl)=>`<th class="sortable ${cl||''} ${CF.k===k?'sorted'+(CF.asc?' asc':''):''}" data-csort="${k}">${l}</th>`;
  const fb=(k,l)=>`<button class="btn ${CF.f===k?'on':''}" data-cf="${k}">${l}</button>`;
  const tbl=`<div class="tbl-wrap"><table class="hold"><thead><tr><th class="l">名称</th><th class="l">行业</th>${th('score','景气 基础→最终（政策）','l')}${th('pp','政策分')}<th class="l">档位</th>
    <th>现价</th><th>目标价</th>${th('up','空间')}<th class="l">分区</th><th class="l">建议</th><th class="l">政策要点</th></tr></thead><tbody>`+
    rows.map(r=>{const a=advParts(r.advice),d=/^(1|5)/.test(r.code)?3:2,
      tu=(TIER_R[r.tier_key]??1)>(TIER_R[r.tier_base_key]??1),td=(TIER_R[r.tier_key]??1)<(TIER_R[r.tier_base_key]??1);
      return `<tr class="${r.held?'held':''}" ${stockOf(r.code)?`data-code="${esc(stockOf(r.code).code)}"`:''}>
      <td class="l name"><b>${esc(r.name)}</b><span class="code">${esc(r.code)}</span><span class="tag ${r.held?'etf':''}">${esc(r.who)}</span></td>
      <td class="l small">${esc(r.industry)}</td><td class="l num small">${esc(r.heat)}</td>
      <td><div style="display:flex;gap:6px;align-items:center;justify-content:flex-end"><span class="num small ${cls(r.pp)}">${r.pp?sign(r.pp)+fx(r.pp,1):'-'}</span>${pbar(r.pp,r.kind==='etf'||!r.held?maxp:maxp)}</div></td>
      <td class="l small">${esc(r.tier_key?TIER[r.tier_key]:r.tier||'-')}${tu?'<span class="tag new" title="政策分衰减后会回落，需业绩验证">政策上调</span>':td?'<span class="tag ok">政策下调</span>':''}</td>
      <td class="num">${isNum(r.px)?fx(r.px,d):'-'}${r.live?'':' <span class="muted small" title="复查时价格">*</span>'}</td>
      <td class="num">${isNum(r.target)?fx(r.target,d):'-'}</td><td class="num ${cls(r.up)}">${pct(r.up,1)}</td>
      <td class="l small">${esc(r.zone||'-')}</td>
      <td class="l"><div class="adv"><span class="tag ${advCls(a.verb)}">${esc(a.verb)}</span>${a.rest?`<span class="r">${esc(a.rest)}</span>`:''}</div></td>
      <td class="l"><div class="pstance" title="${esc(r.policy)}">${esc(r.policy)}</div></td></tr>`}).join('')+'</tbody></table></div>';
  h+=`<div class="card section" style="padding:0"><div style="padding:16px 18px 4px"><h3>个股建议总表 <span class="hint">持仓 + 买入区 / 政策相关自选 · 建议以系统动作为准，政策只通过景气分影响估值参数和空位排序 · 现价实时、空间按实时价重算（* 为复查时价格），分区来自复查</span></h3>
    <div class="filters">${fb('all','全部')}${fb('held','持仓')}${fb('buy','买入 / 补仓')}${fb('policy','政策相关')}${fb('left','左侧观察')}</div></div>${tbl}</div>`;
  // 政策事件 + 行业景气
  const ev=(P.active||[]).map(e=>`<div class="ev"><div class="m"><span class="num">${esc(e.date)}</span><span class="tag etf">${esc(PTYPE[e.type]||e.type)} · 半衰期 ${esc(e.half_life_days||hl[e.type]||'-')} 天</span><span>已过 ${esc(e.age_days)} 天</span></div>
    <div class="t">${e.url?`<a href="${esc(e.url)}" target="_blank" rel="noopener">${esc(e.title)}</a>`:esc(e.title)}</div>
    <div class="m"><span>权重 <b class="num">${fx(e.w,2)}</b></span><div class="bar" style="width:120px"><i style="width:${Math.round((e.w||0)*100)}%"></i></div>
    <span>减半 ${esc(e.half_at||'-')}</span><span>失效 ${esc(e.expire||'-')}</span>${e.local?`<span class="code">${esc(e.local)}</span>`:''}</div></div>`).join('')||'<div class="empty">当前没有有效政策事件（已全部衰减失效或未录入）</div>';
  const stk=Object.entries(P.stocks||{}).filter(([,v])=>v.pts).map(([c,v])=>`<li><span class="d">${esc(c)}</span><span>个股政策分 <b class="${cls(v.pts)}">${sign(v.pts)}${fx(v.pts,1)}</b>：${esc(v.why||'')}</span></li>`).join('');
  const ind=`<div class="tbl-wrap"><table><thead><tr><th class="l">行业</th><th>基础分</th><th>政策分</th><th>最终分</th><th class="l">档位</th><th class="l">依据</th></tr></thead><tbody>`+
    (P.industries||[]).map(x=>{const ch=(TIER_R[x.tier]??1)!==(TIER_R[x.tier_base]??1);
      return `<tr><td class="l"><b>${esc(x.name)}</b>${x.rank?`<span class="code">第 ${esc(x.rank)}/${esc(x.of)}</span>`:''}</td><td class="num">${fx(x.score_base,1)}</td>
      <td><div style="display:flex;gap:6px;align-items:center;justify-content:flex-end"><span class="num small ${cls(x.policy_pts)}">${x.policy_pts?sign(x.policy_pts)+fx(x.policy_pts,1):'0'}</span>${pbar(x.policy_pts,maxp)}</div></td>
      <td class="num"><b>${fx(x.score,1)}</b></td>
      <td class="l small">${ch?`${esc(TIER[x.tier_base])} → <b>${esc(TIER[x.tier])}</b><span class="tag ${TIER_R[x.tier]>TIER_R[x.tier_base]?'new':'ok'}">政策调档</span>`:esc(TIER[x.tier]||'-')}</td>
      <td class="l"><div class="stance" style="max-width:300px" title="${esc(x.why||x.policy_brief||'')}">${esc(x.why||'持仓行业，无政策分')}</div></td></tr>`}).join('')+'</tbody></table></div>';
  h+=`<div class="grid two section"><div class="card"><h3>行业景气 = 基础分 + 政策分 <span class="hint">${esc(C.industry_span||'')} · 政策分 ±${maxp} 封顶 · 进高景气仍需净利增长</span></h3><div style="max-height:620px;overflow:auto">${ind}</div>
      ${stk?`<ul class="list" style="margin-top:8px">${stk}</ul>`:''}</div>
    <div class="card"><h3>有效政策事件 <span class="hint">权重 = 0.5^(天数/半衰期)，&lt; ${esc(pp.min_weight??0.05)} 失效</span></h3>${ev}
      <div class="small muted" style="margin-top:10px">半衰期：${Object.entries(hl).map(([k,v])=>`${esc(PTYPE[k]||k)} ${esc(v)} 天`).join(' · ')}。事件库 policy_signals.json，录入规则 data/research/policy/PROMPT.md。</div></div></div>`;
  if(C.report)h+=`<div class="card section"><h3>最新政策信号报告 <span class="hint">${esc(C.report.name)}</span></h3><details class="fold" open><summary>展开 / 收起</summary><div class="md">${md(C.report.md)}</div></details></div>`;
  if((C.errors||[]).length)h+=`<div class="errs">复查数据缺失：${esc(C.errors.join('；'))}</div>`;
  $('#view').innerHTML=h;
  document.querySelectorAll('[data-cf]').forEach(el=>el.onclick=()=>{CF.f=el.dataset.cf;render(true)});
  document.querySelectorAll('th[data-csort]').forEach(el=>el.onclick=()=>{const k=el.dataset.csort;if(CF.k===k)CF.asc=!CF.asc;else{CF.k=k;CF.asc=false}render(true)});
  document.querySelectorAll('tr[data-code]').forEach(el=>el.onclick=()=>{location.hash='#track/stock/'+el.dataset.code});
}

/* ---------- 分行业资金变化（新浪板块资金，近 5 / 20 日；后端 fw.sources.sector_flow） ---------- */
const SF_STATE_CLS={'加速流入':'up','持续流入':'up','由出转入':'up','由入转出':'down','持续流出':'down','加速流出':'down'};
function sectorFlowCard(){
  const F=D.sector_flows;if(!F||!(F.industries||[]).length)return '';
  const yi=v=>isNum(v)?`<span class="${cls(v)}">${sign(v)}${v.toFixed(1)}</span>`:'-';
  const st=s=>`<span class="tag ${SF_STATE_CLS[s]==='up'?'new':SF_STATE_CLS[s]==='down'?'ok':''}">${esc(s)}</span>`;
  const streak=n=>n?`<span class="${n>0?'up':'down'}">${n>0?'入':'出'} ${Math.abs(n)} 日</span>`:'-';
  const row=(x,extra)=>`<tr><td class="l">${esc(x.name)}${extra||''}</td><td>${yi(x.today_yi)}</td><td>${yi(x.s5_yi)}</td><td>${yi(x.p5_yi)}</td><td class="l">${st(x.state)}</td><td>${yi(x.s20_yi)}</td><td>${streak(x.streak)}</td>`;
  const head=(first,more)=>`<thead><tr><th class="l">${first}</th><th>今日</th><th>近 5 日</th><th>前 5 日</th><th class="l">状态</th><th>近 20 日</th><th>连续</th>${more||''}</tr></thead>`;
  const groups=(F.groups||[]).map(g=>row(g,`<div class="small muted">${esc((g.members||[]).join(' + '))}</div>`)+'</tr>').join('');
  const inds=F.industries.map(x=>{const ch=isNum(x.rank5_week_ago)?x.rank5_week_ago-x.rank5:null;
    return row(x)+`<td>${x.rank5}${ch?` <span class="small ${ch>0?'up':'down'}">${ch>0?'↑':'↓'}${Math.abs(ch)}</span>`:''}</td></tr>`}).join('');
  const turn=(F.turning||[]);
  return `<div class="card section"><h3>分行业资金变化 <span class="hint">新浪板块净流入，单位亿元 · 截至 ${esc(F.date||'-')}${F.live?'（今日为盘中累计）':''} · 状态比较近 5 日与前 5 日</span></h3>
    ${turn.length?`<div class="small" style="margin:4px 0 8px">资金转向：${turn.map(esc).join('、')}</div>`:''}
    <div class="tbl-wrap"><table>${head('关注分组')}<tbody>${groups||'<tr><td colspan="7" class="empty">signals/sector_groups.json 没有分组</td></tr>'}</tbody></table></div>
    <details class="fold"><summary>全部 ${F.industries.length} 个行业（按近 5 日净流入排序，排名箭头为与一周前相比）</summary>
      <div class="tbl-wrap"><table>${head('行业','<th>5 日排名</th>')}<tbody>${inds}</tbody></table></div></details>
    ${(F.errors||[]).length?`<div class="small muted">数据缺口：${F.errors.map(esc).join('；')}</div>`:''}</div>`;
}

/* ---------------- router ---------------- */
/* 股市追踪 = 个股详情 / 自选股 / 长线 & 政策 三个子页签：#track/stock/<代码>、#track/watch、#track/core */
const TRACK_SUBS=[['stock','个股详情'],['watch','自选股'],['core','长线 & 政策']];
function currentRoute(){return routeOf(location.hash)}
function routeOf(hash){
  const [tab,a,b]=(hash.slice(1)||'overview').split('/');
  const t=['overview','track','logs','ops','service','settings'].includes(tab)?tab:'overview';
  if(t!=='track')return {tab:t,arg:a,code:a,key:t};
  const sub=TRACK_SUBS.some(([k])=>k===a)?a:'stock';
  return {tab:t,sub,code:sub==='stock'?b:undefined,arg:b,key:'track/'+sub};
}
const subTabs=sub=>`<div class="subtabs">${TRACK_SUBS.map(([k,l])=>`<a href="#track/${k}" class="${k===sub?'on':''}">${l}</a>`).join('')}</div>`;
function render(soft){
  const r=currentRoute();
  document.querySelectorAll('#tabs a').forEach(a=>a.classList.toggle('on',a.dataset.tab===r.tab));
  renderIndices();
  const y=window.scrollY;
  if(r.tab==='overview')overview();
  else if(r.tab==='track'){
    if(r.sub==='stock')stockView(r.code||allS[0]&&allS[0].code);
    else if(r.sub==='watch')watchView();
    else coreView();
    $('#view').insertAdjacentHTML('afterbegin',subTabs(r.sub));
  }
  else if(r.tab==='logs'){if(soft)return;logsView(r.arg)}
  else if(r.tab==='ops'){if(soft)return;opsView()}
  else if(r.tab==='service'){if(soft)return;window.FW_SERVICE($('#view'))}
  else if(r.tab==='settings'){if(soft)return;window.FW_SETTINGS($('#view'),r.arg)}
  if(soft)window.scrollTo(0,y);
}
let lastRoute=location.hash;
window.addEventListener('hashchange',()=>{
  const pr=routeOf(lastRoute),prev=pr.key,prevTab=pr.tab;
  const tab=currentRoute().tab,key=currentRoute().key;
  if(prevTab==='settings'&&tab!=='settings'&&window.FW_SETTINGS_DIRTY&&window.FW_SETTINGS_DIRTY()&&!confirm('当前配置有未保存的修改，确定离开？')){
    history.replaceState(null,'',lastRoute);return}
  lastRoute=location.hash;
  render(false);
  if(key!==prev)window.scrollTo(0,0);   // 同一页签内切换（如配置项、日志日期、个股）不跳回顶部
  syncData();
});

/* ---------------- 接口数据同步 ---------------- */
const TAB_SECTIONS={overview:['portfolio','core'],'track/stock':['portfolio','core','logs'],'track/watch':['watch','core','portfolio'],
  'track/core':['core','portfolio'],logs:['logs'],ops:['operations','logs']};
let syncing=false;
async function syncData(){
  const tab=currentRoute().key,need=TAB_SECTIONS[tab];
  if(!need||syncing)return;
  syncing=true;
  let changed=[];
  try{changed=await fetchSections(need)}catch(e){/* 网页服务暂时不可用：保留现有数据 */}
  finally{syncing=false}
  renderFoot();
  if(!changed.length)return;
  if(changed.includes('portfolio'))applyPortfolio();
  if(currentRoute().key!==tab)return;
  if(tab==='logs'||tab==='ops'){const y=window.scrollY;render(false);window.scrollTo(0,y)}else render(true);
}
function renderFoot(){
  const t=dataAt?dataAt.toTimeString().slice(0,8):'-';
  $('#foot').innerHTML=`数据读取于 ${t}（切换页签与每分钟自动更新）· 行情快照 ${esc(D.snapshot_at||'-')} · 实时价格来自腾讯财经，每 30 秒刷新 · 仅供参考，不构成投资建议`;
}
setInterval(()=>{if(!document.hidden)syncData()},60000);

$('#btnRefresh').onclick=()=>{refreshLive();syncData()};
$('#btnAuto').onclick=()=>setAuto(!S.auto);
renderFoot();
setStatus('snap');render(false);setAuto(true);refreshLive();
})();
