/* Register the service worker (/sw.js; see static/sw.js). It caches the app
 * shell and static files only; trip data, photos and documents always come
 * from the server. When a new version takes over an open page, say so: the
 * page keeps running the old scripts until it is reloaded.
 *
 * An installed app (iPhone home screen) brought back from the background is
 * resumed, not reloaded, so the browser never asks for a new worker on its
 * own: ask whenever the page becomes visible again. The worker is network
 * first, so a fresh launch always gets the current files; the message tells
 * the owner how to get one where there is no reload button. */

import { toast } from './util.js';

if ('serviceWorker' in navigator && window.isSecureContext) {
  const hadController = !!navigator.serviceWorker.controller;
  const reg = navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => null /* the app works without it */);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState !== 'visible') return;
    reg.then((r) => r && r.update()).catch(() => { /* offline: try next time */ });
  });
  navigator.serviceWorker.addEventListener('controllerchange', () => {
    if (hadController) toast('WanderLost was updated. Reload the page, or close and reopen the app, to use the new version.');
  });
}
