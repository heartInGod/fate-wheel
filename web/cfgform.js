/* 配置的表格化编辑（系统配置页「表格」模式）：把一份 JSON 配置渲染成可直接改的表格，保存前再收集回 JSON。
   渲染规则（通用，不针对某一份文件）：
   - 字段名、取值按 web/cfglabels.js 显示中文（鼠标悬停看原字段名）；说明文字里出现的参数名也换成中文。
   - 以「_」开头的字符串字段是说明，显示成灰色注释，不可编辑（原样保留）。
   - 同一层里连续的标量 / 列表字段合成一张「参数 | 值」表。
   - 连续两个以上结构相近的对象（字段重合过半，如 guards 的各作业、llm 的 default / fallback），或者「每个值都是对象」的对象
     （如 llm.tasks、monitor.rules），渲染成一张「条目 × 字段」的矩阵表；条目里再嵌一层的对象展开成「a · b」列。
   - 对象列表（如关注分组、信号注册表）：结构简单的渲染成矩阵表，一项一行；复杂的（如政策事件）一项一个小节。
   - 其余对象渲染成带小标题的子节，递归处理。
   - 单元格：布尔 → 勾选框；数字 → 数字框；有中文取值表的字符串 → 下拉框；列表 → 逗号分隔（顶层长列表一行一项）；
     时段列表 → 「09:30 ~ 11:30, 13:00 ~ 15:00」；小映射 → 「名=值, 名=值」；更复杂的值 → 一小段 JSON。
     原本没有的字段留空就不写入；原本是 null 的字段留空仍是 null。
   结构性修改（加 / 删条目、改字段名）请切到 JSON 模式。 */
(function () {
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  const isObj = v => v !== null && typeof v === 'object' && !Array.isArray(v);
  const isScalar = v => v === null || typeof v !== 'object';
  const isNote = (k, v) => typeof k === 'string' && k.startsWith('_') && typeof v === 'string';
  const dataKeys = o => Object.keys(o).filter(k => !isNote(k, o[k]));
  const scalarMap = v => isObj(v) && Object.values(v).every(isScalar);
  // 能写成「名=值, 名=值」的小映射：键是字段名（不是行业名 / 代码这类数据键），值里没有分隔符
  const smallMap = v => scalarMap(v) && Object.keys(v).every(k => !isDataKey(k))
    && Object.values(v).every(x => typeof x !== 'string' || !/[,，=]/.test(x));
  const flat = x => isScalar(x) || (Array.isArray(x) && x.every(isScalar));
  // 矩阵里的一行：值都是标量 / 标量列表 / 一层「标量对象」；deep=true（对象列表）时一层对象里还可以有小映射
  const rowLike = (o, deep) => isObj(o) && dataKeys(o).length > 0 && dataKeys(o).every(k => {
    const v = o[k];
    return flat(v) || (isObj(v) && Object.values(v).every(x => flat(x) || (deep && smallMap(x))));
  });
  const overlap = (a, b) => {
    const A = new Set(dataKeys(a)), B = dataKeys(b);
    const n = B.filter(k => A.has(k)).length;
    return n / Math.max(1, Math.min(A.size, B.length));
  };
  const isPairs = v => Array.isArray(v) && v.length > 0 && v.every(p => Array.isArray(p) && p.length === 2 && p.every(x => typeof x === 'string' || typeof x === 'number'));

  /* ------------------------------------------------ 中文名 */
  const LB = () => window.FW_CFGLABELS || {L: {}, OV: {}, ENUM: {}};
  let CFG = '';   // 当前配置名（cfglabels 的覆盖表按配置区分）
  // 数据键（股票代码、行业名、列表下标）不是字段名：不翻译，也不作为「父字段」
  const isDataKey = k => typeof k === 'number' || /^\d+$/.test(k) || /[\u4e00-\u9fff]/.test(k);
  const parentOf = path => { for (let i = path.length - 1; i >= 0; i--) if (!isDataKey(path[i])) return path[i]; return ''; };
  function lab(parentPath, key) {
    if (typeof key === 'number') return `第 ${key + 1} 项`;
    const {L, OV} = LB(), p = parentOf(parentPath);
    return OV[`${CFG}:${p}.${key}`] || OV[`${CFG}:${key}`] || (Object.prototype.hasOwnProperty.call(L, key) ? L[key] : key);
  }
  const keyHtml = (parentPath, key) => `<span title="${esc(parentPath.concat(key).join('.'))}">${esc(lab(parentPath, key))}</span>`;
  function rowLabel(parentPath, rk, o) {
    if (typeof rk === 'number') {
      const n = isObj(o) && [o.name, o.title, o.id].find(x => typeof x === 'string' && x);
      return n ? (o.date ? `${o.date} ${n}` : n) : lab(parentPath, rk);
    }
    if (isDataKey(rk) && isObj(o) && typeof o.name === 'string') return `${rk} ${o.name}`;
    return lab(parentPath, rk);
  }

  /* 说明文字里的参数名（带下划线的字段名）、信号类型和取值换成「中文名」：先按说明所在对象里的字段解析，
     找不到再用整份配置里同名字段的中文名，最后查 cfglabels 的 TERM（信号类型等）和 ENUM 取值 */
  let DOC_NAMES = new Map();
  function collectNames(obj, path, names, short) {
    const walk = (o, p, depth) => {
      if (depth > 8) return;
      if (Array.isArray(o)) { o.slice(0, 50).forEach((x, i) => walk(x, p.concat(i), depth + 1)); return; }
      if (!isObj(o)) return;
      Object.keys(o).forEach(k => {
        if (isNote(k, o[k])) return;
        if ((k.includes('_') || short && /^[a-z][a-z0-9]{2,}$/.test(k)) && !names.has(k)) { const l = lab(p, k); if (l !== k) names.set(k, l); }
        walk(o[k], p.concat(k), depth + 1);
      });
    };
    walk(obj, path, 0);
    return names;
  }
  function noteText(text, obj, path) {
    // 说明所在对象里的字段连短名（confirm、wvr）一起换；整份配置的其他字段只换带下划线的；
    // 取值（ENUM）的短名两侧不能是「.」（避免 market.sector_flow 这类卡片 id）
    const names = new Map();
    collectNames(obj, path, new Map(), true).forEach((l, k) => names.set(k, [l, 's']));
    DOC_NAMES.forEach((l, k) => { if (!names.has(k)) names.set(k, [l, 's']); });
    const {TERM = {}, ENUM = {}} = LB();
    Object.entries(TERM).forEach(([k, l]) => { if (!names.has(k)) names.set(k, [l, 's']); });
    Object.values(ENUM).forEach(m => Object.entries(m).forEach(([k, l]) => { if (!names.has(k) && k.length >= 4) names.set(k, [l, 'e']); }));
    let s = text;
    [...names.keys()].sort((a, b) => b.length - a.length).forEach(k => {
      const [l, mode] = names.get(k);
      // 带下划线的名字可以紧跟在「.」「/」后（如 sleeves.trade.budget_frac）；短名两侧不能是路径 / 文件名字符
      const re = k.includes('_') ? `(?<![A-Za-z0-9_])${k}(?![A-Za-z0-9_]|\\.(?:py|json|md|csv))`
        : mode === 'e' ? `(?<![A-Za-z0-9_/.\\-])${k}(?![A-Za-z0-9_/.\\-])`
        : `(?<![A-Za-z0-9_/\\-])${k}(?![A-Za-z0-9_/\\-]|\\.(?:py|json|md|csv|txt))`;
      // 原文是「key 中文解释」或「中文 key」的写法时，只留一份中文
      s = s.replace(new RegExp(re, 'g'), (m, off, all) => {
        if (!k.includes('_') && all[off - 1] === '.' && all[off + m.length] === '.') return m;   // 模块路径 fw.signals.compress
        if (all.slice(off + m.length).trimStart().startsWith(l) || all.slice(0, off).trimEnd().endsWith(l)) return '';
        return `「${l}」`;
      }).replace(/ {2,}/g, ' ').replace(/ (?=[：；，。、）])/g, '');
    });
    return s;
  }
  const noteHtml = (text, obj, path) => `<div class="cf-note">${esc(noteText(text, obj, path))}</div>`;

  /* ------------------------------------------------ 单元格 */
  function listType(arr) {
    if (!arr.length) return 'str';
    if (arr.every(x => typeof x === 'number')) return 'num';
    if (arr.every(x => typeof x === 'string')) return 'str';
    return null;
  }

  // 输入框宽度：按显示宽度算（汉字等全角字符算 2 个字符宽）
  const wid = (s, lo, hi) => Math.min(hi, Math.max(lo, String(s).length + (String(s).match(/[^\x00-\xff]/g) || []).length + 2));

  function cell(path, v, has, opts = {}) {
    const p = esc(JSON.stringify(path)), h = has ? 1 : 0;
    if (!has) return `<input class="cf-in" data-p="${p}" data-t="auto" data-h="0" placeholder="—" size="6">`;
    if (typeof v === 'boolean') return `<input type="checkbox" class="cf-ck" data-p="${p}" data-t="bool" data-h="1"${v ? ' checked' : ''}>`;
    if (typeof v === 'number') return `<input class="cf-in num" inputmode="decimal" data-p="${p}" data-t="num" data-h="1" value="${esc(v)}" size="${Math.max(4, String(v).length + 1)}">`;
    if (v === null) return `<input class="cf-in" data-p="${p}" data-t="null" data-h="1" placeholder="空（null）">`;
    if (typeof v === 'string') {
      const key = [...path].reverse().find(x => typeof x === 'string'), en = LB().ENUM[key];
      if (en && Object.prototype.hasOwnProperty.call(en, v))
        return `<select class="cf-in cf-sel" data-p="${p}" data-t="str" data-h="1">${Object.entries(en).map(([val, l]) =>
          `<option value="${esc(val)}"${val === v ? ' selected' : ''}>${esc(l)}</option>`).join('')}</select>`;
      return `<input class="cf-in" data-p="${p}" data-t="str" data-h="1" value="${esc(v)}" size="${wid(v, 6, 60)}">`;
    }
    if (isPairs(v)) {
      const num = v.every(q => q.every(x => typeof x === 'number')), s = v.map(q => q.join(' ~ ')).join(', ');
      return `<input class="cf-in" data-p="${p}" data-t="pairs-${num ? 'num' : 'str'}" data-h="1" value="${esc(s)}" placeholder="起 ~ 止, 起 ~ 止" size="${wid(s, 12, 60)}">`;
    }
    if (Array.isArray(v) && listType(v) !== null) {
      const lt = listType(v);
      if (opts.lines && (v.length > 4 || v.some(x => String(x).length > 20)))
        return `<textarea class="cf-in cf-lines" data-p="${p}" data-t="list-${lt}" data-sep="line" data-h="1" rows="${Math.min(12, Math.max(3, v.length + 1))}" placeholder="一行一项">${esc(v.join('\n'))}</textarea>`;
      return `<input class="cf-in" data-p="${p}" data-t="list-${lt}" data-h="1" value="${esc(v.join(', '))}" placeholder="逗号分隔" size="${wid(v.join(', '), 8, 60)}">`;
    }
    if (smallMap(v)) {
      const s = Object.entries(v).map(([k, x]) => `${k}=${x}`).join(', ');
      return `<input class="cf-in" data-p="${p}" data-t="map" data-h="1" value="${esc(s)}" placeholder="名=值, 名=值" size="${wid(s, 10, 60)}">`;
    }
    const j = JSON.stringify(v);
    return `<input class="cf-in mono" data-p="${p}" data-t="json" data-h="1" value="${esc(j)}" size="${Math.min(70, Math.max(10, j.length + 2))}" title="JSON">`;
  }

  /* ------------------------------------------------ 表格 */
  function kvTable(obj, keys, path) {
    const rows = keys.map(k => `<tr><td class="l cf-key">${keyHtml(path, k)}</td><td class="l">${cell(path.concat(k), obj[k], true, {lines: true})}</td></tr>`).join('');
    return `<div class="tbl-wrap"><table class="cf-tbl"><thead><tr><th class="l">参数</th><th class="l">值</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  }

  function matrix(rows, path, label) {
    // rows: [[key 或下标, obj]]；列 = 各行字段的并集（保持首次出现的顺序），一层嵌套对象展开为 a · b
    const cols = [];
    const add = c => { if (!cols.some(x => x.join('.') === c.join('.'))) cols.push(c); };
    rows.forEach(([, o]) => dataKeys(o).forEach(k => {
      if (isObj(o[k])) Object.keys(o[k]).forEach(kk => add([k, kk]));
      else add([k]);
    }));
    const notes = rows.flatMap(([rk, o]) => Object.keys(o).filter(k => isNote(k, o[k])).map(k => [rowLabel(path, rk, o), o[k], o, path.concat(rk)]));
    const get = (o, c) => c.length === 1 ? [c[0] in o, o[c[0]]] : [isObj(o[c[0]]) && c[1] in o[c[0]], isObj(o[c[0]]) ? o[c[0]][c[1]] : undefined];
    const head = c => c.length === 1 ? keyHtml(path, c[0])
      : `<span title="${esc(path.concat(c).join('.'))}">${esc(lab(path, c[0]))} · ${esc(lab(path.concat(c[0]), c[1]))}</span>`;
    const body = rows.map(([rk, o]) => `<tr><td class="l cf-key" title="${esc(path.concat(rk).join('.'))}">${esc(rowLabel(path, rk, o))}</td>${cols.map(c => {
      const [has, v] = get(o, c);
      return `<td class="l">${cell(path.concat(rk, c), v, has)}</td>`;
    }).join('')}</tr>`).join('');
    return `<div class="tbl-wrap"><table class="cf-tbl cf-matrix"><thead><tr><th class="l">${esc(label || '条目')}</th>${cols.map(c => `<th class="l">${head(c)}</th>`).join('')}</tr></thead><tbody>${body}</tbody></table></div>`
      + notes.map(([rl, t, o, p]) => `<div class="cf-note">${esc(rl)}：${esc(noteText(t, o, p))}</div>`).join('');
  }

  const title = (path, k, depth) => `<div class="cf-h${Math.min(depth + 1, 3)}" title="${esc(path.concat(k).join('.'))}">${esc(typeof k === 'number' ? k : lab(path, k))}</div>`;

  /* 对象列表：结构简单的一项一行（矩阵），复杂的一项一个小节 */
  function objList(arr, path, k, depth) {
    const p = path.concat(k);
    if (arr.every(x => rowLike(x, true))) return title(path, k, depth) + matrix(arr.map((x, i) => [i, x]), p, lab(path, k));
    return title(path, k, depth) + arr.map((x, i) =>
      `<div class="cf-sec"><div class="cf-h3" title="${esc(p.concat(i).join('.'))}">${esc(rowLabel(p, i, x))}</div>${section(x, p.concat(i), depth + 2)}</div>`).join('');
  }

  function section(obj, path, depth) {
    let h = '', kv = [];
    const flush = () => { if (kv.length) { h += kvTable(obj, kv, path); kv = []; } };
    const keys = Object.keys(obj);
    if (!dataKeys(obj).length) return h + keys.map(k => noteHtml(obj[k], obj, path)).join('') + '<div class="small muted">（空）</div>';
    for (let i = 0; i < keys.length; i++) {
      const k = keys[i], v = obj[k];
      if (isNote(k, v)) { flush(); h += noteHtml(v, obj, path); continue; }
      if (Array.isArray(v) && v.length && v.every(isObj)) { flush(); h += `<div class="cf-sec">${objList(v, path, k, depth)}</div>`; continue; }
      if (!isObj(v)) { kv.push(k); continue; }
      flush();
      // 连续的同构对象 → 一张矩阵
      const run = [[k, v]];
      while (i + 1 < keys.length && rowLike(obj[keys[i + 1]]) && rowLike(v) && overlap(v, obj[keys[i + 1]]) >= 0.5) {
        i++; run.push([keys[i], obj[keys[i]]]);
      }
      if (run.length >= 2) { h += matrix(run, path, depth ? lab(path.slice(0, -1), path[path.length - 1]) : '条目'); continue; }
      const inner = dataKeys(v), pk = path.concat(k);
      if (inner.length >= 2 && inner.every(x => rowLike(v[x])))
        h += title(path, k, depth) + Object.keys(v).filter(x => isNote(x, v[x])).map(x => noteHtml(v[x], v, pk)).join('')
          + matrix(inner.map(x => [x, v[x]]), pk, lab(path, k));
      else h += `<div class="cf-sec">${title(path, k, depth)}${section(v, pk, depth + 1)}</div>`;
    }
    flush();
    return h;
  }

  /* ------------------------------------------------ 收集 */
  function parseAuto(s) {
    if (s === 'true') return true;
    if (s === 'false') return false;
    if (s === 'null') return null;
    if (/^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/.test(s)) return Number(s);
    return s;
  }

  function setAt(o, path, v) {
    let cur = o;
    for (let i = 0; i < path.length - 1; i++) {
      if (cur[path[i]] === null || typeof cur[path[i]] !== 'object') cur[path[i]] = {};
      cur = cur[path[i]];
    }
    cur[path[path.length - 1]] = v;
  }

  const splitList = s => s.split(/[,，]/).map(x => x.trim()).filter(x => x !== '');
  const toNum = x => { const n = Number(x); if (x === '' || !isFinite(n)) throw new Error(`「${x}」不是数字`); return n; };

  function collect(box, base) {
    const doc = JSON.parse(JSON.stringify(base)), errors = [];
    box.querySelectorAll('[data-p]').forEach(el => {
      const path = JSON.parse(el.dataset.p), t = el.dataset.t, has = el.dataset.h === '1';
      if (t === 'bool') { setAt(doc, path, el.checked); return; }
      const s = el.value.trim();
      let v;
      try {
        if (t === 'num') {
          if (s === '') v = null;
          else { v = Number(s); if (!isFinite(v)) throw new Error('应为数字'); }
        } else if (t === 'str') v = el.value;
        else if (t === 'null' || t === 'auto') { if (s === '') { if (!has) return; v = null; } else v = parseAuto(s); }
        else if (t.startsWith('list-')) {
          const items = s === '' ? [] : (el.dataset.sep === 'line' ? s.split(/\n/).map(x => x.trim()).filter(x => x !== '') : splitList(s));
          v = t === 'list-num' ? items.map(toNum) : items;
        } else if (t.startsWith('pairs-')) {
          v = splitList(s).map(x => {
            const q = x.split(/[~～]/).map(y => y.trim());
            if (q.length !== 2 || q.some(y => y === '')) throw new Error(`「${x}」应写成「起 ~ 止」`);
            return t === 'pairs-num' ? q.map(toNum) : q;
          });
        } else if (t === 'map') {
          v = {};
          splitList(s).forEach(x => {
            const i = x.indexOf('=');
            if (i <= 0) throw new Error(`「${x}」应写成「名=值」`);
            v[x.slice(0, i).trim()] = parseAuto(x.slice(i + 1).trim());
          });
        } else if (t === 'json') v = JSON.parse(s);
      } catch (e) {
        const label = path.map((x, i) => lab(path.slice(0, i), x)).join(' / ');
        errors.push(`${label}：${e.message}`); el.classList.add('bad'); return;
      }
      el.classList.remove('bad');
      setAt(doc, path, v);
    });
    return {doc, errors};
  }

  window.FW_CFGFORM = {
    render(doc, name) {
      CFG = name || '';
      DOC_NAMES = collectNames(doc, [], new Map());
      return `<div class="cf-form">${section(doc, [], 0)}</div>`;
    },
    collect(box, base, name) {
      if (name !== undefined) CFG = name;
      return collect(box, base);
    },
    // 页面顶部的配置说明（服务端给的 note）：同样把参数名换成中文；须在 render 之后调用
    note(text, doc) { return noteText(text, doc, []); },
  };
})();
