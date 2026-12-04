/* The shared trip page (/s/<token>): read-only, rendered by the server.
 *
 * This script only decorates what is already in the page: it colours the
 * day swatches and draws the map from the pins in #sv-map's data attribute.
 * It makes no requests of its own (the page's CSP has connect-src 'none'),
 * has no editing code, and puts trip text on the page through textContent
 * only. Markers are not draggable; the map can be panned and zoomed. */
'use strict';

(function () {
  document.querySelectorAll('.sv-swatch[data-color]').forEach(function (s) {
    var c = s.getAttribute('data-color');
    if (/^#[0-9a-fA-F]{6}$/.test(c)) s.style.backgroundColor = c;
  });

  var box = document.getElementById('sv-map');
  if (!box || typeof L === 'undefined') return;
  var pins;
  try { pins = JSON.parse(box.getAttribute('data-pins') || '[]'); } catch (e) { return; }
  if (!Array.isArray(pins) || !pins.length) return;

  var map = L.map(box, { scrollWheelZoom: false, boxZoom: false });
  L.tileLayer(box.getAttribute('data-tiles'), {
    maxZoom: 19,
    maxNativeZoom: Number(box.getAttribute('data-max-native')) || 19,
    attribution: box.getAttribute('data-attribution') || ''
  }).addTo(map);

  var bounds = [];
  var byDay = {};
  pins.forEach(function (p) {
    if (typeof p.lat !== 'number' || typeof p.lng !== 'number') return;
    var ll = [p.lat, p.lng];
    bounds.push(ll);
    (byDay[p.day] = byDay[p.day] || { color: p.color, path: [] }).path.push(ll);

    var badge = document.createElement('span');
    badge.className = 'sv-pin';
    badge.textContent = String(p.n);
    if (/^#[0-9a-fA-F]{6}$/.test(p.color)) badge.style.backgroundColor = p.color;
    var icon = L.divIcon({ className: 'sv-pin-wrap', html: badge, iconSize: [26, 26], iconAnchor: [13, 13], popupAnchor: [0, -14] });

    var pop = document.createElement('div');
    var t = document.createElement('strong');
    t.textContent = p.title || 'Untitled';
    var d = document.createElement('div');
    d.className = 'sv-muted';
    d.textContent = 'Day ' + p.day;
    pop.appendChild(t);
    pop.appendChild(d);
    L.marker(ll, { icon: icon, draggable: false, keyboard: true, title: p.title || '' }).bindPopup(pop).addTo(map);
  });
  Object.keys(byDay).forEach(function (k) {
    var day = byDay[k];
    if (day.path.length > 1) {
      L.polyline(day.path, { color: day.color, weight: 3, opacity: 0.8, dashArray: '2 8', lineCap: 'round', interactive: false }).addTo(map);
    }
  });
  if (bounds.length === 1) map.setView(bounds[0], 13);
  else map.fitBounds(bounds, { padding: [30, 30], maxZoom: 15 });
})();
