/*
 * المساعد الإحصائي: سؤال بالعربية ⇒ مواصفة منظّمة ⇒ جدول، مع تعديل التفسير يدوياً وتصدير Excel / PDF.
 * الخادم هو من يحوّل السؤال (ask) وينفّذ المواصفة (run)؛ الواجهة تعرض فقط وتبني نموذج التعديل من القوائم المسموحة (META).
 * تعتمد على getCsrf / showToast / setBtnLoading (base.html).
 */
(function () {
  'use strict';

  const $ = id => document.getElementById(id);
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const root = $('ai-root');
  if (!root) return;
  const META = JSON.parse($('ai-meta-data').textContent);
  const HISTORY = JSON.parse($('ai-history-data').textContent);
  const URLS = {ask: root.dataset.ask, run: root.dataset.run, xlsx: root.dataset.xlsx, pdf: root.dataset.pdf};
  const AI_ON = root.dataset.ai === '1';
  const DEFAULT_METRICS = ['rate', 'present', 'late', 'absent', 'excused'];
  const toast = (m, t) => { if (typeof window.showToast === 'function') window.showToast(m, t || 'info', 3500); };

  let currentSpec = null;      // آخر مواصفة منظَّفة عادت من الخادم (هي ما يُصدَّر)
  let conds = [];              // صفوف الشروط في النموذج
  let filters = [];            // فلاتر الحقول: [{field, op, value}] — حقولها وعملياتها من META.fields (مصدرها ai_fields.py)
  let metricOrder = [];        // ترتيب الأعمدة كما جاء في المواصفة (لتبقى كما هي عند التعديل)
  let tbl = {result: null, rows: [], col: -1, dir: 1};
  let lastQuestion = '';       // آخر سؤال أُرسل (يُبنى عليه سؤال التوضيح)
  const PALETTE = ['#2e7d5b', '#c9892b', '#4a7fb5', '#b5523b', '#7a5aa6', '#3a9ca6', '#8c8c3a', '#a05a7a', '#7a7a7a'];

  /* ───────── الاتصال بالخادم ───────── */
  async function post(url, body) {
    const res = await fetch(url, {
      method: 'POST',
      headers: {'X-CSRFToken': getCsrf(), 'X-Requested-With': 'XMLHttpRequest'},
      body: new URLSearchParams(body),
    });
    const data = await res.json().catch(() => ({ok: false, error: 'استجابة غير صالحة من الخادم'}));
    return data;
  }

  /* ───────── نموذج التعديل ───────── */
  $('f-subject').innerHTML = META.subjects.map(s => `<option value="${s.key}">${esc(s.label)}</option>`).join('');
  $('f-group').innerHTML = META.groups.map(g => `<option value="${g.key}">${esc(g.label)}</option>`).join('');
  $('f-circles').innerHTML = META.circles.map(c => `<label class="ai-check"><input type="checkbox" value="${c.id}"> ${esc(c.name)}</label>`).join('')
    || '<span class="ai-meta">لا توجد حلقات</span>';

  const allowedMetrics = (subject, group) => META.metrics[subject].filter(m => !(m.key === 'people' && group === 'person'));

  function renderMetrics(selected) {
    const subject = $('f-subject').value, group = $('f-group').value;
    const list = allowedMetrics(subject, group);
    const keys = list.map(m => m.key);
    let keep = (selected || []).filter(k => keys.includes(k));
    if (!keep.length) keep = list.filter(m => DEFAULT_METRICS.includes(m.key)).map(m => m.key);
    $('f-metrics').innerHTML = list.map(m =>
      `<label class="ai-check"><input type="checkbox" value="${m.key}"${keep.includes(m.key) ? ' checked' : ''}> ${esc(m.label)}</label>`).join('');
    const prevSort = $('f-sort').value;
    const sortOpts = list.map(m => ({key: m.key, label: m.label})).concat([{key: 'name', label: 'الاسم'}], group === 'month' ? [{key: 'month', label: 'الشهر'}] : []);
    $('f-sort').innerHTML = sortOpts.map(o => `<option value="${o.key}">${esc(o.label)}</option>`).join('');
    if (sortOpts.some(o => o.key === prevSort)) $('f-sort').value = prevSort;
    conds = conds.filter(c => keys.includes(c.metric));
    renderConds();
  }

  function renderConds() {
    const list = allowedMetrics($('f-subject').value, $('f-group').value);
    $('f-conds').innerHTML = conds.map((c, i) => `
      <div class="ai-cond" data-i="${i}">
        <select data-k="metric">${list.map(m => `<option value="${m.key}"${m.key === c.metric ? ' selected' : ''}>${esc(m.label)}</option>`).join('')}</select>
        <select data-k="op">${META.ops.map(o => `<option value="${o.key}"${o.key === c.op ? ' selected' : ''}>${esc(o.label)}</option>`).join('')}</select>
        <input type="number" data-k="value" value="${esc(c.value)}" step="any" inputmode="decimal" aria-label="القيمة">
        <button type="button" class="qs-btn" data-del aria-label="حذف الشرط">✕</button>
      </div>`).join('');
    $('f-addcond').hidden = conds.length >= META.max_conditions;
  }

  /* ───────── فلاتر الحقول (تُبنى كلها من META.fields فتتوسّع تلقائياً مع أي حقل جديد) ───────── */
  const fieldsOf = subject => META.fields[subject] || [];
  const fieldDef = (subject, key) => fieldsOf(subject).find(f => f.key === key);
  const NO_VALUE_OPS = ['empty', 'not_empty', 'is_true', 'is_false'];

  function valueControl(f, flt) {
    if (NO_VALUE_OPS.includes(flt.op)) return '';
    const v = esc(flt.value == null ? '' : flt.value);
    if (f.type === 'choice') {
      return `<select data-k="value">${f.choices.map(c => `<option value="${esc(c.value)}"${c.value === flt.value ? ' selected' : ''}>${esc(c.label)}</option>`).join('')}</select>`;
    }
    const type = f.type === 'number' ? 'number" step="any" inputmode="decimal' : (f.type === 'date' ? 'date' : 'text');
    return `<input type="${type}" data-k="value" value="${v}" maxlength="80" aria-label="القيمة">`;
  }

  function renderFilters() {
    const subject = $('f-subject').value, list = fieldsOf(subject);
    filters = filters.filter(f => fieldDef(subject, f.field));
    $('f-filters').innerHTML = filters.map((flt, i) => {
      const f = fieldDef(subject, flt.field);
      if (!f.ops.some(o => o.key === flt.op)) flt.op = f.ops[0].key;
      return `<div class="ai-cond" data-i="${i}">
        <select data-k="field">${list.map(x => `<option value="${x.key}"${x.key === flt.field ? ' selected' : ''}>${esc(x.label)}</option>`).join('')}</select>
        <select data-k="op">${f.ops.map(o => `<option value="${o.key}"${o.key === flt.op ? ' selected' : ''}>${esc(o.label)}</option>`).join('')}</select>
        ${valueControl(f, flt)}
        <button type="button" class="qs-btn" data-del aria-label="حذف الفلتر">✕</button>
      </div>`;
    }).join('');
    $('f-addfilter').hidden = filters.length >= META.max_filters;
  }

  $('f-addfilter').addEventListener('click', () => {
    const first = fieldsOf($('f-subject').value)[0];
    if (!first) return;
    filters.push({field: first.key, op: first.ops[0].key, value: first.type === 'choice' && first.choices[0] ? first.choices[0].value : ''});
    renderFilters();
  });
  $('f-filters').addEventListener('change', e => {
    const row = e.target.closest('.ai-cond');
    if (!row || !e.target.dataset.k) return;
    const flt = filters[+row.dataset.i];
    flt[e.target.dataset.k] = e.target.value;
    if (e.target.dataset.k === 'field') { flt.op = fieldDef($('f-subject').value, flt.field).ops[0].key; flt.value = ''; }
    if (e.target.dataset.k !== 'value') renderFilters();       // تغيّر نوع الحقل أو العملية ⇒ تتبدّل خانة القيمة
  });
  $('f-filters').addEventListener('input', e => {
    const row = e.target.closest('.ai-cond');
    if (row && e.target.dataset.k === 'value') filters[+row.dataset.i].value = e.target.value;
  });
  $('f-filters').addEventListener('click', e => {
    if (!e.target.closest('[data-del]')) return;
    filters.splice(+e.target.closest('.ai-cond').dataset.i, 1);
    renderFilters();
  });

  function toggleVisibility() {
    const students = $('f-subject').value === 'students', person = $('f-group').value === 'person';
    $('f-circles-wrap').hidden = !students;
    $('f-person-wrap').querySelectorAll('label:nth-child(n+2)').forEach(l => { l.hidden = !students; });   // العمر للطلاب فقط
    $('f-monthly-wrap').hidden = !person;
    const tOpt = $('f-group').querySelector('option[value="teacher"]');
    if (tOpt) {
      tOpt.hidden = tOpt.disabled = !students;
      if (!students && $('f-group').value === 'teacher') $('f-group').value = 'person';
    }
    renderFilters();
  }

  function fillForm(s) {
    $('f-subject').value = s.subject;
    $('f-group').value = s.group_by;
    conds = (s.conditions || []).map(c => ({metric: c.metric, op: c.op, value: c.value}));
    filters = (s.filters || []).map(f => ({field: f.field, op: f.op, value: f.value == null ? '' : f.value}));
    metricOrder = (s.metrics || []).slice();
    $('f-sort').innerHTML = '';
    renderMetrics(s.metrics);
    $('f-from').value = s.date_from || '';
    $('f-to').value = s.date_to || '';
    const wanted = new Set((s.circles || []).map(String));
    $('f-circles').querySelectorAll('input').forEach(i => { i.checked = wanted.has(i.value); });
    $('f-name').value = s.name_contains || '';
    $('f-agemin').value = s.age_min == null ? '' : s.age_min;
    $('f-agemax').value = s.age_max == null ? '' : s.age_max;
    $('f-monthly').checked = !!s.monthly_columns;
    $('f-sort').value = s.sort_by;
    $('f-dir').value = s.sort_dir;
    $('f-limit').value = s.limit;
    toggleVisibility();
  }

  function readForm() {
    const subject = $('f-subject').value, group = $('f-group').value;
    const num = id => { const v = $(id).value.trim(); return v === '' || isNaN(Number(v)) ? null : Number(v); };
    return {
      subject, group_by: group,
      metrics: [...$('f-metrics').querySelectorAll('input:checked')].map(i => i.value)
        .sort((a, b) => ((metricOrder.indexOf(a) + 1) || 999) - ((metricOrder.indexOf(b) + 1) || 999)),   // ترتيب المواصفة أولاً
      date_from: $('f-from').value || null, date_to: $('f-to').value || null,
      circles: subject === 'students' ? [...$('f-circles').querySelectorAll('input:checked')].map(i => Number(i.value)) : [],
      name_contains: $('f-name').value.trim(),
      age_min: subject === 'students' ? num('f-agemin') : null, age_max: subject === 'students' ? num('f-agemax') : null,
      monthly_columns: $('f-monthly').checked && group === 'person',
      filters: filters.filter(f => NO_VALUE_OPS.includes(f.op) || (f.value !== '' && f.value != null))
        .map(f => ({field: f.field, op: f.op, value: NO_VALUE_OPS.includes(f.op) ? null : String(f.value)})),
      conditions: conds.filter(c => c.value !== '' && c.value != null && !isNaN(Number(c.value))).map(c => ({metric: c.metric, op: c.op, value: Number(c.value)})),
      sort_by: $('f-sort').value, sort_dir: $('f-dir').value, limit: num('f-limit') || 50,
    };
  }

  const defaultSpec = () => ({subject: 'students', group_by: 'person', metrics: DEFAULT_METRICS.slice(), date_from: null, date_to: null,
    circles: [], name_contains: '', age_min: null, age_max: null, monthly_columns: false, conditions: [], filters: [],
    sort_by: 'rate', sort_dir: 'desc', limit: 50});

  ['f-subject', 'f-group'].forEach(id => $(id).addEventListener('change', () => {
    renderMetrics(readForm().metrics);
    toggleVisibility();
  }));
  $('f-addcond').addEventListener('click', () => {
    const list = allowedMetrics($('f-subject').value, $('f-group').value);
    conds.push({metric: (list.find(m => m.key === 'absent') || list[0]).key, op: '>=', value: ''});
    renderConds();
  });
  $('f-conds').addEventListener('change', e => {
    const row = e.target.closest('.ai-cond');
    if (row && e.target.dataset.k) conds[+row.dataset.i][e.target.dataset.k] = e.target.value;
  });
  $('f-conds').addEventListener('input', e => {
    const row = e.target.closest('.ai-cond');
    if (row && e.target.dataset.k === 'value') conds[+row.dataset.i].value = e.target.value;
  });
  $('f-conds').addEventListener('click', e => {
    if (!e.target.closest('[data-del]')) return;
    conds.splice(+e.target.closest('.ai-cond').dataset.i, 1);
    renderConds();
  });

  /* ───────── عرض النتيجة ───────── */
  function cellHtml(c, v, summary) {
    if (c.kind === 'text') return `<td class="t">${esc(v == null ? '—' : v)}</td>`;
    if (v == null) return '<td class="st-none">—</td>';
    if (c.kind === 'pct') {
      const cls = summary ? '' : (v >= 85 ? 'rate-good' : v >= 65 ? 'rate-mid' : 'rate-bad');
      return `<td class="${cls}">${esc(v)}%</td>`;
    }
    return `<td>${esc(v)}</td>`;
  }

  function drawTable() {
    const res = tbl.result, cols = res.columns;
    const head = cols.map((c, i) => `<th data-i="${i}" class="${tbl.col === i ? (tbl.dir > 0 ? 'asc' : 'desc') : ''}">${esc(c.label)}</th>`).join('');
    const body = tbl.rows.map(r => '<tr>' + r.map((v, i) => cellHtml(cols[i], v, false)).join('') + '</tr>').join('')
      || `<tr><td colspan="${cols.length}" class="ai-empty">لا توجد نتائج مطابقة — خفّف الشروط أو وسّع الفترة.</td></tr>`;
    const foot = res.summary ? '<tfoot><tr class="total">' + res.summary.map((v, i) => cellHtml(cols[i], v, true)).join('') + '</tr></tfoot>' : '';
    $('ai-table').innerHTML = `<thead><tr>${head}</tr></thead><tbody>${body}</tbody>${foot}`;
  }

  $('ai-table').addEventListener('click', e => {           // فرز بالنقر على ترويسة العمود (في الصفحة فقط)
    const th = e.target.closest('th[data-i]');
    if (!th || !tbl.result) return;
    const i = +th.dataset.i, kind = tbl.result.columns[i].kind;
    tbl.dir = tbl.col === i ? -tbl.dir : (kind === 'text' ? 1 : -1);
    tbl.col = i;
    const withVal = tbl.rows.filter(r => r[i] != null), without = tbl.rows.filter(r => r[i] == null);
    withVal.sort((a, b) => (kind === 'text' ? String(a[i]).localeCompare(String(b[i]), 'ar') : a[i] - b[i]) * tbl.dir);
    tbl.rows = withVal.concat(without);
    drawTable();
  });

  /* الرسم: عمود الاسم = أول عمود نصي، والقيمة = أول عمود رقمي */
  function chartCols(res) {
    const li = res.columns.findIndex(c => c.kind === 'text');
    const vi = res.columns.findIndex(c => c.kind !== 'text');
    return li >= 0 && vi >= 0 ? {li, vi} : null;
  }
  const round1 = n => Math.round(n * 10) / 10;

  function drawChart(res, view) {
    const {li, vi} = chartCols(res);
    const unit = res.columns[vi].kind === 'pct' ? '%' : '';
    let pts = res.rows.map(r => ({l: String(r[li] == null ? '—' : r[li]), v: Number(r[vi]) || 0}));
    const box = $('ai-chart');
    if (view === 'bar') {
      pts = pts.slice(0, 40);
      const max = Math.max(...pts.map(p => p.v), 1);
      box.innerHTML = '<div class="ai-bars">' + pts.map(p => `<div class="ai-bar-row"><span class="ai-bar-l" title="${esc(p.l)}">${esc(p.l)}</span><span class="ai-bar-track"><span class="ai-bar-fill" style="width:${(p.v > 0 ? Math.max(p.v / max * 100, 2) : 0).toFixed(1)}%"></span></span><span class="ai-bar-v">${esc(round1(p.v))}${unit}</span></div>`).join('') + '</div>';
    } else if (view === 'line') {
      const W = 640, H = 220, L = 40, R = 12, T = 14, B = 30;
      const max = Math.max(...pts.map(p => p.v), 1);
      const x = i => L + (pts.length < 2 ? (W - L - R) / 2 : i * (W - L - R) / (pts.length - 1));
      const y = v => H - B - v / max * (H - T - B);
      const path = pts.map((p, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${y(p.v).toFixed(1)}`).join(' ');
      const dots = pts.map((p, i) => `<circle cx="${x(i).toFixed(1)}" cy="${y(p.v).toFixed(1)}" r="3.5"><title>${esc(p.l)}: ${esc(round1(p.v))}${unit}</title></circle>`).join('');
      box.innerHTML = `<svg viewBox="0 0 ${W} ${H}" class="ai-line" dir="ltr" role="img" aria-label="${esc(res.title)}">
        <line x1="${L}" y1="${H - B}" x2="${W - R}" y2="${H - B}" class="ax"/><line x1="${L}" y1="${T}" x2="${L}" y2="${H - B}" class="ax"/>
        <text x="${L - 5}" y="${T + 4}" text-anchor="end" class="tx">${esc(round1(max))}${unit}</text><text x="${L - 5}" y="${H - B}" text-anchor="end" class="tx">0</text>
        <text x="${L}" y="${H - 9}" class="tx">${esc(pts[0].l)}</text><text x="${W - R}" y="${H - 9}" text-anchor="end" class="tx">${esc(pts[pts.length - 1].l)}</text>
        <path d="${path}" class="ln"/>${dots}</svg>`;
    } else {                                                   // pie
      pts = pts.filter(p => p.v > 0);
      const top = pts.slice(0, 8), rest = pts.slice(8).reduce((a, p) => a + p.v, 0);
      if (rest > 0) top.push({l: 'أخرى', v: rest});
      const total = top.reduce((a, p) => a + p.v, 0) || 1;
      const C = 90, Rr = 80;
      let ang = -Math.PI / 2;
      const arcs = top.length === 1
        ? `<circle cx="${C}" cy="${C}" r="${Rr}" fill="${PALETTE[0]}"/>`
        : top.map((p, i) => {
          const a1 = ang + p.v / total * 2 * Math.PI;
          const d = `M${C},${C} L${(C + Rr * Math.cos(ang)).toFixed(2)},${(C + Rr * Math.sin(ang)).toFixed(2)} A${Rr},${Rr} 0 ${a1 - ang > Math.PI ? 1 : 0} 1 ${(C + Rr * Math.cos(a1)).toFixed(2)},${(C + Rr * Math.sin(a1)).toFixed(2)} Z`;
          ang = a1;
          return `<path d="${d}" fill="${PALETTE[i % PALETTE.length]}"><title>${esc(p.l)}: ${esc(round1(p.v))}${unit}</title></path>`;
        }).join('');
      const legend = top.map((p, i) => `<div class="ai-leg"><i style="background:${PALETTE[i % PALETTE.length]}"></i><span>${esc(p.l)}</span><b>${esc(round1(p.v))}${unit} · ${Math.round(p.v / total * 100)}%</b></div>`).join('');
      box.innerHTML = `<div class="ai-pie"><svg viewBox="0 0 180 180" width="180" height="180" role="img" aria-label="${esc(res.title)}">${arcs}</svg><div class="ai-legend">${legend}</div></div>`;
    }
  }

  function drawNumbers(res) {
    const row = res.rows[0] || [];
    $('ai-number').innerHTML = res.columns.map((c, i) => {
      const v = row[i];
      return `<div class="ai-big"><b>${esc(v == null ? '—' : v)}${c.kind === 'pct' && v != null ? '%' : ''}</b><span>${esc(c.label)}</span></div>`;
    }).join('');
  }

  function showResult(data) {
    const res = data.result;
    const isText = res.view === 'text';
    const isQuery = !!(data.spec && data.spec.mode === 'query');
    currentSpec = data.spec || null;
    if (data.spec && !isQuery) fillForm(data.spec);
    tbl = {result: res, rows: res.rows.slice(), col: -1, dir: 1};
    $('ai-clarify').hidden = true;
    $('ai-work').hidden = false;
    $('ai-edit').hidden = isQuery || isText;               // التعديل اليدوي لإحصائيات الحضور فقط
    $('ai-understood-box').hidden = isText;
    $('ai-understood').textContent = res.understood || '';
    $('ai-warnings').innerHTML = (data.warnings || []).map(w => `<div class="ai-warn">⚠️ ${esc(w)}</div>`).join('');
    $('ai-assume').hidden = !data.assumptions;
    $('ai-assume').textContent = data.assumptions ? '💡 افتراضي: ' + data.assumptions : '';
    $('ai-title').textContent = res.title;
    const per = res.period && (res.period[0] || res.period[1]) ? ` · الفترة ${res.period[0] || 'البداية'} ← ${res.period[1] || 'اليوم'}` : ' · كل الفترة';
    $('ai-meta').textContent = isText ? '' : `${res.row_count} صفاً${res.truncated ? ' (المعروض أول ' + res.rows.length + ')' : ''}${per}`;
    $('ai-notes').innerHTML = (res.notes || []).map(n => `<div>• ${esc(n)}</div>`).join('');
    $('ai-answer').hidden = !res.answer_text;
    $('ai-answer').innerHTML = res.answer_text ? esc(res.answer_text).replace(/\n/g, '<br>') : '';
    const view = res.view || 'table';
    const numberView = view === 'number' && res.rows.length === 1;
    const chartOk = ['bar', 'line', 'pie'].includes(view) && res.rows.length > 0 && !!chartCols(res);
    $('ai-number').hidden = !numberView;
    if (numberView) drawNumbers(res);
    $('ai-chart').hidden = !chartOk;
    if (chartOk) drawChart(res, view);
    $('ai-table-wrap').hidden = isText || numberView;
    $('ai-xlsx').hidden = $('ai-pdf').hidden = !currentSpec || isText;
    $('ai-result').hidden = false;
    if (!isText && !numberView) drawTable();
  }

  function showClarify(c) {
    $('ai-work').hidden = true;
    $('ai-clarify-q').textContent = c.question;
    $('ai-clarify-opts').innerHTML = (c.options || []).map((o, i) => `<button type="button" class="ai-chip" data-i="${i}">${esc(o)}</button>`).join('');
    $('ai-clarify').hidden = false;
    $('ai-clarify')._options = c.options || [];
    $('ai-clarify').scrollIntoView({behavior: 'smooth', block: 'start'});
  }
  $('ai-clarify-opts').addEventListener('click', e => {
    const b = e.target.closest('.ai-chip');
    if (!b) return;
    const opt = $('ai-clarify')._options[+b.dataset.i];
    const q = `${lastQuestion} — ${opt}`.slice(0, 500);
    $('ai-q').value = q;
    ask(q);
  });

  function showError(msg) {
    const box = $('ai-error');
    box.textContent = '⚠️ ' + msg;
    box.hidden = false;
  }
  const clearError = () => { $('ai-error').hidden = true; };

  /* ───────── سجل الأسئلة ───────── */
  function renderHistory() {
    $('ai-history-box').hidden = HISTORY.length === 0;
    $('ai-history').innerHTML = HISTORY.map((h, i) => `
      <button type="button" class="ai-hist" data-i="${i}">
        <span class="ai-hist-q">${h.question ? esc(h.question) : '⚙️ استعلام يدوي'}</span>
        <span class="ai-hist-t">${esc(h.when)}</span>
      </button>`).join('');
  }
  $('ai-history').addEventListener('click', e => {
    const b = e.target.closest('.ai-hist');
    if (!b) return;
    let spec;
    try { spec = JSON.parse(HISTORY[+b.dataset.i].spec); } catch (err) { return; }
    runSpec(spec);                                          // بلا استدعاء للذكاء الاصطناعي (مجاني وفوري)
  });
  function remember(question, spec) {
    if (!spec) return;                                       // الجواب النصي بلا مواصفة لا يُحفظ في السجل
    const json = JSON.stringify(spec);
    if (HISTORY[0] && HISTORY[0].spec === json && HISTORY[0].question === question) return;     // لا نكرّر نفس الإدخال
    const d = new Date(), p = n => String(n).padStart(2, '0');
    HISTORY.unshift({question, spec: json, via: question ? 'ai' : 'manual', ok: true,
                     when: `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`});
    HISTORY.length = Math.min(HISTORY.length, 12);
    renderHistory();
  }

  /* ───────── الأوامر ───────── */
  async function runSpec(spec, btn) {
    clearError();
    if (btn) setBtnLoading(btn, true);
    try {
      const data = await post(URLS.run, {spec: JSON.stringify(spec)});
      if (!data.ok) { showError(data.error || 'تعذّر التنفيذ'); return; }
      showResult(data);
      remember('', data.spec);
      $('ai-result').scrollIntoView({behavior: 'smooth', block: 'start'});
    } catch (e) {
      showError('تعذّر الاتصال بالخادم');
    } finally {
      if (btn) setBtnLoading(btn, false);
    }
  }

  async function ask(question) {
    question = (question || '').trim();
    if (!question) { toast('⚠️ اكتب سؤالك أولاً', 'warn'); return; }
    clearError();
    $('ai-clarify').hidden = true;
    lastQuestion = question;
    const btn = $('ai-go');
    setBtnLoading(btn, true);
    try {
      const data = await post(URLS.ask, {question});
      if (!data.ok) {
        showError(data.error || 'تعذّر فهم السؤال');
        // عند تعذّر الذكاء الاصطناعي لأي سبب (مفتاح/حدّ/نموذج/شبكة/مهلة) يبقى «تعديل التفسير» اليدوي متاحاً
        if (['no_key', 'rate', 'not_found', 'network', 'timeout', 'auth', 'api'].includes(data.code)) openManual();
        return;
      }
      if (data.kind === 'clarify') { showClarify(data.clarify); return; }
      showResult(data);
      remember(question, data.spec);
      $('ai-result').scrollIntoView({behavior: 'smooth', block: 'start'});
    } catch (e) {
      showError('تعذّر الاتصال بالخادم');
    } finally {
      setBtnLoading(btn, false);
    }
  }

  function openManual() {
    if (!currentSpec || currentSpec.mode === 'query') fillForm(defaultSpec());
    $('ai-work').hidden = false;
    $('ai-edit').hidden = false;
    $('ai-edit').open = true;
    $('ai-edit').scrollIntoView({behavior: 'smooth', block: 'start'});
  }

  function exportAs(fmt) {
    if (!currentSpec) return;
    const f = document.createElement('form');
    f.method = 'post';
    f.action = URLS[fmt];
    f.style.display = 'none';
    [['csrfmiddlewaretoken', getCsrf()], ['spec', JSON.stringify(currentSpec)]].forEach(([k, v]) => {
      const i = document.createElement('input');
      i.type = 'hidden'; i.name = k; i.value = v;
      f.appendChild(i);
    });
    document.body.appendChild(f);
    f.submit();
    setTimeout(() => f.remove(), 1500);
    toast('⏳ جاري تجهيز الملف…', 'info');
  }

  /* ───────── ربط الأحداث ───────── */
  $('ai-go').addEventListener('click', () => ask($('ai-q').value));
  $('ai-q').addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); ask($('ai-q').value); } });
  document.querySelectorAll('.ai-chip').forEach(b => b.addEventListener('click', () => { $('ai-q').value = b.dataset.q; ask(b.dataset.q); }));
  $('ai-manual').addEventListener('click', openManual);
  $('f-run').addEventListener('click', () => runSpec(readForm(), $('f-run')));
  $('ai-xlsx').addEventListener('click', () => exportAs('xlsx'));
  $('ai-pdf').addEventListener('click', () => exportAs('pdf'));

  fillForm(defaultSpec());
  renderHistory();
})();
