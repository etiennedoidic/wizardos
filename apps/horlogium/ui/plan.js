/* Date math, item order, and the fixture fallback.
   normalizeItem, planningRuns, scrollCount, shiftRun, patchPayload, and
   interpretPatch copy core.plan_view. Keep them in step. The page writes
   only through HorlogiumLoad.patchItem, then reloads. A missing API keeps
   edits in memory and HorlogiumLoad.UNSAVED_LABEL says they are not saved.
   At 303d398 each planning day is its own item, and scrollCount is
   refs.length. Notes are not parsed. At 7e3a9e4 category_rank and
   goal_rank are integers and depends_on is a list of task ids.
   Ordering is the user's rank, then category rank, then goal rank.
   predecessorLabels names those tasks when they are loaded.
   A predecessor outside the loaded range is GET /api/plan/items?task_id=
   (cached). rememberLookup copies core.plan_view.label_from_lookup:
   the items must really have that task_id, or the label is "task <id>".
   exportPlanId is the id POST /api/plan/generate returns. */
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
      Number(item.category_rank) || 0,
      Number(item.goal_rank) || 0,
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

  function intOrNull(value) {
    if (typeof value === "boolean" || value == null || value === "") return null;
    if (typeof value === "number" && isFinite(value) && Math.floor(value) === value) return value;
    if (typeof value === "string" && /^-?\d+$/.test(value.trim())) return parseInt(value.trim(), 10);
    return null;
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

  function buildItems(rows, intakeId) {
    var items = [];
    var seen = {};
    (rows || []).forEach(function (row) {
      var item = normalizeItem(row, intakeId || "kit-2026");
      if (!item || seen[String(item.id)]) return;
      seen[String(item.id)] = true;
      items.push(item);
    });
    return items;
  }

  function itemsFromTexts(jsonText, tsvText, intakeId) {
    var jsonRows = [];
    if (jsonText) {
      var data = JSON.parse(jsonText);
      jsonRows = Array.isArray(data) ? data : ((data && data.rows) || []);
    }
    if (!tsvText) return buildItems(jsonRows, intakeId);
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
        if (hit.depends_on != null && hit.depends_on !== "") copy.depends_on = hit.depends_on;
        if (hit.refs != null) copy.refs = hit.refs;
      }
      return copy;
    });
    return buildItems(merged, intakeId);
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

  function sessionFromItems(plan, from, to, items, sample, all) {
    var shown = filterRange(items, from, to);
    return {
      plan: plan,
      from: from,
      to: to,
      sample: sample,
      items: shown,
      allItems: sample ? (all || items) : null,
      conflicts: dayConflicts(shown, parseIso(from), parseIso(to)),
      notices: {},
      announce: "",
      undo: null
    };
  }

  function loadRange(plan, from, to) {
    return global.HorlogiumLoad.getItems(from, to, plan).then(function (result) {
      if (result && result.state === "error") {
        throw new Error(result.message || "The plan could not be loaded.");
      }
      if (result && result.state === "ok") {
        var live = [];
        result.body.items.forEach(function (row) {
          var item = normalizeItem(row, plan);
          if (item) live.push(item);
        });
        return resolvePredecessors(live).then(function () {
          return sessionFromItems(plan, from, to, live, false, null);
        });
      }
      return global.HorlogiumLoad.loadFixture().then(function (fix) {
        return global.HorlogiumLoad.loadItemFixture().then(function (extra) {
          var mapped = itemsFromTexts(fix.jsonText, fix.tsvText, plan);
          (extra || []).forEach(function (row) {
            var item = normalizeItem(row, plan);
            if (item) mapped.push(item);
          });
          return resolvePredecessors(mapped).then(function () {
            return sessionFromItems(plan, from, to, mapped, true, mapped);
          });
        });
      });
    });
  }

  function findItem(session, id) {
    var pool = (session && (session.allItems || session.items)) || [];
    for (var i = 0; i < pool.length; i += 1) {
      if (String(pool[i].id) === String(id)) return pool[i];
    }
    return null;
  }

  function applyServerItem(session, item) {
    if (!item) return;
    var pools = [session.items];
    if (session.allItems) pools.push(session.allItems);
    pools.forEach(function (pool) {
      for (var i = 0; i < pool.length; i += 1) {
        if (String(pool[i].id) !== String(item.id)) continue;
        var next = normalizeItem(item, session.plan) || item;
        Object.keys(pool[i]).forEach(function (key) {
          if (!Object.prototype.hasOwnProperty.call(next, key)) next[key] = pool[i][key];
        });
        pool[i] = next;
      }
    });
  }

  function applyMemory(items, patches) {
    patches.forEach(function (patch) {
      for (var i = 0; i < items.length; i += 1) {
        if (String(items[i].id) !== String(patch.id)) continue;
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
      session.notices = {};
      session.announce = "";
      return Promise.resolve(session);
    }
    var notices = {};
    var stale = false;
    var plain = false;
    var announced = [];
    var chain = Promise.resolve();
    patches.forEach(function (patch) {
      chain = chain.then(function () {
        if (stale) return;
        var current = findItem(session, patch.id);
        var body = patchPayload(current || { version: 1 }, patch.fields);
        return global.HorlogiumLoad.patchItem(patch.id, body).then(function (raw) {
          var read = interpretPatch(raw.status, raw.contentType, raw.text);
          if (read.kind === "stale") {
            stale = true;
            return;
          }
          if (read.kind === "plain" || read.kind === "error") {
            plain = true;
            notices[String(patch.id)] = read.message;
            announced.push(read.message);
            return;
          }
          if (read.item) applyServerItem(session, read.item);
          if (read.conflicts && read.conflicts.length) {
            notices[String(patch.id)] = read.conflicts.join(" ");
            announced.push(read.conflicts.join(" "));
          }
        });
      });
    });
    return chain.then(function () {
      return global.HorlogiumLoad.getItems(session.from, session.to, session.plan).then(function (result) {
        var next;
        if (result && result.state === "ok") {
          var live = [];
          result.body.items.forEach(function (row) {
            var item = normalizeItem(row, session.plan);
            if (item) live.push(item);
          });
          next = sessionFromItems(session.plan, session.from, session.to, live, false, null);
        } else if (stale) {
          throw new Error("Changed elsewhere, reloaded.");
        } else {
          next = session;
        }
        if (stale) {
          next.notices = {};
          next.announce = "Changed elsewhere, reloaded.";
          next.undo = null;
          stampNotices(next, {});
          return next;
        }
        next.notices = notices;
        next.announce = announced.join(" ");
        next.undo = asUndo || plain ? null : inverse;
        stampNotices(next, notices);
        return next;
      });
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
    var text = "est " + days + "d · " + month;
    if (steps) text += " · " + steps + (steps === 1 ? " step" : " steps");
    return text;
  }

  function pageHref(file, date) {
    var params = new URLSearchParams(global.location.search);
    var next = new URLSearchParams();
    if (params.get("plan")) next.set("plan", params.get("plan"));
    var layout = document.documentElement.getAttribute("data-layout");
    if (layout !== "desktop" && layout !== "mobile" && layout !== "print") layout = params.get("layout");
    if (layout === "desktop" || layout === "mobile" || layout === "print") next.set("layout", layout);
    var day = date || params.get("date");
    if (day) next.set("date", day);
    var query = next.toString();
    return file + (query ? "?" + query : "");
  }

  function stampNotices(session, notices) {
    (session.items || []).forEach(function (item) {
      item.notice = notices[String(item.id)] || "";
    });
  }

  function normalizeItem(raw, intakeId) {
    if (!raw || typeof raw !== "object") return null;
    var kind = String(raw.type || "").trim().toLowerCase();
    if (kind === "habit-reserved") return null;
    var start = String(raw.start || "");
    var end = String(raw.end || start);
    if (!parseIso(start) || !parseIso(end) || end < start) return null;
    var taskId = intOrNull(raw.task_id);
    if (taskId == null && !Object.prototype.hasOwnProperty.call(raw, "version")) taskId = intOrNull(raw.id);
    var newShape = Object.prototype.hasOwnProperty.call(raw, "version") && Object.prototype.hasOwnProperty.call(raw, "intake_id");
    var itemId;
    if (newShape && raw.id != null && typeof raw.id !== "boolean") {
      itemId = typeof raw.id === "string" && /^\d+$/.test(raw.id) ? parseInt(raw.id, 10) : raw.id;
    } else {
      itemId = taskId != null ? String(taskId) + "@" + start : String(raw.id || "");
    }
    if (itemId === "" || itemId == null) return null;
    var waiting = isWaiting(raw);
    if (waiting && kind !== "wait" && kind !== "planning" && kind !== "plan") kind = "wait";
    var hours = numberOrNull(raw.hours);
    if (hours == null) hours = numberOrNull(raw.h_per_week);
    var rank = intOrNull(raw.rank);
    if (rank == null) rank = 0;
    var category = String(raw.category || "").trim();
    var catRank = intOrNull(raw.category_rank);
    if (catRank == null) catRank = categoryRank(category);
    var goal = intOrNull(raw.goal_rank);
    if (goal == null) goal = catRank;
    var notes = typeof raw.notes === "string" ? raw.notes : "";
    var source = raw.source_note == null ? null : String(raw.source_note);
    var version = intOrNull(raw.version);
    if (version == null) version = 1;
    return {
      id: itemId,
      version: version,
      intake_id: String(raw.intake_id || intakeId || "kit-2026"),
      task_id: taskId,
      title: String(raw.title || "").trim() || "Untitled",
      type: String(raw.type || (waiting ? "wait" : "work")).trim(),
      start: start,
      end: end,
      hours: hours,
      done: raw.done === true,
      rank: rank,
      notes: notes,
      wait: waiting,
      category: category,
      list: String(raw.list || raw.goal || "").trim(),
      source_note: source,
      by: String(raw.by || "human"),
      category_rank: catRank,
      goal_rank: goal,
      h_per_week: numberOrNull(raw.h_per_week),
      depends_on: dependsText(raw.depends_on),
      refs: Object.prototype.hasOwnProperty.call(raw, "refs") ? refIds(raw.refs) : null,
      notice: raw.notice || ""
    };
  }

  function refIds(value) {
    if (!value || typeof value.length !== "number" || typeof value === "string") return null;
    var found = [];
    for (var i = 0; i < value.length; i += 1) {
      if (value[i] == null || typeof value[i] === "boolean") continue;
      var text = String(value[i]).trim();
      if (text) found.push(text);
    }
    return found;
  }

  function scrollCount(item) {
    if (!item || !Object.prototype.hasOwnProperty.call(item, "refs")) return null;
    var refs = refIds(item.refs);
    if (!refs) return null;
    return refs.length;
  }

  function dependsText(value) {
    if (value == null || typeof value === "boolean") return "";
    if (typeof value.length === "number" && typeof value !== "string") {
      var parts = [];
      for (var i = 0; i < value.length; i += 1) {
        var part = dependsText(value[i]);
        if (part) parts.push(part);
      }
      return parts.join(", ");
    }
    if (typeof value === "number" && isFinite(value)) return String(value);
    if (typeof value === "string") return value.trim();
    return "";
  }

  /* Cached GET /api/plan/items?task_id= results. A settled entry is
     {title, end}. label_from_lookup in core.plan_view is the same rule. */
  var taskLookup = {};
  var taskLookupPending = {};

  function cachedPredecessor(id) {
    return taskLookup[String(id)] || null;
  }

  function rememberLookup(id, status, payload) {
    var ident = String(id);
    var fallback = { id: ident, title: "task " + ident, end: "" };
    var hit = fallback;
    if (typeof status === "number" && status >= 200 && status < 300) {
      var items = payload && Array.isArray(payload.items) ? payload.items : (Array.isArray(payload) ? payload : null);
      if (items) {
        var matched = [];
        for (var i = 0; i < items.length; i += 1) {
          var item = items[i];
          if (item && item.task_id != null && String(item.task_id) === ident) matched.push(item);
        }
        if (matched.length) {
          var title = String(matched[0].title || "").trim() || fallback.title;
          var end = "";
          for (var j = 0; j < matched.length; j += 1) {
            if (matched[j].end && (!end || String(matched[j].end) > end)) end = String(matched[j].end);
          }
          hit = { id: ident, title: title, end: end };
        }
      }
    }
    taskLookup[ident] = hit;
    return hit;
  }

  function resolvePredecessors(items) {
    var missing = [];
    var seen = {};
    (items || []).forEach(function (item) {
      predecessorLabels(item, items).forEach(function (row) {
        if (row.title !== row.id || taskLookup[row.id] || seen[row.id]) return;
        seen[row.id] = true;
        missing.push(row.id);
      });
    });
    if (!missing.length || !global.HorlogiumLoad || !global.HorlogiumLoad.getItemsByTask) {
      return Promise.resolve();
    }
    var waiting = [];
    var fresh = [];
    missing.forEach(function (id) {
      if (taskLookupPending[id]) waiting.push(taskLookupPending[id]);
      else fresh.push(id);
    });
    var job = fresh.length
      ? global.HorlogiumLoad.getItemsByTask(fresh.join(",")).then(function (result) {
        var status = result && result.state === "ok" ? 200 : 404;
        var payload = { items: result && result.items ? result.items : [] };
        fresh.forEach(function (id) {
          rememberLookup(id, status, payload);
          delete taskLookupPending[id];
        });
      }, function () {
        fresh.forEach(function (id) {
          rememberLookup(id, null, null);
          delete taskLookupPending[id];
        });
      })
      : Promise.resolve();
    fresh.forEach(function (id) { taskLookupPending[id] = job; });
    waiting.push(job);
    return Promise.all(waiting).then(function () { return undefined; });
  }

  function predecessorLabels(item, items) {
    var text = item ? dependsText(item.depends_on) : "";
    if (!text) return [];
    var catalog = items || [];
    var found = [];
    text.split(",").forEach(function (part) {
      var dep = part.trim();
      if (!dep) return;
      var matches = [];
      var legacy = [];
      for (var i = 0; i < catalog.length; i += 1) {
        var other = catalog[i];
        if (!other) continue;
        if (other.task_id != null && String(other.task_id) === dep) matches.push(other);
        else if (other.task_id == null && String(other.id) === dep) legacy.push(other);
      }
      if (!matches.length) matches = legacy;
      var title = dep;
      var end = "";
      if (matches.length) {
        title = String(matches[0].title || dep).trim() || dep;
        for (var j = 0; j < matches.length; j += 1) {
          if (matches[j].end && (!end || matches[j].end > end)) end = matches[j].end;
        }
      } else if (taskLookup[dep]) {
        title = taskLookup[dep].title || ("task " + dep);
        end = taskLookup[dep].end || "";
      }
      found.push({ id: dep, title: title, end: end });
    });
    return found;
  }

  function startsAfter(item, items) {
    var rows = predecessorLabels(item, items);
    if (!rows.length) return "";
    var titles = [];
    for (var i = 0; i < rows.length; i += 1) titles.push(rows[i].title);
    return "Starts after " + titles.join(", ");
  }

  function isPlanning(item) {
    var kind = String(item.type || "").trim().toLowerCase();
    return kind === "planning" || kind === "plan";
  }

  function runKey(item) {
    var intake = String(item.intake_id || "");
    if (item.task_id == null) return intake + "\n" + String(item.id);
    return intake + "\n" + String(item.task_id);
  }

  function covers(list, isoDay) {
    for (var i = 0; i < list.length; i += 1) {
      if (String(list[i].start) <= isoDay && isoDay <= String(list[i].end)) return true;
    }
    return false;
  }

  function coveringId(list, isoDay) {
    for (var i = 0; i < list.length; i += 1) {
      if (String(list[i].start) <= isoDay && isoDay <= String(list[i].end)) return list[i].id;
    }
    return null;
  }

  function planningRuns(items) {
    var grouped = {};
    (items || []).forEach(function (item) {
      if (!item || !item.start) return;
      var bucket = isPlanning(item) ? "planning" : (item.wait || String(item.type || "").toLowerCase() === "wait") ? "waits" : "";
      if (!bucket) return;
      var key = runKey(item);
      if (!grouped[key]) grouped[key] = { planning: [], waits: [] };
      grouped[key][bucket].push(item);
    });
    var runs = [];
    Object.keys(grouped).forEach(function (key) {
      var group = grouped[key];
      if (!group.planning.length) return;
      runs.push(buildRun(group.planning, group.waits));
    });
    runs.sort(function (a, b) {
      if (a.start !== b.start) return a.start < b.start ? -1 : 1;
      return String(a.task_id) < String(b.task_id) ? -1 : String(a.task_id) > String(b.task_id) ? 1 : 0;
    });
    return runs;
  }

  function byStart(a, b) {
    if (a.start !== b.start) return a.start < b.start ? -1 : 1;
    return String(a.id) < String(b.id) ? -1 : String(a.id) > String(b.id) ? 1 : 0;
  }

  function buildRun(planning, waits) {
    var sessions = planning.slice().sort(byStart);
    var gaps = waits.slice().sort(byStart);
    var pieces = sessions.concat(gaps);
    var start = pieces[0].start;
    var end = pieces[0].end;
    pieces.forEach(function (piece) {
      if (piece.start < start) start = piece.start;
      if (piece.end > end) end = piece.end;
    });
    var marked = {};
    var order = [];
    sessions.forEach(function (item, index) {
      var dayIso = String(item.start);
      if (marked[dayIso]) return;
      order.push(dayIso);
      marked[dayIso] = {
        date: dayIso,
        role: "session",
        label: "Day " + (index + 1) + " of " + sessions.length,
        item_id: item.id,
        index: index + 1,
        count: sessions.length
      };
    });
    var waitDates = [];
    gaps.forEach(function (item) {
      var cursor = parseIso(item.start);
      var last = parseIso(item.end);
      while (cursor && last && cursor.getTime() <= last.getTime()) {
        waitDates.push(iso(cursor));
        cursor = addDays(cursor, 1);
      }
    });
    var lengths = waitLengths(waitDates);
    waitDates.forEach(function (dayIso) {
      if (marked[dayIso]) return;
      var count = lengths[dayIso] || 1;
      order.push(dayIso);
      marked[dayIso] = {
        date: dayIso,
        role: "wait",
        label: "Waiting for info · " + count + (count === 1 ? " day" : " days"),
        item_id: coveringId(gaps, dayIso),
        index: null,
        count: count
      };
    });
    order.sort();
    var days = order.map(function (dayIso, position) {
      var entry = marked[dayIso];
      if (order.length === 1) entry.edge = "both";
      else if (position === 0) entry.edge = "start";
      else if (position === order.length - 1) entry.edge = "end";
      else entry.edge = "";
      return entry;
    });
    var scrolls = null;
    pieces.forEach(function (piece) {
      var count = scrollCount(piece);
      if (count == null) return;
      scrolls = scrolls == null ? count : Math.max(scrolls, count);
    });
    return {
      intake_id: sessions[0].intake_id || "",
      task_id: sessions[0].task_id,
      title: sessions[0].title || "Planning",
      start: start,
      end: end,
      scrolls: scrolls,
      sessions: sessions.length,
      pieces: pieces,
      days: days
    };
  }

  function waitLengths(dates) {
    var lengths = {};
    var index = 0;
    while (index < dates.length) {
      var run = [dates[index]];
      while (index + 1 < dates.length) {
        var prev = parseIso(dates[index]);
        var next = parseIso(dates[index + 1]);
        if (!prev || !next || next.getTime() !== addDays(prev, 1).getTime()) break;
        index += 1;
        run.push(dates[index]);
      }
      for (var i = 0; i < run.length; i += 1) lengths[run[i]] = run.length;
      index += 1;
    }
    return lengths;
  }

  function shiftRun(items, itemId, newStart) {
    var runs = planningRuns(items);
    for (var r = 0; r < runs.length; r += 1) {
      var anchor = null;
      var pieces = runs[r].pieces;
      for (var i = 0; i < pieces.length; i += 1) {
        if (String(pieces[i].id) === String(itemId)) anchor = pieces[i];
      }
      if (!anchor) continue;
      if (pieces.length < 2) return null;
      var delta = daysBetween(parseIso(anchor.start), newStart);
      if (!delta) return [];
      var patches = [];
      for (var p = 0; p < pieces.length; p += 1) {
        var piece = pieces[p];
        patches.push({
          id: piece.id,
          fields: {
            start: iso(addDays(parseIso(piece.start), delta)),
            end: iso(addDays(parseIso(piece.end), delta))
          },
          before: { start: piece.start, end: piece.end }
        });
      }
      return patches;
    }
    return null;
  }

  function patchPayload(item, fields) {
    var body = {};
    ["start", "end", "done", "rank"].forEach(function (key) {
      if (fields && Object.prototype.hasOwnProperty.call(fields, key)) body[key] = fields[key];
    });
    var version = item ? intOrNull(item.version) : null;
    body.base_version = version == null ? 1 : version;
    return body;
  }

  function interpretPatch(status, contentType, text) {
    var raw = text || "";
    var media = String(contentType || "").split(";")[0].trim().toLowerCase();
    var parsed = null;
    if (media === "application/json" || media.slice(-5) === "+json") {
      try { parsed = raw ? JSON.parse(raw) : null; } catch (err) { parsed = null; }
    }
    if (status === 409) {
      return { kind: "stale", message: "Changed elsewhere, reloaded.", item: null, conflicts: [] };
    }
    if (parsed && typeof parsed === "object" && status >= 200 && status < 300) {
      var conflicts = parsed.conflicts || [];
      if (typeof conflicts === "string") conflicts = [conflicts];
      if (typeof conflicts.length !== "number") conflicts = [String(conflicts)];
      var texts = [];
      for (var i = 0; i < conflicts.length; i += 1) {
        if (String(conflicts[i]).trim()) texts.push(String(conflicts[i]).trim());
      }
      return {
        kind: "applied",
        message: texts.join(" "),
        item: parsed.item && typeof parsed.item === "object" ? parsed.item : null,
        conflicts: texts
      };
    }
    var message = raw.trim();
    if (parsed && parsed.message) message = String(parsed.message).trim();
    if (!message) message = "The change was not saved.";
    return { kind: "plain", message: message, item: null, conflicts: [] };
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
    selectedDate: selectedDate,
    normalizeItem: normalizeItem,
    planningRuns: planningRuns,
    scrollCount: scrollCount,
    predecessorLabels: predecessorLabels,
    startsAfter: startsAfter,
    resolvePredecessors: resolvePredecessors,
    cachedPredecessor: cachedPredecessor,
    rememberLookup: rememberLookup,
    shiftRun: shiftRun,
    patchPayload: patchPayload,
    interpretPatch: interpretPatch
  };
})(window);
