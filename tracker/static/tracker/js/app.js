// Upload/edit helpers: full-surah shortcut and clamping the ayah range to the chosen surah.
(function () {
  var countsEl = document.getElementById("surah-counts");
  var form = document.getElementById("recording-form");
  if (!countsEl || !form) return;
  var counts = JSON.parse(countsEl.textContent);
  var surah = form.querySelector("[name=surah]");
  var start = form.querySelector("[name=start_ayah]");
  var end = form.querySelector("[name=end_ayah]");
  var hint = document.getElementById("ayah-hint");

  function max() { return counts[surah.value] || 0; }
  function refresh() {
    var m = max();
    start.max = m; end.max = m;
    if (hint) hint.textContent = m ? "عدد آيات السورة: " + m : "";
  }
  surah.addEventListener("change", function () { start.value = 1; end.value = max(); refresh(); });
  var full = document.getElementById("full-surah");
  if (full) full.addEventListener("click", function () { start.value = 1; end.value = max(); });
  refresh();
})();
