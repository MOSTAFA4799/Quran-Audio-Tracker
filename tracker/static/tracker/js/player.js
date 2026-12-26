// Public listening player: play in ayah order, repeat, speed, sleep timer. No autoplay on page load.
(function () {
  var list = document.getElementById("tracks");
  var audio = document.getElementById("player");
  if (!list || !audio) return;
  var items = Array.prototype.slice.call(list.querySelectorAll("li"));
  var dock = document.getElementById("dock");
  var now = document.getElementById("now");
  var repeat = document.getElementById("repeat");
  var speed = document.getElementById("speed");
  var sleep = document.getElementById("sleep");
  var current = -1, timer = null;

  function mark() {
    items.forEach(function (li, i) {
      li.classList.toggle("border-teal", i === current);
      li.querySelector(".track-play").textContent = i === current && !audio.paused ? "❚❚" : "▶";
    });
  }
  function play(i) {
    if (i < 0 || i >= items.length) return;
    current = i;
    audio.src = items[i].dataset.src;
    audio.playbackRate = parseFloat(speed.value);
    now.textContent = items[i].dataset.label;
    dock.classList.remove("hidden");
    audio.play();
    if ("mediaSession" in navigator) {
      navigator.mediaSession.metadata = new MediaMetadata({ title: items[i].dataset.label, artist: "تلاوتي" });
      navigator.mediaSession.setActionHandler("nexttrack", next);
      navigator.mediaSession.setActionHandler("previoustrack", function () { play(current - 1); });
    }
    mark();
  }
  function next() { play(current + 1 < items.length ? current + 1 : (repeat.value === "all" ? 0 : -1)); }

  items.forEach(function (li, i) {
    li.querySelector(".track-play").addEventListener("click", function () {
      if (i === current && !audio.paused) audio.pause(); else if (i === current) audio.play(); else play(i);
    });
  });
  document.getElementById("play-all").addEventListener("click", function () { play(0); });
  document.getElementById("next").addEventListener("click", next);
  document.getElementById("prev").addEventListener("click", function () { play(current - 1); });
  audio.addEventListener("play", mark);
  audio.addEventListener("pause", mark);
  audio.addEventListener("ended", function () {
    if (repeat.value === "one") { audio.currentTime = 0; audio.play(); } else { next(); }
  });
  speed.addEventListener("change", function () { audio.playbackRate = parseFloat(speed.value); });
  sleep.addEventListener("change", function () {
    clearTimeout(timer);
    var m = parseInt(sleep.value, 10);
    if (m > 0) timer = setTimeout(function () { audio.pause(); sleep.value = "0"; }, m * 60000);
  });
})();
