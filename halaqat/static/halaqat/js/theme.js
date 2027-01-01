/* يطبّق الاختيار قبل رسم الصفحة ويحفظه على الجهاز فقط. */
(function () {
  'use strict';
  var key = 'taha-theme';
  var paletteKey = 'taha-palette';
  var palettes = ['navy', 'brown', 'green', 'purple'];
  var palette = 'navy';
  try { var savedPalette = localStorage.getItem(paletteKey); if (palettes.indexOf(savedPalette) !== -1) palette = savedPalette; } catch (e) { /* التخزين اختياري */ }
  var root = document.documentElement;
  var media = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
  var saved = null;
  try { saved = localStorage.getItem(key); } catch (e) { /* التخزين اختياري */ }
  if (saved !== 'dark' && saved !== 'light') saved = null;

  function applyPalette(value) {
    palette = palettes.indexOf(value) !== -1 ? value : 'navy';
    root.setAttribute('data-palette', palette);
    document.querySelectorAll('[data-palette-select]').forEach(function (select) { select.value = palette; });
  }

  function apply(theme) {
    root.setAttribute('data-theme', theme);
    var dark = theme === 'dark';
    var meta = document.getElementById('theme-color');
    if (meta) meta.setAttribute('content', dark ? '#171b1b' : '#faf7f2');
    document.querySelectorAll('[data-theme-toggle]').forEach(function (button) {
      var label = dark ? 'تفعيل الوضع النهاري' : 'تفعيل الوضع الليلي';
      button.setAttribute('aria-label', label);
      button.setAttribute('title', label);
      button.setAttribute('aria-pressed', String(dark));
      var icon = button.querySelector('[data-theme-icon]');
      if (icon) icon.textContent = dark ? '☀' : '☾';
    });
  }

  applyPalette(palette);
  apply(saved || (media && media.matches ? 'dark' : 'light'));
  document.addEventListener('DOMContentLoaded', function () {
    apply(root.getAttribute('data-theme'));
    applyPalette(palette);
    document.querySelectorAll('[data-palette-select]').forEach(function (select) {
      select.addEventListener('change', function () {
        applyPalette(select.value);
        try { localStorage.setItem(paletteKey, palette); } catch (e) { /* يعمل حتى بلا تخزين */ }
      });
    });
    document.querySelectorAll('[data-theme-toggle]').forEach(function (button) {
      button.addEventListener('click', function () {
        saved = root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
        try { localStorage.setItem(key, saved); } catch (e) { /* يعمل حتى بلا تخزين */ }
        apply(saved);
      });
    });
  });
  function systemChanged(event) { if (!saved) apply(event.matches ? 'dark' : 'light'); }
  if (media) {
    if (media.addEventListener) media.addEventListener('change', systemChanged);
    else if (media.addListener) media.addListener(systemChanged);
  }
  window.addEventListener('storage', function (event) {
    if (event.key === paletteKey) { applyPalette(event.newValue); return; }
    if (event.key !== key) return;
    saved = event.newValue === 'dark' || event.newValue === 'light' ? event.newValue : null;
    apply(saved || (media && media.matches ? 'dark' : 'light'));
  });
}());
