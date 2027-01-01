/*
 * نافذتان فوق الصفحة نفسها (بلا انتقال):
 *   • data-phones="<id>"  : أرقام الطالب — إضافة وحذف مع صلة القرابة.
 *   • data-daily="<id>"   : صورة التقرير اليومي — حفظ ومشاركة (data-date اختياري).
 */
(function () {
  'use strict';
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const toast = (m, t) => { if (window.showToast) window.showToast(m, t || 'success'); };
  let dialog, body, heading, turn = 0, imageUrl = null;

  function open(title) {
    if (!dialog) {
      dialog = document.createElement('dialog');
      dialog.className = 'st-sheet';
      dialog.innerHTML = '<div class="st-head"><strong></strong><button type="button" class="qs-btn" aria-label="إغلاق">✕</button></div><div class="st-body"></div>';
      heading = dialog.querySelector('strong');
      body = dialog.querySelector('.st-body');
      dialog.querySelector('button').onclick = () => dialog.close();
      dialog.addEventListener('click', e => { if (e.target === dialog) dialog.close(); });
      dialog.addEventListener('close', () => { turn++; release(); body.textContent = ''; });
      document.body.appendChild(dialog);
    }
    turn++;
    release();
    heading.textContent = title;
    body.innerHTML = '<p>جاري التحميل…</p>';
    if (!dialog.open) dialog.showModal();
    return turn;
  }

  function release() { if (imageUrl) URL.revokeObjectURL(imageUrl); imageUrl = null; }

  async function api(url, data) {
    const opt = {cache: 'no-store', headers: {'X-Requested-With': 'XMLHttpRequest'}};
    if (data) {
      opt.method = 'POST';
      opt.headers['X-CSRFToken'] = getCsrf();
      opt.body = new URLSearchParams(data);
    }
    const res = await fetch(url, opt);
    const json = await res.json().catch(() => ({ok: false, error: 'تعذّر الاتصال بالخادم'}));
    if (!res.ok || json.ok === false) throw new Error(json.error || 'حدث خطأ');
    return json;
  }

  /* ───────── الأرقام ───────── */
  const phonesUrl = id => `/students/${id}/phones.json`;

  async function openPhones(id) {
    const mine = open('📞 أرقام الطالب');
    try {
      const data = await api(phonesUrl(id));
      if (mine === turn) paintPhones(id, data);
    } catch (e) { if (mine === turn) body.textContent = e.message; }
  }

  function paintPhones(id, data) {
    heading.textContent = '📞 ' + data.student.name;
    const rows = data.phones.map(p => `
      <div class="st-row">
        <span><b>${esc(p.label || 'الصفة غير محددة')}</b><bdi dir="ltr">${esc(p.display)}</bdi></span>
        <button type="button" class="qs-btn" data-del="${esc(p.key)}">🗑 حذف</button>
      </div>`).join('') || '<p>لا توجد أرقام لهذا الطالب.</p>';
    body.innerHTML = `${rows}
      <form class="st-add">
        <input type="tel" name="number" dir="ltr" maxlength="20" placeholder="الرقم" aria-label="الرقم" required>
        <select name="label" aria-label="صلة القرابة"><option value="">— صلة القرابة —</option>${data.relations.map(r => `<option>${esc(r)}</option>`).join('')}</select>
        <button type="submit" class="btn-primary">＋ إضافة</button>
      </form>`;
    body.querySelector('form').onsubmit = e => {
      e.preventDefault();
      const f = e.target;
      change(id, {action: 'add', number: f.elements.number.value, label: f.elements.label.value}, f.querySelector('button'));
    };
    body.querySelectorAll('[data-del]').forEach(b => {
      b.onclick = () => change(id, {action: 'delete', key: b.dataset.del}, b);
    });
  }

  async function change(id, params, button) {
    const mine = turn;
    button.disabled = true;
    try {
      const preview = await api(phonesUrl(id), Object.assign({step: 'preview'}, params));
      if (mine !== turn || !confirm(preview.description + '؟')) return;
      const done = await api(phonesUrl(id), {step: 'confirm', token: preview.token});
      toast(done.description + ' ✓');
      refreshCards(id, done.phones);
      if (mine === turn) paintPhones(id, done);
    } catch (e) {
      toast(e.message, 'error');
    } finally {
      button.disabled = false;
    }
  }

  /* يحدّث بطاقة الأرقام المعروضة في الصفحة خلف النافذة */
  function refreshCards(id, phones) {
    document.querySelectorAll(`[data-phone-rows="${id}"]`).forEach(box => {
      box.innerHTML = phones.map(p => `<div class="ph-row"><span class="ph-lab">${esc(p.label || 'الصفة غير محددة')}</span><span class="ph-val">${esc(p.display)}</span>`
        + (p.wa ? `<a class="ph-act wa" href="https://wa.me/${esc(p.wa)}" target="_blank" rel="noopener">💬</a><a class="ph-act tel" href="tel:+${esc(p.wa)}">📞</a>` : '<span class="ph-act off">💬</span>')
        + '</div>').join('') || '<div class="ph-num missing">لا يوجد رقم</div>';
    });
  }

  /* ───────── التقرير اليومي ───────── */
  async function openDaily(id, date) {
    const mine = open('🖼 التقرير اليومي');
    try {
      const res = await fetch(`/students/${id}/daily-report/` + (date ? `?date=${encodeURIComponent(date)}` : ''), {cache: 'no-store'});
      if (!res.ok || !(res.headers.get('content-type') || '').startsWith('image/')) throw new Error('تعذّر إنشاء التقرير');
      const blob = await res.blob();
      if (mine !== turn) return;
      imageUrl = URL.createObjectURL(blob);
      const name = `report-${id}-${date || 'today'}.png`;
      body.innerHTML = `<img class="st-img" alt="التقرير اليومي" src="${imageUrl}">
        <div class="st-add"><a class="btn-primary" download="${esc(name)}" href="${imageUrl}">⬇️ حفظ</a>
        <button type="button" class="btn-secondary" hidden>📤 مشاركة</button></div>`;
      const file = typeof File === 'function' ? new File([blob], name, {type: 'image/png'}) : null;
      const share = body.querySelector('button');
      if (file && navigator.canShare && navigator.canShare({files: [file]})) {
        share.hidden = false;
        share.onclick = () => navigator.share({files: [file]}).catch(() => {});
      }
    } catch (e) { if (mine === turn) body.textContent = e.message; }
  }

  document.addEventListener('click', e => {
    const phones = e.target.closest('[data-phones]');
    const daily = e.target.closest('[data-daily]');
    if (!phones && !daily) return;
    e.preventDefault();
    if (phones) openPhones(phones.dataset.phones);
    else openDaily(daily.dataset.daily, daily.dataset.date);
  });
})();
