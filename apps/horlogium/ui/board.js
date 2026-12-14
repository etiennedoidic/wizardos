/* Category lanes and the year stack. Types are a monospace tag and a
   border, never a colour. Lane names lead with category_rank. */
(function (global) {
  "use strict";

  var TAGS = [
    { kind: "plan", label: "PLAN", letter: "P" },
    { kind: "task", label: "TASK", letter: "T" },
    { kind: "sprint", label: "SPRINT", letter: "S" },
    { kind: "repeat", label: "REPEAT", letter: "R" },
    { kind: "wait", label: "WAIT", letter: "W" }
  ];

  function typeOf(item) {
    if (item.waiting || item.wait === true) return "wait";
    var type = String(item.type || "").trim().toLowerCase();
    if (type === "wait") return "wait";
    if (type === "planning" || type === "plan") return "plan";
    if (type === "sprint") return "sprint";
    if (type === "recurring") return "repeat";
    return "task";
  }

  function tagLabel(kind) {
    for (var i = 0; i < TAGS.length; i += 1) {
      if (TAGS[i].kind === kind) return TAGS[i].label;
    }
    return "TASK";
  }

  function countsFor(items) {
    var counts = { plan: 0, task: 0, sprint: 0, repeat: 0, wait: 0 };
    var seen = {};
    items.forEach(function (item) {
      if (seen[item.id]) return;
      seen[item.id] = true;
      counts[typeOf(item)] += 1;
    });
    return counts;
  }

  function countText(counts) {
    var parts = [];
    TAGS.forEach(function (tag) {
      if (counts[tag.kind]) parts.push(tag.letter + counts[tag.kind]);
    });
    return parts.join(" ");
  }

  function renderLegend(root, items) {
    if (!root) return;
    var counts = countsFor(items);
    root.classList.add("type-legend");
    root.replaceChildren();
    TAGS.forEach(function (tag) {
      var li = document.createElement("li");
      var mark = document.createElement("span");
      mark.className = "tag kind-" + tag.kind;
      mark.textContent = tag.label;
      li.appendChild(mark);
      var count = document.createElement("span");
      count.className = "count";
      count.textContent = String(counts[tag.kind]);
      li.appendChild(count);
      root.appendChild(li);
    });
  }

  function flaggedOn(conflicts, date) {
    var ids = {};
    (conflicts || []).forEach(function (row) {
      if (!date || row.date === date) ids[row.flagged_id] = row.note;
    });
    return ids;
  }

  function runMap(items) {
    var map = {};
    if (!global.HorlogiumPlan || !global.HorlogiumPlan.planningRuns) return map;
    global.HorlogiumPlan.planningRuns(items).forEach(function (run) {
      run.days.forEach(function (day) {
        if (!map[day.date]) map[day.date] = [];
        map[day.date].push({ run: run, day: day });
      });
    });
    return map;
  }

  function inLane(run, lane) {
    for (var i = 0; i < run.pieces.length; i += 1) {
      if (String(run.pieces[i].category || "") === String(lane.item.category || "")) return true;
    }
    return false;
  }

  function dayMark(marks, item) {
    for (var i = 0; i < marks.length; i += 1) {
      if (String(marks[i].day.item_id) === String(item.id)) return marks[i];
    }
    return null;
  }

  function paintRun(cell, marks) {
    marks.forEach(function (mark) {
      cell.classList.add(mark.day.role === "wait" ? "run-wait" : "run-session");
      if (mark.day.edge === "start" || mark.day.edge === "both") cell.classList.add("run-start");
      if (mark.day.edge === "end" || mark.day.edge === "both") cell.classList.add("run-end");
    });
  }

  function runLabel(mark) {
    var text = mark.day.label;
    if (mark.day.role === "session" && mark.day.index === 1 && mark.run.scrolls > 0) {
      text += " · " + mark.run.scrolls + (mark.run.scrolls === 1 ? " scroll" : " scrolls");
    }
    return text;
  }

  function itemNode(item, date, conflicts, mark, items) {
    var kind = typeOf(item);
    var art = document.createElement("article");
    art.className = "item kind-" + kind + (item.done ? " is-done" : "");
    art.dataset.id = item.id;
    art.dataset.date = date;

    var grip = document.createElement("button");
    grip.type = "button";
    grip.className = "grip";
    grip.textContent = "⠇";
    grip.setAttribute("aria-label", "Drag " + item.title);
    art.appendChild(grip);

    var main = document.createElement("div");
    main.className = "item-main";
    var tag = document.createElement("span");
    tag.className = "tag kind-" + kind;
    tag.textContent = tagLabel(kind);
    main.appendChild(tag);
    var title = document.createElement("span");
    title.className = "item-title";
    title.textContent = item.title;
    main.appendChild(title);
    var done = document.createElement("span");
    done.className = "done-tag";
    done.textContent = "Done";
    done.hidden = !item.done;
    main.appendChild(done);
    var flags = flaggedOn(conflicts, date);
    if (flags[item.id]) {
      var flag = document.createElement("span");
      flag.className = "flag";
      flag.textContent = "Flagged";
      main.appendChild(flag);
    }
    var meta = document.createElement("p");
    meta.className = "meta";
    meta.textContent = global.HorlogiumPlan.itemMeta(item);
    main.appendChild(meta);
    if (mark) {
      var run = document.createElement("p");
      run.className = "run-label";
      run.textContent = runLabel(mark);
      main.appendChild(run);
    }
    fillStartsAfter(main, item, items);
    if (item.notice) {
      var note = document.createElement("p");
      note.className = "item-note";
      note.setAttribute("aria-live", "polite");
      note.textContent = item.notice;
      main.appendChild(note);
    }
    art.appendChild(main);

    var actions = document.createElement("div");
    actions.className = "item-actions";
    actions.appendChild(iconButton("nudge-up", "Up", "Move " + item.title + " up"));
    actions.appendChild(iconButton("nudge-down", "Down", "Move " + item.title + " down"));
    var move = iconButton("move", "Move to…", "Move " + item.title + " to another day or week");
    actions.appendChild(move);
    var check = iconButton("check", item.done ? "Done" : "Mark done", item.done ? item.title + " is done" : "Mark " + item.title + " done");
    check.setAttribute("aria-pressed", item.done ? "true" : "false");
    actions.appendChild(check);
    var box = document.createElement("span");
    box.className = "tick";
    box.setAttribute("aria-hidden", "true");
    box.textContent = item.done ? "✓" : "";
    actions.appendChild(box);
    art.appendChild(actions);
    return art;
  }

  function fillStartsAfter(parent, item, items) {
    var rows = global.HorlogiumPlan.predecessorLabels
      ? global.HorlogiumPlan.predecessorLabels(item, items)
      : [];
    if (!rows.length) return;
    var hint = document.createElement("p");
    hint.className = "starts-after";
    hint.appendChild(document.createTextNode("Starts after "));
    rows.forEach(function (row, index) {
      if (index) hint.appendChild(document.createTextNode(", "));
      if (row.end) {
        var link = document.createElement("a");
        link.href = global.HorlogiumPlan.pageHref("today.html", row.end);
        link.textContent = row.title;
        hint.appendChild(link);
      } else {
        hint.appendChild(document.createTextNode(row.title));
      }
    });
    parent.appendChild(hint);
  }

  function iconButton(className, text, label) {
    var button = document.createElement("button");
    button.type = "button";
    button.className = className;
    button.textContent = text;
    button.setAttribute("aria-label", label);
    return button;
  }

  function covering(items, date) {
    return items.filter(function (item) {
      return item.start <= date && item.end >= date;
    }).sort(global.HorlogiumPlan.compareItems);
  }

  function lanesFor(items) {
    var map = {};
    var list = [];
    items.forEach(function (item) {
      var key = String(item.category_rank) + "\t" + String(item.category || "");
      if (!map[key]) {
        map[key] = { key: key, item: item, items: [] };
        list.push(map[key]);
      }
      map[key].items.push(item);
    });
    list.sort(function (a, b) {
      return global.HorlogiumPlan.compareItems(
        { rank: 0, goal_rank: 0, category_rank: a.item.category_rank, title: a.item.category, id: a.key },
        { rank: 0, goal_rank: 0, category_rank: b.item.category_rank, title: b.item.category, id: b.key }
      );
    });
    return list;
  }

  function renderLanes(root, opts) {
    root.replaceChildren();
    var days = opts.days || [];
    root.style.setProperty("--days", String(Math.max(days.length, 1)));
    var items = opts.items || [];
    var runs = runMap(items);
    var lanes = lanesFor(items);
    var pageSize = opts.pageSize || 0;
    var pages = pageSize ? Math.max(1, Math.ceil(lanes.length / pageSize)) : 1;
    var page = opts.page || 0;
    if (page >= pages) page = pages - 1;
    if (page < 0) page = 0;
    var shown = pageSize ? lanes.slice(page * pageSize, page * pageSize + pageSize) : lanes;

    var head = document.createElement("div");
    head.className = "cols";
    head.appendChild(document.createElement("div"));
    days.forEach(function (date) {
      var cell = document.createElement("div");
      cell.className = "colhead";
      cell.dataset.drop = date;
      var parsed = global.HorlogiumPlan.parseIso(date);
      var dow = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
      var text = parsed ? dow[(parsed.getDay() + 6) % 7] + " " + parsed.getDate() : date;
      cell.appendChild(document.createTextNode(text));
      if (opts.selected && opts.selected === date) {
        var picked = document.createElement("span");
        picked.className = "picked";
        picked.textContent = "Selected";
        cell.appendChild(picked);
        cell.classList.add("is-selected");
      }
      (opts.conflicts || []).forEach(function (row) {
        if (row.date !== date) return;
        var note = document.createElement("p");
        note.className = "note";
        note.textContent = row.note;
        cell.appendChild(note);
      });
      head.appendChild(cell);
    });
    root.appendChild(head);

    if (!shown.length) {
      var empty = document.createElement("p");
      empty.className = "empty";
      empty.textContent = "Nothing in this range.";
      root.appendChild(empty);
    }

    shown.forEach(function (lane) {
      var section = document.createElement("section");
      section.className = "lane";
      var title = document.createElement("h3");
      title.className = "lane-label";
      title.appendChild(document.createTextNode(global.HorlogiumPlan.laneName(lane.item)));
      var tally = document.createElement("span");
      tally.className = "lane-counts";
      tally.textContent = countText(countsFor(lane.items));
      title.appendChild(tally);
      section.appendChild(title);
      var grid = document.createElement("div");
      grid.className = "lane-days";
      days.forEach(function (date) {
        var cell = document.createElement("div");
        cell.className = "cell";
        cell.dataset.drop = date;
        if (opts.selected && opts.selected === date) cell.classList.add("is-selected");
        var marks = (runs[date] || []).filter(function (mark) { return inLane(mark.run, lane); });
        paintRun(cell, marks);
        covering(lane.items, date).forEach(function (item) {
          cell.appendChild(itemNode(item, date, opts.conflicts, dayMark(marks, item), items));
        });
        if (!cell.querySelector(".item") && marks.length) {
          var gap = document.createElement("p");
          gap.className = "run-label";
          gap.textContent = runLabel(marks[0]);
          cell.appendChild(gap);
        }
        grid.appendChild(cell);
      });
      section.appendChild(grid);
      root.appendChild(section);
    });
    return { lanes: lanes.length, pages: pages, page: page };
  }

  function renderStack(root, opts) {
    root.replaceChildren();
    var items = (opts.items || []).slice().sort(function (a, b) {
      if (a.start < b.start) return -1;
      if (a.start > b.start) return 1;
      return global.HorlogiumPlan.compareItems(a, b);
    });
    var groups = [];
    var index = {};
    items.forEach(function (item) {
      var start = global.HorlogiumPlan.parseIso(item.start);
      var label = start ? global.HorlogiumPlan.formatMonthLabel(start) : "Undated";
      if (!index[label]) {
        index[label] = { label: label, items: [] };
        groups.push(index[label]);
      }
      index[label].items.push(item);
    });
    var paging = opts.pageSize > 0;
    var pages = paging ? Math.max(1, groups.length) : 1;
    var page = opts.page || 0;
    if (page >= pages) page = pages - 1;
    if (page < 0) page = 0;
    var shown = paging ? groups.slice(page, page + 1) : groups;
    shown.forEach(function (group) {
      var section = document.createElement("section");
      section.className = "month";
      var heading = document.createElement("h2");
      heading.textContent = group.label;
      section.appendChild(heading);
      var lanes = lanesFor(group.items);
      lanes.forEach(function (lane) {
        var block = document.createElement("div");
        block.className = "stack-lane";
        var title = document.createElement("h3");
        title.textContent = global.HorlogiumPlan.laneName(lane.item);
        var tally = document.createElement("span");
        tally.className = "lane-counts";
        tally.textContent = countText(countsFor(lane.items));
        title.appendChild(tally);
        block.appendChild(title);
        var runs = runMap(opts.items || []);
        lane.items.slice().sort(global.HorlogiumPlan.compareItems).forEach(function (item) {
          var marks = (runs[item.start] || []).filter(function (mark) { return inLane(mark.run, lane); });
          block.appendChild(itemNode(item, item.start, opts.conflicts, dayMark(marks, item), opts.items || []));
        });
        section.appendChild(block);
      });
      root.appendChild(section);
    });
    if (!shown.length) {
      var empty = document.createElement("p");
      empty.className = "empty";
      empty.textContent = "Nothing in this range.";
      root.appendChild(empty);
    }
    return { groups: groups.length, pages: pages, page: page };
  }

  function markRuns(root, items) {
    if (!root) return;
    root.querySelectorAll(".day").forEach(function (cell) {
      cell.classList.remove("run-session", "run-wait", "run-start", "run-end");
    });
    var runs = runMap(items);
    Object.keys(runs).forEach(function (date) {
      var cell = root.querySelector('.day[data-date="' + date + '"]');
      if (!cell) return;
      paintRun(cell, runs[date]);
    });
  }

  global.HorlogiumBoard = {
    typeOf: typeOf,
    renderLegend: renderLegend,
    renderLanes: renderLanes,
    renderStack: renderStack,
    markRuns: markRuns
  };
})(window);
