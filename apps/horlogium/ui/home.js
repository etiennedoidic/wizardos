/* Today and week schedule, empty-day tools, provenance, Blocked, and
   the planning decision. Decision helpers copy core.home_view. Keep
   them in step. The page writes only over HTTP. A missing route keeps
   the fixture and the Sample data label. */
(function (global) {
  "use strict";

  var freeDays = {};

  function text(value) {
    return value == null ? "" : String(value).trim();
  }

  function clockMinutes(value) {
    var raw = text(value);
    if (!raw) return null;
    if (raw.indexOf("T") !== -1) raw = raw.split("T")[1];
    var match = /^(\d{2}):(\d{2})/.exec(raw);
    if (!match) return null;
    var hour = Number(match[1]);
    var minute = Number(match[2]);
    if (hour > 23 || minute > 59) return null;
    return hour * 60 + minute;
  }

  function formatHour(value, withSuffix) {
    var minutes = clockMinutes(value);
    if (minutes == null) return text(value);
    var hour24 = Math.floor(minutes / 60);
    var minute = minutes % 60;
    var suffix = hour24 < 12 ? "am" : "pm";
    var hour12 = hour24 % 12;
    if (hour12 === 0) hour12 = 12;
    var label = minute === 0 ? String(hour12) : hour12 + ":" + (minute < 10 ? "0" : "") + minute;
    return withSuffix ? label + suffix : label;
  }

  function formatStrip(blocks) {
    var parts = [];
    (blocks || []).forEach(function (block, index) {
      if (!block) return;
      var title = text(block.title) || "Untitled";
      var start = formatHour(block.start, index === 0);
      if (!start) {
        parts.push(title);
        return;
      }
      if (index === 0) {
        parts.push(title + " " + start);
        return;
      }
      var end = text(block.end);
      var span = end ? start + "–" + formatHour(end, false) : start + "–";
      parts.push(title + " " + span);
    });
    return parts.join(" · ");
  }

  function provenanceMarker(record) {
    if (!record) return null;
    var values = {};
    ["by", "source", "provenance"].forEach(function (key) {
      var value = text(record[key]).toLowerCase();
      if (value) values[value] = true;
    });
    if (values.llm_written) return { label: "✦ drafted", title: "Drafted by a model" };
    if (values.llm_formatted) return { label: "✦ formatted", title: "Formatted by a model" };
    return null;
  }

  function markerNode(record) {
    var marker = provenanceMarker(record);
    if (!marker) return null;
    var span = document.createElement("span");
    span.className = "provenance";
    span.textContent = marker.label;
    span.title = marker.title;
    return span;
  }

  function depIds(item) {
    if (!item || item.depends_on == null || typeof item.depends_on === "boolean") return [];
    if (typeof item.depends_on !== "string" && typeof item.depends_on.length === "number") {
      return item.depends_on.map(function (part) { return text(part); }).filter(Boolean);
    }
    return String(item.depends_on).split(",").map(function (part) { return part.trim(); }).filter(Boolean);
  }

  function isWait(item) {
    if (!item) return false;
    if (item.wait === true || item.waiting === true) return true;
    if (text(item.kind).toLowerCase() === "wait") return true;
    return text(item.type).toLowerCase() === "wait";
  }

  function waitingOn(item) {
    if (!item) return "";
    var value = text(item.reason) || text(item.wait_text);
    if (!value && isWait(item)) value = text(item.notes);
    if (!value) return "";
    if (value.toLowerCase().indexOf("waiting on ") === 0) return value.charAt(0).toUpperCase() + value.slice(1);
    return "Waiting on " + value;
  }

  function isBlocked(item, catalog) {
    if (!item) return false;
    if (text(item.status).toLowerCase() === "blocked") return true;
    if (isWait(item)) return true;
    var deps = depIds(item);
    if (!deps.length) return false;
    var others = catalog || [];
    for (var i = 0; i < deps.length; i += 1) {
      var matches = [];
      for (var j = 0; j < others.length; j += 1) {
        var other = others[j];
        if (other && other.task_id != null && String(other.task_id) === deps[i]) matches.push(other);
      }
      if (!matches.length) return true;
      for (var k = 0; k < matches.length; k += 1) if (matches[k].done !== true) return true;
    }
    return false;
  }

  function blockedLabel(item, catalog) {
    return isBlocked(item, catalog) ? "Blocked" : "";
  }

  function isPlanning(item) {
    var kind = text(item && item.type).toLowerCase();
    return kind === "planning" || kind === "plan";
  }

  function seanceAvailability(status) {
    if (status === 405) return "ready";
    if (typeof status === "number" && status >= 200 && status < 300) return "ready";
    return "off";
  }

  function workloadHours(item) {
    if (!item) return 0;
    var weekly = item.h_per_week;
    if (weekly == null || weekly === "") weekly = item.workload;
    if (weekly == null || weekly === "") weekly = item.hours;
    var number = Number(weekly);
    if (!isFinite(number)) return 0;
    if (text(item.workload_unit) === "day") return number * 7;
    return number;
  }

  function fmtHours(value) {
    if (Math.abs(value - Math.round(value)) < 1e-9) return String(Math.round(value));
    return String(Math.round(value * 10) / 10);
  }

  function freeHoursLine(used, free) {
    var over = used - free;
    var base = fmtHours(used) + " of " + fmtHours(free) + " free hours";
    if (over > 1e-9) return base + ", " + fmtHours(over) + " over";
    if (over < -1e-9) return base + ", " + fmtHours(Math.abs(over)) + " under";
    return base;
  }

  function freeHoursTotal(items, free) {
    var used = 0;
    (items || []).forEach(function (item) { used += workloadHours(item); });
    return freeHoursLine(used, free);
  }

  function relatedTasks(item, items) {
    if (!item) return [];
    var own = String(item.id);
    var ownTask = item.task_id == null ? "" : String(item.task_id);
    var intake = text(item.intake_id);
    var category = text(item.category).toLowerCase();
    var deps = {};
    depIds(item).forEach(function (id) { deps[id] = true; });
    var found = [];
    var seen = {};
    (items || []).forEach(function (other) {
      if (!other) return;
      var ident = String(other.id);
      if (ident === own || seen[ident]) return;
      var otherTask = other.task_id == null ? "" : String(other.task_id);
      var otherDeps = {};
      depIds(other).forEach(function (id) { otherDeps[id] = true; });
      var sameIntake = intake && text(other.intake_id) === intake && otherTask !== ownTask;
      var sameCategory = category && text(other.category).toLowerCase() === category && otherTask !== ownTask;
      var linked = (ownTask && otherDeps[ownTask]) || (otherTask && deps[otherTask]);
      if (!sameIntake && !sameCategory && !linked) return;
      seen[ident] = true;
      found.push({
        id: other.id,
        task_id: other.task_id,
        title: text(other.title) || "Untitled",
        version: other.version || 1
      });
    });
    return found;
  }

  function applyDecisionPatches(decision, selected) {
    var note = text(decision);
    if (!note) return [];
    var patches = [];
    (selected || []).forEach(function (item) {
      if (!item || item.id == null) return;
      var version = typeof item.version === "number" ? item.version : 1;
      patches.push({ id: item.id, fields: { notes: "Decision: " + note, base_version: version } });
    });
    return patches;
  }

  function outstanding(items, day) {
    var found = [];
    (items || []).forEach(function (item) {
      if (!item || item.done === true) return;
      var start = text(item.start);
      var end = text(item.end) || start;
      if (start && end && start <= day && day <= end) return;
      found.push(item);
    });
    return found;
  }

  function sampleLine(extra) {
    var el = document.getElementById("sample");
    if (!el) return;
    el.hidden = false;
    el.textContent = extra ? global.HorlogiumLoad.SAMPLE_LABEL + ". " + extra : global.HorlogiumLoad.SAMPLE_LABEL;
  }

  function button(className, label, onClick) {
    var node = document.createElement("button");
    node.type = "button";
    node.className = className;
    node.textContent = label;
    if (onClick) node.addEventListener("click", onClick);
    return node;
  }

  function paintTools(root, state) {
    root.replaceChildren();
    root.appendChild(button("tool", "Bring outstanding tasks into view", function () {
      state.showOutstanding = true;
      paintTodos(state);
    }));
    root.appendChild(button("tool", "Plan this day", function () {
      if (!global.HorlogiumPlan) return;
      location.href = HorlogiumPlan.pageHref("review.html", state.date);
    }));
    var seance = button("tool", state.seance === "ready" ? "Start a planning Seance" : "AI is off", function () {
      if (state.seance !== "ready") return;
      global.HorlogiumLoad.postSeance(state.date).then(function (result) {
        if (seanceAvailability(result.status) !== "ready") {
          state.seance = "off";
          paintTools(root, state);
          return;
        }
        var status = document.getElementById("status");
        if (status) status.textContent = "Seance started.";
      });
    });
    if (state.seance !== "ready") seance.disabled = true;
    root.appendChild(seance);
    root.appendChild(button("tool", "Free day", function () {
      var plan = global.HorlogiumPlan ? HorlogiumPlan.planId() : "";
      global.HorlogiumLoad.postFreeDay(state.date, plan).then(function (result) {
        var status = result ? result.status : 0;
        if (status === 409) {
          refetchDay(state);
          return;
        }
        freeDays[state.date] = true;
        state.free = true;
        if (result && result.body && Array.isArray(result.body.blocks)) state.blocks = result.body.blocks;
        if (!result || status < 200 || status >= 300) sampleLine("This choice is not saved.");
        paintDay(state);
      });
    }));
  }

  function paintBlock(block, state) {
    var row = document.createElement("article");
    row.className = "block";
    if (block.task_id != null) row.classList.add("is-task");
    var when = document.createElement("p");
    when.className = "block-when";
    var start = formatHour(block.start, true);
    var end = text(block.end);
    when.textContent = end ? start + "–" + formatHour(end, true) : start + "–";
    var title = document.createElement("h3");
    title.textContent = block.title;
    var mark = markerNode(block);
    if (mark) title.appendChild(mark);
    row.appendChild(when);
    row.appendChild(title);
    if (isBlocked(block)) {
      var flag = document.createElement("span");
      flag.className = "blocked";
      flag.textContent = "Blocked";
      title.appendChild(flag);
      var reason = waitingOn(block);
      if (reason) {
        var line = document.createElement("p");
        line.className = "waiting";
        line.textContent = reason;
        row.appendChild(line);
      }
    }
    if (block.task_id != null && !isBlocked(block)) {
      var open = button("open-steps", "Steps", function () {
        state.openTask = block;
        paintSteps(state);
      });
      open.setAttribute("aria-label", "Steps for " + block.title);
      row.appendChild(open);
    }
    return row;
  }

  function paintTimeline(state) {
    var strip = document.getElementById(state.stripId || "strip");
    var timeline = document.getElementById(state.timelineId || "timeline");
    if (strip) strip.textContent = state.free ? "Free day" : formatStrip(state.blocks);
    if (!timeline) return;
    timeline.replaceChildren();
    if (state.free && !state.blocks.length) {
      var calm = document.createElement("p");
      calm.className = "free-day";
      calm.textContent = "This day is free.";
      timeline.appendChild(calm);
      return;
    }
    if (!state.blocks.length) {
      var empty = document.createElement("p");
      empty.className = "empty-day";
      empty.textContent = "Nothing on the calendar.";
      timeline.appendChild(empty);
      return;
    }
    state.blocks.forEach(function (block) {
      timeline.appendChild(paintBlock(block, state));
    });
  }

  function paintSteps(state) {
    var root = document.getElementById("steps");
    if (!root) return;
    var block = state.openTask;
    if (!block) {
      root.hidden = true;
      root.replaceChildren();
      return;
    }
    root.hidden = false;
    root.replaceChildren();
    var heading = document.createElement("h2");
    heading.textContent = block.title;
    root.appendChild(heading);
    var list = document.createElement("ol");
    list.className = "step-list";
    (block.steps || []).forEach(function (step) {
      var li = document.createElement("li");
      var check = button("step", step.title, function () {
        var next = !step.done;
        var version = stepBaseVersion(step, block, state.schedule, state.intakeVersion);
        global.HorlogiumLoad.postCheck(block.task_id, step.id, next, version).then(function (result) {
          var status = result ? result.status : 0;
          if (status === 409) {
            refetchDay(state);
            return;
          }
          if (!result || status < 200 || status >= 300) {
            step.done = next;
            sampleLine("Checks on this page are not saved.");
          } else {
            step.done = result.body && result.body.step ? !!result.body.step.done : next;
            state.notice = "";
            if (result.body && result.body.intake && typeof result.body.intake.version === "number") {
              state.intakeVersion = result.body.intake.version;
              if (state.schedule) state.schedule.version = result.body.intake.version;
            }
          }
          paintSteps(state);
        });
      });
      if (step.done) check.classList.add("is-done");
      check.setAttribute("aria-pressed", step.done ? "true" : "false");
      var mark = markerNode(step);
      if (mark) check.appendChild(mark);
      if (step.done) {
        var tag = document.createElement("span");
        tag.className = "done-tag";
        tag.textContent = "Done";
        check.appendChild(tag);
      }
      li.appendChild(check);
      list.appendChild(li);
    });
    if (!(block.steps || []).length) {
      var none = document.createElement("p");
      none.textContent = "No steps on this block.";
      root.appendChild(none);
    }
    root.appendChild(list);
    root.appendChild(button("close-steps", "Close", function () {
      state.openTask = null;
      paintSteps(state);
    }));
  }

  function paintTodos(state) {
    var root = document.getElementById("todos");
    if (!root) return;
    root.replaceChildren();
    var heading = document.createElement("h2");
    heading.textContent = "To do";
    root.appendChild(heading);
    var items = state.items || [];
    if (state.showOutstanding) {
      var list = document.createElement("ul");
      outstanding(items, state.date).forEach(function (item) {
        var li = document.createElement("li");
        li.appendChild(document.createTextNode(item.title || "Untitled"));
        var blocked = blockedLabel(item, items);
        if (blocked) {
          var flag = document.createElement("span");
          flag.className = "blocked";
          flag.textContent = blocked;
          li.appendChild(flag);
        }
        var waiting = waitingOn(item);
        if (waiting) {
          var line = document.createElement("p");
          line.className = "waiting";
          line.textContent = waiting;
          li.appendChild(line);
        }
        li.appendChild(button("move-today", "Move to today", function () {
          if (!global.HorlogiumPlan || !state.session) return;
          HorlogiumPlan.commit(state.session, [{
            id: item.id,
            fields: { start: state.date, end: state.date },
            before: { start: item.start, end: item.end }
          }]).then(function (next) {
            state.session = next;
            state.items = next.items;
            if (next.sample) sampleLine("Edits on this page are not saved.");
            paintTodos(state);
          });
        }));
        list.appendChild(li);
      });
      root.appendChild(list);
      return;
    }
    var dayItems = items.filter(function (item) {
      return item.start && item.end && item.start <= state.date && item.end >= state.date;
    });
    var list = document.createElement("ul");
    dayItems.forEach(function (item) {
      var li = document.createElement("li");
      li.textContent = item.title || "Untitled";
      if (isBlocked(item, items)) {
        var flag = document.createElement("span");
        flag.className = "blocked";
        flag.textContent = "Blocked";
        li.appendChild(flag);
      }
      var waiting = waitingOn(item);
      if (waiting) {
        var line = document.createElement("p");
        line.className = "waiting";
        line.textContent = waiting;
        li.appendChild(line);
      }
      var mark = markerNode(item);
      if (mark) li.appendChild(mark);
      list.appendChild(li);
    });
    root.appendChild(list);
  }

  function actionLabel(record) {
    if (!record || record.id == null) return null;
    if (text(record.by).toLowerCase() === "human") return null;
    var target = text(record.target);
    var rest = target.indexOf("/") === -1 ? target : target.slice(target.indexOf("/") + 1);
    var field = text(record.field);
    var after = text(record.after);
    var summary = field && after ? field + ": " + after : (after || field);
    return { id: record.id, title: rest || "Change", summary: summary, by: record.by };
  }

  function paintAgent(state) {
    var root = document.getElementById("agent-changes");
    if (!root) return;
    var changes = [];
    (state.actions || []).forEach(function (row) {
      var labeled = actionLabel(row);
      if (labeled) changes.push(labeled);
    });
    if (!changes.length) {
      root.hidden = true;
      root.replaceChildren();
      return;
    }
    root.hidden = false;
    root.replaceChildren();
    var heading = document.createElement("h2");
    heading.textContent = "Changes by agent";
    root.appendChild(heading);
    var list = document.createElement("ul");
    changes.forEach(function (change) {
      var li = document.createElement("li");
      li.appendChild(document.createTextNode(change.title + (change.summary ? " — " + change.summary : "")));
      li.appendChild(button("undo-agent", "Undo", function () {
        global.HorlogiumLoad.postUndo(change.id).then(function (result) {
          var status = result ? result.status : 0;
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
          if (status < 200 || status >= 300) {
            sampleLine("Edits on this page are not saved.");
            return;
          }
          li.remove();
        });
      }));
      list.appendChild(li);
    });
    root.appendChild(list);
  }

  function paintDay(state) {
    var tools = document.getElementById("day-tools");
    if (state.free) {
      if (tools) tools.replaceChildren();
    } else if (tools && !state.blocks.length) {
      paintTools(tools, state);
    } else if (tools) {
      tools.replaceChildren();
    }
    paintTimeline(state);
    paintSteps(state);
    paintTodos(state);
    paintAgent(state);
    var status = document.getElementById("status");
    if (status) {
      status.classList.remove("is-error");
      status.textContent = state.notice ? state.notice : (state.free ? "Free day." : (state.blocks.length ? "" : "Nothing on this day."));
    }
    if (global.HorlogiumPlan && state.date) {
      var when = document.getElementById("when");
      if (when) when.textContent = HorlogiumPlan.formatDay(HorlogiumPlan.parseIso(state.date));
      var dayHref = HorlogiumPlan.pageHref.bind(HorlogiumPlan);
      var year = document.getElementById("year-link");
      var week = document.getElementById("week-link");
      var review = document.getElementById("review-link");
      if (year) year.href = dayHref("year.html", state.date);
      if (week) week.href = dayHref("week.html", state.date);
      if (review) review.href = dayHref("review.html", state.date);
    }
  }

  function mountDay() {
    var date = global.HorlogiumPlan ? HorlogiumPlan.iso(HorlogiumPlan.selectedDate()) : "";
    var state = {
      date: date,
      blocks: [],
      items: [],
      actions: [],
      seance: "off",
      schedule: null,
      intakeVersion: null,
      notice: "",
      free: !!freeDays[date],
      showOutstanding: false,
      openTask: null,
      sample: false
    };
    var lanes = document.getElementById("lanes");
    var list = document.getElementById("list");
    if (lanes) lanes.hidden = true;
    if (list) list.hidden = true;
    global.HorlogiumLoad.probeSeance().then(function (status) {
      state.seance = seanceAvailability(status);
      if (!state.blocks.length && !state.free) paintTools(document.getElementById("day-tools"), state);
    });
    var plan = global.HorlogiumPlan ? HorlogiumPlan.planId() : "";
    global.HorlogiumLoad.getScheduleDay(date, plan).then(function (result) {
      applyDay(state, result.body || { blocks: [] });
      state.sample = !!result.sample;
      if (result.sample) sampleLine("Checks on this page are not saved.");
      paintDay(state);
    });
    global.HorlogiumLoad.getFreeHours(plan).then(function (result) {
      if (result && typeof result.version === "number") state.intakeVersion = result.version;
    });
    if (global.HorlogiumPlan) {
      var from = HorlogiumPlan.iso(HorlogiumPlan.addDays(HorlogiumPlan.parseIso(date), -7));
      var to = HorlogiumPlan.iso(HorlogiumPlan.addDays(HorlogiumPlan.parseIso(date), 90));
      HorlogiumPlan.loadRange(HorlogiumPlan.planId(), from, to).then(function (session) {
        state.session = session;
        state.items = session.allItems || session.items || [];
        paintTodos(state);
      });
    }
    global.HorlogiumLoad.getAgentChanges().then(function (result) {
      state.actions = result.actions || [];
      paintAgent(state);
    });
    global.HorlogiumHome._dayState = state;
  }

  function stepBaseVersion(step, task, schedule, intakeVersion) {
    function pick(source) {
      if (!source) return null;
      if (typeof source.base_version === "number") return source.base_version;
      if (typeof source.version === "number") return source.version;
      return null;
    }
    var found = pick(step);
    if (found == null) found = pick(task);
    if (found == null) found = pick(schedule);
    if (found == null && typeof intakeVersion === "number") found = intakeVersion;
    return found;
  }

  function applyDay(state, body) {
    state.schedule = body || {};
    state.blocks = (body && body.blocks) || [];
    if (body && typeof body.version === "number") state.intakeVersion = body.version;
    if (body && body.free === true) {
      state.free = true;
      if (state.date) freeDays[state.date] = true;
    } else if (body && body.free === false) {
      state.free = !!(state.date && freeDays[state.date]);
    }
  }

  function refetchDay(state) {
    state.notice = "Changed elsewhere.";
    var plan = global.HorlogiumPlan ? HorlogiumPlan.planId() : "";
    global.HorlogiumLoad.getScheduleDay(state.date, plan).then(function (result) {
      applyDay(state, result.body || { blocks: [] });
      paintDay(state);
    });
    global.HorlogiumLoad.getFreeHours(plan).then(function (result) {
      if (result && typeof result.version === "number") state.intakeVersion = result.version;
    });
  }

  function weekLine(block) {
    var clock = "";
    if (!(text(block.bucket) && !text(block.start))) {
      var start = formatHour(block.start, true);
      if (start) {
        clock = " " + (text(block.end) ? start + "–" + formatHour(block.end, true) : start + "–");
      }
    }
    var extra = "";
    if (isBlocked(block)) extra = " Blocked" + (waitingOn(block) ? " · " + waitingOn(block) : "");
    return block.title + clock + extra;
  }

  function groupWeek(body, start) {
    body = body || {};
    var resolution = text(body.resolution) || "hour";
    var monday = text(body.start) || text(start);
    var dates = Array.isArray(body.dates) ? body.dates.filter(Boolean).slice() : [];
    if (!dates.length && monday && global.HorlogiumPlan) {
      HorlogiumPlan.eachIso(monday, HorlogiumPlan.iso(HorlogiumPlan.addDays(HorlogiumPlan.parseIso(monday), 6))).forEach(function (iso) {
        dates.push(iso);
      });
    }
    var blocks = Array.isArray(body.blocks) ? body.blocks : [];
    var freeSet = {};
    (Array.isArray(body.free_days) ? body.free_days : []).forEach(function (iso) {
      freeSet[text(iso).slice(0, 10)] = true;
    });
    if (resolution === "week" || resolution === "month") {
      var order = [];
      var grouped = {};
      blocks.forEach(function (block) {
        var key = text(block && block.bucket);
        if (!grouped[key]) {
          grouped[key] = [];
          order.push(key);
        }
        grouped[key].push(block);
      });
      return {
        resolution: resolution,
        dates: dates,
        days: [],
        buckets: order.map(function (key) { return { bucket: key, blocks: grouped[key] }; })
      };
    }
    var byDate = {};
    blocks.forEach(function (block) {
      var key = text(block && block.date).slice(0, 10);
      if (!byDate[key]) byDate[key] = [];
      byDate[key].push(block);
    });
    return {
      resolution: resolution,
      dates: dates,
      days: dates.map(function (iso) {
        return { date: iso, blocks: byDate[iso] || [], free: !!freeSet[iso] };
      }),
      buckets: []
    };
  }

  function paintWeek(state) {
    var root = document.getElementById("week-schedule");
    if (!root) return;
    root.replaceChildren();
    var lanes = document.getElementById("lanes");
    if (lanes) lanes.hidden = true;
    (state.days || []).forEach(function (day) {
      var section = document.createElement("section");
      section.className = "week-day";
      var heading = document.createElement("h2");
      heading.textContent = day.date;
      section.appendChild(heading);
      var marked = !!(day.free || freeDays[day.date]);
      if (marked && !(day.blocks || []).length) {
        var calm = document.createElement("p");
        calm.className = "free-day";
        calm.textContent = "This day is free.";
        section.appendChild(calm);
      } else if (!(day.blocks || []).length) {
        var empty = document.createElement("p");
        empty.className = "empty-day";
        empty.textContent = "Nothing on the calendar.";
        section.appendChild(empty);
        var tools = document.createElement("div");
        tools.className = "day-tools";
        tools.appendChild(button("tool", "Bring outstanding tasks into view", function () {
          location.href = HorlogiumPlan.pageHref("today.html", day.date);
        }));
        tools.appendChild(button("tool", "Plan this day", function () {
          location.href = HorlogiumPlan.pageHref("review.html", day.date);
        }));
        var seance = button("tool", state.seance === "ready" ? "Start a planning Seance" : "AI is off");
        if (state.seance !== "ready") seance.disabled = true;
        tools.appendChild(seance);
        tools.appendChild(button("tool", "Free day", function () {
          global.HorlogiumLoad.postFreeDay(day.date, state.plan || "").then(function (result) {
            var status = result ? result.status : 0;
            if (status === 409) {
              var note = document.getElementById("status");
              if (note) note.textContent = "Changed elsewhere.";
              if (state.reload) state.reload();
              return;
            }
            freeDays[day.date] = true;
            day.free = true;
            if (!result || status < 200 || status >= 300) sampleLine("This choice is not saved.");
            paintWeek(state);
          });
        }));
        section.appendChild(tools);
      } else {
        if (marked) {
          var calmDay = document.createElement("p");
          calmDay.className = "free-day";
          calmDay.textContent = "This day is free.";
          section.appendChild(calmDay);
        }
        var strip = document.createElement("p");
        strip.className = "strip";
        strip.textContent = formatStrip(day.blocks);
        section.appendChild(strip);
        var list = document.createElement("div");
        list.className = "timeline";
        day.blocks.forEach(function (block) {
          var row = document.createElement("p");
          row.className = "block";
          row.textContent = weekLine(block);
          list.appendChild(row);
        });
        section.appendChild(list);
      }
      root.appendChild(section);
    });
    (state.buckets || []).forEach(function (bucket) {
      var section = document.createElement("section");
      section.className = "week-day week-bucket";
      var heading = document.createElement("h2");
      heading.textContent = bucket.bucket || "Unbucketed";
      section.appendChild(heading);
      var list = document.createElement("div");
      list.className = "timeline";
      (bucket.blocks || []).forEach(function (block) {
        var row = document.createElement("p");
        row.className = "block";
        row.textContent = weekLine(block);
        list.appendChild(row);
      });
      section.appendChild(list);
      root.appendChild(section);
    });
  }

  function mountWeek() {
    var day = global.HorlogiumPlan ? HorlogiumPlan.selectedDate() : new Date();
    var bounds = global.HorlogiumPlan ? HorlogiumPlan.weekBounds(day) : { start: day };
    var start = global.HorlogiumPlan ? HorlogiumPlan.iso(bounds.start) : "";
    var plan = global.HorlogiumPlan ? HorlogiumPlan.planId() : "";
    var state = { days: [], buckets: [], seance: "off", plan: plan, start: start };
    global.HorlogiumLoad.probeSeance().then(function (status) {
      state.seance = seanceAvailability(status);
      paintWeek(state);
    });
    function loadWeek() {
      global.HorlogiumLoad.getScheduleWeek(start, plan).then(function (result) {
        var grouped = groupWeek(result.body || {}, start);
        state.days = grouped.days;
        state.buckets = grouped.buckets;
        (state.days || []).forEach(function (day) {
          if (day.free) freeDays[day.date] = true;
        });
        if (result.sample) sampleLine("");
        paintWeek(state);
      });
    }
    state.reload = loadWeek;
    loadWeek();
  }

  function dialogParts() {
    var shade = document.getElementById("decide-shade");
    var root = document.getElementById("decide");
    if (!shade) {
      shade = document.createElement("div");
      shade.id = "decide-shade";
      shade.className = "modal-shade";
      shade.hidden = true;
      document.body.appendChild(shade);
    }
    if (!root) {
      root = document.createElement("div");
      root.id = "decide";
      shade.appendChild(root);
    }
    root.className = "dialog";
    root.setAttribute("role", "dialog");
    root.setAttribute("aria-modal", "true");
    root.setAttribute("aria-labelledby", "decide-title");
    if (root.parentNode !== shade) shade.appendChild(root);
    return { shade: shade, root: root };
  }

  function focusables(root) {
    return [].filter.call(root.querySelectorAll("button, textarea, input, select, a"), function (node) {
      return !node.disabled && node.offsetParent !== null;
    });
  }

  function askDecision(item, items) {
    if (!isPlanning(item)) return;
    var parts = dialogParts();
    var shade = parts.shade;
    var root = parts.root;
    var previous = document.activeElement;
    function close() {
      shade.hidden = true;
      if (shade._onKey) document.removeEventListener("keydown", shade._onKey, true);
      if (shade._onFocus) document.removeEventListener("focusin", shade._onFocus, true);
      shade._onKey = null;
      shade._onFocus = null;
      if (previous && previous.focus) previous.focus();
    }
    shade._onKey = function (event) {
      if (shade.hidden) return;
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        close();
        return;
      }
      if (event.key !== "Tab") return;
      var list = focusables(root);
      if (!list.length) return;
      var first = list[0];
      var last = list[list.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };
    shade._onFocus = function (event) {
      if (shade.hidden || root.contains(event.target)) return;
      var list = focusables(root);
      if (list.length) list[0].focus();
    };
    document.addEventListener("keydown", shade._onKey, true);
    document.addEventListener("focusin", shade._onFocus, true);
    root.replaceChildren();
    var bar = document.createElement("div");
    bar.className = "titlebar";
    var closeBox = document.createElement("button");
    closeBox.type = "button";
    closeBox.className = "close-box";
    closeBox.setAttribute("aria-label", "Close");
    closeBox.addEventListener("click", close);
    var title = document.createElement("span");
    title.id = "decide-title";
    title.className = "title-knockout";
    title.textContent = "Planning done";
    bar.appendChild(closeBox);
    bar.appendChild(title);
    root.appendChild(bar);
    var form = document.createElement("form");
    form.className = "window-body";
    var prompt = document.createElement("p");
    prompt.className = "prompt";
    prompt.textContent = "What did you decide?";
    var input = document.createElement("textarea");
    input.className = "decision-input";
    input.rows = 3;
    input.setAttribute("aria-label", "What did you decide?");
    var actions = document.createElement("div");
    actions.className = "dialog-actions";
    var save = button("save-decision is-default", "Save");
    save.type = "submit";
    var cancel = button("cancel-decision", "Cancel", close);
    actions.appendChild(save);
    actions.appendChild(cancel);
    form.appendChild(prompt);
    form.appendChild(input);
    form.appendChild(actions);
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      var decision = text(input.value);
      if (!decision) return;
      var taskId = item.task_id != null ? item.task_id : item.id;
      global.HorlogiumLoad.postDecision(taskId, decision).then(function (result) {
        if (!result || result.state !== "ok") {
          global.HorlogiumLoad.patchItem(item.id, {
            notes: decision,
            base_version: item.version || 1
          }).then(function (patched) {
            if (!patched || patched.status < 200 || patched.status >= 300) sampleLine("Edits on this page are not saved.");
          });
        }
        offerRelated(form, item, items || [], decision, close);
      });
    });
    root.appendChild(form);
    shade.hidden = false;
    input.focus();
  }

  function offerRelated(body, item, items, decision, close) {
    var old = body.querySelector(".related");
    if (old) old.remove();
    var related = relatedTasks(item, items);
    var box = document.createElement("fieldset");
    box.className = "related";
    var legend = document.createElement("legend");
    legend.textContent = "Update related tasks?";
    box.appendChild(legend);
    if (!related.length) {
      var none = document.createElement("p");
      none.textContent = "No related tasks.";
      box.appendChild(none);
    }
    related.forEach(function (row) {
      var line = document.createElement("label");
      var check = document.createElement("input");
      check.type = "checkbox";
      check.value = String(row.id);
      check.dataset.id = String(row.id);
      line.appendChild(check);
      line.appendChild(document.createTextNode(" " + row.title));
      box.appendChild(line);
    });
    var apply = button("apply-decision", "Apply", function () {
      var selected = [];
      box.querySelectorAll("input[type=checkbox]").forEach(function (check) {
        if (!check.checked) return;
        for (var i = 0; i < related.length; i += 1) {
          if (String(related[i].id) === check.dataset.id) selected.push(related[i]);
        }
      });
      var patches = applyDecisionPatches(decision, selected);
      var chain = Promise.resolve();
      patches.forEach(function (patch) {
        chain = chain.then(function () { return global.HorlogiumLoad.patchItem(patch.id, patch.fields); });
      });
      chain.then(close);
    });
    var skip = button("skip-decision", "Skip", close);
    box.appendChild(apply);
    box.appendChild(skip);
    body.appendChild(box);
  }

  global.HorlogiumHome = {
    formatHour: formatHour,
    formatStrip: formatStrip,
    provenanceMarker: provenanceMarker,
    isBlocked: isBlocked,
    groupWeek: groupWeek,
    stepBaseVersion: stepBaseVersion,
    actionLabel: actionLabel,
    blockedLabel: blockedLabel,
    waitingOn: waitingOn,
    isPlanning: isPlanning,
    seanceAvailability: seanceAvailability,
    workloadHours: workloadHours,
    freeHoursLine: freeHoursLine,
    freeHoursTotal: freeHoursTotal,
    relatedTasks: relatedTasks,
    applyDecisionPatches: applyDecisionPatches,
    outstanding: outstanding,
    mountDay: mountDay,
    mountWeek: mountWeek,
    askDecision: askDecision
  };
})(window);
