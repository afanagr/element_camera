/* Админка: список камер, добавление, рестарт, удаление, popup с логами. */
(function () {
  "use strict";

  var body = document.getElementById("cameras-body");
  var form = document.getElementById("add-form");
  var message = document.getElementById("form-message");
  var logsModal = document.getElementById("logs-modal");
  var logsTitle = document.getElementById("logs-title");
  var logsHls = document.getElementById("logs-hls");
  var logsPreview = document.getElementById("logs-preview");
  var logsTimer = null;
  var logsCameraId = null;

  function escapeHtml(value) {
    return String(value === null || value === undefined ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function api(path, options) {
    var init = options || {};
    init.credentials = "same-origin";
    init.headers = { "Content-Type": "application/json" };
    return fetch(path, init).then(function (response) {
      return response.text().then(function (text) {
        var data = null;
        try {
          data = text ? JSON.parse(text) : null;
        } catch (error) {
          data = null;
        }
        if (!response.ok) {
          var detail = data && data.detail ? data.detail : "HTTP " + response.status;
          if (Object.prototype.toString.call(detail) === "[object Array]") {
            detail = detail
              .map(function (item) {
                return item.msg || JSON.stringify(item);
              })
              .join("; ");
          }
          throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
        }
        return data;
      });
    });
  }

  function showMessage(text, kind) {
    message.hidden = false;
    message.className = "form-message " + kind;
    message.textContent = text;
  }

  function render(rows) {
    if (!rows.length) {
      body.innerHTML = '<tr><td colspan="7" class="muted">Камер пока нет</td></tr>';
      return;
    }
    body.innerHTML = rows
      .map(function (row) {
        var status =
          row.status === "online"
            ? '<span class="status-online">online</span>'
            : '<span class="status-offline">offline</span>';
        var title = row.last_error ? ' title="' + escapeHtml(row.last_error) + '"' : "";
        return (
          '<tr data-id="' + row.id + '">' +
          "<td>" + escapeHtml(row.name) + "</td>" +
          '<td' + title + ">" + status + "</td>" +
          "<td>" + escapeHtml(row.codec || "—") + "</td>" +
          "<td>" + row.restart_count + "</td>" +
          '<td class="url-cell">' + escapeHtml(row.rtsp_url) +
          ' <button type="button" class="btn tiny" data-action="copy-rtsp" title="Скопировать RTSP">⧉</button></td>' +
          '<td class="url-cell"><a href="' + escapeHtml(row.hls_url) +
          '" target="_blank" rel="noopener">' + escapeHtml(row.hls_url) + "</a>" +
          ' <button type="button" class="btn tiny" data-action="copy-hls" title="Скопировать m3u8">⧉</button></td>' +
          '<td class="actions-cell">' +
          '<button type="button" class="btn tiny" data-action="restart">Перезапустить</button> ' +
          '<button type="button" class="btn tiny" data-action="logs">Логи</button> ' +
          '<button type="button" class="btn tiny danger" data-action="delete">Удалить</button>' +
          "</td></tr>"
        );
      })
      .join("");
  }

  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text);
    }
    // по http:// буфер обмена недоступен — старый добрый execCommand
    var area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    try {
      document.execCommand("copy");
    } finally {
      document.body.removeChild(area);
    }
    return Promise.resolve();
  }

  var lastRows = [];

  function load() {
    api("/api/cameras")
      .then(function (rows) {
        lastRows = rows;
        render(rows);
      })
      .catch(function (error) {
        body.innerHTML =
          '<tr><td colspan="7" class="status-offline">' + escapeHtml(error.message) + "</td></tr>";
      });
  }

  function findRow(id) {
    for (var i = 0; i < lastRows.length; i += 1) {
      if (String(lastRows[i].id) === String(id)) return lastRows[i];
    }
    return null;
  }

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    var submit = form.querySelector('button[type="submit"]');
    var payload = {
      name: form.elements.name.value.trim(),
      rtsp_url: form.elements.rtsp_url.value.trim(),
    };
    submit.disabled = true;
    showMessage("Проверяю поток…", "ok");
    api("/api/cameras", { method: "POST", body: JSON.stringify(payload) })
      .then(function () {
        showMessage("Камера добавлена", "ok");
        form.reset();
        load();
      })
      .catch(function (error) {
        showMessage(error.message, "error");
      })
      .then(function () {
        submit.disabled = false;
      });
  });

  body.addEventListener("click", function (event) {
    var button = event.target.closest ? event.target.closest("button[data-action]") : null;
    if (!button) return;
    var row = event.target.closest("tr");
    if (!row) return;
    var id = row.getAttribute("data-id");
    var camera = findRow(id);
    var action = button.getAttribute("data-action");

    if (action === "copy-rtsp" || action === "copy-hls") {
      if (!camera) return;
      var value = action === "copy-rtsp" ? camera.rtsp_url : camera.hls_url;
      copyText(value || "").then(function () {
        showMessage("Ссылка скопирована", "ok");
      });
      return;
    }

    if (action === "restart") {
      button.disabled = true;
      api("/api/cameras/" + id + "/restart", { method: "POST" })
        .then(function () {
          showMessage("Процессы перезапущены", "ok");
          load();
        })
        .catch(function (error) {
          showMessage(error.message, "error");
        })
        .then(function () {
          button.disabled = false;
        });
      return;
    }

    if (action === "logs") {
      openLogs(id, camera ? camera.name : "камера " + id);
      return;
    }

    if (action === "delete") {
      var name = camera ? camera.name : "камера " + id;
      if (!window.confirm("Удалить «" + name + "»? Процессы будут остановлены.")) return;
      api("/api/cameras/" + id, { method: "DELETE" })
        .then(function () {
          showMessage("Камера удалена", "ok");
          load();
        })
        .catch(function (error) {
          showMessage(error.message, "error");
        });
    }
  });

  // --- логи --------------------------------------------------------------

  function refreshLogs() {
    if (logsCameraId === null) return;
    api("/api/cameras/" + logsCameraId + "/logs")
      .then(function (data) {
        logsHls.textContent = data.hls || "(пусто)";
        logsPreview.textContent = data.preview || "(пусто)";
      })
      .catch(function (error) {
        logsHls.textContent = error.message;
      });
  }

  function openLogs(id, name) {
    closeLogs();
    logsCameraId = id;
    logsTitle.textContent = "Логи — " + name;
    logsModal.hidden = false;
    refreshLogs();
    logsTimer = window.setInterval(refreshLogs, 3000);
  }

  function closeLogs() {
    if (logsTimer !== null) {
      window.clearInterval(logsTimer);
      logsTimer = null;
    }
    logsCameraId = null;
    logsModal.hidden = true;
  }

  var logsClose = document.getElementById("logs-close");
  if (logsClose) logsClose.addEventListener("click", closeLogs);
  logsModal.addEventListener("click", function (event) {
    if (event.target === logsModal) closeLogs();
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && !logsModal.hidden) closeLogs();
  });

  // --- запуск ------------------------------------------------------------

  load();
  window.setInterval(function () {
    if (!document.hidden && logsCameraId === null) load();
  }, 15000);
})();

