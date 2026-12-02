/* Стена: превью раз в N секунд, статусы по SSE, popup с HLS. */
(function () {
  "use strict";

  var wall = document.getElementById("wall");
  if (!wall) return;

  var refreshMs = Math.max(5, Number(wall.getAttribute("data-preview-interval") || 60)) * 1000;
  var tiles = Array.prototype.slice.call(wall.querySelectorAll(".tile"));
  var modal = document.getElementById("modal");
  var video = document.getElementById("player");
  var playerStatus = document.getElementById("player-status");
  var modalTitle = document.getElementById("modal-title");
  var hls = null;

  function formatTime(iso) {
    if (!iso) return "—";
    var date = new Date(iso);
    if (isNaN(date.getTime())) return "—";
    return date.toLocaleTimeString("ru-RU", {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  }

  function placeholder(tile, text) {
    var img = tile.querySelector(".tile-img");
    var offline = tile.querySelector("[data-offline]");
    img.hidden = true;
    img.removeAttribute("src");
    offline.textContent = text;
    offline.hidden = false;
  }

  function showImage(tile) {
    var img = tile.querySelector(".tile-img");
    var offline = tile.querySelector("[data-offline]");
    offline.hidden = true;
    img.hidden = false;
    return img;
  }

  function loadPreview(tile) {
    if (tile.dataset.status !== "online") {
      placeholder(tile, "Камера недоступна");
      return;
    }
    var img = tile.querySelector(".tile-img");
    var url = img.getAttribute("data-src") + "?t=" + Date.now();
    var probe = new Image();
    probe.onload = function () {
      img.src = url;
      showImage(tile);
    };
    probe.onerror = function () {
      placeholder(tile, "нет превью");
    };
    probe.src = url;
  }

  function applyStatus(tile, data) {
    tile.dataset.status = data.status || "offline";
    var badge = tile.querySelector("[data-badge]");
    badge.textContent = tile.dataset.status === "online" ? "online" : "offline";
    var time = tile.querySelector("[data-time]");
    time.textContent = formatTime(data.preview_updated_at);
    if (tile.dataset.status !== "online") {
      placeholder(tile, "Камера недоступна");
    }
  }

  function refreshAll() {
    tiles.forEach(function (tile) {
      loadPreview(tile);
    });
  }

  function findTile(id) {
    for (var i = 0; i < tiles.length; i += 1) {
      if (tiles[i].getAttribute("data-camera-id") === String(id)) return tiles[i];
    }
    return null;
  }

  function connectStatusStream() {
    if (!window.EventSource) return;
    var source = new EventSource("/api/cameras/stream-status");
    source.onmessage = function (event) {
      var data;
      try {
        data = JSON.parse(event.data);
      } catch (error) {
        return;
      }
      data.forEach(function (item) {
        var tile = findTile(item.id);
        if (!tile) return;
        var wasOnline = tile.dataset.status === "online";
        applyStatus(tile, item);
        if (!wasOnline && item.status === "online") loadPreview(tile);
        if (wasOnline && item.status !== "online") placeholder(tile, "Камера недоступна");
      });
    };
  }

  // --- popup -------------------------------------------------------------

  function setPlayerStatus(text, isError) {
    playerStatus.hidden = false;
    playerStatus.textContent = text;
    playerStatus.classList.toggle("error", !!isError);
  }

  function closePlayer() {
    if (hls) {
      hls.destroy();
      hls = null;
    }
    video.pause();
    video.removeAttribute("src");
    video.load();
    modal.hidden = true;
  }

  function openPlayer(tile) {
    var id = tile.getAttribute("data-camera-id");
    modalTitle.textContent = tile.getAttribute("data-name") || "Камера";
    modal.hidden = false;
    setPlayerStatus("Загрузка потока…");
    var url = "/hls/" + id + "/index.m3u8";

    if (video.canPlayType("application/vnd.apple.mpegurl")) {
      video.src = url;
      video.addEventListener("loadeddata", function () { playerStatus.hidden = true; }, { once: true });
      video.addEventListener("error", function () { setPlayerStatus("Не удалось открыть поток", true); }, { once: true });
      video.play().catch(function () {});
      return;
    }

    if (!window.Hls || !window.Hls.isSupported()) {
      setPlayerStatus("Браузер не поддерживает HLS", true);
      return;
    }

    hls = new window.Hls({ lowLatencyMode: false, enableWorker: true, backBufferLength: 30 });
    var retries = 0;
    hls.on(window.Hls.Events.MANIFEST_PARSED, function () {
      playerStatus.hidden = true;
      video.play().catch(function () {});
    });
    hls.on(window.Hls.Events.ERROR, function (event, data) {
      if (!data || !data.fatal) return;
      if (data.type === window.Hls.ErrorTypes.NETWORK_ERROR && retries < 10) {
        retries += 1;
        setPlayerStatus("Поток готовится, попытка " + retries + "/10…");
        setTimeout(function () {
          if (hls) hls.startLoad();
        }, 3000);
        return;
      }
      if (data.type === window.Hls.ErrorTypes.MEDIA_ERROR) {
        hls.recoverMediaError();
        return;
      }
      setPlayerStatus("Ошибка воспроизведения: " + data.details, true);
      hls.destroy();
      hls = null;
    });
    hls.loadSource(url);
    hls.attachMedia(video);
  }

  tiles.forEach(function (tile) {
    var button = tile.querySelector(".tile-btn");
    if (!button) return;
    button.addEventListener("click", function () {
      openPlayer(tile);
    });
  });

  var closeBtn = document.getElementById("modal-close");
  var fullBtn = document.getElementById("modal-fullscreen");
  if (closeBtn) closeBtn.addEventListener("click", closePlayer);
  if (fullBtn) {
    fullBtn.addEventListener("click", function () {
      if (document.fullscreenElement) {
        document.exitFullscreen();
      } else if (video.requestFullscreen) {
        video.requestFullscreen().catch(function () {});
      }
    });
  }
  if (modal) {
    modal.addEventListener("click", function (event) {
      if (event.target === modal) closePlayer();
    });
  }
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && modal && !modal.hidden) closePlayer();
  });

  // --- запуск ------------------------------------------------------------

  refreshAll();
  connectStatusStream();
  setInterval(function () {
    if (!document.hidden) refreshAll();
  }, refreshMs);
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden) refreshAll();
  });
})();

