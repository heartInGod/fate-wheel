/* 配置的表格化编辑（系统配置页「表格」模式）：把一份 JSON 配置渲染成可直接改的表格，保存前再收集回 JSON。
   渲染规则（通用，不针对某一份文件）：
   - 以「_」开头的字符串字段是说明，显示成灰色注释，不可编辑（原样保留）。
   - 同一层里连续的标量 / 列表字段合成一张「参数 | 值」表。
   - 连续两个以上结构相近的对象（字段重合过半，如 guards 的各作业、llm 的 default / fallback），或者「每个值都是对象」的对象
     （如 llm.tasks、monitor.rules），渲染成一张「条目 × 字段」的矩阵表；条目里再嵌一层的对象展开成「a.b」列。
   - 其余对象渲染成带小标题的子节，递归处理。
   - 单元格：布尔 → 勾选框；数字 → 数字框；列表 → 逗号分隔（顶层长列表一行一项）；更复杂的值 → 一小段 JSON。
     原本没有的字段留空就不写入；原本是 null 的字段留空仍是 null。
   结构性修改（加 / 删条目、改字段名）请切到 JSON 模式。 */
(function () {
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  const isObj = v => v !== null && typeof v === 'object' && !Array.isArray(v);
  const isScalar = v => v === null || typeof v !== 'object';
  const isNote = (k, v) => k.startsWith('_') && typeof v === 'string';
  const dataKeys = o => Object.keys(o).filter(k => !isNote(k, o[k]));
  // 矩阵里的一行：值都是标量 / 标量列表 / 一层「标量对象」
  const rowLike = o => isObj(o) && dataKeys(o).length > 0 && dataKeys(o).every(k => {
    const v = o[k];
    return isScalar(v) || Array.isArray(v) || (isObj(v) && Object.values(v).every(x => isScalar(x) || Array.isArray(x)));
  });
  const overlap = (a, b) => {
    const A = new Set(dataKeys(a)), B = dataKeys(b);
    const n = B.filter(k => A.has(k)).length;
    return n / Math.max(1, Math.min(A.size, B.length));
  };

  /* ------------------------------------------------ 单元格 */
  function listType(arr) {
    if (!arr.length) return 'str';
    if (arr.every(x => typeof x === 'number')) return 'num';
    if (arr.every(x => typeof x === 'string')) return 'str';
    return null;
  }

  function cell(path, v, has, opts = {}) {
    const p = esc(JSON.stringify(path)), h = has ? 1 : 0;
    if (!has) return `<input class="cf-in" data-p="${p}" data-t="auto" data-h="0" placeholder="—" size="6">`;
    if (typeof v === 'boolean') return `<input type="checkbox" class="cf-ck" data-p="${p}" data-t="bool" data-h="1"${v ? ' checked' : ''}>`;
    if (typeof v === 'number') return `<input class="cf-in num" inputmode="decimal" data-p="${p}" data-t="num" data-h="1" value="${esc(v)}" size="${Math.max(4, String(v).length + 1)}">`;
    if (v === null) return `<input class="cf-in" data-p="${p}" data-t="null" data-h="1" placeholder="空（null）">`;
    if (typeof v === 'string') return `<input class="cf-in" data-p="${p}" data-t="str" data-h="1" value="${esc(v)}" size="${Math.min(60, Math.max(6, v.length + 2))}">`;
    if (Array.isArray(v) && listType(v) !== null) {
      const lt = listType(v);
      if (opts.lines && (v.length > 4 || v.some(x => String(x).length > 20)))
        return `<textarea class="cf-in cf-lines" data-p="${p}" data-t="list-${lt}" data-sep="line" data-h="1" rows="${Math.min(12, Math.max(3, v.length + 1))}" placeholder="一行一项">${esc(v.join('\n'))}</textarea>`;
      return `<input class="cf-in" data-p="${p}" data-t="list-${lt}" data-h="1" value="${esc(v.join(', '))}" placeholder="逗号分隔" size="${Math.min(60, Math.max(8, v.join(', ').length + 2))}">`;
    }
    const j = JSON.stringify(v);
    return `<input class="cf-in mono" data-p="${p}" data-t="json" data-h="1" value="${esc(j)}" size="${Math.min(70, Math.max(10, j.length + 2))}" title="JSON">`;
  }

  /* ------------------------------------------------ 表格 */
  function kvTable(obj, keys, path) {
    const rows = keys.map(k => {
      const v = obj[k];
      return `<tr><td class="l cf-key">${esc(k)}</td><td class="l">${cell(path.concat(k), v, true, {lines: true})}</td></tr>`;
    }).join('');
    return `<div class="tbl-wrap"><table class="cf-tbl"><thead><tr><th class="l">参数</th><th class="l">值</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  }

  function matrix(rows, path, label) {
    // rows: [[key, obj]]；列 = 各行字段的并集（保持首次出现的顺序），一层嵌套对象展开为 a.b
    const cols = [];
    const add = c => { if (!cols.some(x => x.join('.') === c.join('.'))) cols.push(c); };
    rows.forEach(([, o]) => dataKeys(o).forEach(k => {
      if (isObj(o[k])) Object.keys(o[k]).forEach(kk => add([k, kk])); else add([k]);
    }));
    const notes = rows.flatMap(([rk, o]) => Object.keys(o).filter(k => isNote(k, o[k])).map(k => `${rk}.${k}：${o[k]}`));
    const get = (o, c) => c.length === 1 ? [c[0] in o, o[c[0]]] : [isObj(o[c[0]]) && c[1] in o[c[0]], isObj(o[c[0]]) ? o[c[0]][c[1]] : undefined];
    const body = rows.map(([rk, o]) => `<tr><td class="l cf-key">${esc(rk)}</td>${cols.map(c => {
      const [has, v] = get(o, c);
      return `<td class="l">${cell(path.concat(rk, c), v, has)}</td>`;
    }).join('')}</tr>`).join('');
    return `<div class="tbl-wrap"><table class="cf-tbl cf-matrix"><thead><tr><th class="l">${esc(label || '条目')}</th>${cols.map(c => `<th class="l">${esc(c.join('.'))}</th>`).join('')}</tr></thead><tbody>${body}</tbody></table></div>`
      + notes.map(n => `<div class="cf-note">${esc(n)}</div>`).join('');
  }

  function section(obj, path, depth) {
    let h = '', kv = [];
    const flush = () => { if (kv.length) { h += kvTable(obj, kv, path); kv = []; } };
    const keys = Object.keys(obj);
    for (let i = 0; i < keys.length; i++) {
      const k = keys[i], v = obj[k];
      if (isNote(k, v)) { flush(); h += `<div class="cf-note">${esc(v)}</div>`; continue; }
      if (!isObj(v)) { kv.push(k); continue; }
      flush();
      // 连续的同构对象 → 一张矩阵
      const run = [[k, v]];
      while (i + 1 < keys.length && rowLike(obj[keys[i + 1]]) && rowLike(v) && overlap(v, obj[keys[i + 1]]) >= 0.5) {
        i++; run.push([keys[i], obj[keys[i]]]);
      }
      if (run.length >= 2) { h += matrix(run, path, depth ? k : '条目'); continue; }
      const inner = dataKeys(v);
      const title = `<div class="cf-h${Math.min(depth + 1, 3)}">${esc(k)}</div>`;
      if (inner.length >= 2 && inner.every(x => rowLike(v[x])))
        h += title + Object.keys(v).filter(x => isNote(x, v[x])).map(x => `<div class="cf-note">${esc(v[x])}</div>`).join('')
          + matrix(inner.map(x => [x, v[x]]), path.concat(k), k);
      else h += `<div class="cf-sec">${title}${section(v, path.concat(k), depth + 1)}</div>`;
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
      if (!isObj(cur[path[i]])) cur[path[i]] = {};
      cur = cur[path[i]];
    }
    cur[path[path.length - 1]] = v;
  }

  function collect(box, base) {
    const doc = JSON.parse(JSON.stringify(base)), errors = [];
    box.querySelectorAll('[data-p]').forEach(el => {
      const path = JSON.parse(el.dataset.p), t = el.dataset.t, has = el.dataset.h === '1', name = path.join('.');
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
          const items = s === '' ? [] : (el.dataset.sep === 'line' ? s.split(/\n/) : s.split(/[,，]/)).map(x => x.trim()).filter(x => x !== '');
          v = t === 'list-num' ? items.map(x => { const n = Number(x); if (!isFinite(n)) throw new Error(`「${x}」不是数字`); return n; }) : items;
        } else if (t === 'json') v = JSON.parse(s);
      } catch (e) { errors.push(`${name}：${e.message}`); el.classList.add('bad'); return; }
      el.classList.remove('bad');
      setAt(doc, path, v);
    });
    return {doc, errors};
  }

  window.FW_CFGFORM = {
    render(doc) {
      return `<div class="cf-form">${section(doc, [], 0)}</div>`;
    },
    collect,
  };
})();
