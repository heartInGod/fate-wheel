/* 两个页签（需经后台 fw-daemon 打开，http://localhost:8765；双击 file:// 打开只显示提示）：
   #service          服务运维：后台状态、调度表（下次触发 / 暂停 / 运行中）、今天的运行与步骤、手动触发、暂停 / 恢复定时
   #settings/<name>  系统配置：编辑 config/ data/config/ signals/ 下的配置
   写操作带请求头 X-FW-Console: 1（服务端据此拒绝其他网站发起的请求）。 */
(function () {
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  const st = {list: null, cur: null, doc: null, orig: '', status: null, msg: '', poll: null, seq: 0,
    mode: 'json', base: null, origCanon: '', jsonText: '', modePref: {}};

  async function api(method, path, body) {
    const r = await fetch(path, {method, headers: {'Content-Type': 'application/json', 'X-FW-Console': '1'},
      body: body === undefined ? undefined : JSON.stringify(body)});
    let j = {};
    try { j = await r.json(); } catch (e) { j = {error: `HTTP ${r.status}`}; }
    if (!r.ok) throw new Error(j.error || `HTTP ${r.status}`);
    return j;
  }

  function needServer(view) {
    if (location.protocol !== 'file:') return false;
    view.innerHTML = `<div class="card section empty"><b>需要通过网页服务打开</b>当前是直接打开的本地文件，只能查看。请在 WSL 里运行 <code>fw start</code>，再用 <code>fw view</code> 打开（地址 http://localhost:8765/web/console.html）。</div>`;
    return true;
  }

  function cantConnect(view, e) {
    view.innerHTML = `<div class="card section empty"><b>连不上后台</b>${esc(e.message)}。请确认 <code>fw start</code> 已运行（fw-daemon 服务）。</div>`;
  }

  function out(id, text, bad) {
    const el = document.getElementById(id);
    if (el) { el.textContent = text; el.classList.toggle('bad', !!bad); }
  }

  /* ================================================================ 服务运维 */

  const FLOW_NAMES = {premarket: '盘前分析', premarket_watchdog: '盘前兜底', intraday: '盘中分析', close: '收盘复盘', weekly: '周报',
    stock_selection: '周度选股', maintenance: '维护'};
  const RUN_CN = {completed: '完成', failed: '失败', running: '运行中', skipped: '跳过', crashed: '中断'};
  const RUN_TAG = {completed: 'ok', failed: 'new', running: 'warn', crashed: 'new'};
  const TRIG_CN = {cron: '定时', catchup: '补偿', watchdog: '兜底', manual: '命令行', console: '控制台', signal: '盯盘信号'};

  function statusHtml(s) {
    const d = s.daemon || {};
    const busy = (d.jobs || []).filter(j => j.running);
    return `<h3>后台状态 <span class="hint">运行模式 <b>${esc(s.mode)}</b> · ${d.pid ? `fw-daemon pid ${esc(d.pid)} · 启动于 ${esc((d.started_at || '').slice(5, 16).replace('T', ' '))} · 线程池 ${esc(d.threads)}` : '后台对象不可用'}${d.scheduler === false ? ' · <b>调度器未运行</b>' : ''}</span></h3>
      ${busy.length ? `<div class="errs" style="margin:6px 0">正在运行：${busy.map(j => esc((FLOW_NAMES[j.job] || j.job) + '（' + j.running + '）')).join('、')}</div>` : ''}
      ${(d.catchups || []).length ? `<div class="small muted">启动补偿：${d.catchups.map(c => esc(`${c.job} ${c.scheduled_at.slice(5).replace('T', ' ')}（${c.why}）`)).join('、')}</div>` : ''}`;
  }

  function jobsHtml(s) {
    const rows = ((s.daemon || {}).jobs || []).map(j => `<tr><td class="l" title="${esc(j.desc)}">${esc(FLOW_NAMES[j.job] || j.job)}</td>
      <td>${j.paused ? '<span class="tag new">已暂停</span>' : esc((j.next_run || '-').slice(5, 16).replace('T', ' '))}</td>
      <td class="l">${j.running ? '<span class="tag warn">运行中</span>' : ''}</td>
      <td><button class="btn" data-pause="${esc(j.job)}" data-paused="${j.paused ? 1 : 0}">${j.paused ? '恢复定时' : '暂停定时'}</button></td></tr>`).join('');
    return `<table><thead><tr><th class="l">作业</th><th>下次触发</th><th class="l">状态</th><th></th></tr></thead><tbody>${rows || '<tr><td colspan="4" class="empty">没有调度信息</td></tr>'}</tbody></table>`;
  }

  function runsHtml(s) {
    const rows = (s.runs || []).slice(-15).reverse().map(r => {
      const bad = (r.steps || []).filter(x => !['completed', 'running'].includes(x.status));
      const steps = (r.steps || []).length ? `${(r.steps || []).filter(x => x.status === 'completed').length}/${(r.steps || []).length}` : '';
      return `<tr><td class="l">${esc(FLOW_NAMES[r.flow] || r.flow)}</td><td>${esc(TRIG_CN[r.trigger] || r.trigger || '')}</td><td>${esc((r.scheduled_at || '').slice(11, 16))}</td>
      <td>${esc((r.ended_at || '').slice(11, 16) || '-')}</td><td class="l"><span class="tag ${RUN_TAG[r.status] || ''}">${esc(RUN_CN[r.status] || r.status)}</span>
      <span class="small muted">${esc(steps)}</span>${bad.length ? `<div class="small muted">${bad.map(x => esc(`${x.step}#${x.attempt} ${x.status}${x.error ? '：' + x.error.slice(0, 80) : ''}`)).join('<br>')}</div>` : ''}</td></tr>`;
    }).join('');
    return `<table><thead><tr><th class="l">作业</th><th>来源</th><th>计划</th><th>结束</th><th class="l">状态 / 步骤</th></tr></thead><tbody>${rows || '<tr><td colspan="5" class="empty">今天还没有运行</td></tr>'}</tbody></table>`;
  }

  function serviceHtml(s) {
    return `<div class="card section" id="svcStatus">${statusHtml(s)}</div>
      <div class="grid" style="grid-template-columns:1.1fr 1.2fr;gap:18px">
        <div>
          <div class="card section">
            <h3>手动触发</h3>
            <div class="small muted" style="margin-bottom:6px">写入命令队列，后台立即执行；和定时运行一样有守卫与去重，加「强制」才会跳过时间窗和去重；同名作业正在跑时会被拒绝</div>
            <div class="cfg-form">
              <label>作业 <select id="runFlow">${(s.flows || []).map(f => `<option value="${f}">${esc(FLOW_NAMES[f] || f)}（${f}）</option>`).join('')}</select></label>
              <label>业务日期 <input id="runDate" type="date" value="${esc(s.today)}"></label>
              <label id="slotWrap">时点 <input id="runSlot" type="time" step="900" value="10:00"></label>
              <label class="ck"><input id="runForce" type="checkbox"> 强制</label>
              <label class="ck"><input id="runNoLlm" type="checkbox"> 不调用模型</label>
              <button class="btn on" id="btnRun">触发</button>
            </div>
            <pre class="cfg-out" id="opsOut">${esc(st.msg)}</pre>
          </div>
          <div class="card section"><h3>调度 <span class="hint">定时在 src/fw/flows/schedule.py，暂停后不再定时触发，手动触发不受影响</span></h3>
            <div class="tbl-wrap" id="svcJobs">${jobsHtml(s)}</div></div>
        </div>
        <div class="card section"><h3>今天的运行 <span class="hint">最近 15 条；步骤 = 完成数 / 总数，未完成的步骤列在下面</span></h3>
          <div class="tbl-wrap" id="svcRuns">${runsHtml(s)}</div></div>
      </div>`;
  }

  /* 只更新状态、调度与运行列表，不动表单（避免把用户填了一半的触发参数冲掉） */
  function refreshStatusParts() {
    const a = document.getElementById('svcStatus'), b = document.getElementById('svcRuns'), c = document.getElementById('svcJobs');
    if (a) a.innerHTML = statusHtml(st.status);
    if (b) b.innerHTML = runsHtml(st.status);
    if (c) { c.innerHTML = jobsHtml(st.status); bindPause(); }
  }

  async function reloadStatus() {
    try { st.status = await api('GET', '/api/status'); refreshStatusParts(); } catch (e) { /* 下次再取 */ }
  }

  function bindPause() {
    document.querySelectorAll('#svcJobs [data-pause]').forEach(b => b.onclick = async () => {
      const job = b.dataset.pause, resume = b.dataset.paused === '1';
      if (!confirm(`${resume ? '恢复' : '暂停'} ${FLOW_NAMES[job] || job} 的定时触发？${resume ? '' : '\n暂停期间到点不会运行，也不会被启动补偿补跑。'}`)) return;
      try { await api('POST', resume ? '/api/resume' : '/api/pause', {flow: job}); await reloadStatus(); }
      catch (e) { out('opsOut', `${resume ? '恢复' : '暂停'}失败：` + e.message, true); }
    });
  }

  /* 触发后轮询命令结果，直到完成 / 失败（页签切走就停） */
  function watchCommand(id, desc) {
    clearInterval(st.poll);
    st.poll = setInterval(async () => {
      if (location.hash.split('/')[0] !== '#service') { clearInterval(st.poll); return; }
      try {
        const c = await api('GET', `/api/command?id=${id}`);
        if (c.status === 'done' || c.status === 'failed') {
          clearInterval(st.poll);
          st.msg = `${desc}：${c.status === 'done' ? '完成' : '失败'}（命令 ${id}）${c.error ? '\n' + c.error : ''}\n${c.result ? JSON.stringify(c.result, null, 2) : ''}`;
          out('opsOut', st.msg, c.status === 'failed');
        }
        await reloadStatus();
      } catch (e) { /* 继续等 */ }
    }, 5000);
  }

  function bindService() {
    const flowSel = document.getElementById('runFlow');
    const syncSlot = () => { document.getElementById('slotWrap').style.display = flowSel.value === 'intraday' ? '' : 'none'; };
    flowSel.onchange = syncSlot; syncSlot();
    bindPause();
    document.getElementById('btnRun').onclick = async () => {
      const body = {flow: flowSel.value, date: document.getElementById('runDate').value, slot: document.getElementById('runSlot').value,
        force: document.getElementById('runForce').checked, no_llm: document.getElementById('runNoLlm').checked};
      const desc = `${FLOW_NAMES[body.flow] || body.flow} ${body.date}${body.flow === 'intraday' ? ' ' + body.slot : ''}${body.force ? '（强制）' : ''}${body.no_llm ? '（不调用模型）' : ''}`;
      if (!confirm(`确认触发：${desc}？\n后台会实际运行${body.no_llm ? '' : '，并按规则发送飞书通知'}。`)) return;
      out('opsOut', '提交中…');
      try {
        const r = await api('POST', '/api/run', body);
        st.msg = `已提交 ${desc}（命令 ${r.command_id}，${r.status === 'running' ? '后台已开始运行' : '等待后台接手'}）${r.hint ? '\n⚠ ' + r.hint : ''}\n运行结束后这里会显示结果…`;
        out('opsOut', st.msg);
        await reloadStatus();
        watchCommand(r.command_id, desc);
      } catch (e) { out('opsOut', '触发失败：' + e.message, true); }
    };
  }

  window.FW_SERVICE = async function (view) {
    if (needServer(view)) return;
    if (!st.status) view.innerHTML = '<div class="card section empty">读取中…</div>';
    try { st.status = await api('GET', '/api/status'); } catch (e) { cantConnect(view, e); return; }
    if (location.hash.split('/')[0] !== '#service') return;          // 等待期间已切走
    view.innerHTML = serviceHtml(st.status);
    bindService();
  };

  /* ================================================================ 系统配置 */

  function navHtml() {
    const groups = {};
    (st.list || []).forEach(c => (groups[c.group] = groups[c.group] || []).push(c));
    return Object.entries(groups).map(([g, cs]) => `<div class="small muted" style="padding:8px 10px 2px">${esc(g)}</div>` +
      cs.map(c => `<a href="#settings/${c.name}" data-cfg="${c.name}" title="${esc(c.path)}"><span>${esc(c.title)}</span><span class="small muted">${esc(c.path.split('/').pop())}</span></a>`).join('')).join('');
  }

  function editorHtml() {
    if (!st.doc) return `<div class="card"><div class="empty">${esc(st.msg || '在左侧选择一份配置')}</div></div>`;
    const d = st.doc, form = st.mode === 'form';
    const formHtml = form ? window.FW_CFGFORM.render(st.base, st.cur) : '';
    const note = d.note && form ? window.FW_CFGFORM.note(d.note, st.base) : d.note;
    return `<div class="card">
      <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap"><h3 style="margin:0">${esc(d.title)}</h3><span class="small muted">${esc(d.path)}</span>
        <span id="dirty" class="tag warn" style="display:none">未保存</span><span style="flex:1"></span>
        <span class="seg"><button class="btn ${form ? 'on' : ''}" data-mode="form" ${st.base ? '' : 'disabled title="文件不是合法 JSON，只能用 JSON 模式修"'}>表格</button><button class="btn ${form ? '' : 'on'}" data-mode="json">JSON</button></span></div>
      ${note ? `<div class="small muted" style="margin:6px 0">${esc(note)}</div>` : ''}
      ${form ? `<div class="cf-box" id="cfgForm">${formHtml}</div>
        <div class="small muted" style="margin-top:6px">表格只改已有字段的值；空白的「—」格是该条目原本没有的字段，留空就不写入。加 / 删条目、改字段名请切到 JSON。</div>`
        : `<textarea class="cfg-text" id="cfgText" spellcheck="false">${esc(st.jsonText)}</textarea>`}
      <div class="cfg-form" style="margin-top:10px">
        ${form ? '' : '<button class="btn" id="btnFmt">格式化 / 检查 JSON</button>'}
        <button class="btn" id="btnReload">放弃修改</button>
        <button class="btn on" id="btnSave">保存</button>
        <span class="small muted">保存前服务端会逐项校验，旧版本备份到 ~/.fate-wheel/backup/config/；改动下次运行生效</span>
      </div>
      <pre class="cfg-out" id="cfgOut"></pre></div>`;
  }

  function markNav() {
    document.querySelectorAll('#cfgNav a').forEach(a => a.classList.toggle('on', a.dataset.cfg === st.cur));
  }

  /* 当前编辑内容 → 对象（表格模式从输入框收集；JSON 模式解析文本）。有错误时抛出，消息逐项列出 */
  function currentDoc() {
    if (st.mode === 'form') {
      const r = window.FW_CFGFORM.collect(document.getElementById('cfgForm'), st.base, st.cur);
      if (r.errors.length) throw new Error('这些格子填得不对：\n' + r.errors.join('\n'));
      return r.doc;
    }
    try { return JSON.parse(document.getElementById('cfgText').value); }
    catch (e) { throw new Error('JSON 格式错误：' + e.message); }
  }

  function dirty() {
    if (!st.doc || !document.getElementById(st.mode === 'form' ? 'cfgForm' : 'cfgText')) return false;
    try { return JSON.stringify(currentDoc()) !== st.origCanon; } catch (e) { return true; }
  }

  function renderEditor() {
    const box = document.getElementById('cfgEditor');
    if (!box) return;
    box.innerHTML = editorHtml();
    bindEditor();
  }

  function bindEditor() {
    const markDirty = () => { const el = document.getElementById('dirty'); if (el) el.style.display = dirty() ? '' : 'none'; };
    const ta = document.getElementById('cfgText'), fm = document.getElementById('cfgForm');
    if (!ta && !fm) return;
    if (fm) { fm.addEventListener('input', markDirty); fm.addEventListener('change', markDirty); }
    if (ta) {
      ta.oninput = markDirty;
      ta.onkeydown = e => { if (e.key === 'Tab') { e.preventDefault(); const p = ta.selectionStart; ta.setRangeText('  ', p, ta.selectionEnd, 'end'); markDirty(); } };
      document.getElementById('btnFmt').onclick = () => {
        try { ta.value = JSON.stringify(JSON.parse(ta.value), null, 2); markDirty(); out('cfgOut', 'JSON 格式正确（保存时服务端还会做业务校验）'); }
        catch (e) { out('cfgOut', 'JSON 格式错误：' + e.message, true); }
      };
    }
    markDirty();
    document.querySelectorAll('[data-mode]').forEach(b => b.onclick = () => {
      const to = b.dataset.mode;
      if (to === st.mode) return;
      let doc;
      try { doc = currentDoc(); } catch (e) { out('cfgOut', '切换前请先改正：' + e.message, true); return; }
      if (to === 'form') st.base = doc; else st.jsonText = JSON.stringify(doc, null, 2);
      st.mode = st.modePref[st.cur] = to;
      renderEditor();
    });
    document.getElementById('btnReload').onclick = () => { if (!dirty() || confirm('放弃未保存的修改？')) loadDoc(st.cur); };
    document.getElementById('btnSave').onclick = async () => {
      let doc;
      try { doc = currentDoc(); } catch (e) { out('cfgOut', e.message, true); return; }
      if (JSON.stringify(doc) === st.origCanon) { out('cfgOut', '内容没有变化'); return; }
      if (!confirm(`保存 ${st.doc.path}？\n旧版本会备份，改动在下次运行时生效。`)) return;
      out('cfgOut', '保存中…');
      try {
        const r = await api('PUT', `/api/config?name=${encodeURIComponent(st.cur)}`, {text: JSON.stringify(doc, null, 2), mtime: st.doc.mtime});
        if (!r.saved) { out('cfgOut', r.message); return; }
        await loadDoc(st.cur);
        out('cfgOut', `已保存。改动的顶层项：${(r.changed || []).join('、')}\n旧版本：${r.backup}${r.hint ? '\n⚠ ' + r.hint : ''}`);
      } catch (e) { out('cfgOut', '保存失败：' + e.message, true); }
    };
  }

  /* 只替换右侧编辑器；导航和页面其余部分不重画。默认用表格（文件不是合法 JSON 时只能用 JSON）；切换过的按本次会话记住 */
  async function loadDoc(name) {
    const seq = ++st.seq;
    st.cur = name;
    markNav();
    try {
      const d = await api('GET', `/api/config?name=${encodeURIComponent(name)}`);
      if (seq !== st.seq) return;
      st.doc = d; st.orig = d.text; st.jsonText = d.text; st.msg = '';
      try { st.base = JSON.parse(d.text); st.origCanon = JSON.stringify(st.base); } catch (e) { st.base = null; st.origCanon = d.text; }
      st.mode = st.base ? (st.modePref[name] || 'form') : 'json';
    }
    catch (e) { if (seq !== st.seq) return; st.doc = null; st.msg = '读取配置失败：' + e.message; }
    renderEditor();
  }

  window.FW_SETTINGS = async function (view, name) {
    if (needServer(view)) return;
    if (dirty() && name !== st.cur && !confirm('当前配置有未保存的修改，确定离开？')) {
      history.replaceState(null, '', '#settings/' + st.cur);
      markNav();
      return;
    }
    if (!st.list) {
      view.innerHTML = '<div class="card section empty">读取中…</div>';
      try { st.list = await api('GET', '/api/configs'); } catch (e) { cantConnect(view, e); return; }
    }
    const pick = name && st.list.some(c => c.name === name) ? name : (st.cur || st.list[0].name);
    if (!document.getElementById('cfgLayout')) {                // 首次进入（或从别的页签回来）：画一次框架，读最新文件
      view.innerHTML = `<div class="log-layout" id="cfgLayout"><nav class="card picker" id="cfgNav">${navHtml()}</nav><div id="cfgEditor"><div class="card"><div class="empty">读取中…</div></div></div></div>`;
    } else if (pick === st.cur && st.doc) {
      return;                                                     // 同一份配置，不重复读取
    }
    await loadDoc(pick);
  };

  window.FW_SETTINGS_DIRTY = () => !!dirty();
})();
