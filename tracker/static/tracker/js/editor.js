// Waveform editor: draw the original, drag to choose the part to keep, preview it.
// The decoded audio never leaves the browser; the server applies the edit with ffmpeg.
(function () {
  var canvas = document.getElementById("wave");
  if (!canvas) return;
  var form = document.getElementById("editor-form");
  var fStart = form.querySelector("[name=trim_start]");
  var fEnd = form.querySelector("[name=trim_end]");
  var audio = document.getElementById("editor-audio");
  var statusEl = document.getElementById("wave-status");
  var readout = document.getElementById("wave-readout");
  var duration = 0, peaks = null, sel = { s: 0, e: 0 }, drag = null, playhead = null;
  var MAX_BYTES = 40 * 1024 * 1024;
  var dpr = window.devicePixelRatio || 1;

  function fmt(t) { var m = Math.floor(t / 60), s = (t % 60).toFixed(1); return m + ":" + (s < 10 ? "0" : "") + s; }
  function toX(t) { return duration ? (t / duration) * canvas.width : 0; }
  function toT(x) { return Math.min(Math.max(x / canvas.width, 0), 1) * duration; }

  function draw() {
    var w = canvas.width, h = canvas.height, ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, w, h);
    if (!peaks) return;
    var a = toX(sel.s), b = toX(sel.e);
    for (var i = 0; i < peaks.length; i++) {
      var x = (i / peaks.length) * w, bar = Math.max(2 * dpr, peaks[i] * h * 0.9);
      ctx.fillStyle = x >= a && x <= b ? "#0A6C74" : "#B9C6CB";
      ctx.fillRect(x, (h - bar) / 2, Math.max(1, w / peaks.length - 1), bar);
    }
    ctx.fillStyle = "#0A2533";
    ctx.fillRect(a - 1.5 * dpr, 0, 3 * dpr, h);
    ctx.fillRect(b - 1.5 * dpr, 0, 3 * dpr, h);
    if (playhead !== null) { ctx.fillStyle = "#4FD1C5"; ctx.fillRect(toX(playhead) - dpr, 0, 2 * dpr, h); }
    readout.textContent = fmt(sel.s) + " – " + fmt(sel.e) + " (" + fmt(sel.e - sel.s) + ")";
  }

  function writeInputs() {
    fStart.value = sel.s > 0.01 ? sel.s.toFixed(2) : "";
    fEnd.value = sel.e < duration - 0.01 ? sel.e.toFixed(2) : "";
  }
  function readInputs() {
    var s = parseFloat(fStart.value), e = parseFloat(fEnd.value);
    sel.s = isNaN(s) ? 0 : Math.min(Math.max(s, 0), duration);
    sel.e = isNaN(e) ? duration : Math.min(Math.max(e, 0), duration);
    if (sel.e <= sel.s) { sel.s = 0; sel.e = duration; }
    draw();
  }

  function resize() {
    canvas.width = Math.floor(canvas.clientWidth * dpr);
    canvas.height = Math.floor(canvas.clientHeight * dpr);
    draw();
  }

  function computePeaks(buffer) {
    var n = Math.min(canvas.width || 600, 900), data = buffer.getChannelData(0);
    var step = Math.floor(data.length / n) || 1, out = new Float32Array(n), max = 0;
    for (var i = 0; i < n; i++) {
      var m = 0, from = i * step, to = Math.min(from + step, data.length);
      for (var j = from; j < to; j += 8) { var v = Math.abs(data[j]); if (v > m) m = v; }
      out[i] = m; if (m > max) max = m;
    }
    if (max > 0) for (var k = 0; k < n; k++) out[k] /= max;
    return out;
  }

  function evtT(ev) { var r = canvas.getBoundingClientRect(); return toT((ev.clientX - r.left) * (canvas.width / r.width)); }

  canvas.addEventListener("pointerdown", function (ev) {
    if (!peaks) return;
    var t = evtT(ev), tol = (14 * dpr / canvas.width) * duration;
    if (Math.abs(t - sel.s) < tol) drag = "s";
    else if (Math.abs(t - sel.e) < tol) drag = "e";
    else { drag = "new"; sel.s = t; sel.e = t; }
    canvas.setPointerCapture(ev.pointerId);
  });
  canvas.addEventListener("pointermove", function (ev) {
    if (!drag) return;
    var t = evtT(ev);
    if (drag === "s") sel.s = Math.min(t, sel.e - 0.05);
    else if (drag === "e") sel.e = Math.max(t, sel.s + 0.05);
    else if (t >= sel.s) sel.e = t; else sel.s = t;
    draw();
  });
  function end() {
    if (!drag) return;
    drag = null;
    if (sel.e - sel.s < 0.05) { sel.s = 0; sel.e = duration; }
    writeInputs(); draw();
  }
  canvas.addEventListener("pointerup", end);
  canvas.addEventListener("pointercancel", end);

  fStart.addEventListener("input", readInputs);
  fEnd.addEventListener("input", readInputs);

  document.getElementById("wave-reset").addEventListener("click", function () {
    sel.s = 0; sel.e = duration; writeInputs(); draw();
  });
  document.getElementById("wave-preview").addEventListener("click", function () {
    if (!duration) return;
    audio.currentTime = sel.s;
    audio.play();
  });
  audio.addEventListener("timeupdate", function () {
    playhead = audio.currentTime;
    if (!audio.paused && audio.currentTime >= sel.e) audio.pause();
    draw();
  });
  audio.addEventListener("pause", function () { playhead = null; draw(); });
  window.addEventListener("resize", resize);
  form.addEventListener("reset", function () { setTimeout(readInputs, 0); });

  resize();
  if (parseInt(canvas.dataset.size || "0", 10) > MAX_BYTES) {
    statusEl.textContent = "الملف كبير على رسم الموجة. استخدم خانات الثواني بالأسفل.";
    return;
  }
  statusEl.textContent = "جارٍ رسم الموجة…";
  fetch(canvas.dataset.src, { credentials: "same-origin" })
    .then(function (r) { if (!r.ok) throw new Error("http " + r.status); return r.arrayBuffer(); })
    .then(function (buf) {
      var Ctx = window.AudioContext || window.webkitAudioContext;
      return new Ctx().decodeAudioData(buf);
    })
    .then(function (buffer) {
      duration = buffer.duration;
      peaks = computePeaks(buffer);
      readInputs();
      statusEl.textContent = "اسحب على الموجة لتحديد الجزء المحتفظ به، أو اكتب الثواني بالأسفل.";
    })
    .catch(function () {
      statusEl.textContent = "تعذّر رسم الموجة. يمكنك إدخال الثواني يدوياً.";
    });
})();
