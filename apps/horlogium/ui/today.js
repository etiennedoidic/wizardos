/* Horlogium today. Renders GET /api/today and writes checks with POST /api/oplog.
   Done state is whatever the server returns. The host is HORLOGIUM_CONFIG.host. */
(function () {
  "use strict";

  var listEl = document.getElementById("list");
  var whenEl = document.getElementById("when");
  var promiseEl = document.getElementById("promise");
  var statusEl = document.getElementById("status");
  var yearLink = document.getElementById("year-link");
  var modeButton = document.getElementById("mode-toggle");
  var prevButton = document.getElementById("prev-day");
  var nextButton = document.getElementById("next-day");

  var view = null;
  var busy = false;
  var modeLocked = false;

  function api(path) {
    var host = "";
    var cfg = window.HORLOGIUM_CONFIG;
    if (cfg && typeof cfg.host === "string") host = cfg.host.replace(/\/$/, "");
    return host + path;
  }

  function fail(message) {
    statusEl.textContent = message;
    statusEl.classList.add("is-error");
  }

  function queryString() {
    return new URLSearchParams(location.search).toString();
  }

  function load() {
    var q = queryString();
    var url = api("/api/today" + (q ? "?" + q : ""));
    statusEl.classList.remove("is-error");
    return fetch(url, { cache: "no-store" }).then(function (res) {
      return res.json().then(function (body) {
        if (!res.ok) {
          var message = body && body.message ? body.message : "The list could not be loaded.";
          throw new Error(message);
        }
        return body;
      });
    }).then(function (body) {
      view = body;
      render(body);
    }).catch(function (err) {
      view = null;
      listEl.replaceChildren();
      fail(err && err.message ? err.message : "The list could not be loaded.");
    });
  }

  function render(body) {
    promiseEl.textContent = body.promise || "";
    whenEl.textContent = body.when || body.date || "";
    document.title = "Horlogium — " + (body.when || "Today");
    var rows = body.rows || [];
    statusEl.classList.remove("is-error");
    statusEl.textContent = rows.length
      ? String(rows.length) + (rows.length === 1 ? " row" : " rows")
      : (body.empty || "Nothing on this day.");
    yearLink.href = yearHref(body.plan);
    listEl.replaceChildren();
    rows.forEach(function (row) {
      listEl.appendChild(renderRow(row));
    });
  }

  function yearHref(plan) {
    var params = new URLSearchParams();
    if (plan) params.set("plan", plan);
    var mode = new URLSearchParams(location.search).get("mode");
    if (mode) params.set("mode", mode);
    var q = params.toString();
    return "year.html" + (q ? "?" + q : "");
  }

  function renderRow(row) {
    var li = document.createElement("li");
    var button = document.createElement("button");
    button.type = "button";
    button.className = "task" + (row.done ? " is-done" : "") + (row.waiting ? " is-wait" : "");
    button.setAttribute("role", "checkbox");
    button.setAttribute("aria-checked", row.done ? "true" : "false");
    var labelBits = [row.display || row.title || "Row"];
    if (row.waiting && row.title && row.title !== row.display) labelBits.push(row.title);
    if (row.hours_label) labelBits.push(row.hours_label);
    labelBits.push(row.done ? "done" : "not done");
    button.setAttribute("aria-label", labelBits.join(", "));

    var box = document.createElement("span");
    box.className = "box";
    box.setAttribute("aria-hidden", "true");
    button.appendChild(box);

    var body = document.createElement("span");
    body.className = "body";
    var name = document.createElement("span");
    name.className = "name";
    name.textContent = row.display || row.title || "";
    body.appendChild(name);
    if (row.waiting && row.title && row.title !== row.display) {
      var detail = document.createElement("span");
      detail.className = "detail";
      detail.textContent = row.title;
      body.appendChild(detail);
    } else if (row.category) {
      var category = document.createElement("span");
      category.className = "detail";
      category.textContent = row.category;
      body.appendChild(category);
    }
    button.appendChild(body);

    if (row.hours_label && !(row.waiting && row.hours_label === "0 h")) {
      var hours = document.createElement("span");
      hours.className = "hours";
      hours.textContent = row.hours_label;
      button.appendChild(hours);
    }
    if (row.done) {
      var state = document.createElement("span");
      state.className = "state";
      state.textContent = "Done";
      button.appendChild(state);
    }

    button.addEventListener("click", function () {
      toggle(row);
    });
    li.appendChild(button);
    return li;
  }

  function toggle(row) {
    if (busy || !view) return;
    busy = true;
    statusEl.classList.remove("is-error");
    statusEl.textContent = "Saving…";
    var payload = {
      op: "check",
      plan: view.plan,
      row_id: row.row_id,
      date: view.date,
      done: !row.done
    };
    fetch(api("/api/oplog"), {
      method: "POST",
      cache: "no-store",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    }).then(function (res) {
      return res.json().then(function (body) {
        if (!res.ok) {
          var message = body && body.message ? body.message : "The check could not be saved.";
          throw new Error(message);
        }
      });
    }).then(function () {
      return load();
    }).catch(function (err) {
      fail(err && err.message ? err.message : "The check could not be saved.");
      return load();
    }).then(function () {
      busy = false;
    });
  }

  function shift(which) {
    if (!view || !view[which]) return;
    var params = new URLSearchParams(location.search);
    params.set("date", view[which]);
    if (view.plan) params.set("plan", view.plan);
    history.replaceState(null, "", "?" + params.toString());
    load();
  }

  function applyMode(mode, writeUrl) {
    var eink = mode === "eink";
    document.documentElement.setAttribute("data-mode", eink ? "eink" : "paper");
    modeButton.textContent = eink ? "Paper" : "Eink";
    modeButton.setAttribute("aria-pressed", eink ? "true" : "false");
    if (writeUrl) {
      var url = new URL(location.href);
      url.searchParams.set("mode", eink ? "eink" : "paper");
      history.replaceState(null, "", url);
    }
    if (view) yearLink.href = yearHref(view.plan);
  }

  prevButton.addEventListener("click", function () { shift("previous"); });
  nextButton.addEventListener("click", function () { shift("next"); });
  modeButton.addEventListener("click", function () {
    modeLocked = true;
    var next = document.documentElement.getAttribute("data-mode") === "eink" ? "paper" : "eink";
    applyMode(next, true);
  });

  var initial = new URLSearchParams(location.search).get("mode");
  modeLocked = initial === "eink" || initial === "paper" || initial === "color";
  applyMode(document.documentElement.getAttribute("data-mode"), false);
  if (!modeLocked && window.matchMedia) {
    var mq = window.matchMedia("(prefers-contrast: more), (monochrome)");
    var onChange = function () {
      if (!modeLocked) applyMode(mq.matches ? "eink" : "paper", false);
    };
    if (mq.addEventListener) mq.addEventListener("change", onChange);
  }

  load();
})();
