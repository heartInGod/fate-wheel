/* fate-wheel 控制台页面逻辑（入口 web/console.html）。 */
/* 数据全部经后台 fw-daemon 的接口按页签读取：GET /api/console/<portfolio|watch|core|logs|operations>，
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
    view.innerHTML = '<div class="card empty"><b>需要通过网页服务打开</b>控制台数据由后台 fw-daemon 按请求读取。请在 WSL 里运行 <code>fw start</code>，再用 <code>fw view</code> 打开（http://localhost:8765/web/console.html）。</div>';
    return false;
  }
  view.innerHTML = '<div class="card section empty">读取中…</div>';
  try{
    await fetchSections(SECTIONS);
    return true;
  }catch(e){
    view.innerHTML = '<div class="card empty"><b>数据加载失败</b>' + String(e && e.message || e) +
      '<br>请确认后台在运行（<code>fw start</code>），服务日志：<code>journalctl -u fw-daemon -n 50</code>。</div>';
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
      h+='<div class="tbl-wrap"><table class="md-table sortable-tbl"><thead><tr>'+cells(rows[0]).map(c=>`<th>${inline(c)}</th>`).join('')+'</tr></thead><tbody>'+
        body.map(r=>'<tr>'+cells(r).map(c=>`<td>${inline(c)}</td>`).join('')+'</tr>').join('')+'</tbody></table></div>';continue}
    if(/^>\s?/.test(l)){const b=[];while(i<L.length&&/^>\s?/.test(L[i]))b.push(L[i++].replace(/^>\s?/,''));h+=`<blockquote>${inline(b.join(' '))}</blockquote>`;continue}
    if(isList(l)){const b=[];while(i<L.length&&(isList(L[i])||(/^\s{2,}\S/.test(L[i])&&!/^\s*```/.test(L[i]))))b.push(L[i++]);h+=mdList(b);continue}
    if(!l.trim()){i++;continue}
    const b=[];while(i<L.length&&L[i].trim()&&!/^(#{1,6}\s|\s*\||>|\s*```)/.test(L[i])&&!isList(L[i]))b.push(L[i++]);
    h+=`<p>${inline(b.join(' '))}</p>`;
  }
  return h;
}

/* ---------------- 通用表头排序 ----------------
   <table class="sortable-tbl" data-sid="稳定的表名">（Markdown 表按表头文字自动取名）。点表头：降序 → 升序 → 原顺序；
   单元格取 data-v，没有就取文字；以数字开头（+12.3% / 3 ↑2 / -0.5）按数字比，否则按中文文字比；空值与「-」始终排最后。
   排序状态按表名记在 TSORT 里：数据刷新、页面重画后自动恢复。 */
const TSORT={};
function tsVal(td){
  if(!td)return null;
  const raw=td.dataset.v!==undefined?td.dataset.v:td.textContent.trim();
  if(raw===''||raw==='-'||raw==='—')return null;
  const m=/^[+\-−]?\d/.test(raw)&&raw.replace(/[,，\s]/g,'').replace('−','-').match(/^[+-]?\d+(\.\d+)?/);
  return m?parseFloat(m[0]):raw}
function tsSid(tbl){
  if(!tbl.dataset.sid)tbl.dataset.sid='md:'+[...tbl.tHead.rows[0].cells].map(c=>c.textContent.trim()).join('|');
  return tbl.dataset.sid}
function tsApply(tbl){
  const st=TSORT[tsSid(tbl)],ths=[...tbl.tHead.rows[0].cells],tb=tbl.tBodies[0];
  ths.forEach((th,i)=>{th.classList.add('sortable');th.classList.toggle('sorted',!!st&&st.c===i);th.classList.toggle('asc',!!st&&st.c===i&&st.asc)});
  if(!tb)return;
  const rows=[...tb.rows];
  if(rows.length<2||rows.some(r=>r.cells.length!==ths.length))return;   // 「没有数据」之类的整行合并单元格不排
  rows.forEach((r,i)=>{if(r.dataset.i===undefined)r.dataset.i=i});
  const key=st?r=>tsVal(r.cells[st.c]):null;
  rows.sort((a,b)=>{
    if(!st)return a.dataset.i-b.dataset.i;
    const x=key(a),y=key(b);
    if(x===null||y===null)return x===y?a.dataset.i-b.dataset.i:x===null?1:-1;
    const nx=typeof x==='number',ny=typeof y==='number';
    const c=nx&&ny?x-y:nx!==ny?(nx?-1:1):String(x).localeCompare(String(y),'zh');
    return (st.asc?c:-c)||a.dataset.i-b.dataset.i});
  rows.forEach(r=>tb.appendChild(r))}
function bindSortTables(root){
  (root||document).querySelectorAll('table.sortable-tbl').forEach(tbl=>{
    if(tbl.dataset.sbound||!tbl.tHead||!tbl.tHead.rows.length)return;
    tbl.dataset.sbound='1';
    tsApply(tbl);
    [...tbl.tHead.rows[0].cells].forEach((th,i)=>th.addEventListener('click',()=>{
      const sid=tsSid(tbl),s=TSORT[sid];
      if(!s||s.c!==i){const v=[...tbl.tBodies[0].rows].map(r=>tsVal(r.cells[i])).find(x=>x!==null);
        const first=typeof v!=='number';                     // 数字列先降序，文字列先升序
        TSORT[sid]={c:i,asc:first,first}}
      else if(s.asc===s.first)s.asc=!s.asc;                   // 第二次点：反向
      else delete TSORT[sid];                                 // 第三次点：恢复原顺序
      tsApply(tbl)}))})}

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
  const L=S.live[s.code]||(s.cand||s.watch?S.live['w:'+s.code]:null),sn=s.snap||{};
  const q=Object.assign({},{price:sn.price,prev:sn.prev_close,open:sn.open,high:sn.high,low:sn.low,chg:sn.change,pct:sn.pct,
    amount:sn.amount_wan,turnover:sn.turnover_rate,pe:sn.pe_ttm,amp:sn.amplitude,time:sn.quote_time,premium:sn.premium_pct,iopv:sn.iopv,
    limitUp:sn.limit_up,limitDown:sn.limit_down,volRatio:sn.volume_ratio,mv:sn.total_mv_yi},L||{});
  const rate=s.currency==='HKD'?S.rate:1;
  q.rate=rate;
  if((s.cand||s.watch)&&L&&isNum(q.price)&&isNum(q.prev))q.chg=q.price-q.prev;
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

/* 今日个股建议（/api/console/portfolio 的 advices；后端已按 未读在前、各自时间倒序 排好，同股同动作只留最新一条）。
   已读按 交易日+股票+动作 记：同股同动作当天之后的建议自动归入已读，也不再推送飞书。 */
const ADV_ACT={buy:['🟢买入','new'],sell:['🔴卖出','ok'],t_pair:['🔄做T','warn']};
function advZone(z){return z&&z.length?`${fx(Math.min(...z),3).replace(/\.?0+$/,'')}~${fx(Math.max(...z),3).replace(/\.?0+$/,'')}`:'-'}
function advItem(a,firstOfStock,multi){
  const [an,ac]=ADV_ACT[a.action]||[a.action,''];
  let what='';
  if(a.action==='t_pair'){const zl=a.zone||[],bl=a.back_zone||[],hi=zl.length&&bl.length&&Math.min(...zl)>Math.max(...bl);
    what=`${hi?'高抛':'低吸'} ${advZone(zl)} → ${hi?'回补':'卖回'} ${advZone(bl)}`}
  else{what=advZone(a.zone);const mid=a.zone&&a.zone.length?(a.zone[0]+a.zone[1])/2:null;if(isNum(mid)&&isNum(a.qty))what+=` <span class="muted">约 ${Math.round(mid*a.qty).toLocaleString('zh-CN')} 元</span>`}
  const btn=a.read?`<button class="btn small" data-adv-unread="${esc(a.code)}" data-act="${esc(a.action)}" title="撤回已读：之后的同股同动作建议恢复推送">标为未读</button>`
    :`<button class="btn small" data-adv-read="${esc(a.code)}" data-act="${esc(a.action)}" title="标为已读：今天之后的同股同动作建议不再推送飞书">已读</button>`+
     (firstOfStock&&multi?` <button class="btn small" data-adv-read-all="${esc(a.code)}" title="这只股今天的全部建议标为已读">本股全部已读</button>`:'');
  return `<div class="adv-it ${a.read?'read':''}">
    <span class="adv-t num">${esc(a.label)}<span class="small muted"> ${esc((a.at||'').slice(11,16))}</span></span>
    <span class="adv-m"><span class="tag ${ac}">${esc(an)}</span><a href="#track/${esc(a.code)}"><b>${esc(a.name||a.code)}</b></a><span class="code">${esc(a.code)}</span>
      <span class="num">${what}</span> <span class="num">${isNum(a.qty)?a.qty+' 股':''}</span>
      ${a.validation==='clipped'&&a.validation_note?`<span class="tag warn" title="${esc(a.validation_note)}">裁剪</span>`:''}
      ${(a.flags||[]).includes('risk_over_budget')?'<span class="tag warn">组合风险超预算</span>':''}
      <span class="tag ${a.sent?'etf':''}">${a.sent?'已推送':'未推送'}</span>
      ${a.times>1?`<span class="tag" title="今天 ${esc((a.first_at||'').slice(11,16))} 起共出现 ${a.times} 次，这里只显示最新一条">今天 ${a.times} 次</span>`:''}
      <div class="small muted adv-r pop" data-full="${esc(a.reason)}" title="点击查看全文">${esc(a.reason)}</div></span>
    <span class="adv-b">${btn}</span></div>`}
function adviceCard(){
  const A=D.advices||{items:[]},items=A.items||[];
  const unread=items.filter(a=>!a.read),read=items.filter(a=>a.read);
  const cnt={};unread.forEach(a=>cnt[a.code]=(cnt[a.code]||0)+1);
  const seen=new Set();
  const uHtml=unread.map(a=>{const f=!seen.has(a.code);seen.add(a.code);return advItem(a,f,cnt[a.code]>1)}).join('');
  const rHtml=read.map(a=>advItem(a,false,false)).join('');
  const body=A.error?`<div class="errs">${esc(A.error)}</div>`:!items.length?'<div class="empty">今天还没有个股操作建议</div>':
    (uHtml||'<div class="empty small">没有未读建议</div>')+
    (read.length?`<details class="adv-read" ${S.advReadOpen?'open':''}><summary>已读 ${read.length} 条</summary>${rHtml}</details>`:'');
  return `<div class="card section adv-card"><h3>今日个股建议 <span class="hint">${esc(A.date||'')} · 买入 / 卖出 / 做T · 未读 ${unread.length} / 已读 ${read.length} · 已读后今天同股同动作的建议不再推送飞书</span></h3>${body}</div>`}
async function advWrite(body){
  try{await apiWrite('/api/advices/read',body);await fetchSections(['portfolio']);applyPortfolio();render(true)}
  catch(e){alert('操作失败：'+e.message)}}
function bindAdvice(){
  const det=document.querySelector('details.adv-read');if(det)det.ontoggle=()=>{S.advReadOpen=det.open};
  document.querySelectorAll('[data-adv-read]').forEach(b=>b.onclick=e=>{e.stopPropagation();b.disabled=true;advWrite({code:b.dataset.advRead,action:b.dataset.act,read:true})});
  document.querySelectorAll('[data-adv-unread]').forEach(b=>b.onclick=e=>{e.stopPropagation();b.disabled=true;advWrite({code:b.dataset.advUnread,action:b.dataset.act,read:false})});
  document.querySelectorAll('[data-adv-read-all]').forEach(b=>b.onclick=e=>{e.stopPropagation();b.disabled=true;advWrite({code:b.dataset.advReadAll,read:true})});
  bindPop()}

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
    ${kpi('可用资金',yuan(T.cash),`<span class="muted">来自台账账户快照</span>`)}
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
  h+=adviceCard();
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
  document.querySelectorAll('tr[data-code]').forEach(el=>el.onclick=()=>{location.hash='#track/'+el.dataset.code});
  bindAdvice();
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

/* 抽屉里的个股详情：持仓 / 候选 / 自选通用（s 为持仓或候选对象，自选未入候选的由 trackItems 现拼；w 为自选名单条目） */
function detailHtml(s,w){
  const q=quoteOf(s),d=priceDigits(s),t=(s.snap&&s.snap.tech)||{},ff=s.snap&&s.snap.fund_flow_today;
  const sg=grpOf(s),dt=detailOf(s.code);
  const clsCard=dt?(()=>{const ck=(dt.checks||[]).map(c=>`<tr><td>${esc(c.k)}</td><td class="r">${esc(c.v??'-')}</td><td class="r ${c.ok===true?'y':c.ok===false?'x':'q'}">${c.ok===true?'✓':c.ok===false?'✗':'?'}</td></tr>`).join('');
    const nPass=(dt.checks||[]).filter(c=>c.ok===true).length,nAll=(dt.checks||[]).length;
    const kv=(l,v)=>v!=null&&v!==''?`<div class="stat"><div class="l">${l}</div><div class="v" style="font-size:14px">${v}</div></div>`:'';
    return `<div class="card"><h3>分类与归属 <span class="hint">来自 core_auto.json（${esc(((D.core&&(D.core.generated_at||D.core.asof))||'').slice(0,16))} 复查）</span></h3>
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap"><span class="small muted">类型</span><b>${esc(dt.type||'-')}</b><span class="small muted" style="margin-left:12px">归属</span>${grpTag(sg)}${dt.tier?`<span class="small muted" style="margin-left:12px">行业景气</span><span class="tag">${esc(dt.tier)}</span>`:''}</div>
      <div class="why-box">${sg==='trade'?tradeWhy(s,dt):sg==='cand'?`<b>为什么在候选区：</b>${esc(dt.why||'-')}<div class="small muted" style="margin-top:4px">${s.manual?'这只在你的<b>手工候选名单</b>里（fw cand / 股市追踪页上方「手工候选名单」维护），不论是否通过长线条件都显示在候选区；系统只在通过长线条件且进入买入区时才给买入建议，没通过的条件见下方长线条件逐项检查。':'候选区 = 自选股里通过长线准入条件、且处于买入区（或有政策分 / 景气档位变化）的股票；长线仓有空位或轮换时从这里挑。'}${s.source?`来源：${esc(s.source==='manual'?'手工加入':s.source)}${s.added?`（${esc(s.added)} 加入）`:''}`:''}</div>`:`<b>为什么归到「${GL[sg]}」：</b>${esc(dt.why||'-')}`}${sg==='watch'?'<div class="small muted" style="margin-top:4px">待观察 = 仍在长线仓，但本次复查未通过长线条件或触发了逻辑复查，下次复查决定去留。</div>':''}${dt.industry_note?`<div class="small muted" style="margin-top:6px">行业：${esc(dt.industry_note)}</div>`:''}</div>
      ${(dt.review||[]).map(r=>`<div class="rv">⚠ ${esc(r)}</div>`).join('')}
      <div class="grid two" style="margin-top:12px;align-items:start"><div>${nAll?`<div class="small muted" style="margin-bottom:4px">${sg==='trade'?'为什么没进长线 · ':''}长线准入条件 · 通过 ${nPass}/${nAll}${dt.screen_ok?' <span class="tag ok">全部满足</span>':''}</div><table class="chk"><tbody>${ck}</tbody></table>`:`<div class="small muted">为什么没进长线：${esc(dt.why||'不适用长线准入条件')}（港股 / 非个股固定归交易仓）</div>`}</div>
      <div><div class="stats" style="grid-template-columns:repeat(2,1fr)">${kv('估值分区',esc(ZN[dt.zone]||dt.zone||'-'))}${kv('目标价',isNum(dt.target)?fx(dt.target,d):'-')}${kv('距目标空间',isNum(dt.upside_pct)?`<span class="${cls(dt.upside_pct)}">${pct(dt.upside_pct,1)}</span>`:'-')}${kv('系统动作',esc(dt.action||'无'))}</div>
      ${dt.buy_block?`<div class="small" style="margin-top:8px"><b>买入限制：</b>${esc(dt.buy_block)}</div>`:''}${dt.sell_block?`<div class="small" style="margin-top:8px"><b>卖出限制：</b>${esc(dt.sell_block)}</div>`:''}</div></div></div>`})()
    :`<div class="card"><h3>分类与归属</h3><div class="empty">${s.watch?'自选股，本次长线复查没有列入候选（不在买入区、没有政策分），没有准入明细。':'core_auto.json 里没有这只标的的复查结果，运行 fw core review 后刷新。'}</div></div>`;
  const st=(l,v,c='')=>`<div class="stat"><div class="l">${l}</div><div class="v num ${c}">${v}</div></div>`;
  const ccy=s.currency==='HKD'?' HKD':'';
  const stats=(s.cand||s.watch?[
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
  const wsig=((w&&w.signals)||[]).map(x=>`<div class="tl ${x.sent?'sent':''}"><div class="h">${esc(x.date.slice(4,6)+'-'+x.date.slice(6))} ${esc(x.time||'')} · ${esc(x.label)} ${decTag(x)}</div><div class="sig">${esc(x.price)}${x.zone?` 区间 ${esc(x.zone.join('~'))}`:''}${x.qty?` · ${esc(x.qty)} 股`:''} — ${esc(x.reason||'')}${x.note?`<div class="small muted">判断：${esc(x.note)}</div>`:''}</div></div>`).join('');
  const relHtml=wsig+(related.length?related.slice(0,12).map(r=>`<div class="tl ${nstat(r.sec).startsWith('已发送')?'sent':''}"><div class="h">${r.date} ${r.sec.time} · ${esc(r.sec.title)}</div><div class="md">${md(r.lines.join('\n'))}</div></div>`).join(''):(wsig?'':'<div class="empty">分析日志里还没有提到这只标的</div>'));
  return `<div class="grid" style="align-content:start">
    <div class="card"><div class="sh"><div><div class="t">${esc(s.name)} <span class="muted small num">${esc(s.key)}</span>${s.currency==='HKD'?'<span class="tag hk">港股</span>':''}${s.snap&&s.snap.is_etf?'<span class="tag etf">ETF</span>':''}${grpTag(sg)}</div>
      <div class="small muted">${esc(s.type||'')} · 行情时间 ${esc(q.time||'')}</div></div>
      <div class="p num ${cls(q.pct)}">${fx(q.price,d)}</div><div class="num ${cls(q.pct)}" style="font-size:16px">${sign(q.chg)}${fx(q.chg,d)}　${pct(q.pct)}</div></div>
      <div class="stance-box"><b>${s.cand||s.watch?'关注要点':'当前定位'}：</b>${thTags(s.thesis)}${esc(s.stance||'-')}${s.cand||s.watch?'':thBox(s.thesis,s.code)}${s.cand||s.watch?'':cmBox(s.commodity)}</div>
      <div class="stats">${stats}</div></div>
    ${clsCard}
    <div class="card" id="kcard"><h3>日 K 线 <span class="hint" id="klStatus"></span></h3>${klineSvg(s)}</div>
    <div class="grid two"><div class="card"><h3>技术位</h3>${tech}</div><div class="card"><h3>当日资金流</h3>${flow}</div></div>
    <div class="grid two"><div class="card"><h3>公告 <span class="hint">近 90 天 · ${anns.length} 条</span></h3><div style="max-height:460px;overflow:auto">${annHtml}</div></div>
      <div class="card"><h3>信号与日志提及 <span class="hint">自选信号 + 分析日志中提到本标的的记录</span></h3><div class="timeline" style="max-height:460px;overflow:auto">${relHtml}</div></div></div>
    <div class="card"><h3>公司 / 基金资料 <span class="hint">profiles/${esc(s.key)}.md</span></h3>${s.profile_md?`<div class="md">${md(s.profile_md.replace(/^#[^\n]*\n/,''))}</div>`:'<div class="empty">暂无资料档案</div>'}</div>
</div>`;
}
function bindDetail(s){
  bindKline(s);
  if(!S.klines['_fresh_'+s.code]&&S.liveOk!==false){S.klines['_fresh_'+s.code]=true;
    refreshKline(s).then(ok=>{const r=currentRoute();if(ok&&r.tab==='track'&&ckey(r.code)===ckey(s.code)){const box=$('#kcard');if(box){box.innerHTML=`<h3>日 K 线 <span class="hint">已更新为最新数据</span></h3>${klineSvg(s)}`;bindKline(s)}}})}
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
    :`<div class="empty"><b>暂无成交记录</b>成交后运行 <code>fw record-op 卖出 600353 500 21.30 --note 减仓</code> 记录（写入 fw.db），刷新后显示。</div>`;
  const sent=al.filter(a=>nstat(a).startsWith('已发送')).length;
  $('#view').innerHTML=`<div class="grid two section">
    <div class="card"><h3>操作建议与提醒 <span class="hint">从分析日志提取 · 共 ${al.length} 次，通知已发送 ${sent} 次</span></h3>${alHtml}</div>
    <div class="card"><h3>实际成交记录 <span class="hint">fw.db · ${ops.length} 笔</span></h3>${opHtml}</div></div>`;
}

/* ---------- watchlist ---------- */
const decTag=x=>x.decision==='accept'?(x.sent?'<span class="tag new">已提醒</span>':'<span class="tag new">采纳</span>'):x.decision==='reject'?'<span class="tag">否决</span>':'<span class="tag warn">待判断</span>';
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
document.addEventListener('keydown',e=>{if(e.key!=='Escape')return;if(document.getElementById('pop'))closePop();else if(currentRoute().tab==='track'&&currentRoute().code)location.hash='#track'});
addEventListener('scroll',e=>{if(!(e.target.closest&&e.target.closest('#pop')))closePop()},true);
/* ---------- 长线 & 政策（core_auto.json） ---------- */
const CF={f:'all',k:null,asc:false};
const TIER={hot:'高景气',neutral:'中性',cold:'低景气'},TIER_R={cold:0,neutral:1,hot:2};
const PTYPE={speech:'讲话',presser:'发布会',regulation:'监管规则',document:'政策文件',funding:'资金落地'};
const ckey=c=>String(c||'').replace(/\D/g,'').replace(/^0+/,'');
const coreRow=code=>D.core&&(D.core.advice||[]).find(r=>ckey(r.code)===ckey(code));
const stockOf=code=>stocks.find(s=>ckey(s.code)===ckey(code));
const detailOf=code=>{const d=D.core&&D.core.detail;if(!d)return null;const k=Object.keys(d).find(c=>ckey(c)===ckey(code));return k?d[k]:null};
const GL={core:'长线',trade:'交易',watch:'待观察',cand:'候选',self:'自选'};
const ZN={buy:'买入区',hold:'持有区',sell_half:'卖出区（卖一半）',sell_all:'清仓区',na:'无法定价'};
function planOf(code){const P=(D.sleeves&&D.sleeves.plans)||{};const k=Object.keys(P).find(c=>ckey(c)===ckey(code));return k?P[k]:null}
/* 两仓归属：执行计划（holding_horizon.json）为准；没有计划的回退到长线复查分类 */
function grpOf(s){if(s.cand)return 'cand';if(s.watch)return 'self';const pl=planOf(s.code);if(pl)return pl.sleeve;const d=detailOf(s.code);if(d)return d.group;const sl=D.core&&D.core.sleeve;if(sl){const k=Object.keys(sl).find(c=>ckey(c)===ckey(s.code));if(k)return sl[k]==='core'?'core':'trade'}return 'trade'}
const sleeveOf=s=>grpOf(s)==='trade'?'trade':'core';   // 待观察仍计入长线仓
const SL={core:{name:'长线仓',horizon:'6–12 个月分批兑现',color:'#3a63f3'},trade:{name:'交易仓',horizon:'3 个月内分批兑现',color:'#ea580c'}};
const grpTag=(g,cl='')=>`<span class="tag g-${g} ${cl}">${GL[g]||g}</span>`;
function grpBar(cur,attr){const L=attr==='sf'?allS:stocks,n={all:L.length,core:0,trade:0,watch:0,cand:0};L.forEach(s=>n[grpOf(s)]++);
  const opts=[['all','全部'],['core','长线'],['trade','交易'],['watch','待观察']].concat(attr==='sf'&&cands.length?[['cand','候选']]:[]);
  return `<div class="fbar">${opts.map(([k,l])=>`<button class="btn ${cur===k?'on':''}" data-${attr}="${k}" title="${k==='watch'?'长线仓里归属待定：触发逻辑复查，或本次没过长线条件、只因上次已归长线仓留着':k==='cand'?'候选区：未持有、通过长线条件且在买入区（或有政策分 / 档位变化）的自选股，以及手工候选名单里的股票':''}">${l}<span class="n">${n[k]}</span></button>`).join('')}</div>`}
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
/* ---------- 股市追踪：持仓 + 自选一张总表（同一只只出现一行），点行在右侧抽屉看详情；下方近期动态、行业景气与政策 ---------- */
const TF={f:'all',k:null,asc:false,order:[],dcode:null};
const GRANK={core:0,watch:1,trade:2,cand:3,self:4};
const W_OBJ={};
function trackItems(){
  const out=[],seen=new Set(),wm={};
  (D.watch||[]).forEach(w=>{wm[ckey(w.code)]=w});
  stocks.forEach(s=>{seen.add(ckey(s.code));out.push({s,w:wm[ckey(s.code)]||null})});
  (D.watch||[]).forEach(w=>{const k=ckey(w.code);if(seen.has(k))return;seen.add(k);
    let s=cands.find(c=>ckey(c.code)===k);
    if(!s){s=W_OBJ[w.code]||(W_OBJ[w.code]={});
      Object.assign(s,{code:w.code,name:w.name,key:w.key||w.code,tencent:w.tencent,watch:true,type:'自选',currency:'CNY',shares:null,available:null,cost:null,
        stance:w.focus||'',source:w.source,added:w.added,industry:w.industry,snap:Object.assign({},w.snap||{},{tech:w.tech}),announcements:w.announcements||[]});
      if(!S.klines[w.code])S.klines[w.code]=[]}
    out.push({s,w})});
  cands.forEach(s=>{const k=ckey(s.code);if(!seen.has(k)){seen.add(k);out.push({s,w:null})}});
  return out.map(x=>Object.assign(x,{g:grpOf(x.s)}))}
function trackRow(it){
  const {s,w,g}=it,q=quoteOf(s),t=(s.snap&&s.snap.tech)||{},cr=coreRow(s.code),px=q.price;
  const rel=v=>isNum(px)&&isNum(v)&&v?(px/v-1)*100:null;
  const up=cr&&isNum(cr.target)&&isNum(px)&&px?(cr.target/px-1)*100:(cr?cr.upside:null);
  const sg=w&&(w.signals||[])[0];
  return {s,w,g,q,cr,sg,name:s.name,pct:q.pct,ma20:rel(t.ma20),h20:rel(t.high20),l20:rel(t.low20),up,pp:cr?cr.pp:null,
    sig:sg?sg.date+(sg.time||''):'',note:(w&&w.focus)||s.stance||''}}
const TFL={all:['全部',()=>true],core:['长线',r=>r.g==='core'],trade:['交易',r=>r.g==='trade'],watch:['待观察',r=>r.g==='watch'],
  cand:['候选',r=>r.g==='cand'],self:['自选',r=>r.g==='cand'||r.g==='self'],buy:['建议买入',r=>r.cr&&/^(买入|补仓)/.test(r.cr.advice)],policy:['政策相关',r=>!!r.pp]};
/* 手工候选名单（fw cand / POST /api/cands）：用户维护，总是显示在候选区；写请求带 X-FW-Console 头 */
async function apiWrite(path,body){
  const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json','X-FW-Console':'1'},body:JSON.stringify(body)});
  let j={};try{j=await r.json()}catch(e){j={error:'HTTP '+r.status}}
  if(!r.ok)throw new Error(j.error||'HTTP '+r.status);return j}
const manualList=()=>(D.watch||[]).filter(w=>w.source==='manual');
function candBox(){
  const L=manualList();
  return `<div class="cand-box"><b>手工候选名单</b><span class="hint">你维护的股票总是显示在候选区；系统只在通过长线条件且进入买入区时给买入建议</span>
    <span class="chips">${L.map(w=>`<span class="chip"><a href="#track/${esc(w.code)}">${esc(w.name||w.code)}</a><span class="code">${esc(w.code)}</span><button title="移出手工候选名单" data-cand-rm="${esc(w.code)}">✕</button></span>`).join('')||'<span class="muted small">（空）</span>'}</span>
    <span class="cand-add"><input id="candCode" placeholder="股票代码，多只用逗号或空格分隔" size="26"><button class="btn" id="candAdd">加入</button></span>
    <span class="small" id="candMsg"></span></div>`}
async function candAfter(msg,bad){
  try{await fetchSections(['portfolio','watch','core']);applyPortfolio()}catch(e){}
  render(true);const m=$('#candMsg');if(m){m.textContent=msg;m.className='small '+(bad?'down':'muted')}}
function bindCandBox(){
  const inp=$('#candCode'),btn=$('#candAdd');if(!inp)return;
  const add=async()=>{const v=inp.value.trim();if(!v)return;btn.disabled=true;$('#candMsg').textContent='核对代码中…';
    try{const r=await apiWrite('/api/cands',{codes:v.split(/[\s,，、]+/).filter(Boolean)});
      const names=(r.added||[]).map(w=>`${w.name} ${w.code}`).join('、');
      await candAfter(`已加入：${names}${(r.held||[]).length?`（${r.held.join('、')} 已持仓，不显示在候选区）`:''}。估值和长线条件在下次长线复查后出现。`)}
    catch(e){btn.disabled=false;const m=$('#candMsg');m.textContent=e.message;m.className='small down'}};
  btn.onclick=add;inp.onkeydown=e=>{if(e.key==='Enter')add()};
  document.querySelectorAll('[data-cand-rm]').forEach(b=>b.onclick=async e=>{e.stopPropagation();const c=b.dataset.candRm;
    if(!confirm(`把 ${c} 移出手工候选名单？`))return;
    try{await apiWrite('/api/cands/remove',{codes:[c]});await candAfter(`已移出 ${c}`)}catch(err){alert('移出失败：'+err.message)}})}
function feedHtml(items){
  const since=new Date(Date.now()-30*864e5).toISOString().slice(0,10),ev=[];
  items.forEach(({s,w})=>{
    ((w&&w.signals)||[]).forEach(x=>ev.push({t:`${x.date.slice(0,4)}-${x.date.slice(4,6)}-${x.date.slice(6)} ${x.time||''}`,s,x}));
    (s.announcements||[]).forEach(a=>{if((a.date||'').slice(0,10)>=since)ev.push({t:(a.date||'').slice(0,16),s,a})})});
  ev.sort((a,b)=>b.t.localeCompare(a.t));
  if(!ev.length)return '<div class="empty">近 30 天没有信号和公告</div>';
  return `<div class="timeline">${ev.slice(0,40).map(e=>{const nm=`<a href="#track/${esc(e.s.code)}"><b>${esc(e.s.name)}</b></a>`;
    return e.x?`<div class="tl ${e.x.sent?'sent':''}"><div class="h"><b class="num">${esc(e.t.slice(5))}</b> · <span class="tag new">信号</span> ${nm} · ${esc(e.x.label)} ${decTag(e.x)}</div>
      <div class="sig">${esc(e.x.price)}${e.x.zone?` 区间 ${esc(e.x.zone.join('~'))}`:''} — ${esc(e.x.reason||'')}${e.x.note?`<div class="small muted">判断：${esc(e.x.note)}</div>`:''}</div></div>`
    :`<div class="tl"><div class="h"><b class="num">${esc(e.t.slice(5))}</b> · <span class="tag">公告</span> ${nm}</div><div><a href="${esc(e.a.url)}" target="_blank" rel="noopener">${esc(e.a.title)}</a></div></div>`}).join('')}</div>`}
function policyHtml(){
  const C=D.core;if(!C)return '<div class="card section empty"><b>还没有长线复查结果</b>运行 fw core review 生成 core_auto.json 后刷新。</div>';
  const P=C.policy||{},pp=P.params||{},maxp=pp.max_points||10,hl=pp.half_life_days||{};
  const upInd=(P.industries||[]).filter(x=>(TIER_R[x.tier]??1)!==(TIER_R[x.tier_base]??1));
  let h='';
  // 政策事件 + 行业景气
  const ev=(P.active||[]).map(e=>`<div class="ev"><div class="m"><span class="num">${esc(e.date)}</span><span class="tag etf">${esc(PTYPE[e.type]||e.type)} · 半衰期 ${esc(e.half_life_days||hl[e.type]||'-')} 天</span><span>已过 ${esc(e.age_days)} 天</span></div>
    <div class="t">${e.url?`<a href="${esc(e.url)}" target="_blank" rel="noopener">${esc(e.title)}</a>`:esc(e.title)}</div>
    <div class="m"><span>权重 <b class="num">${fx(e.w,2)}</b></span><div class="bar" style="width:120px"><i style="width:${Math.round((e.w||0)*100)}%"></i></div>
    <span>减半 ${esc(e.half_at||'-')}</span><span>失效 ${esc(e.expire||'-')}</span>${e.local?`<span class="code">${esc(e.local)}</span>`:''}</div></div>`).join('')||'<div class="empty">当前没有有效政策事件（已全部衰减失效或未录入）</div>';
  const stk=Object.entries(P.stocks||{}).filter(([,v])=>v.pts).map(([c,v])=>`<li><span class="d">${esc(c)}</span><span>个股政策分 <b class="${cls(v.pts)}">${sign(v.pts)}${fx(v.pts,1)}</b>：${esc(v.why||'')}</span></li>`).join('');
  const ind=`<div class="tbl-wrap"><table class="sortable-tbl" data-sid="industry-heat"><thead><tr><th class="l">行业</th><th>基础分</th><th>政策分</th><th>最终分</th><th class="l">档位</th><th class="l">依据</th></tr></thead><tbody>`+
    (P.industries||[]).map(x=>{const ch=(TIER_R[x.tier]??1)!==(TIER_R[x.tier_base]??1);
      return `<tr><td class="l" data-v="${esc(x.name)}"><b>${esc(x.name)}</b>${x.rank?`<span class="code">第 ${esc(x.rank)}/${esc(x.of)}</span>`:''}</td><td class="num">${fx(x.score_base,1)}</td>
      <td data-v="${isNum(x.policy_pts)?x.policy_pts:0}"><div style="display:flex;gap:6px;align-items:center;justify-content:flex-end"><span class="num small ${cls(x.policy_pts)}">${x.policy_pts?sign(x.policy_pts)+fx(x.policy_pts,1):'0'}</span>${pbar(x.policy_pts,maxp)}</div></td>
      <td class="num"><b>${fx(x.score,1)}</b></td>
      <td class="l small" data-v="${TIER_R[x.tier]??''}">${ch?`${esc(TIER[x.tier_base])} → <b>${esc(TIER[x.tier])}</b><span class="tag ${TIER_R[x.tier]>TIER_R[x.tier_base]?'new':'ok'}">政策调档</span>`:esc(TIER[x.tier]||'-')}</td>
      <td class="l"><div class="stance" style="max-width:300px" title="${esc(x.why||x.policy_brief||'')}">${esc(x.why||'持仓行业，无政策分')}</div></td></tr>`}).join('')+'</tbody></table></div>';
  h+=`<div class="grid two section"><div class="card"><h3>行业景气 = 基础分 + 政策分 <span class="hint">${esc(C.industry_span||'')} · 政策分 ±${maxp} 封顶 · 进高景气仍需净利增长</span></h3><div style="max-height:620px;overflow:auto">${ind}</div>
      ${stk?`<ul class="list" style="margin-top:8px">${stk}</ul>`:''}</div>
    <div class="card"><h3>有效政策事件 <span class="hint">权重 = 0.5^(天数/半衰期)，&lt; ${esc(pp.min_weight??0.05)} 失效</span></h3>${ev}
      <div class="small muted" style="margin-top:10px">半衰期：${Object.entries(hl).map(([k,v])=>`${esc(PTYPE[k]||k)} ${esc(v)} 天`).join(' · ')}。事件库 policy_signals.json，录入规则 data/research/policy/PROMPT.md。</div></div></div>`;
  if(C.report)h+=`<div class="card section"><h3>最新政策信号报告 <span class="hint">${esc(C.report.name)}</span></h3><details class="fold" open><summary>展开 / 收起</summary><div class="md">${md(C.report.md)}</div></details></div>`;
  if((C.errors||[]).length)h+=`<div class="errs">复查数据缺失：${esc(C.errors.join('；'))}</div>`;
  return h.replace('<h3>有效政策事件 <span class="hint">',`<h3>有效政策事件 <span class="hint">${(P.active||[]).length} 个 · 因政策跨档行业：${esc(upInd.map(x=>x.name).join('、')||'无')} · `)}
function trackView(code){
  const items=trackItems(),all=items.map(trackRow);
  const rows=all.filter((TFL[TF.f]||TFL.all)[1]);
  if(TF.k){const k=TF.k,dir=TF.asc?1:-1;rows.sort((a,b)=>{const x=a[k],y=b[k];
    if(k==='name'||k==='sig')return dir*String(x||'').localeCompare(String(y||''),'zh');return dir*((isNum(x)?x:-Infinity)-(isNum(y)?y:-Infinity))})}
  else rows.sort((a,b)=>(GRANK[a.g]-GRANK[b.g])||((isNum(b.pct)?b.pct:-99)-(isNum(a.pct)?a.pct:-99)));
  TF.order=rows.map(r=>r.s.code);
  const th=(k,l,cl='')=>`<th class="sortable ${cl} ${TF.k===k?'sorted'+(TF.asc?' asc':''):''}" data-tsort="${k}">${l}</th>`;
  const fbar=`<div class="fbar">${Object.entries(TFL).map(([k,[l,f]])=>`<button class="btn ${TF.f===k?'on':''}" data-tf="${k}">${l}<span class="n">${all.filter(f).length}</span></button>`).join('')}</div>`;
  const C=D.core||{},asof=(C.generated_at||C.asof||'').slice(0,16);
  const body=rows.length?rows.map(r=>{const {s,q,cr,sg}=r,d=priceDigits(s),a=cr?advParts(cr.advice):null,newAnn=r.w&&r.w.snap&&(r.w.snap.announcements_new||[]).length;
    return `<tr data-code="${esc(s.code)}" class="${ckey(s.code)===ckey(code)?'sel':''}"><td class="l name"><b>${esc(s.name)}</b>${grpTag(r.g)}${s.manual?'<span class="tag warn" title="手工候选名单（fw cand）">手工</span>':''}${thTags(s.thesis)}<span class="code">${esc(s.key||s.code)}${s.industry?' · '+esc(s.industry):''}</span>${newAnn?'<span class="tag new">新公告</span>':''}</td>
      <td class="num ${cls(q.pct)}">${fx(q.price,d)}</td><td class="num ${cls(q.pct)}">${pct(q.pct)}</td>
      <td class="num ${cls(r.ma20)}">${pct(r.ma20,1)}</td><td class="num ${cls(r.h20)}">${pct(r.h20,1)}</td><td class="num ${cls(r.l20)}">${pct(r.l20,1)}</td>
      <td class="l small">${esc(cr&&cr.zone||'-')}</td><td class="num">${cr&&isNum(cr.target)?fx(cr.target,d):'-'}</td><td class="num ${cls(r.up)}">${pct(r.up,1)}</td>
      <td class="num small ${cls(r.pp)}">${r.pp?sign(r.pp)+fx(r.pp,1):'-'}</td>
      <td class="l">${a?`<span class="tag ${advCls(a.verb)}" title="${esc(cr.advice)}">${esc(a.verb)}</span>`:'<span class="muted">-</span>'}</td>
      <td class="l small">${sg?`${esc(sg.date.slice(4,6)+'-'+sg.date.slice(6))} ${esc(sg.time||'')} ${esc(sg.label)} ${decTag(sg)}`:'<span class="muted">-</span>'}</td>
      <td class="l">${r.note?`<div class="stance pop" data-full="${esc(r.note)}" title="点击查看全文">${esc(r.note)}</div>`:'<span class="muted">-</span>'}</td></tr>`}).join('')
    :`<tr><td colspan="13" class="empty">没有「${esc(TFL[TF.f][0])}」标的</td></tr>`;
  let h=`<div class="card section" style="padding:0"><div style="padding:16px 18px 4px"><h3>股市追踪 <span class="hint">持仓 ${stocks.length} + 自选 ${(D.watch||[]).length}，共 ${all.length} 只 · 分区 / 目标价 / 建议来自长线复查${asof?'（'+esc(asof)+'）':''}，空间按实时价重算 · 自选只找买点 · 点行在右侧看详情</span></h3>${fbar}${candBox()}</div>
    <div class="tbl-wrap"><table class="hold"><thead><tr>${th('name','名称','l')}<th>现价</th>${th('pct','涨跌幅')}${th('ma20','距MA20')}${th('h20','距20日高')}${th('l20','距20日低')}<th class="l">分区</th><th>目标价</th>${th('up','空间')}${th('pp','政策分')}<th class="l">建议</th>${th('sig','最近信号','l')}<th class="l">要点 / 定位</th></tr></thead><tbody>${body}</tbody></table></div></div>
    <div class="card section"><h3>近期动态 <span class="hint">自选信号（近 10 天）+ 全部标的公告（近 30 天），按时间倒序</span></h3><div style="max-height:520px;overflow:auto">${feedHtml(items)}</div></div>
    ${policyHtml()}`;
  const it=code?items.find(x=>ckey(x.s.code)===ckey(code)):null;
  if(it){const idx=TF.order.findIndex(c=>ckey(c)===ckey(code));
    h+=`<div class="drawer-mask" id="dmask"></div><aside class="drawer${TF.dcode===it.s.code?'':' anim'}" id="drawer"><div class="dhead"><button class="btn" data-dnav="-1" ${idx<=0?'disabled':''} title="上一只（当前筛选与排序）">‹</button><button class="btn" data-dnav="1" ${idx<0||idx>=TF.order.length-1?'disabled':''} title="下一只">›</button>
      <span class="small muted">${idx>=0?`${idx+1} / ${TF.order.length}`:''}</span><span style="flex:1"></span><button class="btn" id="dclose" title="关闭（Esc）">✕ 关闭</button></div>${detailHtml(it.s,it.w)}</aside>`}
  const keep=it&&TF.dcode===it.s.code,top=keep&&$('#drawer')?$('#drawer').scrollTop:0;
  $('#view').innerHTML=h;
  document.body.classList.toggle('noscroll',!!it);
  TF.dcode=it?it.s.code:null;
  document.querySelectorAll('[data-tf]').forEach(el=>el.onclick=()=>{TF.f=el.dataset.tf;render(true)});
  document.querySelectorAll('th[data-tsort]').forEach(el=>el.onclick=()=>{const k=el.dataset.tsort;if(TF.k===k)TF.asc=!TF.asc;else{TF.k=k;TF.asc=k==='name'}render(true)});
  document.querySelectorAll('tr[data-code]').forEach(el=>el.onclick=()=>{location.hash='#track/'+el.dataset.code});
  bindPop();
  bindCandBox();
  if(it){const dr=$('#drawer');dr.scrollTop=top;
    $('#dmask').onclick=()=>{location.hash='#track'};$('#dclose').onclick=()=>{location.hash='#track'};
    dr.querySelectorAll('[data-dnav]').forEach(b=>b.onclick=()=>{const i=TF.order.findIndex(c=>ckey(c)===ckey(code))+(+b.dataset.dnav);if(TF.order[i])location.hash='#track/'+TF.order[i]});
    bindDetail(it.s)}
}

/* ---------- 行业资金变化（新浪板块资金，近 5 / 20 日；后端 fw.sources.sector_flow）；两张表都可点表头排序 ---------- */
const SF_STATE_CLS={'加速流入':'up','持续流入':'up','由出转入':'up','由入转出':'down','持续流出':'down','加速流出':'down'};
function sectorFlowCard(){
  const F=D.sector_flows;if(!F||!(F.industries||[]).length)return '';
  const yi=v=>isNum(v)?`<span class="${cls(v)}">${sign(v)}${v.toFixed(1)}</span>`:'-';
  const st=s=>`<span class="tag ${SF_STATE_CLS[s]==='up'?'new':SF_STATE_CLS[s]==='down'?'ok':''}">${esc(s)}</span>`;
  const streak=n=>n?`<span class="${n>0?'up':'down'}">${n>0?'入':'出'} ${Math.abs(n)} 日</span>`:'-';
  const row=(x,extra)=>`<tr><td class="l" data-v="${esc(x.name)}">${esc(x.name)}${extra||''}</td><td>${yi(x.today_yi)}</td><td>${yi(x.s5_yi)}</td><td>${yi(x.p5_yi)}</td><td class="l">${st(x.state)}</td><td>${yi(x.s20_yi)}</td><td${isNum(x.streak)&&x.streak?` data-v="${x.streak}"`:''}>${streak(x.streak)}</td>`;
  const head=(first,more)=>`<thead><tr><th class="l">${first}</th><th>今日</th><th>近 5 日</th><th>前 5 日</th><th class="l">状态</th><th>近 20 日</th><th>连续</th>${more||''}</tr></thead>`;
  const groups=(F.groups||[]).map(g=>row(g,`<div class="small muted">${esc((g.members||[]).join(' + '))}</div>`)+'</tr>').join('');
  const inds=F.industries.map(x=>{const ch=isNum(x.rank5_week_ago)?x.rank5_week_ago-x.rank5:null;
    return row(x)+`<td>${x.rank5}${ch?` <span class="small ${ch>0?'up':'down'}">${ch>0?'↑':'↓'}${Math.abs(ch)}</span>`:''}</td></tr>`}).join('');
  const turn=(F.turning||[]);
  return `<div class="card section"><h3>行业资金变化 <span class="hint">新浪板块净流入，单位亿元 · 截至 ${esc(F.date||'-')}${F.live?'（今日为盘中累计）':''} · 状态比较近 5 日与前 5 日 · 点表头排序</span></h3>
    ${turn.length?`<div class="small" style="margin:4px 0 8px">资金转向：${turn.map(esc).join('、')}</div>`:''}
    <div class="tbl-wrap"><table class="sortable-tbl" data-sid="sf-groups">${head('关注分组')}<tbody>${groups||'<tr><td colspan="7" class="empty">signals/sector_groups.json 没有分组</td></tr>'}</tbody></table></div>
    <details class="fold"><summary>全部 ${F.industries.length} 个行业（默认按近 5 日净流入排序，排名箭头为与一周前相比）</summary>
      <div class="tbl-wrap"><table class="sortable-tbl" data-sid="sf-industries">${head('行业','<th>5 日排名</th>')}<tbody>${inds}</tbody></table></div></details>
    ${(F.errors||[]).length?`<div class="small muted">数据缺口：${F.errors.map(esc).join('；')}</div>`:''}</div>`;
}

/* ---------------- router ---------------- */
function currentRoute(){const [tab,arg]=(location.hash.slice(1)||'overview').split('/');return {tab:['overview','track','logs','ops','service','settings'].includes(tab)?tab:'overview',code:arg,arg}}
function render(soft){
  const r=currentRoute();
  document.querySelectorAll('#tabs a').forEach(a=>a.classList.toggle('on',a.dataset.tab===r.tab));
  renderIndices();
  if(r.tab!=='track')document.body.classList.remove('noscroll');
  const y=window.scrollY;
  if(r.tab==='overview')overview();
  else if(r.tab==='track')trackView(r.code);
  else if(r.tab==='logs'){if(soft)return;logsView(r.arg)}
  else if(r.tab==='ops'){if(soft)return;opsView()}
  else if(r.tab==='service'){if(soft)return;window.FW_SERVICE($('#view'))}
  else if(r.tab==='settings'){if(soft)return;window.FW_SETTINGS($('#view'),r.arg)}
  if(soft)window.scrollTo(0,y);
}
let lastRoute=location.hash;
window.addEventListener('hashchange',()=>{
  const prev=(lastRoute.slice(1)||'overview').split('/')[0],tab=currentRoute().tab;
  if(prev==='settings'&&tab!=='settings'&&window.FW_SETTINGS_DIRTY&&window.FW_SETTINGS_DIRTY()&&!confirm('当前配置有未保存的修改，确定离开？')){
    history.replaceState(null,'',lastRoute);return}
  lastRoute=location.hash;
  render(false);
  if(tab!==prev)window.scrollTo(0,0);   // 同一页签内切换（如配置项、日志日期、打开个股抽屉）不跳回顶部
  syncData();
});

/* ---------------- 接口数据同步 ---------------- */
const TAB_SECTIONS={overview:['portfolio','core'],track:['portfolio','watch','core','logs'],logs:['logs'],ops:['operations','logs']};
let syncing=false;
async function syncData(){
  const tab=currentRoute().tab,need=TAB_SECTIONS[tab];
  if(!need||syncing)return;
  syncing=true;
  let changed=[];
  try{changed=await fetchSections(need)}catch(e){/* 网页服务暂时不可用：保留现有数据 */}
  finally{syncing=false}
  renderFoot();
  if(!changed.length)return;
  if(changed.includes('portfolio'))applyPortfolio();
  if(currentRoute().tab!==tab)return;
  if(tab==='logs'||tab==='ops'){const y=window.scrollY;render(false);window.scrollTo(0,y)}else render(true);
}
function renderFoot(){
  const t=dataAt?dataAt.toTimeString().slice(0,8):'-';
  $('#foot').innerHTML=`数据读取于 ${t}（切换页签与每分钟自动更新）· 行情快照 ${esc(D.snapshot_at||'-')} · 实时价格来自腾讯财经，每 30 秒刷新 · 仅供参考，不构成投资建议`;
}
setInterval(()=>{if(!document.hidden)syncData()},60000);

$('#btnRefresh').onclick=()=>{refreshLive();syncData()};
$('#btnAuto').onclick=()=>setAuto(!S.auto);
// 任何页签（含异步渲染的日志 / 报告）里新出现的可排序表格自动绑定；已绑定的表不重复处理，排序本身的 DOM 移动不会再触发
let tsPending=false;
new MutationObserver(()=>{if(tsPending)return;tsPending=true;requestAnimationFrame(()=>{tsPending=false;bindSortTables($('#view'))})})
  .observe($('#view'),{childList:true,subtree:true});
renderFoot();
setStatus('snap');render(false);setAuto(true);refreshLive();
})();
