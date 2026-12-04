/* The setup-code page (/redeem): an admin's link carries the code after
 * "#", which never reaches the server or its logs. Copy it into the form
 * and drop it from the address bar. Loaded with defer (after parsing). */
(function () {
  var code = location.hash.slice(1);
  if (!code) return;
  var input = document.getElementById('setup-token');
  if (input) input.value = decodeURIComponent(code);
  history.replaceState(null, '', location.pathname);
})();
