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

// Side menu on small screens.
(function () {
  var side = document.getElementById("side"), open = document.getElementById("menu-open");
  if (!side || !open) return;
  var shade = document.getElementById("side-shade"), close = document.getElementById("menu-close");
  open.classList.remove("hidden"); // without JavaScript the bottom bar is the menu
  function set(on) {
    side.classList.toggle("open", on);
    shade.classList.toggle("hidden", !on);
    open.setAttribute("aria-expanded", on ? "true" : "false");
    (on ? close : open).focus();
  }
  open.addEventListener("click", function () { set(true); });
  close.addEventListener("click", function () { set(false); });
  shade.addEventListener("click", function () { set(false); });
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && side.classList.contains("open")) set(false);
  });
})();

// Slow submissions (marked data-busy) say so and cannot be sent twice.
document.querySelectorAll("form[data-busy]").forEach(function (form) {
  form.addEventListener("submit", function (ev) {
    if (form.getAttribute("aria-busy") === "true") { ev.preventDefault(); return; }
    form.setAttribute("aria-busy", "true");
    var note = form.querySelector("[data-busy-note]");
    if (note) note.textContent = form.dataset.busy;
  });
});
