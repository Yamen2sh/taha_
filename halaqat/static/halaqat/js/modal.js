/* صفحة أرقام الطالب فقط تُفتح كنافذة، وصفحة جميع الأرقام تبقى صفحة مستقلة. */
(function () {
  const PAGES = ['/admin-panel/teacher-accounts/', '/admin-panel/teacher-links/', '/help/'];
  const embedded = document.documentElement.classList.contains('embed');
  const frames = new Map();
  let dialog, dirty = false, currentContact = false;

  function build() {
    dialog = document.createElement('dialog');
    dialog.className = 'page-modal';
    dialog.setAttribute('aria-label', 'نافذة إدارة البيانات');
    dialog.innerHTML = '<div class="page-modal-bar"><strong></strong><button type="button" aria-label="إغلاق">✕</button></div>';
    dialog.querySelector('button').onclick = () => dialog.close();
    dialog.addEventListener('close', () => {
      // لا نعيد استخدام نموذج الطالب بعد الإغلاق، حتى لا تبقى بيانات أو معاينة قديمة.
      if (currentContact) {
        frames.forEach((frame, key) => {
          if (frame.dataset.contact === 'true') { frame.remove(); frames.delete(key); }
        });
      }
      // الحفظ عبر fetch لا يُطلق submit: الصفحة الداخلية تضع العلامة على إطارها
      frames.forEach(f => { if (f.dataset.dirty) { dirty = true; delete f.dataset.dirty; } });
      if (dirty) location.reload();
      dirty = false;
    });
    document.body.appendChild(dialog);
  }

  function open(url, title, contact) {
    if (!dialog) build();
    currentContact = contact;
    dialog.classList.toggle('contact-modal', contact);
    dialog.querySelector('strong').textContent = title;
    frames.forEach(f => { f.hidden = true; });
    let frame = frames.get(url);
    if (!frame) {
      frame = document.createElement('iframe');
      frame.name = 'taha-page-modal';
      frame.title = title;
      frame.dataset.contact = String(contact);
      frame.addEventListener('load', () => {
        try {
          frame.contentDocument.addEventListener('submit', e => {
            // معاينة التعديل لا تحفظ شيئاً؛ إعادة التحميل فقط بعد التأكيد.
            if (e.target.method.toLowerCase() === 'post' &&
                (!contact || (e.submitter && e.submitter.name === 'confirm'))) dirty = true;
          }, true);
        } catch (e) { /* إطار انتقل إلى أصل آخر */ }
      });
      frame.src = url;
      frames.set(url, frame);
      dialog.appendChild(frame);
    }
    frame.hidden = false;
    dialog.showModal();
  }

  document.addEventListener('click', e => {
    const a = e.target.closest('a[href]');
    if (!a || e.defaultPrevented || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey || a.target || a.hasAttribute('download')) return;
    const u = new URL(a.href, location.href);
    if (u.origin !== location.origin || a.getAttribute('href').startsWith('#')) return;
    if (embedded) {
      if (u.pathname !== location.pathname && !/\/(export|template)\//.test(u.pathname)) {
        e.preventDefault();
        window.parent.location.href = u.href;
      }
      return;
    }
    const contact = a.hasAttribute('data-contact-modal') && /^\/students\/\d+\/contacts\/$/.test(u.pathname);
    if (typeof HTMLDialogElement === 'function' && navigator.onLine &&
        (contact || PAGES.includes(u.pathname)) && u.pathname !== location.pathname) {
      e.preventDefault();
      if (typeof toggleDrawer === 'function' && document.getElementById('side-drawer')) toggleDrawer(false);
      open(u.pathname + u.search, a.textContent.trim(), contact);
    }
  });
})();
