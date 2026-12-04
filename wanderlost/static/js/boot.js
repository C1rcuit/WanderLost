/* Runs in <head>, before the page paints: in "system" mode, pick the light
 * or dark palette from the OS setting. The server has already written the
 * saved mode and palettes onto <html> (data-mode, data-light, data-dark);
 * pages without them (the sign-in page) get the default palettes.
 * A classic script, not a module, because modules run after first paint. */
(function () {
  var r = document.documentElement;
  var mode = r.getAttribute('data-mode') || 'system';
  if (mode !== 'system') return;
  var dark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
  r.setAttribute('data-theme', dark ? (r.getAttribute('data-dark') || 'dark') : (r.getAttribute('data-light') || 'light'));
})();
