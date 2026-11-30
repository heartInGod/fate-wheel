/* 系统配置页（#settings）：编辑 config/ data/config/ signals/ 下的配置、手动触发 flow、重启服务、刷新控制台数据。
   只在经网页服务（fw start → fw-web，http://localhost:8765）打开时可用；双击 file:// 打开只显示提示。
   写操作带请求头 X-FW-Console: 1（服务端据此拒绝其他网站发起的请求）。 */
(function () {
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  const st = {list: null, cur: null, doc: null, orig: '', status: null, msg: '', poll: null};

  async function api(method, path, body) {
    const r = await fetch(path, {method, headers: {'Content-Type': 'application/json', 'X-FW-Console': '1'},
      body: body === undefined ? undefined : JSON.stringify(body)});
    let j = {};
    try { j = await r.json(); } catch (e) { j = {error: `HTTP ${r.status}`}; }
    if (!r.ok) throw new Error(j.error || `HTTP ${r.status}`);
    return j;
  }

  const FLOW_NAMES = {premarket: '盘前分析', intraday: '盘中分析', close: '收盘复盘', weekly: '周报', stock_selection: '周度选股', maintenance: '维护'};
  const RUN_CN = {completed: '完成', failed: '失败', running: '运行中', skipped: '跳过'};
  const RUN_TAG = {completed: 'ok', failed: 'new', running: 'warn'};

  function opsCard(s) {
    const runs = (s.runs || []).slice(-12).reverse().map(r => `<tr><td class="l">${esc(FLOW_NAMES[r.flow] || r.flow)}</td><td>${esc((r.scheduled_at || '').slice(11, 16))}</td>
      <td>${esc((r.ended_at || '').slice(11, 16) || '-')}</td><td class="l"><span class="tag ${RUN_TAG[r.status] || ''}">${esc(RUN_CN[r.status] || r.status)}</span></td></tr>`).join('');
    const rs = s.restart || {};
    return `<div class="card section">
      <h3>服务与运维 <span class="hint">运行模式 <b>${esc(s.mode)}</b> · ${esc(s.service)}</span></h3>
      ${s.running && s.running.length ? `<div class="errs" style="margin:6px 0">正在运行：${s.running.map(esc).join('、')}（重启会中断它们）</div>` : ''}
      ${rs.running ? '<div class="errs" style="margin:6px 0">正在重启服务…</div>' : rs.result ? `<div class="small muted">上次重启 ${esc((rs.result.at || '').slice(11, 19))}：${rs.result.rc === 0 ? '成功' : '失败'} · ${esc(rs.result.service)}</div>` : ''}
      <div class="grid" style="grid-template-columns:1.3fr 1fr;gap:18px;margin-top:10px">
        <div>
          <div class="small muted" style="margin-bottom:6px">手动触发 flow（经 Prefect 部署提交给 worker，和定时运行一样有守卫与去重；加「强制」才会跳过时间窗和去重）</div>
          <div class="cfg-form">
            <label>flow <select id="runFlow">${(s.flows || []).map(f => `<option value="${f}">${esc(FLOW_NAMES[f] || f)}（${f}）</option>`).join('')}</select></label>
            <label>业务日期 <input id="runDate" type="date" value="${esc(s.today)}"></label>
            <label id="slotWrap">时点 <input id="runSlot" type="time" step="900" value="10:00"></label>
            <label class="ck"><input id="runForce" type="checkbox"> 强制</label>
            <label class="ck"><input id="runNoLlm" type="checkbox"> 不调用模型</label>
            <button class="btn on" id="btnRun">触发</button>
          </div>
          <div class="cfg-form" style="margin-top:10px">
            <button class="btn" id="btnRestart">重启服务（Prefect server + worker）</button>
            <button class="btn" id="btnConsole">刷新控制台数据</button>
          </div>
          <pre class="cfg-out" id="opsOut">${esc(st.msg)}</pre>
        </div>
        <div><div class="small muted" style="margin-bottom:6px">今天的运行（最近 12 条）</div>
          <div class="tbl-wrap"><table><thead><tr><th class="l">flow</th><th>计划</th><th>结束</th><th class="l">状态</th></tr></thead><tbody>${runs || '<tr><td colspan="4" class="empty">今天还没有运行</td></tr>'}</tbody></table></div></div>
      </div></div>`;
  }

  function editorCard() {
    if (!st.doc) return `<div class="card"><div class="empty">在左侧选择一份配置</div></div>`;
    const d = st.doc;
    return `<div class="card">
      <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap"><h3 style="margin:0">${esc(d.title)}</h3><span class="small muted">${esc(d.path)}</span>
        <span id="dirty" class="tag warn" style="display:none">未保存</span></div>
      ${d.note ? `<div class="small muted" style="margin:6px 0">${esc(d.note)}</div>` : ''}
      <textarea class="cfg-text" id="cfgText" spellcheck="false">${esc(d.text)}</textarea>
      <div class="cfg-form" style="margin-top:10px">
        <button class="btn" id="btnFmt">格式化 / 检查 JSON</button>
        <button class="btn" id="btnReload">放弃修改</button>
        <button class="btn on" id="btnSave">保存</button>
        <span class="small muted">保存前服务端会逐项校验，旧版本备份到 ~/.fate-wheel/backup/config/；改动下次运行生效</span>
      </div>
      <pre class="cfg-out" id="cfgOut"></pre></div>`;
  }

  function navHtml() {
    const groups = {};
    (st.list || []).forEach(c => (groups[c.group] = groups[c.group] || []).push(c));
    return Object.entries(groups).map(([g, cs]) => `<div class="small muted" style="padding:8px 10px 2px">${esc(g)}</div>` +
      cs.map(c => `<a href="#settings/${c.name}" class="${st.cur === c.name ? 'on' : ''}" title="${esc(c.path)}"><span>${esc(c.title)}</span><span class="small muted">${esc(c.path.split('/').pop())}</span></a>`).join('')).join('');
  }

  function out(id, text, bad) {
    const el = document.getElementById(id);
    if (el) { el.textContent = text; el.classList.toggle('bad', !!bad); }
  }

  function paint(view) {
    view.innerHTML = opsCard(st.status) + `<div class="log-layout"><nav class="card picker">${navHtml()}</nav><div>${editorCard()}</div></div>`;
    const flowSel = document.getElementById('runFlow');
    const syncSlot = () => { document.getElementById('slotWrap').style.display = flowSel.value === 'intraday' ? '' : 'none'; };
    flowSel.onchange = syncSlot; syncSlot();
    document.getElementById('btnRun').onclick = async () => {
      const body = {flow: flowSel.value, date: document.getElementById('runDate').value, slot: document.getElementById('runSlot').value,
        force: document.getElementById('runForce').checked, no_llm: document.getElementById('runNoLlm').checked};
      const desc = `${FLOW_NAMES[body.flow] || body.flow} ${body.date}${body.flow === 'intraday' ? ' ' + body.slot : ''}${body.force ? '（强制）' : ''}${body.no_llm ? '（不调用模型）' : ''}`;
      if (!confirm(`确认触发：${desc}？\n会经 Prefect 提交给 worker 实际运行${body.no_llm ? '' : '，并按规则发送飞书通知'}。`)) return;
      out('opsOut', '提交中…');
      try { const r = await api('POST', '/api/run', body); st.msg = `已提交 ${desc}\n${JSON.stringify(r, null, 2)}`; out('opsOut', st.msg); }
      catch (e) { out('opsOut', '触发失败：' + e.message, true); }
    };
    document.getElementById('btnRestart').onclick = async () => {
      const busy = (st.status.running || []).length ? `\n正在运行的 ${st.status.running.join('、')} 会被中断。` : '';
      if (!confirm(`确认重启 Prefect server 和 worker？${busy}\n网页服务本身不重启。`)) return;
      try { await api('POST', '/api/restart'); st.msg = '已开始重启，完成后这里会更新状态…'; out('opsOut', st.msg); watchRestart(view); }
      catch (e) { out('opsOut', '重启失败：' + e.message, true); }
    };
    document.getElementById('btnConsole').onclick = async () => {
      out('opsOut', '正在生成控制台数据…');
      try { const r = await api('POST', '/api/console/refresh'); st.msg = r.message + '\n刷新页面后生效。'; out('opsOut', st.msg); }
      catch (e) { out('opsOut', '生成失败：' + e.message, true); }
    };
    const ta = document.getElementById('cfgText');
    if (!ta) return;
    const markDirty = () => { document.getElementById('dirty').style.display = ta.value !== st.orig ? '' : 'none'; };
    ta.oninput = markDirty;
    ta.onkeydown = e => { if (e.key === 'Tab') { e.preventDefault(); const p = ta.selectionStart; ta.setRangeText('  ', p, ta.selectionEnd, 'end'); markDirty(); } };
    document.getElementById('btnFmt').onclick = () => {
      try { ta.value = JSON.stringify(JSON.parse(ta.value), null, 2); markDirty(); out('cfgOut', 'JSON 格式正确（保存时服务端还会做业务校验）'); }
      catch (e) { out('cfgOut', 'JSON 格式错误：' + e.message, true); }
    };
    document.getElementById('btnReload').onclick = () => { if (ta.value === st.orig || confirm('放弃未保存的修改？')) loadDoc(st.cur, view); };
    document.getElementById('btnSave').onclick = async () => {
      if (ta.value === st.orig) { out('cfgOut', '内容没有变化'); return; }
      try { JSON.parse(ta.value); } catch (e) { out('cfgOut', 'JSON 格式错误：' + e.message, true); return; }
      if (!confirm(`保存 ${st.doc.path}？\n旧版本会备份，改动在下次运行时生效。`)) return;
      out('cfgOut', '保存中…');
      try {
        const r = await api('PUT', `/api/config?name=${encodeURIComponent(st.cur)}`, {text: ta.value, mtime: st.doc.mtime});
        if (!r.saved) { out('cfgOut', r.message); return; }
        await loadDoc(st.cur, view, false);
        out('cfgOut', `已保存。改动的顶层项：${(r.changed || []).join('、')}\n旧版本：${r.backup}${r.hint ? '\n⚠ ' + r.hint : ''}`);
      } catch (e) { out('cfgOut', '保存失败：' + e.message, true); }
    };
  }

  async function loadDoc(name, view, repaint = true) {
    st.cur = name;
    try { st.doc = await api('GET', `/api/config?name=${encodeURIComponent(name)}`); st.orig = st.doc.text; }
    catch (e) { st.doc = null; st.msg = '读取配置失败：' + e.message; }
    paint(view);
  }

  function watchRestart(view) {
    clearInterval(st.poll);
    st.poll = setInterval(async () => {
      try {
        st.status = await api('GET', '/api/status');
        if (!(st.status.restart || {}).running) {
          clearInterval(st.poll);
          const r = st.status.restart.result || {};
          st.msg = `重启${r.rc === 0 ? '完成' : '失败（看 journalctl -u fw-prefect-server / fw-prefect-worker）'}：${r.service || ''}`;
          if (location.hash.startsWith('#settings')) paint(view);
        }
      } catch (e) { /* 重启期间偶尔取不到状态，继续等 */ }
    }, 3000);
  }

  window.FW_SETTINGS = async function (view, name) {
    if (location.protocol === 'file:') {
      view.innerHTML = `<div class="card section empty"><b>系统配置需要通过网页服务打开</b>当前是直接打开的本地文件，只能查看。请在 WSL 里运行 <code>fw start</code>，再用 <code>fw view</code> 打开（地址 http://localhost:8765/web/console.html）。</div>`;
      return;
    }
    if (st.cur && name !== st.cur && document.getElementById('cfgText') && document.getElementById('cfgText').value !== st.orig &&
        !confirm('当前配置有未保存的修改，确定离开？')) { location.hash = '#settings/' + st.cur; return; }
    view.innerHTML = '<div class="card section empty">读取中…</div>';
    try {
      [st.status, st.list] = await Promise.all([api('GET', '/api/status'), st.list ? Promise.resolve(st.list) : api('GET', '/api/configs')]);
    } catch (e) {
      view.innerHTML = `<div class="card section empty"><b>连不上网页服务</b>${esc(e.message)}。请确认 <code>fw start</code> 已运行（fw-web 服务）。</div>`;
      return;
    }
    const pick = name && st.list.some(c => c.name === name) ? name : (st.cur || st.list[0].name);
    if (pick !== st.cur || !st.doc) await loadDoc(pick, view); else paint(view);
  };
})();
