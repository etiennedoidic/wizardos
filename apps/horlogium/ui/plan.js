/* Date math, item order, and the fixture fallback.
   weekBounds, moveSpan, moveToWeek, itemSortKey, and dayConflicts copy
   core.plan_items. Keep them in step. The page writes only through
   HorlogiumLoad.patchItem, then reloads. A missing API keeps edits in
   memory and HorlogiumLoad.UNSAVED_LABEL says they are not saved. */
(function (global) {
  "use strict";

  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
  var CATEGORY_RANK = {
    shop: 1,
    code: 2,
    garden: 3,
    body: 4,
    kin: 5,
    study: 6,
    money: 7,
    house: 8
  };
  var UNKNOWN_RANK = 100;
  var WEEK_CAPACITY_HOURS = 24;
  var DAY_CAPACITY_HOURS = WEEK_CAPACITY_HOURS / 7;
  var TSV_COLUMNS = [
    "id", "title", "category", "type", "start", "end",
    "h_per_week", "est_source", "goal", "depends_on", "cost", "source_note"
  ];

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

  function daysBetween(a, b) {
    var utc = function (date) {
      return Date.UTC(date.getFullYear(), date.getMonth(), date.getDate());
    };
    return Math.round((utc(b) - utc(a)) / 86400000);
  }

  function weekdayMon(date) {
    return (date.getDay() + 6) % 7;
  }

  function weekBounds(date) {
    var monday = addDays(date, -weekdayMon(date));
    return { start: monday, end: addDays(monday, 6) };
  }

  function moveSpan(start, end, newStart) {
    if (!start || !end || !newStart || end < start) return null;
    return { start: newStart, end: addDays(newStart, daysBetween(start, end)) };
  }

  function moveToWeek(start, end, weekMonday) {
    if (!weekMonday || weekdayMon(weekMonday) !== 0) return null;
    return moveSpan(start, end, addDays(weekMonday, weekdayMon(start)));
  }

  function formatDay(date) {
    return MONTHS[date.getMonth()] + " " + date.getDate() + " " + date.getFullYear();
  }

  function formatSpan(start, end) {
    return formatDay(start) + " → " + formatDay(end);
  }

  function formatMonthLabel(date) {
    return MONTHS[date.getMonth()] + " " + date.getFullYear();
  }

  function formatWhen(date) {
    return WEEKDAYS[weekdayMon(date)] + " " + formatDay(date);
  }

  function categoryRank(name) {
    var key = String(name || "").trim().toLowerCase();
    if (!key) return UNKNOWN_RANK;
    return Object.prototype.hasOwnProperty.call(CATEGORY_RANK, key) ? CATEGORY_RANK[key] : UNKNOWN_RANK;
  }

  function laneName(item) {
    var rank = Number(item.category_rank);
    if (!isFinite(rank)) rank = categoryRank(item.category);
    var raw = String(item.category || "").trim();
    var label = raw ? raw.charAt(0).toUpperCase() + raw.slice(1) : "Other";
    return rank + " " + label;
  }

  function itemSortKey(item) {
    return [
      Number(item.rank) || 0,
      Number(item.goal_rank) || 0,
      Number(item.category_rank) || 0,
      String(item.title || "").toLowerCase(),
      String(item.id || "")
    ];
  }

  function compareItems(a, b) {
    var left = itemSortKey(a);
    var right = itemSortKey(b);
    for (var i = 0; i < left.length; i += 1) {
      if (left[i] < right[i]) return -1;
      if (left[i] > right[i]) return 1;
    }
    return 0;
  }

  function formatAmount(value) {
    var text = Number(value).toFixed(6).replace(/0+$/, "").replace(/\.$/, "");
    if (text === "" || text === "-0") return "0";
    return text;
  }

  function numberOrNull(value) {
    if (value == null || value === "" || typeof value === "boolean") return null;
    var number = Number(value);
    return isFinite(number) ? number : null;
  }

  function dayDemand(item, day) {
    if (item.done === true) return 0;
    var start = parseIso(item.start);
    var end = parseIso(item.end);
    if (!start || !end || day < start || day > end) return 0;
    if (start.getTime() === end.getTime()) {
      if (item.hours != null && item.hours !== "") return Number(item.hours);
      if (item.h_per_week != null && item.h_per_week !== "") return Number(item.h_per_week);
      return 0;
    }
    if (item.h_per_week != null && item.h_per_week !== "") return Number(item.h_per_week) / 7;
    if (item.hours == null || item.hours === "") return 0;
    var span = daysBetween(start, end) + 1;
    return span < 1 ? 0 : Number(item.hours) / span;
  }

  function dayConflicts(items, start, end, dayCapacity) {
    var capacity = dayCapacity == null ? DAY_CAPACITY_HOURS : dayCapacity;
    var found = [];
    var day = start;
    while (day <= end) {
      var covering = items.filter(function (item) {
        var itemStart = parseIso(item.start);
        var itemEnd = parseIso(item.end);
        return itemStart && itemEnd && itemStart <= day && day <= itemEnd;
      }).sort(compareItems);
      var running = 0;
      var total = 0;
      var flagged = null;
      covering.forEach(function (item) {
        var load = dayDemand(item, day);
        if (flagged == null && load > 0 && running <= capacity && running + load > capacity) flagged = item;
        running += load;
        total += load;
      });
      if (total > capacity && flagged) {
        var title = flagged.title || "Untitled";
        found.push({
          date: iso(day),
          hours: Math.round(total * 1000000) / 1000000,
          capacity_hours: Math.round(capacity * 1000000) / 1000000,
          flagged_id: flagged.id,
          note: "Over full: " + formatAmount(total) + " h on a " + formatAmount(capacity) + " h day. Flagged: " + title + "."
        });
      }
      day = addDays(day, 1);
      if (daysBetween(start, day) > 800) break;
    }
    return found;
  }

  function eachIso(from, to) {
    var days = [];
    var cursor = parseIso(from);
    var last = parseIso(to);
    if (!cursor || !last) return days;
    while (cursor <= last) {
      days.push(iso(cursor));
      cursor = addDays(cursor, 1);
      if (days.length > 800) break;
    }
    return days;
  }

  function overlaps(item, from, to) {
    return item.start <= to && item.end >= from;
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

  function isWaiting(row) {
    if (row.waiting === true || row.wait === true) return true;
    if (typeof row.wait === "string" && /^(true|1|yes)$/i.test(row.wait.trim())) return true;
    if (String(row.kind || "").trim().toLowerCase() === "wait") return true;
    return String(row.type || "").trim().toLowerCase() === "wait";
  }

  function buildItems(rows) {
    var items = [];
    var seen = {};
    rows.forEach(function (row) {
      if (!row || typeof row !== "object") return;
      if (String(row.type || "").trim().toLowerCase() === "habit-reserved") return;
      var start = String(row.start || "");
      var end = String(row.end || start);
      if (!parseIso(start) || !parseIso(end) || end < start) return;
      var category = String(row.category || "").trim();
      var catRank = numberOrNull(row.category_rank);
      if (catRank == null) catRank = categoryRank(category);
      var goal = numberOrNull(row.goal_rank);
      if (goal == null) goal = catRank;
      var rank = numberOrNull(row.rank);
      if (rank == null) rank = 0;
      var task = row.task_id != null && row.task_id !== "" ? String(row.task_id) : (row.id != null ? String(row.id) : "");
      var itemId = row.item_id || row.server_id || (task ? task + "@" + start : "");
      if (!itemId || seen[itemId]) return;
      seen[itemId] = true;
      items.push({
        id: itemId,
        title: String(row.title || "").trim() || "Untitled",
        category: category,
        category_rank: catRank,
        goal: String(row.goal || "").trim(),
        goal_rank: goal,
        type: String(row.type || "").trim(),
        start: start,
        end: end,
        hours: numberOrNull(row.hours),
        h_per_week: numberOrNull(row.h_per_week),
        done: row.done === true,
        rank: rank,
        waiting: isWaiting(row),
        recurring: String(row.type || "").trim().toLowerCase() === "recurring",
        depends_on: row.depends_on == null ? "" : String(row.depends_on).trim()
      });
    });
    return items;
  }

  function itemsFromTexts(jsonText, tsvText) {
    var jsonRows = [];
    if (jsonText) {
      var data = JSON.parse(jsonText);
      jsonRows = Array.isArray(data) ? data : ((data && data.rows) || []);
    }
    if (!tsvText) return buildItems(jsonRows);
    var extra = {};
    jsonRows.forEach(function (row) {
      if (!row || typeof row !== "object") return;
      var id = row.task_id != null && row.task_id !== "" ? String(row.task_id) : (row.id != null ? String(row.id) : "");
      extra[id + "@" + (row.start || "")] = row;
    });
    var merged = parseTsv(tsvText).map(function (row) {
      var hit = extra[String(row.id) + "@" + (row.start || "")];
      var copy = {
        id: row.id,
        title: row.title,
        category: row.category,
        type: row.type,
        start: row.start,
        end: row.end,
        h_per_week: row.h_per_week,
        goal: row.goal,
        depends_on: row.depends_on
      };
      if (hit) {
        if (hit.hours != null) copy.hours = hit.hours;
        if (hit.wait != null) copy.wait = hit.wait;
        if (hit.kind) copy.kind = hit.kind;
        if (hit.goal_rank != null) copy.goal_rank = hit.goal_rank;
        if (hit.category_rank != null) copy.category_rank = hit.category_rank;
        if (hit.done != null) copy.done = hit.done;
      }
      return copy;
    });
    return buildItems(merged);
  }

  function filterRange(items, from, to) {
    return items.filter(function (item) { return overlaps(item, from, to); })
      .sort(function (a, b) {
        if (a.start < b.start) return -1;
        if (a.start > b.start) return 1;
        return compareItems(a, b);
      });
  }

  function sliceSession(all, plan, from, to, sample) {
    var items = filterRange(all, from, to);
    return {
      plan: plan,
      from: from,
      to: to,
      sample: sample,
      items: items,
      allItems: sample ? all : null,
      conflicts: dayConflicts(items, parseIso(from), parseIso(to)),
      undo: null
    };
  }

  function loadRange(plan, from, to) {
    return global.HorlogiumLoad.getItems(from, to, plan).then(function (result) {
      if (result && result.state === "ok") {
        return {
          plan: plan,
          from: from,
          to: to,
          sample: false,
          items: result.body.items,
          allItems: null,
          conflicts: result.body.conflicts || [],
          undo: null
        };
      }
      return global.HorlogiumLoad.loadFixture().then(function (fix) {
        return sliceSession(itemsFromTexts(fix.jsonText, fix.tsvText), plan, from, to, true);
      });
    });
  }

  function applyMemory(items, patches) {
    patches.forEach(function (patch) {
      for (var i = 0; i < items.length; i += 1) {
        if (items[i].id !== patch.id) continue;
        var next = {};
        Object.keys(items[i]).forEach(function (key) { next[key] = items[i][key]; });
        Object.keys(patch.fields).forEach(function (key) { next[key] = patch.fields[key]; });
        items[i] = next;
      }
    });
  }

  function commit(session, patches, asUndo) {
    var inverse = patches.map(function (patch) {
      return { id: patch.id, fields: patch.before || {} };
    });
    if (session.sample) {
      var store = session.allItems || session.items;
      applyMemory(store, patches);
      if (session.allItems) session.items = filterRange(session.allItems, session.from, session.to);
      session.conflicts = dayConflicts(session.items, parseIso(session.from), parseIso(session.to));
      session.undo = asUndo ? null : inverse;
      return Promise.resolve(session);
    }
    var chain = Promise.resolve();
    patches.forEach(function (patch) {
      chain = chain.then(function () {
        return global.HorlogiumLoad.patchItem(patch.id, patch.fields, session.plan).then(function (result) {
          if (!result || result.state !== "ok") {
            throw new Error((result && result.message) || "The change was not saved.");
          }
        });
      });
    });
    return chain.then(function () {
      return global.HorlogiumLoad.getItems(session.from, session.to, session.plan);
    }).then(function (result) {
      if (!result || result.state !== "ok") throw new Error("The plan could not be reloaded.");
      return {
        plan: session.plan,
        from: session.from,
        to: session.to,
        sample: false,
        items: result.body.items,
        allItems: null,
        conflicts: result.body.conflicts || [],
        undo: asUndo ? null : inverse
      };
    });
  }

  function stepCount(item) {
    var raw = String(item.depends_on || "").trim();
    if (!raw) return 0;
    return raw.split(",").filter(function (part) { return part.trim() !== ""; }).length;
  }

  function itemMeta(item) {
    var start = parseIso(item.start);
    var end = parseIso(item.end) || start;
    var days = start && end ? daysBetween(start, end) + 1 : 0;
    var month = start ? MONTHS[start.getMonth()] : "";
    var steps = stepCount(item);
    return "est " + days + "d · " + month + " · " + steps + (steps === 1 ? " step" : " steps");
  }

  function pageHref(file, date) {
    var params = new URLSearchParams(global.location.search);
    var next = new URLSearchParams();
    if (params.get("plan")) next.set("plan", params.get("plan"));
    var mode = params.get("mode");
    if (mode) next.set("mode", mode);
    var day = date || params.get("date");
    if (day) next.set("date", day);
    var query = next.toString();
    return file + (query ? "?" + query : "");
  }

  function planId() {
    return new URLSearchParams(global.location.search).get("plan") || "kit-2026";
  }

  function selectedDate() {
    var parsed = parseIso(new URLSearchParams(global.location.search).get("date"));
    if (parsed) return parsed;
    var today = new Date();
    return new Date(today.getFullYear(), today.getMonth(), today.getDate());
  }

  global.HorlogiumPlan = {
    MONTHS: MONTHS,
    WEEK_CAPACITY_HOURS: WEEK_CAPACITY_HOURS,
    DAY_CAPACITY_HOURS: DAY_CAPACITY_HOURS,
    TSV_COLUMNS: TSV_COLUMNS,
    parseIso: parseIso,
    iso: iso,
    addDays: addDays,
    daysBetween: daysBetween,
    weekBounds: weekBounds,
    moveSpan: moveSpan,
    moveToWeek: moveToWeek,
    formatDay: formatDay,
    formatSpan: formatSpan,
    formatMonthLabel: formatMonthLabel,
    formatWhen: formatWhen,
    categoryRank: categoryRank,
    laneName: laneName,
    itemSortKey: itemSortKey,
    compareItems: compareItems,
    dayConflicts: dayConflicts,
    eachIso: eachIso,
    itemsFromTexts: itemsFromTexts,
    loadRange: loadRange,
    commit: commit,
    itemMeta: itemMeta,
    stepCount: stepCount,
    pageHref: pageHref,
    planId: planId,
    selectedDate: selectedDate
  };
})(window);
