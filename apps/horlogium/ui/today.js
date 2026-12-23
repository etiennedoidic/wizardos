/* Horlogium today. Renders GET /api/today and writes checks with POST /api/oplog.
   Both go through HorlogiumLoad, which checks status and content type before
   parsing. When the API is missing or not JSON, the list is the fixture plan
   and checks stay on this page. Done state from the API is whatever the
   server returns. The host is HORLOGIUM_CONFIG.host in load.js. */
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

  var WEEKDAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  var view = null;
  var busy = false;
  var modeLocked = false;
  var samplePlan = null;
  var localDone = {};

  function showSample(on) {
    var el = document.getElementById("sample");
    if (!el) return;
    el.hidden = !on;
    if (on) el.textContent = HorlogiumLoad.SAMPLE_LABEL + ". Checks on this page are not saved.";
  }

  function fail(message) {
    statusEl.textContent = message;
    statusEl.classList.add("is-error");
  }

  function queryString() {
    return new URLSearchParams(location.search).toString();
  }

  function parseIso(value) {
    var match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value || "");
    if (!match) return null;
    var year = Number(match[1]);
    var month = Number(match[2]);
    var day = Number(match[3]);
    var date = new Date(year, month - 1, day);
    if (date.getFullYear() !== year || date.getMonth() !== month - 1 || date.getDate() !== day) return null;
    return date;
  }

  function iso(date) {
    var month = date.getMonth() + 1;
    var day = date.getDate();
    return date.getFullYear() + "-" + (month < 10 ? "0" : "") + month + "-" + (day < 10 ? "0" : "") + day;
  }

  function addDays(date, count) {
    return new Date(date.getFullYear(), date.getMonth(), date.getDate() + count);
  }

  function selectedDay() {
    var params = new URLSearchParams(location.search);
    return parseIso(params.get("date")) || new Date();
  }

  function planIdFromQuery() {
    var plan = new URLSearchParams(location.search).get("plan");
    return plan || "kit-2026";
  }

  function unescapeTsv(value) {
    var out = "";
    for (var i = 0; i < value.length; i += 1) {
      if (value.charAt(i) === "\\" && i + 1 < value.length) {
        var next = value.charAt(i + 1);
        if (next === "\\") { out += "\\"; i += 1; continue; }
        if (next === "n") { out += "\n"; i += 1; continue; }
        if (next === "t") { out += "\t"; i += 1; continue; }
      }
      out += value.charAt(i);
    }
    return out;
  }

  function parseTsv(text) {
    var lines = String(text || "").replace(/\r\n/g, "\n").replace(/\r/g, "\n").split("\n");
    if (lines.length && lines[lines.length - 1] === "") lines.pop();
    if (!lines.length) return [];
    var header = lines[0].split("\t");
    var rows = [];
    for (var i = 1; i < lines.length; i += 1) {
      if (!lines[i]) continue;
      var cells = lines[i].split("\t");
      if (cells.length !== header.length) continue;
      var row = {};
      header.forEach(function (name, index) { row[name] = unescapeTsv(cells[index]); });
      rows.push(row);
    }
    return rows;
  }

  function hoursLabel(value) {
    if (value === null || value === undefined || value === "" || typeof value === "boolean") return "";
    var number = Number(value);
    if (!isFinite(number)) return "";
    var text = number.toFixed(6).replace(/0+$/, "").replace(/\.$/, "");
    if (text === "" || text === "-0") text = "0";
    return text + " h";
  }

  function isWaiting(row) {
    if (row.wait === true) return true;
    if (typeof row.wait === "string" && /^(true|1|yes)$/i.test(row.wait.trim())) return true;
    if (String(row.kind || "").trim().toLowerCase() === "wait") return true;
    return String(row.type || "").trim().toLowerCase() === "wait";
  }

  function planRows(jsonText, tsvText) {
    var jsonRows = [];
    if (jsonText) {
      var data = JSON.parse(jsonText);
      jsonRows = Array.isArray(data) ? data : ((data && data.rows) || []);
    }
    if (!tsvText) return jsonRows.filter(function (row) { return row && typeof row === "object"; });
    var extra = {};
    jsonRows.forEach(function (row) {
      if (!row || typeof row !== "object") return;
      var id = row.task_id != null && row.task_id !== "" ? String(row.task_id) : (row.id != null ? String(row.id) : "");
      extra[id + "@" + (row.start || "")] = row;
    });
    return parseTsv(tsvText).map(function (row) {
      var hit = extra[String(row.id) + "@" + (row.start || "")];
      var merged = {
        task_id: row.id,
        title: row.title,
        category: row.category,
        type: row.type,
        start: row.start,
        end: row.end,
        h_per_week: row.h_per_week
      };
      if (hit) {
        if (hit.hours != null) merged.hours = hit.hours;
        if (hit.notes) merged.notes = hit.notes;
        if (Object.prototype.hasOwnProperty.call(hit, "wait")) merged.wait = hit.wait;
        if (hit.kind) merged.kind = hit.kind;
      }
      return merged;
    });
  }

  function sampleBody(day) {
    var isoDay = iso(day);
    var rows = [];
    planRows(samplePlan.jsonText, samplePlan.tsvText).forEach(function (row) {
      if (String(row.type || "").trim().toLowerCase() === "habit-reserved") return;
      var start = row.start || "";
      var end = row.end || start;
      if (!start || !end || end < start || isoDay < start || isoDay > end) return;
      var waiting = isWaiting(row);
      var title = String(row.title || "").trim() || "Untitled";
      var hours = row.hours != null && row.hours !== "" ? row.hours : (row.h_per_week === "" || row.h_per_week == null ? null : Number(row.h_per_week));
      var taskText = row.task_id == null || row.task_id === "" ? "" : String(row.task_id);
      var rowId = (taskText || "row") + "@" + start;
      var doneKey = rowId + "@" + isoDay;
      rows.push({
        row_id: rowId,
        task_id: /^\d+$/.test(taskText) ? Number(taskText) : (taskText || null),
        title: title,
        display: waiting ? "Waiting" : title,
        hours: hours,
        hours_label: hoursLabel(hours),
        type: String(row.type || ""),
        category: String(row.category || ""),
        waiting: waiting,
        recurring: String(row.type || "").trim().toLowerCase() === "recurring",
        done: Object.prototype.hasOwnProperty.call(localDone, doneKey) ? localDone[doneKey] : false,
        start: start,
        end: end
      });
    });
    return {
      plan: samplePlan.planId,
      date: isoDay,
      when: WEEKDAYS[day.getDay()] + " " + MONTHS[day.getMonth()] + " " + day.getDate() + " " + day.getFullYear(),
      previous: iso(addDays(day, -1)),
      next: iso(addDays(day, 1)),
      promise: "Do today's list and the year stays on track.",
      empty: "Nothing on this day.",
      sample: true,
      rows: rows
    };
  }

  function showSampleDay(day) {
    view = sampleBody(day);
    showSample(true);
    render(view);
  }

  function loadSample() {
    var planId = planIdFromQuery();
    return HorlogiumLoad.loadFixture().then(function (plan) {
      samplePlan = { jsonText: plan.jsonText, tsvText: plan.tsvText, planId: planId };
      showSampleDay(selectedDay());
    });
  }

  var itemSession = null;
  var lanePage = 0;

  function paintLanes() {
    var day = HorlogiumPlan.iso(HorlogiumPlan.selectedDate());
    document.getElementById("lanes").hidden = false;
    listEl.hidden = true;
    HorlogiumBoard.renderLegend(document.getElementById("legend"), itemSession.items);
    var rows = pageSize();
    var info = HorlogiumBoard.renderLanes(document.getElementById("lanes"), {
      items: itemSession.items,
      days: [day],
      conflicts: itemSession.conflicts,
      selected: day,
      page: lanePage,
      pageSize: rows
    });
    lanePage = info.page;
    var label = document.getElementById("page-label");
    if (label) label.textContent = "Page " + (info.page + 1) + " of " + info.pages;
    var prev = document.getElementById("page-prev");
    var next = document.getElementById("page-next");
    if (prev) prev.disabled = info.page <= 0;
    if (next) next.disabled = info.page >= info.pages - 1;
    whenEl.textContent = HorlogiumPlan.formatWhen(HorlogiumPlan.parseIso(day));
    document.title = "Horlogium — " + whenEl.textContent;
    statusEl.classList.remove("is-error");
    statusEl.textContent = itemSession.items.length
      ? String(itemSession.items.length) + (itemSession.items.length === 1 ? " row" : " rows")
      : "Nothing on this day.";
    showSample(!!itemSession.sample);
    if (itemSession.sample) {
      var sample = document.getElementById("sample");
      if (sample) sample.textContent = HorlogiumLoad.UNSAVED_LABEL + " Checks on this page are not saved.";
    }
    if (window.HorlogiumEdit) HorlogiumEdit.syncUndo(document.getElementById("undo"), itemSession);
    var dayLink = document.getElementById("day-link");
    var weekLink = document.getElementById("week-link");
    if (dayLink) dayLink.href = HorlogiumPlan.pageHref("today.html", day);
    if (weekLink) weekLink.href = HorlogiumPlan.pageHref("week.html", day);
    yearLink.href = HorlogiumPlan.pageHref("year.html", day);
    var reviewLink = document.getElementById("review-link");
    var grimoireLink = document.getElementById("grimoire-link");
    if (reviewLink) reviewLink.href = HorlogiumPlan.pageHref("review.html", day);
    if (grimoireLink) grimoireLink.href = HorlogiumPlan.pageHref("grimoire.html", day);
  }

  function pageSize() {
    if (document.documentElement.getAttribute("data-profile") !== "eink") return 0;
    var count = Math.floor((window.innerHeight - 460) / 240);
    return count < 1 ? 1 : count;
  }

  function loadItems() {
    var day = HorlogiumPlan.iso(HorlogiumPlan.selectedDate());
    return HorlogiumPlan.loadRange(HorlogiumPlan.planId(), day, day).then(function (next) {
      if (next.sample) {
        return load().then(function () {
          if (!view || view.sample) {
            itemSession = next;
            if (!view) view = { sample: true, plan: next.plan, date: day };
            paintLanes();
          }
        });
      }
      itemSession = next;
      view = { sample: false, plan: next.plan, date: day, previous: HorlogiumPlan.iso(HorlogiumPlan.addDays(HorlogiumPlan.parseIso(day), -1)), next: HorlogiumPlan.iso(HorlogiumPlan.addDays(HorlogiumPlan.parseIso(day), 1)) };
      paintLanes();
    }).catch(function () {
      return load();
    });
  }

  function commitItems(patches, asUndo) {
    return HorlogiumPlan.commit(itemSession, patches, asUndo).then(function (next) {
      itemSession = next;
      paintLanes();
      return next;
    });
  }

  function load() {
    var q = queryString();
    var url = HorlogiumLoad.api("/api/today" + (q ? "?" + q : ""));
    statusEl.classList.remove("is-error");
    return HorlogiumLoad.read(url, "json").then(function (result) {
      if (result.state === "fallback") return loadSample();
      if (result.state === "error") throw new Error(result.message || "The list could not be loaded.");
      var body = JSON.parse(result.text);
      if (!body || typeof body !== "object" || !Array.isArray(body.rows)) {
        throw new Error("The list could not be loaded.");
      }
      body.sample = false;
      samplePlan = null;
      view = body;
      showSample(false);
      render(body);
    }).catch(function (err) {
      view = null;
      listEl.replaceChildren();
      showSample(false);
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
    listEl.hidden = false;
    var lanes = document.getElementById("lanes");
    if (lanes) lanes.hidden = true;
    listEl.replaceChildren();
    rows.forEach(function (row) {
      listEl.appendChild(renderRow(row));
    });
  }

  function yearHref(plan) {
    if (window.HorlogiumPlan) return HorlogiumPlan.pageHref("year.html");
    var params = new URLSearchParams();
    if (plan) params.set("plan", plan);
    var layout = document.documentElement.getAttribute("data-layout");
    if (layout === "desktop" || layout === "mobile" || layout === "print") params.set("layout", layout);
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
    if (view.sample) {
      localDone[row.row_id + "@" + view.date] = !row.done;
      showSampleDay(parseIso(view.date));
      return;
    }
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
    HorlogiumLoad.read(HorlogiumLoad.api("/api/oplog"), "json", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    }).then(function (result) {
      if (!result || result.state !== "ok") {
        throw new Error((result && result.message) || "The check could not be saved.");
      }
      JSON.parse(result.text);
      return load();
    }).catch(function (err) {
      fail(err && err.message ? err.message : "The check could not be saved.");
      return load();
    }).then(function () {
      busy = false;
    });
  }

  function shift(which) {
    if (window.HorlogiumHome && window.HorlogiumPlan) {
      var step = which === "next" ? 1 : -1;
      var nextDay = HorlogiumPlan.addDays(HorlogiumPlan.selectedDate(), step);
      history.replaceState(null, "", HorlogiumPlan.pageHref("today.html", HorlogiumPlan.iso(nextDay)));
      HorlogiumHome.mountDay();
      return;
    }
    if (!view || !view[which]) return;
    if (window.HorlogiumPlan) {
      history.replaceState(null, "", HorlogiumPlan.pageHref("today.html", view[which]));
    } else {
      var params = new URLSearchParams(location.search);
      params.delete("mode");
      params.delete("profile");
      params.set("date", view[which]);
      if (view.plan) params.set("plan", view.plan);
      history.replaceState(null, "", "?" + params.toString());
    }
    if (window.HorlogiumPlan) loadItems();
    else load();
  }

  prevButton.addEventListener("click", function () { shift("previous"); });
  nextButton.addEventListener("click", function () { shift("next"); });
  var profileButton = document.getElementById("profile-toggle") || modeButton;
  function afterProfile() {
    if (view) yearLink.href = yearHref(view.plan);
    if (itemSession) paintLanes();
  }
  if (profileButton && profileButton.tagName === "SELECT") {
    profileButton.addEventListener("change", function () {
      if (window.HorlogiumLoad) HorlogiumLoad.setProfile(profileButton.value);
      afterProfile();
    });
  } else if (profileButton) {
    profileButton.addEventListener("click", function () {
      if (window.HorlogiumLoad) HorlogiumLoad.toggleProfile();
      afterProfile();
    });
  }

  if (window.HorlogiumLoad) {
    HorlogiumLoad.watchLayout(function () {
      if (itemSession) paintLanes();
    });
    HorlogiumLoad.syncProfileButton();
  }

  if (window.HorlogiumEdit && window.HorlogiumPlan) {
    HorlogiumEdit.watch(document.querySelector("main"), {
      item: function (id) {
        var items = (itemSession && (itemSession.allItems || itemSession.items)) || [];
        for (var i = 0; i < items.length; i += 1) if (String(items[i].id) === String(id)) return items[i];
        return null;
      },
      itemsOn: function (date) {
        var items = (itemSession && (itemSession.allItems || itemSession.items)) || [];
        return items.filter(function (item) { return item.start <= date && item.end >= date; });
      },
      items: function () {
        return (itemSession && (itemSession.allItems || itemSession.items)) || [];
      },
      commit: commitItems,
      undoPatches: function () {
        if (!itemSession || !itemSession.undo) return null;
        return itemSession.undo.map(function (patch) {
          return { id: patch.id, fields: patch.fields, before: {} };
        });
      }
    });
  }

  var pagePrev = document.getElementById("page-prev");
  var pageNext = document.getElementById("page-next");
  if (pagePrev) pagePrev.addEventListener("click", function () { lanePage -= 1; if (itemSession) paintLanes(); });
  if (pageNext) pageNext.addEventListener("click", function () { lanePage += 1; if (itemSession) paintLanes(); });

  if (window.HorlogiumHome) HorlogiumHome.mountDay();
  else if (window.HorlogiumPlan) loadItems();
  else load();
})();
