/* Horlogium year view.
   ?plan=<id> loads /api/plan/<id>.json and /api/plan/<id>.tsv.
   If that plan is not published there, the same id is loaded from
   Horlogium's own store at /api/horlogium/plan/<id>.json and .tsv.
   A 404, a network failure, or a non-JSON/TSV body falls back through
   HorlogiumLoad to fixtures/plan.json and fixtures/plan.tsv and shows
   Sample data. Otherwise window.HORLOGIUM_PLAN / #horlogium-plan, then
   that same fixture pair. See README.md.

   The sheet is 365 days from the plan start (last day = start + 364).
   Header and month labels match core/horlogium.py:
   format_span → "Dec 11 2026 → Dec 10 2027", format_month_label → "Dec 2026".
   The first in-range day of a new year is a year boundary (class is-year). */
(function () {
  "use strict";

  var COLS = 21;
  var TSV_COLUMNS = [
    "id", "title", "category", "type", "start", "end",
    "h_per_week", "est_source", "goal", "depends_on", "cost", "source_note"
  ];
  var MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December"
  ];
  var MONTHS_SHORT = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var DOW = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"];
  var PALETTE = [
    { swatch: "#f3cfc6", ink: "#7c2f26" },
    { swatch: "#d5dcf2", ink: "#24356b" },
    { swatch: "#d3e6d4", ink: "#1f4d32" },
    { swatch: "#f3e0c0", ink: "#7a4e10" },
    { swatch: "#f6d4e0", ink: "#7a3048" },
    { swatch: "#d7e3ea", ink: "#2c4554" },
    { swatch: "#e6e3c2", ink: "#4e4816" },
    { swatch: "#ead6c8", ink: "#5c3a28" }
  ];
  var NAMED = {
    shop: 0,
    code: 1,
    garden: 2,
    body: 3,
    kin: 4,
    study: 5,
    money: 6,
    house: 7
  };

  var yearEl = document.getElementById("year");
  var asideEl = document.getElementById("aside");
  var detailEl = document.getElementById("detail");
  var statusEl = document.getElementById("status");
  var legendEl = document.getElementById("legend");
  var titleEl = document.getElementById("plan-title");
  var rangeEl = document.getElementById("range");
  var modeButton = document.getElementById("mode-toggle");

  var itemsById = new Map();
  var pinned = null;
  var hideTimer = 0;
  var modeLocked = false;

  function parseDate(value) {
    if (value == null || value === "") return null;
    var match = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(value).trim());
    if (!match) return null;
    var y = Number(match[1]);
    var m = Number(match[2]);
    var d = Number(match[3]);
    var date = new Date(y, m - 1, d);
    if (date.getFullYear() !== y || date.getMonth() !== m - 1 || date.getDate() !== d) return null;
    return date;
  }

  function addDays(date, n) {
    var next = new Date(date.getFullYear(), date.getMonth(), date.getDate());
    next.setDate(next.getDate() + n);
    return next;
  }

  function daysBetween(a, b) {
    var utc = function (date) {
      return Date.UTC(date.getFullYear(), date.getMonth(), date.getDate());
    };
    return Math.round((utc(b) - utc(a)) / 86400000);
  }

  function mondayOnOrBefore(date) {
    var sinceMonday = (date.getDay() + 6) % 7;
    return addDays(date, -sinceMonday);
  }

  function categoryRankOf(name) {
    if (window.HorlogiumPlan) return HorlogiumPlan.categoryRank(name);
    return 100;
  }

  function iso(date) {
    var m = String(date.getMonth() + 1);
    var d = String(date.getDate());
    if (m.length < 2) m = "0" + m;
    if (d.length < 2) d = "0" + d;
    return date.getFullYear() + "-" + m + "-" + d;
  }

  function formatLong(date) {
    return date.getDate() + " " + MONTHS[date.getMonth()] + " " + date.getFullYear();
  }

  function formatShort(date) {
    return date.getDate() + " " + MONTHS_SHORT[date.getMonth()] + " " + date.getFullYear();
  }

  /* Header day, month-first, matching horlogium.format_day. */
  function formatDay(date) {
    return MONTHS_SHORT[date.getMonth()] + " " + date.getDate() + " " + date.getFullYear();
  }

  function formatSpan(start, end) {
    return formatDay(start) + " → " + formatDay(end);
  }

  /* Every month, including the first. Matching horlogium.format_month_label. */
  function formatMonthLabel(date) {
    return MONTHS_SHORT[date.getMonth()] + " " + date.getFullYear();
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
    var lines = String(text).replace(/\r\n/g, "\n").replace(/\r/g, "\n").split("\n");
    if (lines.length && lines[lines.length - 1] === "") lines.pop();
    if (!lines.length) throw new Error("The plan TSV is empty.");
    var header = lines[0].split("\t");
    var headerOk = header.length === TSV_COLUMNS.length && header.every(function (col, index) {
      return col === TSV_COLUMNS[index];
    });
    if (!headerOk) throw new Error("The plan TSV header does not match the export columns.");
    var rows = [];
    for (var i = 1; i < lines.length; i += 1) {
      if (lines[i] === "") continue;
      var cells = lines[i].split("\t");
      if (cells.length !== TSV_COLUMNS.length) {
        throw new Error("Plan TSV row " + i + " does not have " + TSV_COLUMNS.length + " columns.");
      }
      var row = {};
      TSV_COLUMNS.forEach(function (col, index) {
        row[col] = unescapeTsv(cells[index]);
      });
      rows.push(row);
    }
    return rows;
  }

  function rowId(row) {
    if (!row || typeof row !== "object") return "";
    if (row.task_id != null && row.task_id !== "") return String(row.task_id);
    if (row.id != null && row.id !== "") return String(row.id);
    return "";
  }

  function fromExportRow(row) {
    return {
      id: rowId(row),
      title: row.title || "",
      category: row.category || "",
      type: row.type || "",
      start: row.start || "",
      end: row.end || "",
      h_per_week: row.h_per_week != null ? row.h_per_week : "",
      hours: row.hours,
      est_source: row.est_source || "",
      goal: row.goal || "",
      depends_on: dependsIds(row.depends_on),
      refs: row.refs || [],
      cost: row.cost != null ? row.cost : "",
      source_note: row.source_note || "",
      notes: row.notes || "",
      reason: row.reason || "",
      server_id: row.server_id || "",
      done: row.done === true,
      rank: row.rank,
      goal_rank: row.goal_rank,
      category_rank: row.category_rank
    };
  }

  function normalizeInput(data, tsvText) {
    if (typeof data === "string") {
      var trimmed = data.trim();
      if (trimmed.charAt(0) === "{" || trimmed.charAt(0) === "[") data = JSON.parse(data);
      else { tsvText = data; data = null; }
    }
    var json = data;
    if (json && typeof json === "object" && json.json && !json.rows) {
      tsvText = tsvText || json.tsv || null;
      json = json.json;
    }
    var tsvRows = null;
    if (typeof tsvText === "string" && tsvText.trim()) tsvRows = parseTsv(tsvText);
    var title = "";
    var start = "";
    var planId = "";
    var jsonRows = [];
    var unscheduled = [];
    var overload = [];
    if (Array.isArray(json)) jsonRows = json;
    else if (json && typeof json === "object") {
      title = json.title || json.name || "";
      start = json.start || json.start_date || "";
      planId = json.planId || json.plan_id || "";
      jsonRows = json.rows || json.items || json.tasks || [];
      unscheduled = json.unscheduled || [];
      overload = json.overload_weeks || json.overload || [];
    } else if (!tsvRows) {
      throw new Error("Plan JSON must be an object or an array of rows.");
    }
    var grid;
    if (tsvRows) {
      var extra = new Map();
      jsonRows.forEach(function (row) {
        if (!row || typeof row !== "object") return;
        var id = rowId(row);
        if (id && row.start) extra.set(id + "@" + row.start, row);
      });
      grid = tsvRows.map(function (row) {
        var hit = extra.get(String(row.id) + "@" + row.start);
        if (!hit) return row;
        if (hit.notes) row.notes = hit.notes;
        if (hit.hours != null && row.hours == null) row.hours = hit.hours;
        if (hit.category_rank != null) row.category_rank = hit.category_rank;
        if (hit.goal_rank != null) row.goal_rank = hit.goal_rank;
        if (hit.refs != null) row.refs = hit.refs;
        if (hit.depends_on != null && hit.depends_on !== "") row.depends_on = hit.depends_on;
        return row;
      });
    } else {
      grid = jsonRows.map(fromExportRow);
    }
    return {
      title: title,
      start: start,
      planId: planId,
      rows: grid,
      unscheduled: unscheduled.map(fromExportRow),
      overload: overload
    };
  }

  function isMark(row, start, end) {
    var type = String(row.type || "").trim().toLowerCase();
    if (type === "event") return true;
    if (type === "sprint") return false;
    return start.getTime() === end.getTime();
  }

  function segments(startIndex, endIndex) {
    var parts = [];
    var i = startIndex;
    while (i <= endIndex) {
      var row = Math.floor(i / COLS);
      var rowEnd = Math.min(endIndex, row * COLS + COLS - 1);
      parts.push({
        row: row,
        col: i % COLS,
        span: rowEnd - i + 1,
        first: i === startIndex,
        last: rowEnd === endIndex
      });
      i = rowEnd + 1;
    }
    return parts;
  }

  function compile(plan) {
    var warnings = [];
    var skipped = 0;
    var parsed = [];
    var offRaw = (plan.unscheduled || []).slice();
    var minStart = null;

    plan.rows.forEach(function (row, index) {
      if (!row || typeof row !== "object") {
        skipped += 1;
        return;
      }
      var type = String(row.type || "").trim().toLowerCase();
      var start = parseDate(row.start);
      var end = parseDate(row.end) || start;
      if (type === "habit-reserved" || !start) {
        offRaw.push(row);
        return;
      }
      if (!end || end < start) {
        skipped += 1;
        return;
      }
      if (!minStart || start < minStart) minStart = start;
      parsed.push({ row: row, start: start, end: end, index: index });
    });

    var rangeStart = parseDate(plan.start) || minStart;
    if (!rangeStart) {
      var onlyOff = offRaw.map(function (row, index) {
        return {
          key: "off-" + (rowId(row) || String(index)),
          id: rowId(row),
          title: String((row && row.title) || "").trim() || "Untitled",
          category: String((row && row.category) || "").trim(),
          type: String((row && row.type) || "").trim(),
          reason: String((row && row.reason) || "").trim(),
          notes: row && row.notes ? String(row.notes) : "",
          source_note: row && row.source_note ? String(row.source_note) : "",
          offsheet: true,
          hatch: 0,
          swatch: "#fff",
          ink: "#1c1612"
        };
      });
      var onlyById = new Map();
      onlyOff.forEach(function (item) { onlyById.set(item.key, item); });
      return {
        title: plan.title || plan.planId || "",
        start: null,
        last: null,
        cells: [],
        rowCount: 0,
        lanesPerRow: [],
        items: [],
        byId: onlyById,
        legend: [],
        warnings: warnings,
        barCount: 0,
        markCount: 0,
        unscheduled: onlyOff,
        overload: plan.overload || []
      };
    }
    /* 365 days inclusive, from the plan start month. Not January–December. */
    var lastDay = addDays(rangeStart, 364);
    var gridStart = mondayOnOrBefore(rangeStart);
    var count = daysBetween(gridStart, lastDay) + 1;
    var remainder = count % COLS;
    if (remainder) count += COLS - remainder;

    var today = new Date();
    today = new Date(today.getFullYear(), today.getMonth(), today.getDate());

    var cells = [];
    var prevInRange = null;
    for (var i = 0; i < count; i += 1) {
      var date = addDays(gridStart, i);
      var inRange = date >= rangeStart && date <= lastDay;
      var monthLabel = "";
      var yearBoundary = false;
      if (inRange) {
        var yearChanged = !!(prevInRange && date.getFullYear() !== prevInRange.getFullYear());
        var monthChanged = !prevInRange || date.getMonth() !== prevInRange.getMonth() || yearChanged;
        if (monthChanged) monthLabel = formatMonthLabel(date);
        yearBoundary = yearChanged;
        prevInRange = date;
      }
      cells.push({
        date: date,
        iso: iso(date),
        inRange: inRange,
        before: date < rangeStart,
        today: inRange && date.getTime() === today.getTime(),
        monthLabel: monthLabel,
        yearBoundary: yearBoundary
      });
    }

    var styles = new Map();
    var nextFree = 0;
    function styleFor(name) {
      var label = String(name || "").trim() || "uncategorised";
      var key = label.toLowerCase();
      if (styles.has(key)) return styles.get(key);
      var idx = Object.prototype.hasOwnProperty.call(NAMED, key) ? NAMED[key] : null;
      if (idx === null) {
        var taken = new Set();
        styles.forEach(function (style) { taken.add(style.hatch); });
        idx = nextFree;
        while (taken.has(idx % PALETTE.length) && taken.size < PALETTE.length) idx += 1;
        nextFree = idx + 1;
      }
      var colour = PALETTE[idx % PALETTE.length];
      var style = {
        name: label,
        hatch: idx % PALETTE.length,
        swatch: colour.swatch,
        ink: colour.ink
      };
      styles.set(key, style);
      return style;
    }

    var items = [];
    parsed.forEach(function (entry) {
      var row = entry.row;
      var id = rowId(row).trim();
      if (!id) {
        id = "row-" + (entry.index + 1);
        warnings.push("A row had no id.");
      }
      var style = styleFor(String(row.category || "").trim() || String(row.type || "").trim());
      var mark = isMark(row, entry.start, entry.end);
      var startIndex = daysBetween(gridStart, entry.start);
      var endIndex = daysBetween(gridStart, entry.end);
      var lastIndex = daysBetween(gridStart, lastDay);
      if (endIndex < 0 || startIndex > lastIndex) return;
      startIndex = Math.max(0, startIndex);
      endIndex = Math.min(lastIndex, endIndex);
      items.push({
        key: id + "@" + iso(entry.start),
        id: id,
        title: String(row.title || "").trim() || "Untitled",
        category: String(row.category || "").trim(),
        type: String(row.type || "").trim(),
        start: entry.start,
        end: entry.end,
        h_per_week: row.h_per_week,
        hours: row.hours,
        est_source: row.est_source == null ? "" : String(row.est_source),
        goal: row.goal == null ? "" : String(row.goal),
        depends_on: dependsIds(row.depends_on),
        refs: row.refs || [],
        cost: row.cost,
        source_note: row.source_note == null ? "" : String(row.source_note),
        notes: row.notes == null ? "" : String(row.notes),
        reason: "",
        serverId: row.server_id ? String(row.server_id) : ((id || "row") + "@" + iso(entry.start)),
        done: row.done === true,
        rank: row.rank == null || row.rank === "" ? 0 : Number(row.rank),
        goal_rank: row.goal_rank == null || row.goal_rank === "" ? categoryRankOf(row.category) : Number(row.goal_rank),
        category_rank: row.category_rank == null || row.category_rank === "" ? categoryRankOf(row.category) : Number(row.category_rank),
        hatch: style.hatch,
        swatch: style.swatch,
        ink: style.ink,
        mark: mark,
        lane: 0,
        startIndex: startIndex,
        endIndex: endIndex,
        segments: mark ? [] : segments(startIndex, endIndex)
      });
    });

    var bars = items.filter(function (item) { return !item.mark; });
    bars.sort(function (a, b) {
      return a.startIndex - b.startIndex || b.endIndex - a.endIndex;
    });
    var laneEnds = [];
    bars.forEach(function (item) {
      var placed = false;
      for (var lane = 0; lane < laneEnds.length; lane += 1) {
        if (laneEnds[lane] < item.startIndex) {
          item.lane = lane;
          laneEnds[lane] = item.endIndex;
          placed = true;
          break;
        }
      }
      if (!placed) {
        item.lane = laneEnds.length;
        laneEnds.push(item.endIndex);
      }
    });

    var rowCount = count / COLS;
    var lanesPerRow = [];
    for (var r = 0; r < rowCount; r += 1) lanesPerRow.push(1);
    bars.forEach(function (item) {
      item.segments.forEach(function (seg) {
        lanesPerRow[seg.row] = Math.max(lanesPerRow[seg.row], item.lane + 1);
      });
    });

    var offSeen = new Set();
    var unscheduled = [];
    offRaw.forEach(function (row, index) {
      if (!row || typeof row !== "object") return;
      var id = rowId(row).trim();
      if (id && offSeen.has(id)) return;
      if (id) offSeen.add(id);
      unscheduled.push({
        key: "off-" + (id || String(index)),
        id: id,
        title: String(row.title || "").trim() || "Untitled",
        category: String(row.category || "").trim(),
        type: String(row.type || "").trim(),
        reason: String(row.reason || "").trim(),
        goal: row.goal == null ? "" : String(row.goal),
        source_note: row.source_note == null ? "" : String(row.source_note),
        notes: row.notes == null ? "" : String(row.notes),
        offsheet: true,
        hatch: 0,
        swatch: "transparent",
        ink: "currentColor"
      });
    });

    var byId = new Map();
    items.forEach(function (item) {
      byId.set(item.key, item);
      if (!byId.has(item.id)) byId.set(item.id, item);
    });
    unscheduled.forEach(function (item) { byId.set(item.key, item); });

    var legend = [];
    styles.forEach(function (style) { legend.push(style); });

    if (skipped) {
      warnings.unshift("Skipped " + skipped + (skipped === 1 ? " row" : " rows") + " with no usable date.");
    }

    return {
      title: plan.title || plan.planId || "",
      start: rangeStart,
      last: lastDay,
      cells: cells,
      rowCount: rowCount,
      lanesPerRow: lanesPerRow,
      items: items,
      byId: byId,
      legend: legend,
      warnings: warnings,
      barCount: bars.length,
      markCount: items.length - bars.length,
      unscheduled: unscheduled,
      overload: plan.overload || []
    };
  }

  function ariaLabel(item) {
    var when = item.start.getTime() === item.end.getTime()
      ? formatShort(item.start)
      : formatShort(item.start) + " to " + formatShort(item.end);
    return item.title + ", " + item.category + " " + (item.type || "") + ", " + when;
  }

  function render(model) {
    itemsById = model.byId;
    pinned = null;
    detailEl.hidden = true;

    titleEl.textContent = model.title || "Year plan";
    document.title = "Horlogium — " + titleEl.textContent;
    if (!model.start || !model.cells.length) {
      rangeEl.textContent = "";
      yearEl.removeAttribute("aria-label");
      statusEl.textContent = "Nothing scheduled.";
      statusEl.classList.remove("is-error");
      legendEl.replaceChildren();
      yearEl.replaceChildren();
      var empty = document.createElement("p");
      empty.className = "empty-year";
      empty.textContent = "Nothing scheduled on this plan.";
      yearEl.appendChild(empty);
      renderAside(model);
      paintBoard(model);
      return;
    }
    rangeEl.textContent = formatSpan(model.start, model.last);
    yearEl.setAttribute("aria-label", "Plan from " + formatSpan(model.start, model.last));

    var counts = model.barCount + (model.barCount === 1 ? " bar" : " bars");
    counts += " · " + model.markCount + (model.markCount === 1 ? " mark" : " marks");
    if (model.unscheduled && model.unscheduled.length) {
      counts += " · " + model.unscheduled.length + " not on the sheet";
    }
    statusEl.textContent = model.warnings.length ? counts + " · " + model.warnings.join(" ") : counts;
    statusEl.classList.toggle("is-error", false);

    if (legendEl && window.HorlogiumBoard) {
      HorlogiumBoard.renderLegend(legendEl, boardItems(model));
    } else if (legendEl) {
      legendEl.replaceChildren();
    }

    var dow = document.createElement("div");
    dow.className = "dow";
    dow.setAttribute("aria-hidden", "true");
    for (var g = 0; g < 3; g += 1) {
      DOW.forEach(function (name) {
        var span = document.createElement("span");
        span.textContent = name;
        dow.appendChild(span);
      });
    }

    var rows = [];
    for (var r = 0; r < model.rowCount; r += 1) {
      var gridrow = document.createElement("div");
      gridrow.className = "gridrow";
      gridrow.style.setProperty("--lanes", String(model.lanesPerRow[r]));
      var days = document.createElement("div");
      days.className = "days";
      gridrow.appendChild(days);
      var bars = document.createElement("div");
      bars.className = "bars";
      gridrow.appendChild(bars);
      rows.push({ days: days, bars: bars, marks: [] });
    }

    model.cells.forEach(function (cell, index) {
      var row = rows[Math.floor(index / COLS)];
      var day = document.createElement("div");
      day.className = "day";
      if (!cell.inRange) day.classList.add(cell.before ? "is-before" : "is-beyond");
      if (cell.today) day.classList.add("is-today");
      if (cell.monthLabel) day.classList.add("is-month");
      if (cell.yearBoundary) {
        day.classList.add("is-year");
        day.setAttribute("data-year-boundary", String(cell.date.getFullYear()));
      }
      day.dataset.date = cell.iso;
      if (cell.inRange) day.dataset.drop = cell.iso;
      var head = document.createElement("div");
      head.className = "dayhead";
      if (cell.inRange) {
        var num = document.createElement("span");
        num.className = "num";
        num.textContent = String(cell.date.getDate());
        head.appendChild(num);
        if (cell.monthLabel) {
          var mon = document.createElement("span");
          mon.className = "mon";
          mon.textContent = cell.monthLabel;
          head.appendChild(mon);
        }
      }
      var marks = document.createElement("span");
      marks.className = "marks";
      head.appendChild(marks);
      day.appendChild(head);
      row.days.appendChild(day);
      row.marks.push(marks);
    });

    model.items.forEach(function (item) {
      if (item.mark) {
        var marks = rows[Math.floor(item.startIndex / COLS)].marks[item.startIndex % COLS];
        var mark = document.createElement("button");
        mark.type = "button";
        mark.className = "mark kind-" + kindOf(item) + (item.done ? " is-done" : "");
        mark.dataset.item = item.key;
        mark.dataset.id = item.serverId || item.id;
        mark.dataset.date = iso(item.start);
        mark.textContent = "⠇";
        mark.setAttribute("aria-label", "Drag " + item.title);
        marks.appendChild(mark);
        return;
      }
      item.segments.forEach(function (seg) {
        var bar = document.createElement("div");
        bar.className = "bar kind-" + kindOf(item) +
          (item.done ? " is-done" : "") +
          (seg.first ? " is-first" : "") +
          (seg.last ? " is-last" : "");
        bar.style.setProperty("--col", String(seg.col));
        bar.style.setProperty("--span", String(seg.span));
        bar.style.setProperty("--lane", String(item.lane));
        bar.dataset.item = item.key;
        bar.dataset.id = item.serverId || item.id;
        bar.dataset.date = iso(item.start);
        bar.setAttribute("aria-label", ariaLabel(item));
        if (seg.first) {
          var grip = document.createElement("button");
          grip.type = "button";
          grip.className = "grip";
          grip.textContent = "⠇";
          grip.setAttribute("aria-label", "Drag " + item.title);
          bar.appendChild(grip);
        }
        var label = document.createElement("span");
        label.className = "bar-title";
        label.textContent = item.title;
        bar.appendChild(label);
        if (item.done) {
          var done = document.createElement("span");
          done.className = "done-tag";
          done.textContent = "Done";
          bar.appendChild(done);
        }
        if (seg.first) {
          var move = document.createElement("button");
          move.type = "button";
          move.className = "move mini-move";
          move.textContent = "Move to…";
          move.setAttribute("aria-label", "Move " + item.title + " to another day or week");
          bar.appendChild(move);
        }
        rows[seg.row].bars.appendChild(bar);
      });
    });

    var fragment = document.createDocumentFragment();
    fragment.appendChild(dow);
    rows.forEach(function (row) { fragment.appendChild(row.days.parentNode); });
    yearEl.replaceChildren(fragment);
    renderAside(model);
    paintBoard(model);
  }

  var boardSession = null;
  var stackPage = 0;
  var planExtras = { title: "", unscheduled: [], overload: [], start: "" };

  function kindOf(item) {
    if (!window.HorlogiumBoard) return "task";
    return HorlogiumBoard.typeOf({
      type: item.type,
      waiting: String(item.type || "").toLowerCase() === "wait"
    });
  }

  function boardItems(model) {
    var list = [];
    (model.items || []).forEach(function (item) {
      if (!item.start || !item.end || item.offsheet) return;
      list.push({
        id: item.serverId || (item.id + "@" + iso(item.start)),
        title: item.title,
        category: item.category || "",
        category_rank: item.category_rank,
        goal: item.goal || "",
        goal_rank: item.goal_rank,
        type: item.type || "",
        start: iso(item.start),
        end: iso(item.end),
        hours: item.hours == null || item.hours === "" ? null : Number(item.hours),
        h_per_week: item.h_per_week == null || item.h_per_week === "" ? null : Number(item.h_per_week),
        done: item.done === true,
        rank: Number(item.rank) || 0,
        waiting: String(item.type || "").toLowerCase() === "wait",
        recurring: String(item.type || "").toLowerCase() === "recurring",
        depends_on: item.depends_on || ""
      });
    });
    return list;
  }

  function apiToRow(item) {
    return {
      id: item.id,
      server_id: item.id,
      title: item.title,
      category: item.category,
      type: item.type,
      start: item.start,
      end: item.end,
      hours: item.hours,
      h_per_week: item.h_per_week,
      goal: item.goal || item.list,
      goal_rank: item.goal_rank,
      category_rank: item.category_rank,
      rank: item.rank,
      done: item.done,
      depends_on: item.depends_on,
      wait: item.wait === true || item.waiting === true,
      kind: item.wait === true || item.waiting === true ? "wait" : "",
      task_id: item.task_id,
      version: item.version,
      intake_id: item.intake_id,
      notes: item.notes,
      list: item.list,
      source_note: item.source_note,
      by: item.by,
      refs: item.refs,
      notice: item.notice
    };
  }

  function drawItems(items, conflicts, sample) {
    var model = compile(normalizeInput({
      title: planExtras.title,
      start: planExtras.start,
      rows: items.map(apiToRow),
      unscheduled: planExtras.unscheduled,
      overload_weeks: planExtras.overload
    }));
    var previous = boardSession;
    boardSession = previous || {};
    boardSession.items = items;
    boardSession.conflicts = conflicts;
    boardSession.sample = sample;
    if (sample && previous && previous.allItems) boardSession.allItems = previous.allItems;
    else if (sample) boardSession.allItems = items;
    render(model);
  }

  var shownModel = null;

  function paintBoard(model) {
    if (!window.HorlogiumBoard || !window.HorlogiumPlan) return;
    if (model) shownModel = model;
    if (model) {
      planExtras.title = model.title || planExtras.title;
      if (model.unscheduled) planExtras.unscheduled = model.unscheduled;
      if (model.overload) planExtras.overload = model.overload;
      if (model.start) planExtras.start = iso(model.start);
    }
    var items = boardSession ? boardSession.items : boardItems(model || { items: [] });
    var conflicts = boardSession ? boardSession.conflicts : [];
    if (!boardSession && model && model.start && model.last) {
      conflicts = HorlogiumPlan.dayConflicts(items, model.start, model.last);
    }
    var sample = !!(boardSession && boardSession.sample);
    showSample(sample);
    if (sample) {
      var sampleEl = document.getElementById("sample");
      if (sampleEl) sampleEl.textContent = HorlogiumLoad.UNSAVED_LABEL;
    }
    var selected = HorlogiumPlan.iso(HorlogiumPlan.selectedDate());
    var weekBoard = document.getElementById("week-board");
    if (weekBoard && model && model.start) {
      var anchor = HorlogiumPlan.parseIso(selected) || model.start;
      if (anchor < model.start) anchor = model.start;
      if (model.last && anchor > model.last) anchor = model.last;
      var bounds = HorlogiumPlan.weekBounds(anchor);
      var startIso = HorlogiumPlan.iso(bounds.start);
      var endIso = HorlogiumPlan.iso(bounds.end);
      var planFrom = iso(model.start);
      var planTo = iso(model.last);
      if (startIso < planFrom) startIso = planFrom;
      if (endIso > planTo) endIso = planTo;
      HorlogiumBoard.renderLanes(weekBoard, {
        items: items.filter(function (item) { return item.end >= startIso && item.start <= endIso; }),
        days: HorlogiumPlan.eachIso(startIso, endIso),
        conflicts: (conflicts || []).filter(function (row) { return row.date >= startIso && row.date <= endIso; }),
        selected: selected,
        page: 0,
        pageSize: 0
      });
    }
    var stack = document.getElementById("year-stack");
    if (stack) {
      var info = HorlogiumBoard.renderStack(stack, {
        items: items,
        conflicts: conflicts,
        page: stackPage,
        pageSize: document.documentElement.getAttribute("data-profile") === "eink" ? 1 : 0
      });
      stackPage = info.page;
      var pageLabel = document.getElementById("page-label");
      if (pageLabel) pageLabel.textContent = "Page " + (info.page + 1) + " of " + info.pages;
      var prev = document.getElementById("page-prev");
      var next = document.getElementById("page-next");
      if (prev) prev.disabled = info.page <= 0;
      if (next) next.disabled = info.page >= info.pages - 1;
    }
    var conflictLine = document.getElementById("conflicts");
    if (conflictLine) {
      var onSelected = (conflicts || []).filter(function (row) { return row.date === selected; });
      var other = (conflicts || []).length - onSelected.length;
      var text = onSelected.map(function (row) { return row.note; }).join(" ");
      if (other > 0) text += (text ? " " : "") + other + " other days are over full.";
      if (!text && (conflicts || []).length) text = (conflicts || []).length + " days are over full.";
      conflictLine.textContent = text;
    }
    if (window.HorlogiumBoard && HorlogiumBoard.markRuns) HorlogiumBoard.markRuns(yearEl, items);
    if (window.HorlogiumEdit) HorlogiumEdit.syncUndo(document.getElementById("undo"), boardSession);
    syncTodayLink();
  }

  function enrich(model, planId) {
    if (!model.start || !window.HorlogiumPlan) return Promise.resolve();
    var from = iso(model.start);
    var to = iso(model.last);
    var id = planId || new URLSearchParams(location.search).get("plan") || "kit-2026";
    return HorlogiumPlan.loadRange(id, from, to).then(function (session) {
      boardSession = session;
      drawItems(session.items, session.conflicts, session.sample);
    });
  }

  function commitBoard(patches, asUndo) {
    if (!boardSession || !window.HorlogiumPlan) return Promise.resolve();
    return HorlogiumPlan.commit(boardSession, patches, asUndo).then(function (next) {
      var undo = next.undo;
      var announce = next.announce;
      var notices = next.notices;
      boardSession = next;
      boardSession.undo = undo;
      boardSession.announce = announce;
      boardSession.notices = notices;
      drawItems(next.items, next.conflicts, next.sample);
      return boardSession;
    });
  }

  function decimalText(value) {
    if (value == null || value === "") return "";
    var raw = String(value).trim();
    if (raw === "") return "";
    var n = Number(raw);
    if (!Number.isFinite(n)) return raw;
    var text = n.toFixed(6).replace(/0+$/, "").replace(/\.$/, "");
    if (text === "" || text === "-" || text === "-0") return "0";
    return text;
  }

  function renderAside(model) {
    if (!asideEl) return;
    asideEl.replaceChildren();
    var off = model.unscheduled || [];
    var overload = model.overload || [];
    if (!off.length && !overload.length) {
      asideEl.hidden = true;
      return;
    }
    asideEl.hidden = false;
    if (off.length) {
      var heading = document.createElement("h2");
      heading.textContent = "Not on the sheet";
      asideEl.appendChild(heading);
      var list = document.createElement("ul");
      off.forEach(function (item) {
        var li = document.createElement("li");
        var button = document.createElement("button");
        button.type = "button";
        button.className = "aside-item";
        button.dataset.item = item.key;
        button.textContent = item.title;
        li.appendChild(button);
        var meta = [item.type, item.reason].filter(Boolean).join(" · ");
        if (meta) {
          var span = document.createElement("span");
          span.className = "aside-meta";
          span.textContent = meta;
          li.appendChild(span);
        }
        list.appendChild(li);
      });
      asideEl.appendChild(list);
    }
    if (overload.length) {
      var overHeading = document.createElement("h2");
      overHeading.textContent = "Over capacity";
      asideEl.appendChild(overHeading);
      var weeks = document.createElement("ul");
      overload.forEach(function (week) {
        var li = document.createElement("li");
        li.textContent = (week.iso_week || "Week") + " · " +
          decimalText(week.demand_hours) + " h demanded, " +
          decimalText(week.capacity_hours) + " h capacity";
        weeks.appendChild(li);
      });
      asideEl.appendChild(weeks);
    }
  }

  /* A list of task ids, or the older comma-separated string. */
  function dependsIds(raw) {
    if (raw == null || raw === "") return [];
    if (typeof raw !== "string" && typeof raw.length === "number") {
      var ids = [];
      for (var i = 0; i < raw.length; i += 1) {
        if (raw[i] == null || typeof raw[i] === "boolean" || raw[i] === "") continue;
        var text = String(raw[i]).trim();
        if (text) ids.push(text);
      }
      return ids;
    }
    return String(raw).split(",").map(function (part) { return part.trim(); }).filter(Boolean);
  }

  function dependLabel(raw, itemKey) {
    var ids = dependsIds(raw);
    if (!ids.length) return "";
    var pending = [];
    var text = ids.map(function (id) {
      var item = itemsById.get(id);
      if (item && item.title) return item.title;
      var cached = window.HorlogiumPlan && HorlogiumPlan.cachedPredecessor(id);
      if (cached) return cached.title;
      pending.push(id);
      return "task " + id;
    }).filter(Boolean).join(", ");
    if (pending.length && window.HorlogiumPlan && HorlogiumPlan.resolvePredecessors) {
      HorlogiumPlan.resolvePredecessors(pending.map(function (id) {
        return { depends_on: id };
      })).then(function () {
        if (!itemKey || pinned !== itemKey) return;
        var current = itemsById.get(itemKey);
        if (current) fillDetail(current);
      });
    }
    return text;
  }

  function hoursLabel(value) {
    var text = decimalText(value);
    if (text === "") return "";
    return text + " h/week";
  }

  function totalHoursLabel(value) {
    var text = decimalText(value);
    if (text === "") return "";
    return text + " h";
  }

  function costLabel(value) {
    if (value == null || value === "") return "";
    return String(value);
  }

  function addField(parent, label, value) {
    if (value == null || value === "") return;
    var p = document.createElement("p");
    var k = document.createElement("span");
    k.className = "k";
    k.textContent = label;
    p.appendChild(k);
    p.appendChild(document.createTextNode(value));
    parent.appendChild(p);
  }

  function fillDetail(item) {
    detailEl.replaceChildren();
    var top = document.createElement("div");
    top.className = "detail-top";
    var title = document.createElement("p");
    title.className = "detail-title";
    title.textContent = item.title;
    var close = document.createElement("button");
    close.type = "button";
    close.className = "detail-close";
    close.textContent = "×";
    close.setAttribute("aria-label", "Close");
    close.addEventListener("click", function () { unpin(); });
    top.appendChild(title);
    top.appendChild(close);
    detailEl.appendChild(top);

    var cat = document.createElement("p");
    cat.className = "detail-cat";
    var swatch = document.createElement("span");
    swatch.className = "swatch hatch-" + item.hatch;
    swatch.style.setProperty("--swatch", item.swatch);
    swatch.style.setProperty("--ink", item.ink);
    swatch.setAttribute("aria-hidden", "true");
    cat.appendChild(swatch);
    var catText = item.category && item.type
      ? item.category + " · " + item.type
      : (item.category || item.type || "");
    cat.appendChild(document.createTextNode(catText));
    detailEl.appendChild(cat);

    if (item.start && item.end) {
      var when = item.start.getTime() === item.end.getTime()
        ? formatLong(item.start)
        : formatLong(item.start) + " – " + formatLong(item.end);
      addField(detailEl, "When", when);
    }
    addField(detailEl, "Id", item.id);
    addField(detailEl, "Hours per week", hoursLabel(item.h_per_week));
    if (decimalText(item.hours) !== "" && decimalText(item.hours) !== decimalText(item.h_per_week)) {
      addField(detailEl, "Hours", totalHoursLabel(item.hours));
    }
    addField(detailEl, "Estimate", item.est_source);
    addField(detailEl, "Goal", item.goal);
    addField(detailEl, "Starts after", dependLabel(item.depends_on, item.key));
    addField(detailEl, "Cost", costLabel(item.cost));
    addField(detailEl, "Source note", item.source_note);
    addField(detailEl, "Notes", item.notes);
    addField(detailEl, "Reason", item.reason);
    if (item.start) {
      var tools = document.createElement("div");
      tools.className = "item-actions";
      tools.dataset.id = item.serverId || item.id;
      tools.dataset.date = iso(item.start);
      tools.appendChild(detailButton("grip", "⠇", "Drag " + item.title));
      tools.appendChild(detailButton("nudge-up", "Up", "Move " + item.title + " up"));
      tools.appendChild(detailButton("nudge-down", "Down", "Move " + item.title + " down"));
      tools.appendChild(detailButton("move", "Move to…", "Move " + item.title + " to another day or week"));
      var check = detailButton("check", item.done ? "Done" : "Mark done", item.done ? item.title + " is done" : "Mark " + item.title + " done");
      check.setAttribute("aria-pressed", item.done ? "true" : "false");
      tools.appendChild(check);
      detailEl.appendChild(tools);
    }
  }

  function detailButton(className, text, label) {
    var button = document.createElement("button");
    button.type = "button";
    button.className = className;
    button.textContent = text;
    button.setAttribute("aria-label", label);
    return button;
  }

  function place(left, top) {
    detailEl.hidden = false;
    detailEl.style.left = "0px";
    detailEl.style.top = "0px";
    var rect = detailEl.getBoundingClientRect();
    var x = left;
    var y = top + 8;
    if (x + rect.width > window.innerWidth - 8) x = Math.max(8, window.innerWidth - rect.width - 8);
    if (y + rect.height > window.innerHeight - 8) y = Math.max(8, top - rect.height - 8);
    detailEl.style.left = Math.max(8, x) + "px";
    detailEl.style.top = Math.max(8, y) + "px";
  }

  function showItem(id, anchor) {
    var item = itemsById.get(id);
    if (!item || !anchor) return;
    fillDetail(item);
    var rect = anchor.getBoundingClientRect();
    place(rect.left, rect.bottom);
  }

  function hideSoon() {
    if (pinned) return;
    window.clearTimeout(hideTimer);
    hideTimer = window.setTimeout(function () {
      if (!pinned) detailEl.hidden = true;
    }, 140);
  }

  function unpin() {
    pinned = null;
    detailEl.hidden = true;
    detailEl.classList.remove("is-pinned");
  }

  function showSample(on) {
    var el = document.getElementById("sample");
    if (!el) return;
    el.hidden = !on;
  }

  function fail(message) {
    showSample(false);
    statusEl.textContent = message;
    statusEl.classList.add("is-error");
    yearEl.replaceChildren();
    legendEl.replaceChildren();
    if (asideEl) {
      asideEl.replaceChildren();
      asideEl.hidden = true;
    }
  }

  function setPlan(data, tsvText) {
    try {
      render(compile(normalizeInput(data, tsvText)));
    } catch (err) {
      fail(err && err.message ? err.message : String(err));
    }
  }

  function readInjected() {
    var injected = window.HORLOGIUM_PLAN;
    if (typeof injected === "string") {
      var trimmed = injected.trim();
      if (trimmed.charAt(0) === "{" || trimmed.charAt(0) === "[") return JSON.parse(injected);
      return injected;
    }
    if (injected && typeof injected === "object") return injected;
    var node = document.getElementById("horlogium-plan");
    if (node && node.textContent.trim()) return JSON.parse(node.textContent);
    return null;
  }

  function apiUrl(path) {
    return HorlogiumLoad.api(path);
  }

  function planEndpoints(id) {
    var exportId = window.HorlogiumLoad && HorlogiumLoad.exportPlanId
      ? HorlogiumLoad.exportPlanId(id)
      : id;
    var enc = encodeURIComponent(exportId);
    return {
      jsonUrl: apiUrl("/api/plan/" + enc + ".json"),
      tsvUrl: apiUrl("/api/plan/" + enc + ".tsv")
    };
  }

  function syncTodayLink() {
    var link = document.getElementById("today-link");
    if (!link) return;
    var params = new URLSearchParams(location.search);
    var kept = new URLSearchParams();
    var date = window.HorlogiumPlan ? HorlogiumPlan.iso(HorlogiumPlan.selectedDate()) : "";
    if (window.HorlogiumPlan) {
      link.href = HorlogiumPlan.pageHref("today.html", date);
      var week = document.getElementById("week-link");
      if (week) week.href = HorlogiumPlan.pageHref("week.html", date);
      var review = document.getElementById("review-link");
      if (review) review.href = HorlogiumPlan.pageHref("review.html", date);
      var grimoire = document.getElementById("grimoire-link");
      if (grimoire) grimoire.href = HorlogiumPlan.pageHref("grimoire.html", date);
      return;
    }
    if (params.get("plan")) kept.set("plan", params.get("plan"));
    var layout = document.documentElement.getAttribute("data-layout");
    if (layout === "desktop" || layout === "mobile" || layout === "print") kept.set("layout", layout);
    var q = kept.toString();
    link.href = "today.html" + (q ? "?" + q : "");
  }

  function siblingUrl(url, fromExt, toExt) {
    if (url.toLowerCase().slice(-fromExt.length) !== fromExt) return "";
    return url.slice(0, -fromExt.length) + toExt;
  }

  function isPlanId(value) {
    if (!value || /[\/\\?#]/.test(value)) return false;
    if (/^[a-z][a-z0-9+.-]*:/i.test(value)) return false;
    if (/\.(json|tsv)$/i.test(value)) return false;
    if (value === "." || value === "..") return false;
    return true;
  }

  function fetchText(url, kind) {
    if (!url) return Promise.resolve(null);
    return HorlogiumLoad.read(url, kind).then(function (result) {
      if (result.state === "error") throw new Error(result.message || "Could not load the plan.");
      if (result.state !== "ok") return null;
      return result.text;
    });
  }

  function loadPair(jsonUrl, tsvUrl, planId, sample) {
    return Promise.all([
      fetchText(jsonUrl, "json"),
      fetchText(tsvUrl, "tsv")
    ]).then(function (parts) {
      if (parts[0] == null && parts[1] == null) throw new Error("Could not load the plan.");
      var json = parts[0] == null ? null : JSON.parse(parts[0]);
      var merged = normalizeInput(json, parts[1]);
      if (!merged.title && planId) merged.title = planId;
      var model = compile(merged);
      render(model);
      showSample(!!sample);
      return enrich(model, planId);
    });
  }

  function loadFixturePair() {
    return loadPair(HorlogiumLoad.FIXTURE_JSON, HorlogiumLoad.FIXTURE_TSV, "", true);
  }

  function load() {
    var params = new URLSearchParams(location.search);
    var spec = params.get("plan");
    if (spec && /^\s*javascript:/i.test(spec)) {
      fail("The plan URL is not a plan.");
      return;
    }
    var job;
    if (spec && isPlanId(spec)) {
      var ends = planEndpoints(spec);
      var enc = encodeURIComponent(spec);
      job = loadPair(ends.jsonUrl, ends.tsvUrl, spec, false).catch(function (err) {
        if (!err || err.message !== "Could not load the plan.") throw err;
        return loadPair(
          apiUrl("/api/horlogium/plan/" + enc + ".json"),
          apiUrl("/api/horlogium/plan/" + enc + ".tsv"),
          spec,
          false
        );
      }).catch(function (err) {
        if (!err || err.message !== "Could not load the plan.") throw err;
        return loadFixturePair();
      });
    } else if (spec) {
      var jsonUrl = "";
      var tsvUrl = "";
      var lower = spec.toLowerCase();
      if (lower.slice(-5) === ".json") {
        jsonUrl = spec;
        tsvUrl = siblingUrl(spec, ".json", ".tsv");
      } else if (lower.slice(-4) === ".tsv") {
        tsvUrl = spec;
        jsonUrl = siblingUrl(spec, ".tsv", ".json");
      } else {
        jsonUrl = spec;
      }
      job = loadPair(jsonUrl, tsvUrl, "", false).catch(function (err) {
        if (!err || err.message !== "Could not load the plan.") throw err;
        return loadFixturePair();
      });
    } else {
      var inline = null;
      var inlineTsv = null;
      try {
        inline = readInjected();
        if (typeof window.HORLOGIUM_TSV === "string") inlineTsv = window.HORLOGIUM_TSV;
      } catch (err) {
        fail("The injected plan is not valid JSON.");
        return;
      }
      if (inline || inlineTsv) {
        setPlan(inline, inlineTsv);
        showSample(false);
        return;
      }
      job = loadFixturePair();
    }
    job.catch(function (err) {
      var message = err && err.message ? err.message : "Could not load the plan.";
      if (!spec) message += " Open this page from a server so the fixture can load.";
      fail(message);
    });
  }

  function applyProfile() {
    if (window.HorlogiumLoad) HorlogiumLoad.syncProfileButton();
    syncTodayLink();
  }

  [yearEl, asideEl].forEach(function (root) {
    if (!root) return;
    root.addEventListener("pointerover", function (event) {
      var el = event.target.closest("[data-item]");
      if (!el || pinned) return;
      window.clearTimeout(hideTimer);
      showItem(el.dataset.item, el);
    });
    root.addEventListener("pointerout", function (event) {
      if (pinned) return;
      var el = event.target.closest("[data-item]");
      if (!el) return;
      var next = event.relatedTarget;
      if (next && next.closest && (next.closest("[data-item]") === el || next.closest(".detail"))) return;
      hideSoon();
    });
    root.addEventListener("click", function (event) {
      if (event.target.closest(".grip, .move, .nudge-up, .nudge-down, .check")) return;
      var el = event.target.closest("[data-item]");
      if (!el) return;
      window.clearTimeout(hideTimer);
      if (pinned === el.dataset.item) {
        unpin();
        return;
      }
      pinned = el.dataset.item;
      detailEl.classList.add("is-pinned");
      showItem(pinned, el);
    });
  });

  detailEl.addEventListener("pointerenter", function () {
    window.clearTimeout(hideTimer);
  });
  detailEl.addEventListener("pointerleave", hideSoon);

  document.addEventListener("click", function (event) {
    if (!pinned) return;
    if (event.target.closest(".detail") || event.target.closest("[data-item]")) return;
    unpin();
  });

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") unpin();
  });

  var profileButton = document.getElementById("profile-toggle") || document.getElementById("mode-toggle");
  function afterProfile() {
    applyProfile();
    if (shownModel) paintBoard(shownModel);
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

  var pagePrev = document.getElementById("page-prev");
  var pageNext = document.getElementById("page-next");
  if (pagePrev) pagePrev.addEventListener("click", function () {
    stackPage -= 1;
    if (shownModel) paintBoard(shownModel);
  });
  if (pageNext) pageNext.addEventListener("click", function () {
    stackPage += 1;
    if (shownModel) paintBoard(shownModel);
  });

  if (window.HorlogiumEdit) {
    HorlogiumEdit.watch(document.body, {
      item: function (id) {
        var pool = (boardSession && (boardSession.allItems || boardSession.items)) || [];
        for (var i = 0; i < pool.length; i += 1) if (String(pool[i].id) === String(id)) return pool[i];
        return null;
      },
      itemsOn: function (date) {
        var pool = (boardSession && (boardSession.allItems || boardSession.items)) || [];
        return pool.filter(function (item) { return item.start <= date && item.end >= date; });
      },
      items: function () {
        return (boardSession && (boardSession.allItems || boardSession.items)) || [];
      },
      commit: commitBoard,
      undoPatches: function () {
        if (!boardSession || !boardSession.undo) return null;
        return boardSession.undo.map(function (patch) {
          return { id: patch.id, fields: patch.fields, before: {} };
        });
      }
    });
  }

  document.getElementById("print-sheet").addEventListener("click", function () {
    window.print();
  });

  if (window.HorlogiumLoad) {
    HorlogiumLoad.watchLayout(function () {
      if (shownModel) paintBoard(shownModel);
    });
    HorlogiumLoad.syncProfileButton();
  }
  applyProfile();

  window.Horlogium = {
    setPlan: setPlan,
    load: load
  };

  load();
})();
