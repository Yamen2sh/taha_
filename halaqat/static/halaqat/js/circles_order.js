/*
 * ترتيب ظهور الحلقات (display_order) بالسحب والإفلات.
 *
 *   • بالماوس والقلم: اسحب البطاقة نفسها (HTML5 drag أو Pointer Events).
 *   • باللمس: اسحب من المقبض ⠿ (touch-action:none على البطاقة يمنع تمرير الصفحة).
 *   • بديل مضمون دائماً: أزرار ▲ ▼ — لا يعتمد على السحب إطلاقاً.
 *
 * يُحفظ الترتيب صراحةً بزر «حفظ الترتيب»؛ ولا يُرسل شيء قبل ذلك.
 */
(function () {
  'use strict';

  var board = document.getElementById('co-board');
  var bar = document.getElementById('co-bar');
  if (!board || !bar) return;

  var SAVE_URL = bar.dataset.saveUrl;
  var rows = function () { return Array.prototype.slice.call(board.querySelectorAll('.co-row')); };
  var saveBtn = document.getElementById('co-save');
  var resetBtn = document.getElementById('co-reset');
  var stateChip = document.getElementById('co-state');
  var dirtyChip = document.getElementById('co-dirty');

  var savedOrder = rows().map(function (r) { return r.dataset.id; });
  var dragging = null;

  function csrf() {
    var el = document.querySelector('input[name="csrfmiddlewaretoken"]');
    if (el && el.value) return el.value;
    var m = document.cookie.match(/(^|;\s*)csrftoken=([^;]+)/);
    return m ? decodeURIComponent(m[2]) : '';
  }

  /* أعد ترقيم البطاقات (1، 2، 3 …) — الرقم هو الترتيب الفعلي */
  function renumber() {
    rows().forEach(function (r, i) {
      r.dataset.order = String(i + 1);
      var n = r.querySelector('[data-num]');
      if (n) n.textContent = String(i + 1);
      var up = r.querySelector('[data-up]'), down = r.querySelector('[data-down]');
      if (up) up.disabled = i === 0;
      if (down) down.disabled = i === rows().length - 1;
    });
    markDirty();
  }

  function currentOrder() {
    return rows().map(function (r) { return r.dataset.id; });
  }

  function markDirty() {
    var now = currentOrder().join(',');
    var changed = now !== savedOrder.join(',');
    saveBtn.disabled = !changed;
    resetBtn.disabled = !changed;
    dirtyChip.hidden = !changed;
    stateChip.hidden = changed;
    stateChip.textContent = 'مطابق للمحفوظ';
    if (changed) dirtyChip.textContent = 'تغييرات غير محفوظة';
  }

  function toast(msg, type) {
    if (window.showToast) window.showToast(msg, type || 'success');
  }

  /* ───────── الترتيب اليدوي بالأزرار (يعمل دائماً) ───────── */
  board.addEventListener('click', function (e) {
    var up = e.target.closest('[data-up]');
    var down = e.target.closest('[data-down]');
    if (!up && !down) return;
    var row = e.target.closest('.co-row');
    if (!row) return;
    if (up && row.previousElementSibling) {
      board.insertBefore(row, row.previousElementSibling);
    } else if (down && row.nextElementSibling) {
      board.insertBefore(row.nextElementSibling, row);
    }
    renumber();
    try { row.scrollIntoView({ block: 'nearest' }); } catch (err) { /* غير مدعوم */ }
  });

  /* ───────── السحب: HTML5 (ماوس على حاسب) ───────── */
  var usingPointer = false;

  board.addEventListener('dragstart', function (e) {
    var row = e.target.closest('.co-row');
    if (!row) return;
    dragging = row;
    row.classList.add('is-drag');
    try {
      e.dataTransfer.effectAllowed = 'move';
      e.dataTransfer.setData('text/plain', row.dataset.id);
    } catch (err) { /* بعض المتصفحات */ }
  });

  board.addEventListener('dragover', function (e) {
    if (!dragging) return;
    e.preventDefault();
    var over = e.target.closest('.co-row');
    if (!over || over === dragging) return;
    rows().forEach(function (r) { r.classList.remove('is-over'); });
    over.classList.add('is-over');
    var box = over.getBoundingClientRect();
    var after = (e.clientY - box.top) > box.height / 2;
    board.insertBefore(dragging, after ? over.nextElementSibling : over);
    renumber();
  });

  function endDrag() {
    if (dragging) dragging.classList.remove('is-drag');
    rows().forEach(function (r) { r.classList.remove('is-over'); });
    dragging = null;
  }
  board.addEventListener('dragend', endDrag);
  board.addEventListener('drop', function (e) { e.preventDefault(); endDrag(); });
  board.addEventListener('dragleave', function (e) {
    var over = e.target.closest('.co-row');
    if (over && !over.contains(e.relatedTarget)) over.classList.remove('is-over');
  });

  /* ───────── السحب: Pointer Events (لمس + احتياط للماوس) ───────── */
  var p = null;   // { row, startY, offsetY, active }

  board.addEventListener('pointerdown', function (e) {
    var row = e.target.closest('.co-row');
    if (!row) return;
    // اللمس: من المقبض فقط. الماوس: يُترك لـ HTML5 drag (لا نُعطّله)
    var touch = e.pointerType === 'touch' || e.pointerType === 'pen';
    if (touch && !e.target.closest('.co-grip')) return;
    if (!touch) return;
    p = { row: row, startY: e.clientY, active: false };
    try { row.setPointerCapture(e.pointerId); } catch (err) { /* غير مدعوم */ }
  });

  board.addEventListener('pointermove', function (e) {
    if (!p) return;
    if (!p.active && Math.abs(e.clientY - p.startY) < 8) return;   // عتبة صغيرة
    if (!p.active) { p.active = true; usingPointer = true; p.row.classList.add('is-drag'); }
    e.preventDefault();
    var el = document.elementFromPoint(e.clientX, e.clientY);
    var over = el && el.closest && el.closest('.co-row');
    if (!over || over === p.row) return;
    var box = over.getBoundingClientRect();
    var after = (e.clientY - box.top) > box.height / 2;
    board.insertBefore(p.row, after ? over.nextElementSibling : over);
    renumber();
  });

  function endPointer(e) {
    if (!p) return;
    if (p.row) {
      p.row.classList.remove('is-drag');
      try { p.row.releasePointerCapture(e.pointerId); } catch (err) { /* غير مدعوم */ }
    }
    p = null;
    setTimeout(function () { usingPointer = false; }, 60);
  }
  board.addEventListener('pointerup', endPointer);
  board.addEventListener('pointercancel', endPointer);

  /* ───────── الحفظ ───────── */
  saveBtn.addEventListener('click', function () {
    var order = currentOrder();
    if (!order.length) return;
    saveBtn.disabled = true;
    saveBtn.textContent = '…جارٍ الحفظ';
    var fd = new FormData();
    order.forEach(function (id) { fd.append('order[]', id); });
    fd.append('csrfmiddlewaretoken', csrf());
    fetch(SAVE_URL, { method: 'POST', body: fd, credentials: 'same-origin',
                      headers: { 'X-CSRFToken': csrf() } })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d.ok) throw new Error(d.error || 'فشل الحفظ');
        savedOrder = order.slice();
        rows().forEach(function (r) {
          r.classList.remove('is-saved');
          void r.offsetWidth;            // إعادة تشغيل الحركة
          r.classList.add('is-saved');
        });
        saveBtn.textContent = '💾 حفظ الترتيب';
        renumber();
        if (usingPointer) toast('تم حفظ ترتيب الحلقات ✓', 'success');
        else toast('تم حفظ ترتيب الحلقات ✓', 'success');
      })
      .catch(function (err) {
        saveBtn.textContent = '💾 حفظ الترتيب';
        saveBtn.disabled = false;
        toast('تعذّر الحفظ: ' + err.message, 'error');
      });
  });

  /* استرجاع المحفوظ: أعد ترتيب البطاقات حسب savedOrder */
  resetBtn.addEventListener('click', function () {
    var byId = {};
    rows().forEach(function (r) { byId[r.dataset.id] = r; });
    savedOrder.forEach(function (id) { if (byId[id]) board.appendChild(byId[id]); });
    renumber();
    toast('أُعيد الترتيب المحفوظ', 'info');
  });

  /* تحذير قبل مغادرة الصفحة بتغييرات غير محفوظة */
  window.addEventListener('beforeunload', function (e) {
    if (!saveBtn.disabled) { e.preventDefault(); e.returnValue = ''; }
  });

  renumber();
})();
