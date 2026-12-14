/* فتح الصفحات الإدارية داخل نافذة منبثقة: تُطلب مرة واحدة وتبقى محمّلة حتى يحدث تعديل. */
(function () {
  const PAGES = ['/admin-panel/phones/', '/admin-panel/teacher-accounts/', '/admin-panel/teacher-links/', '/help/'];
  const embedded = window.self !== window.top;
  const frames = new Map();
  let dialog, dirty = false;

  function build() {
    dialog = document.createElement('dialog');
    dialog.className = 'page-modal';
    dialog.innerHTML = '<div class="page-modal-bar"><strong></strong><button type="button" aria-label="إغلاق">✕</button></div>';
    dialog.querySelector('button').onclick = () => dialog.close();
    dialog.addEventListener('close', () => { if (dirty) location.reload(); });
    document.body.appendChild(dialog);
  }

  function open(url, title) {
    if (!dialog) build();
    dialog.querySelector('strong').textContent = title;
    frames.forEach(f => { f.hidden = true; });
    let frame = frames.get(url);
    if (!frame) {
      frame = document.createElement('iframe');
      frame.title = title;
      frame.addEventListener('load', () => {
        try {
          frame.contentDocument.addEventListener('submit', e => {
            if (e.target.method === 'post') dirty = true;
          }, true);
        } catch (e) { /* صفحة خارج الموقع */ }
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
    if (!a || e.defaultPrevented || e.ctrlKey || e.metaKey || e.shiftKey || a.target || a.hasAttribute('download')) return;
    const u = new URL(a.href, location.href);
    if (u.origin !== location.origin || a.getAttribute('href').startsWith('#')) return;
    if (embedded) {
      // الانتقال لصفحة أخرى من داخل النافذة يتم في الصفحة الرئيسية (ما عدا ملفات التصدير)
      if (u.pathname !== location.pathname && !/\/(export|template)\//.test(u.pathname)) {
        e.preventDefault();
        window.top.location.href = u.href;
      }
      return;
    }
    if (typeof HTMLDialogElement === 'function' && navigator.onLine &&
        PAGES.includes(u.pathname) && u.pathname !== location.pathname) {
      e.preventDefault();
      if (typeof toggleDrawer === 'function' && document.getElementById('side-drawer')) toggleDrawer(false);
      open(u.pathname + u.search, a.textContent.trim());
    }
  });
})();
