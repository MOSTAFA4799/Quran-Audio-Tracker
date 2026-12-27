// Audio studio: A/B comparison, quick settings, and background processing with progress and cancel.
// Works on top of a normal form, so the page still functions if this script does not run.
(function () {
  var form = document.getElementById("editor-form");
  if (!form) return;
  var $ = function (id) { return document.getElementById(id); };
  var a = $("player-a"), b = $("player-b"), btnA = $("ab-a"), btnB = $("ab-b");
  var offset = parseFloat($("compare").dataset.offset) || 0;

  // --- A/B ---------------------------------------------------------------
  function mark(which) {
    [[btnA, which === "a"], [btnB, which === "b"]].forEach(function (pair) {
      pair[0].setAttribute("aria-pressed", pair[1] ? "true" : "false");
      pair[0].classList.toggle("btn", pair[1]);
      pair[0].classList.toggle("btn-quiet", !pair[1]);
    });
  }
  function seek(el, t) {
    t = Math.max(t, 0);
    if (el.readyState >= 1) el.currentTime = t;
    else el.addEventListener("loadedmetadata", function () { el.currentTime = t; }, { once: true });
  }
  function switchTo(which) {
    var to = which === "a" ? a : b, from = which === "a" ? b : a;
    if (!to.getAttribute("src")) return;
    var playing = !from.paused, t = from.currentTime;
    from.pause();
    // Both players are lined up on the original's timeline (a trimmed copy starts later).
    if (t > 0) seek(to, which === "a" ? t + offset : t - offset);
    mark(which);
    if (playing) to.play();
  }
  btnA.addEventListener("click", function () { switchTo("a"); });
  btnB.addEventListener("click", function () { switchTo("b"); });
  a.addEventListener("play", function () { b.pause(); mark("a"); });
  b.addEventListener("play", function () { a.pause(); mark("b"); });
  [a, b].forEach(function (el) {
    el.addEventListener("error", function () { if (el.getAttribute("src")) $("player-error").hidden = false; });
  });
  function setB(url, newOffset, label) {
    b.pause();
    b.src = url;
    offset = newOffset;
    $("b-label").textContent = label;
    btnB.disabled = false;
    mark("a");
  }
  document.querySelectorAll("[data-compare]").forEach(function (el) {
    el.addEventListener("click", function () {
      setB(el.dataset.compare, parseFloat(el.dataset.offset) || 0, el.dataset.label);
      $("compare").scrollIntoView({ block: "start" });
    });
  });

  // --- settings ----------------------------------------------------------
  var field = function (name) { return form.elements.namedItem(name); };
  function syncOutputs() {
    form.querySelectorAll("input[type=range]").forEach(function (r) {
      var out = form.querySelector('output[for="' + r.id + '"]');
      if (out) out.textContent = (r.value > 0 ? "+" : "") + r.value;
    });
  }
  var hasPreview = false;
  function changed(ev) {
    var name = ev && ev.target ? ev.target.name : "";
    syncOutputs();
    if (name === "reverb") field("confirm_reverb").checked = false;
    if (hasPreview && name !== "confirm_reverb" && name !== "preview_start") $("stale-note").hidden = false;
  }
  form.addEventListener("input", changed);
  form.addEventListener("change", changed);
  function apply(values) {
    Object.keys(values).forEach(function (name) {
      var el = field(name);
      if (el.type === "checkbox") el.checked = values[name];
      else el.value = values[name];
    });
    field("confirm_reverb").checked = false;
    syncOutputs();
    if (hasPreview) $("stale-note").hidden = false;
  }
  var off = { noise: "off", highpass: false, bass: 0, mid: 0, treble: 0, compression: "off", reverb: "off", loudness: "off" };
  $("fx-bypass").addEventListener("click", function () { apply(off); });
  $("fx-clean").addEventListener("click", function () {
    apply(Object.assign({}, off, { noise: "light", highpass: true, loudness: "-16" }));
  });
  form.addEventListener("reset", function () { setTimeout(function () { syncOutputs(); $("stale-note").hidden = true; }, 0); });
  syncOutputs();

  // --- processing --------------------------------------------------------
  var box = $("job"), bar = $("job-bar"), label = $("job-label"), errorEl = $("job-error"), cancelForm = $("job-cancel-form");
  var submits = form.querySelectorAll("button[type=submit]");
  var token = form.querySelector("[name=csrfmiddlewaretoken]").value;
  var current = null, timer = null, misses = 0;
  var ready = !submits[0].disabled;

  function jobUrl(id) { return box.dataset.url.replace(/0\/$/, id + "/"); }
  function busy(on) {
    submits.forEach(function (s) { s.disabled = on || !ready; });
    cancelForm.hidden = !on;
    bar.hidden = !on;
  }
  function fail(message) {
    busy(false);
    box.hidden = false;
    label.textContent = "لم تكتمل المعالجة";
    errorEl.textContent = message;
  }
  function show(job) {
    current = job.id;
    box.hidden = false;
    errorEl.textContent = job.error || "";
    var what = job.kind === "preview" ? "المعاينة" : "حفظ النسخة";
    label.textContent = what + ": " + job.label + (job.status === "running" ? " " + job.progress + "%" : "");
    bar.value = job.progress;
    cancelForm.action = jobUrl(job.id) + "cancel/";
    if (job.status === "queued" || job.status === "running") {
      busy(true);
      timer = setTimeout(poll, 700);
      return;
    }
    busy(false);
    if (job.status === "done" && job.kind === "save") {
      window.location.assign(form.dataset.url);
    } else if (job.status === "done" && job.audio_url) {
      hasPreview = true;
      $("stale-note").hidden = true;
      setB(job.audio_url, job.offset, "معاينة");
      label.textContent = "المعاينة جاهزة. اضغط «ب» لتسمعها.";
    }
  }
  function request(url, options) {
    options = Object.assign({ credentials: "same-origin" }, options);
    options.headers = { Accept: "application/json" };
    return fetch(url, options).then(function (r) {
      return r.json().then(function (data) {
        if (!r.ok) { var e = new Error(data.error || "خطأ"); e.server = true; throw e; }
        return data;
      });
    });
  }
  function poll() {
    request(jobUrl(current)).then(function (data) { misses = 0; show(data.job); }).catch(function () {
      misses += 1;
      if (misses < 5) timer = setTimeout(poll, 2000);
      else fail("انقطع الاتصال. حدّث الصفحة لمعرفة الحالة.");
    });
  }
  form.addEventListener("submit", function (ev) {
    ev.preventDefault();
    var data = new FormData(form);
    data.set("action", ev.submitter ? ev.submitter.value : "preview");
    clearTimeout(timer);
    box.hidden = false;
    errorEl.textContent = "";
    label.textContent = "جارٍ الإرسال…";
    bar.value = 0;
    busy(true);
    cancelForm.hidden = true;
    request(form.dataset.url, { method: "POST", body: data })
      .then(function (res) { show(res.job); })
      .catch(function (e) { fail(e.server ? e.message : "تعذّر الوصول إلى الخادم."); });
  });
  cancelForm.addEventListener("submit", function (ev) {
    ev.preventDefault();
    var body = new FormData();
    body.set("csrfmiddlewaretoken", token);
    label.textContent = "جارٍ الإلغاء…";
    request(cancelForm.action, { method: "POST", body: body }).catch(function () {
      errorEl.textContent = "تعذّر إرسال الإلغاء. أعد المحاولة.";
    });
  });

  // Pick up a job that was still running when the page was opened.
  if (box.dataset.status === "queued" || box.dataset.status === "running") {
    current = box.dataset.job;
    busy(true);
    poll();
  }
})();
