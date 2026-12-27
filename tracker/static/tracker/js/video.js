// Video editor: preview cards in time with the audio, tap-to-time, and export progress.
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var form = $("video-form");
  if (!form) return;

  // Choosing a theme also picks its readable text colour and dimming.
  var themes = JSON.parse($("themes").textContent);
  form.elements.namedItem("theme").addEventListener("change", function (ev) {
    themes.forEach(function (t) {
      if (t.key !== ev.target.value) return;
      form.elements.namedItem("color").value = t.color;
      form.elements.namedItem("scrim").value = t.scrim;
    });
  });

  // --- synced preview ------------------------------------------------------
  var audio = $("video-audio"), frame = $("frame"), cues = JSON.parse($("cues").textContent);
  var shown = "";
  function show() {
    var t = audio.currentTime;
    for (var i = 0; i < cues.length; i++) {
      if (t >= cues[i][0] && t < cues[i][1]) {
        if (shown !== cues[i][2]) {
          shown = cues[i][2];
          frame.src = shown;
          if (cues[i + 1]) new Image().src = cues[i + 1][2];
        }
        return;
      }
    }
  }
  if (audio && frame) ["timeupdate", "seeked"].forEach(function (name) { audio.addEventListener(name, show); });

  // --- tap to time -----------------------------------------------------------
  var inputs = document.querySelectorAll("#timing-form input[name=t]");
  var next = $("tap-next"), status = $("tap-status"), index = 0;
  function prompt() {
    if (index >= inputs.length) {
      next.disabled = true;
      status.textContent = "اكتمل. راجع الأوقات ثم احفظ.";
      return;
    }
    status.textContent = "اضغط «التالي» عند بداية: " + inputs[index].labels[0].textContent;
  }
  $("tap-start").addEventListener("click", function () {
    if (!audio) return;
    index = 0;
    inputs.forEach(function (input) { input.value = ""; });
    next.disabled = false;
    audio.currentTime = 0;
    audio.play();
    prompt();
  });
  next.addEventListener("click", function () {
    if (index >= inputs.length) return;
    inputs[index].value = audio.currentTime.toFixed(2);
    index += 1;
    prompt();
  });

  // --- export ----------------------------------------------------------------
  var box = $("export"), label = $("export-label"), bar = $("export-bar"), errorEl = $("export-error");
  var exportForm = $("export-form"), cancelForm = $("cancel-form"), misses = 0;
  function send(url, body) {
    return fetch(url, { method: body ? "POST" : "GET", body: body, credentials: "same-origin",
                        headers: { Accept: "application/json" } })
      .then(function (r) {
        return r.json().then(function (data) {
          if (!r.ok) { var e = new Error(data.error); e.server = true; throw e; }
          return data;
        });
      });
  }
  function running(on) {
    exportForm.hidden = on;
    cancelForm.hidden = !on;
    bar.hidden = !on;
  }
  function update(job) {
    label.textContent = job.label + (job.status === "running" ? " " + job.progress + "%" : "");
    bar.value = job.progress;
    errorEl.textContent = job.error || "";
    if (job.active) {
      running(true);
      setTimeout(poll, 1200);
    } else if (job.status === "done") {
      window.location.reload();
    } else {
      running(false);
      exportForm.querySelector("button").textContent = "أعد المحاولة";
    }
  }
  function poll() {
    send(box.dataset.statusUrl).then(function (d) { misses = 0; update(d.job); }).catch(function () {
      misses += 1;
      if (misses < 5) setTimeout(poll, 3000);
      else errorEl.textContent = "انقطع الاتصال. حدّث الصفحة لمعرفة الحالة.";
    });
  }
  exportForm.addEventListener("submit", function (ev) {
    ev.preventDefault();
    errorEl.textContent = "";
    label.textContent = "جارٍ الإرسال…";
    running(true);
    send(exportForm.action, new FormData(exportForm)).then(function (d) { update(d.job); }).catch(function (e) {
      running(false);
      label.textContent = "لم يبدأ التصدير";
      errorEl.textContent = e.server ? e.message : "تعذّر الوصول إلى الخادم.";
    });
  });
  cancelForm.addEventListener("submit", function (ev) {
    ev.preventDefault();
    label.textContent = "جارٍ الإلغاء…";
    send(cancelForm.action, new FormData(cancelForm)).catch(function () {
      errorEl.textContent = "تعذّر إرسال الإلغاء.";
    });
  });
  if (box.dataset.active === "1") { running(true); poll(); }
})();
