/* Year plan review. Writes go through PATCH /api/plan/items.
   Free hours are GET /api/plan/free-hours, pending on Peon #3.
   After intake, open review.html?plan=<intake id>. */
(function () {
  "use strict";

  var items = [];
  var freeHours = 28;
  var focus = "";
  var dragId = null;

  function planId() {
    return HorlogiumPlan.planId();
  }

  function showSample(on) {
    var el = document.getElementById("sample");
    if (!el) return;
    el.hidden = !on;
    if (on) el.textContent = HorlogiumLoad.UNSAVED_LABEL;
  }

  function focusWeek() {
    if (!focus) return items;
    var end = addDays(focus, 6);
    return items.filter(function (item) {
      return item.start && item.end && item.start <= end && item.end >= focus;
    });
  }

  function paintFree() {
    document.getElementById("free-line").textContent = HorlogiumHome.freeHoursTotal(focusWeek(), freeHours);
  }

  function save(item, fields) {
    var body = {};
    Object.keys(fields).forEach(function (key) { body[key] = fields[key]; });
    body.base_version = item.version || 1;
    return HorlogiumLoad.patchItem(item.id, body).then(function (result) {
      if (!result || result.status < 200 || result.status >= 300) {
        Object.keys(fields).forEach(function (key) { item[key] = fields[key]; });
        showSample(true);
      } else {
        try {
          var parsed = JSON.parse(result.text || "{}");
          if (parsed.item && parsed.item.version) item.version = parsed.item.version;
        } catch (err) { /* keep the local version */ }
        Object.keys(fields).forEach(function (key) { item[key] = fields[key]; });
      }
      paint();
    });
  }

  function move(item, direction) {
    var index = items.indexOf(item);
    var next = index + direction;
    if (next < 0 || next >= items.length) return;
    var other = items[next];
    var rank = item.rank;
    var otherRank = other.rank;
    items[index] = other;
    items[next] = item;
    save(item, { rank: otherRank });
    save(other, { rank: rank });
  }

  function row(item) {
    var li = document.createElement("li");
    li.className = "review-row";
    li.dataset.id = String(item.id);
    var grip = document.createElement("button");
    grip.type = "button";
    grip.className = "grip";
    grip.textContent = "≡";
    grip.setAttribute("aria-label", "Drag " + (item.title || "task"));
    grip.addEventListener("pointerdown", function (event) {
      dragId = String(item.id);
      grip.setPointerCapture(event.pointerId);
    });
    li.appendChild(grip);
    var title = document.createElement("span");
    title.className = "review-title";
    title.textContent = item.title || "Untitled";
    var mark = HorlogiumHome.provenanceMarker(item);
    if (mark) {
      var chip = document.createElement("span");
      chip.className = "provenance";
      chip.textContent = mark.label;
      chip.title = mark.title;
      title.appendChild(chip);
    }
    if (HorlogiumHome.isBlocked(item, items)) {
      var blocked = document.createElement("span");
      blocked.className = "blocked";
      blocked.textContent = "Blocked";
      title.appendChild(blocked);
    }
    var waiting = HorlogiumHome.waitingOn(item);
    if (waiting) {
      var line = document.createElement("span");
      line.className = "waiting";
      line.textContent = waiting;
      title.appendChild(line);
    }
    li.appendChild(title);
    li.appendChild(icon("Up", function () { move(item, -1); }));
    li.appendChild(icon("Down", function () { move(item, 1); }));
    var hours = document.createElement("input");
    hours.type = "number";
    hours.min = "0";
    hours.step = "0.5";
    hours.className = "estimate";
    hours.setAttribute("aria-label", "Estimate hours for " + (item.title || "task"));
    hours.value = item.hours == null ? "" : String(item.hours);
    hours.addEventListener("change", function () {
      save(item, { hours: Number(hours.value) });
    });
    var hoursLabel = document.createElement("label");
    hoursLabel.className = "field";
    hoursLabel.appendChild(document.createTextNode("Estimate (h)"));
    hoursLabel.appendChild(hours);
    li.appendChild(hoursLabel);
    var load = document.createElement("input");
    load.type = "number";
    load.min = "0";
    load.step = "0.5";
    load.className = "workload";
    load.value = item.h_per_week == null ? "" : String(item.h_per_week);
    var unit = document.createElement("select");
    unit.className = "workload-unit";
    unit.setAttribute("aria-label", "Workload unit for " + (item.title || "task"));
    ["week", "day"].forEach(function (name) {
      var option = document.createElement("option");
      option.value = name;
      option.textContent = name === "week" ? "per week" : "per day";
      if ((item.workload_unit || "week") === name) option.selected = true;
      unit.appendChild(option);
    });
    var loadName = document.createElement("span");
    function loadCaption() {
      loadName.textContent = unit.value === "day" ? "Hours per day" : "Hours per week";
      load.setAttribute("aria-label", loadName.textContent + " for " + (item.title || "task"));
    }
    loadCaption();
    function commitLoad() {
      loadCaption();
      save(item, { h_per_week: Number(load.value), workload_unit: unit.value });
    }
    load.addEventListener("change", commitLoad);
    unit.addEventListener("change", commitLoad);
    var loadLabel = document.createElement("label");
    loadLabel.className = "field";
    loadLabel.appendChild(loadName);
    loadLabel.appendChild(load);
    loadLabel.appendChild(unit);
    li.appendChild(loadLabel);
    if (HorlogiumHome.isPlanning(item)) {
      li.appendChild(icon("Done", function () {
        save(item, { done: true }).then(function () {
          HorlogiumHome.askDecision(item, items);
        });
      }));
    }
    li.addEventListener("pointerup", function () {
      if (!dragId || dragId === String(item.id)) {
        dragId = null;
        return;
      }
      var from = null;
      for (var i = 0; i < items.length; i += 1) if (String(items[i].id) === dragId) from = items[i];
      dragId = null;
      if (!from) return;
      var rank = from.rank;
      save(from, { rank: item.rank });
      save(item, { rank: rank });
    });
    return li;
  }

  function icon(label, onClick) {
    var node = document.createElement("button");
    node.type = "button";
    node.className = "nudge";
    node.textContent = label;
    node.addEventListener("click", onClick);
    return node;
  }

  function paint() {
    items.sort(function (a, b) { return HorlogiumPlan.compareItems(a, b); });
    var list = document.getElementById("review-list");
    list.replaceChildren();
    var ul = document.createElement("ul");
    items.forEach(function (item) { ul.appendChild(row(item)); });
    list.appendChild(ul);
    paintFree();
    var focusItems = [];
    items.forEach(function (item) {
      if (item.start && item.start >= focus && item.start <= addDays(focus, 92)) focusItems.push(item);
    });
    var next = document.getElementById("next-months");
    next.replaceChildren();
    var heading = document.createElement("h2");
    heading.textContent = "Next 3 months";
    next.appendChild(heading);
    var months = document.createElement("ul");
    focusItems.sort(function (a, b) {
      if (a.start < b.start) return -1;
      if (a.start > b.start) return 1;
      return String(a.title || "").localeCompare(String(b.title || ""));
    });
    focusItems.forEach(function (item) {
      var li = document.createElement("li");
      li.textContent = (item.start || "") + " " + (item.title || "Untitled");
      months.appendChild(li);
    });
    if (!focusItems.length) {
      var empty = document.createElement("p");
      empty.textContent = "Nothing begins in the next 3 months.";
      next.appendChild(empty);
    }
    next.appendChild(months);
    document.getElementById("when").textContent = "WEEKLY FREE HOURS";
    var day = HorlogiumPlan.iso(HorlogiumPlan.selectedDate());
    document.getElementById("day-link").href = HorlogiumPlan.pageHref("today.html", day);
    document.getElementById("week-link").href = HorlogiumPlan.pageHref("week.html", day);
    document.getElementById("year-link").href = HorlogiumPlan.pageHref("year.html", day);
    var grimoireLink = document.getElementById("grimoire-link");
    if (grimoireLink) grimoireLink.href = HorlogiumPlan.pageHref("grimoire.html", day);
  }

  function addDays(iso, count) {
    var date = HorlogiumPlan.parseIso(iso);
    return HorlogiumPlan.iso(HorlogiumPlan.addDays(date, count));
  }

  function load() {
    focus = HorlogiumPlan.iso(HorlogiumPlan.selectedDate());
    var from = addDays(focus, -30);
    var to = addDays(focus, 400);
    HorlogiumLoad.getFreeHours(planId()).then(function (result) {
      freeHours = result.hours;
      if (result.sample) showSample(true);
      paintFree();
    });
    HorlogiumPlan.loadRange(planId(), from, to).then(function (session) {
      items = (session.allItems || session.items || []).slice();
      if (session.sample) showSample(true);
      document.getElementById("status").textContent = items.length + " tasks";
      paint();
      if (new URLSearchParams(location.search).get("decide") === "1") {
        var planning = null;
        for (var i = 0; i < items.length; i += 1) {
          if (HorlogiumHome.isPlanning(items[i])) { planning = items[i]; break; }
        }
        if (!planning) {
          planning = { id: 8, task_id: 8, type: "planning", title: "Planner schema", version: 1, intake_id: planId(), category: "code", depends_on: [3] };
        }
        HorlogiumHome.askDecision(planning, items);
      }
    }).catch(function (err) {
      document.getElementById("status").textContent = err && err.message ? err.message : "The plan could not be loaded.";
    });
    HorlogiumLoad.getAgentChanges().then(function (result) {
      var root = document.getElementById("agent-changes");
      var changes = [];
      (result.actions || []).forEach(function (row) {
        var labeled = HorlogiumHome.actionLabel(row);
        if (labeled) changes.push(labeled);
      });
      if (!changes.length) return;
      root.hidden = false;
      var heading = document.createElement("h2");
      heading.textContent = "Changes by agent";
      root.appendChild(heading);
      var ul = document.createElement("ul");
      changes.forEach(function (change) {
        var li = document.createElement("li");
        li.textContent = change.title + (change.summary ? " — " + change.summary : "");
        var undo = document.createElement("button");
        undo.type = "button";
        undo.textContent = "Undo";
        undo.addEventListener("click", function () {
          HorlogiumLoad.postUndo(change.id).then(function (reply) {
            var status = reply ? reply.status : 0;
            if (status === 409) {
              var note = li.querySelector(".undo-note");
              if (!note) {
                note = document.createElement("span");
                note.className = "undo-note quiet";
                li.appendChild(note);
              }
              note.textContent = "Changed elsewhere.";
              return;
            }
            if (status >= 200 && status < 300) li.remove();
          });
        });
        li.appendChild(undo);
        ul.appendChild(li);
      });
      root.appendChild(ul);
    });
  }

  var profileButton = document.getElementById("profile-toggle");
  if (profileButton && profileButton.tagName === "SELECT") {
    profileButton.addEventListener("change", function () {
      HorlogiumLoad.setProfile(profileButton.value);
    });
  } else if (profileButton) {
    profileButton.addEventListener("click", function () {
      HorlogiumLoad.toggleProfile();
    });
  }
  HorlogiumLoad.watchLayout();
  HorlogiumLoad.syncProfileButton();
  load();
})();
