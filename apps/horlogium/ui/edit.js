/* Pointer drag (mouse, touch, pen) and keyboard drag.
   HTML5 dragstart is not used: it does not fire for touch.
   Space or Enter picks an item up, arrows move it, Enter drops,
   Escape cancels. Move to… is on every item and does not need a drag.
   Announcements go to #live (aria-live) and stay on screen. */
(function (global) {
  "use strict";

  var api = null;
  var carry = null;
  var pointer = null;
  var suppressClick = false;
  var dialog = null;
  var dialogReturn = null;

  function live(text) {
    var node = document.getElementById("live");
    if (node) node.textContent = text;
  }

  function sameId(a, b) {
    return String(a) === String(b);
  }

  function itemById(id) {
    return api && api.item(id);
  }

  function allItems() {
    return api && api.items ? api.items() : [];
  }

  function afterCommit(session, fallback) {
    if (session && session.announce) live(session.announce);
    else live(fallback);
  }

  function dates() {
    if (!api) return [];
    var seen = [];
    api.root.querySelectorAll("[data-drop]").forEach(function (node) {
      if (seen.indexOf(node.dataset.drop) === -1) seen.push(node.dataset.drop);
    });
    return seen;
  }

  function itemsOn(date) {
    return api.itemsOn(date).slice().sort(global.HorlogiumPlan.compareItems);
  }

  function clearMarks() {
    api.root.querySelectorAll(".is-carrying, .is-target, .is-slot").forEach(function (node) {
      node.classList.remove("is-carrying", "is-target", "is-slot");
    });
  }

  function paintCarry() {
    if (!api || !api.root) return;
    clearMarks();
    if (!carry) return;
    api.root.querySelectorAll('.item[data-id="' + cssEscape(carry.id) + '"]').forEach(function (node) {
      node.classList.add("is-carrying");
    });
    api.root.querySelectorAll('[data-drop="' + carry.date + '"]').forEach(function (node) {
      node.classList.add("is-target");
    });
    var nodes = api.root.querySelectorAll('.item[data-date="' + carry.date + '"]');
    var seen = [];
    var at = 0;
    Array.prototype.forEach.call(nodes, function (node) {
      if (seen.indexOf(node.dataset.id) !== -1) return;
      seen.push(node.dataset.id);
      if (at === carry.index) node.classList.add("is-slot");
      at += 1;
    });
  }

  function cssEscape(value) {
    return String(value).replace(/\\/g, "\\\\").replace(/"/g, '\\"');
  }

  function describe(item, date, index) {
    var when = global.HorlogiumPlan.parseIso(date);
    var day = when ? global.HorlogiumPlan.formatWhen(when) : date;
    return item.title + ", over " + day + ", position " + (index + 1) + ". Enter drops. Escape cancels.";
  }

  function pickup(id, date, index, via) {
    var item = itemById(id);
    if (!item) return;
    var list = itemsOn(date);
    var at = index;
    if (at == null) {
      at = 0;
      for (var i = 0; i < list.length; i += 1) {
        if (sameId(list[i].id, id)) at = i;
      }
    }
    carry = { id: id, date: date, index: at, originDate: date, originIndex: at, via: via || "key" };
    paintCarry();
    var grip = api.root.querySelector('.item[data-id="' + cssEscape(id) + '"] .grip');
    if (grip) grip.setAttribute("aria-pressed", "true");
    live("Picked up " + item.title + ". Arrow keys move. Enter drops. Escape cancels.");
  }

  function cancel() {
    carry = null;
    if (api && api.root) {
      api.root.querySelectorAll(".grip[aria-pressed='true']").forEach(function (node) {
        node.setAttribute("aria-pressed", "false");
      });
      clearMarks();
    }
    live("Cancelled.");
  }

  function rankPatches(ordered) {
    var patches = [];
    ordered.forEach(function (item, index) {
      var rank = (index + 1) * 10;
      if (Number(item.rank) !== rank) {
        patches.push({ id: item.id, fields: { rank: rank }, before: { rank: item.rank } });
      }
    });
    return patches;
  }

  function patchesFor(snapshot) {
    var item = itemById(snapshot.id);
    if (!item) return [];
    if (snapshot.date === snapshot.originDate && snapshot.index === snapshot.originIndex) return [];
    var patches = [];
    var moving = snapshot.date !== item.start;
    var start = global.HorlogiumPlan.parseIso(item.start);
    var end = global.HorlogiumPlan.parseIso(item.end);
    var dest = global.HorlogiumPlan.parseIso(snapshot.date);
    if (moving && dest) {
      var shifted = global.HorlogiumPlan.shiftRun(allItems(), item.id, dest);
      if (shifted && shifted.length) {
        patches = shifted;
      } else if (start && end) {
        var span = global.HorlogiumPlan.moveSpan(start, end, dest);
        if (span) {
          patches.push({
            id: item.id,
            fields: { start: global.HorlogiumPlan.iso(span.start), end: global.HorlogiumPlan.iso(span.end) },
            before: { start: item.start, end: item.end }
          });
        }
      }
    }
    var ordered = itemsOn(snapshot.date).filter(function (row) { return !sameId(row.id, item.id); });
    var index = snapshot.index;
    if (index < 0) index = 0;
    if (index > ordered.length) index = ordered.length;
    var placed = {
      id: item.id,
      rank: item.rank,
      goal_rank: item.goal_rank,
      category_rank: item.category_rank,
      title: item.title
    };
    ordered.splice(index, 0, placed);
    return patches.concat(rankPatches(ordered));
  }

  function dropCarry() {
    if (!carry) return;
    var snapshot = carry;
    var item = itemById(snapshot.id);
    carry = null;
    if (api && api.root) {
      api.root.querySelectorAll(".grip[aria-pressed='true']").forEach(function (node) {
        node.setAttribute("aria-pressed", "false");
      });
      clearMarks();
    }
    var patches = patchesFor(snapshot);
    if (!patches.length) {
      live("Cancelled.");
      return;
    }
    api.commit(patches, false).then(function (session) {
      var title = item ? item.title : "Item";
      afterCommit(session, "Moved " + title + ".");
    }, function (err) {
      live(err && err.message ? err.message : "The change was not saved.");
    });
  }

  function nudge(id, date, direction) {
    var list = itemsOn(date);
    var index = -1;
    for (var i = 0; i < list.length; i += 1) if (sameId(list[i].id, id)) index = i;
    var next = index + direction;
    if (index < 0 || next < 0 || next >= list.length) {
      live("Already at the end of the day.");
      return;
    }
    var ordered = list.slice();
    var swapped = ordered[index];
    ordered[index] = ordered[next];
    ordered[next] = swapped;
    var patches = rankPatches(ordered);
    if (!patches.length) return;
    api.commit(patches, false).then(function () {
      live("Reordered " + swapped.title + ".");
    }, function (err) {
      live(err && err.message ? err.message : "The change was not saved.");
    });
  }

  function toggleDone(id) {
    var item = itemById(id);
    if (!item) return;
    var markingDone = !item.done;
    api.commit([{ id: id, fields: { done: !item.done }, before: { done: item.done } }], false).then(function () {
      live(item.done ? "Marked " + item.title + " not done." : "Marked " + item.title + " done.");
      var kind = String(item.type || "").trim().toLowerCase();
      if (markingDone && (kind === "planning" || kind === "plan") && window.HorlogiumHome) {
        HorlogiumHome.askDecision(item, api.items ? api.items() : []);
      }
    }, function (err) {
      live(err && err.message ? err.message : "The change was not saved.");
    });
  }

  function moveTarget(key) {
    if (!carry) return;
    var list = dates();
    var at = list.indexOf(carry.date);
    if (key === "ArrowLeft" || key === "ArrowRight") {
      if (at < 0) return;
      var step = key === "ArrowLeft" ? -1 : 1;
      var next = at + step;
      if (next < 0 || next >= list.length) {
        live("Edge of this view. Use Move to… for another week. Enter drops. Escape cancels.");
        return;
      }
      carry.date = list[next];
      carry.index = itemsOn(carry.date).length;
    } else if (key === "ArrowUp" || key === "ArrowDown") {
      var count = itemsOn(carry.date).length + (itemsOn(carry.date).some(function (row) { return sameId(row.id, carry.id); }) ? 0 : 1);
      var delta = key === "ArrowUp" ? -1 : 1;
      var index = carry.index + delta;
      if (index < 0) index = 0;
      if (index > count) index = count;
      carry.index = index;
    }
    paintCarry();
    var item = itemById(carry.id);
    if (item) live(describe(item, carry.date, carry.index));
  }

  function onKey(event) {
    if (!api) return;
    if (dialog && !dialog.hidden) {
      if (event.key === "Escape") {
        event.preventDefault();
        closeMove();
      }
      return;
    }
    if (event.key === "Escape" && carry) {
      event.preventDefault();
      cancel();
      return;
    }
    if (carry && (event.key === "ArrowLeft" || event.key === "ArrowRight" || event.key === "ArrowUp" || event.key === "ArrowDown")) {
      event.preventDefault();
      moveTarget(event.key);
      return;
    }
    if (carry && event.key === "Enter") {
      event.preventDefault();
      dropCarry();
      return;
    }
    var grip = event.target.closest && event.target.closest(".grip");
    if (!grip) return;
    if (event.key === " " || event.key === "Enter") {
      event.preventDefault();
      if (carry) {
        if (event.key === "Enter") dropCarry();
        return;
      }
      var item = grip.closest("[data-id]");
      if (!item) return;
      pickup(item.dataset.id, item.dataset.date, null, "key");
    }
  }

  function onPointerDown(event) {
    var grip = event.target.closest && event.target.closest(".grip");
    if (!grip || !api || !api.root.contains(grip)) return;
    if (event.button != null && event.button > 0) return;
    var host = grip.closest("[data-id]");
    if (!host) return;
    pointer = {
      id: event.pointerId,
      itemId: host.dataset.id,
      date: host.dataset.date,
      x: event.clientX,
      y: event.clientY,
      moved: false,
      grip: grip
    };
    try { grip.setPointerCapture(event.pointerId); } catch (err) { /* older pens */ }
  }

  function onPointerMove(event) {
    if (!pointer || event.pointerId !== pointer.id) return;
    var distance = Math.abs(event.clientX - pointer.x) + Math.abs(event.clientY - pointer.y);
    if (!pointer.moved && distance < 10) return;
    if (!pointer.moved) {
      pointer.moved = true;
      pickup(pointer.itemId, pointer.date, null, "pointer");
    }
    var under = document.elementFromPoint(event.clientX, event.clientY);
    var drop = under && under.closest ? under.closest("[data-drop]") : null;
    var over = under && under.closest ? under.closest(".item") : null;
    if (!drop || !carry) return;
    carry.date = drop.dataset.drop;
    var list = itemsOn(carry.date);
    if (over && over.dataset.date === carry.date && !sameId(over.dataset.id, carry.id)) {
      var index = 0;
      for (var i = 0; i < list.length; i += 1) {
        if (sameId(list[i].id, over.dataset.id)) index = i;
      }
      carry.index = index;
    } else {
      carry.index = list.length;
    }
    paintCarry();
    var item = itemById(carry.id);
    if (item) live(describe(item, carry.date, carry.index));
    event.preventDefault();
  }

  function onPointerUp(event) {
    if (!pointer || event.pointerId !== pointer.id) return;
    var moved = pointer.moved;
    pointer = null;
    if (moved) {
      suppressClick = true;
      dropCarry();
    }
  }

  function onClick(event) {
    if (!api || !api.root.contains(event.target)) return;
    if (suppressClick) {
      suppressClick = false;
      event.preventDefault();
      return;
    }
    var grip = event.target.closest(".grip");
    if (grip) {
      if (carry) return;
      var host = grip.closest("[data-id]");
      if (host) pickup(host.dataset.id, host.dataset.date, null, "key");
      return;
    }
    var move = event.target.closest(".move");
    if (move) {
      var moveHost = move.closest("[data-id]");
      if (moveHost) openMove(moveHost.dataset.id, move);
      return;
    }
    var up = event.target.closest(".nudge-up");
    var down = event.target.closest(".nudge-down");
    if (up || down) {
      var nudgeHost = (up || down).closest("[data-id]");
      if (nudgeHost) nudge(nudgeHost.dataset.id, nudgeHost.dataset.date, up ? -1 : 1);
      return;
    }
    var check = event.target.closest(".check");
    if (check) {
      var checkHost = check.closest("[data-id]");
      if (checkHost) toggleDone(checkHost.dataset.id);
    }
  }

  function ensureDialog() {
    if (dialog) return dialog;
    dialog = document.createElement("div");
    dialog.className = "move-dialog";
    dialog.setAttribute("role", "dialog");
    dialog.setAttribute("aria-modal", "true");
    dialog.setAttribute("aria-labelledby", "move-title");
    dialog.hidden = true;
    dialog.innerHTML = ""
      + "<h2 id=\"move-title\">Move to…</h2>"
      + "<p id=\"move-which\"></p>"
      + "<div class=\"move-modes\">"
      + "<button type=\"button\" id=\"move-day\" aria-pressed=\"true\">Day</button>"
      + "<button type=\"button\" id=\"move-week\" aria-pressed=\"false\">Week</button>"
      + "</div>"
      + "<div class=\"move-nav\">"
      + "<button type=\"button\" id=\"move-prev\">Previous month</button>"
      + "<p id=\"move-month\"></p>"
      + "<button type=\"button\" id=\"move-next\">Next month</button>"
      + "</div>"
      + "<div id=\"move-grid\" class=\"move-grid\"></div>"
      + "<button type=\"button\" id=\"move-cancel\">Cancel</button>";
    document.body.appendChild(dialog);
    dialog.querySelector("#move-cancel").addEventListener("click", closeMove);
    dialog.querySelector("#move-day").addEventListener("click", function () { setMode("day"); });
    dialog.querySelector("#move-week").addEventListener("click", function () { setMode("week"); });
    dialog.querySelector("#move-prev").addEventListener("click", function () { shiftMonth(-1); });
    dialog.querySelector("#move-next").addEventListener("click", function () { shiftMonth(1); });
    dialog.addEventListener("keydown", onDialogKey);
    return dialog;
  }

  var dialogItem = null;
  var dialogMode = "day";
  var dialogMonth = null;

  function setMode(mode) {
    dialogMode = mode;
    dialog.querySelector("#move-day").setAttribute("aria-pressed", mode === "day" ? "true" : "false");
    dialog.querySelector("#move-week").setAttribute("aria-pressed", mode === "week" ? "true" : "false");
    paintDialog();
  }

  function shiftMonth(delta) {
    dialogMonth = new Date(dialogMonth.getFullYear(), dialogMonth.getMonth() + delta, 1);
    paintDialog();
  }

  function openMove(id, trigger) {
    var item = itemById(id);
    if (!item) return;
    ensureDialog();
    dialogItem = item;
    dialogReturn = trigger || document.activeElement;
    dialogMode = "day";
    var start = global.HorlogiumPlan.parseIso(item.start) || global.HorlogiumPlan.selectedDate();
    dialogMonth = new Date(start.getFullYear(), start.getMonth(), 1);
    dialog.hidden = false;
    dialog.querySelector("#move-which").textContent = item.title;
    setMode("day");
    var first = dialog.querySelector("#move-grid button") || dialog.querySelector("button");
    if (first) first.focus();
    live("Move " + item.title + ". Choose a day or a week. Escape cancels.");
  }

  function closeMove() {
    if (!dialog) return;
    dialog.hidden = true;
    dialogItem = null;
    var back = dialogReturn;
    dialogReturn = null;
    if (back && back.focus) back.focus();
    live("Cancelled.");
  }

  function paintDialog() {
    var grid = dialog.querySelector("#move-grid");
    var month = dialog.querySelector("#move-month");
    month.textContent = global.HorlogiumPlan.formatMonthLabel(dialogMonth);
    grid.replaceChildren();
    if (dialogMode === "week") paintWeeks(grid);
    else paintDays(grid);
  }

  function paintDays(grid) {
    grid.classList.add("is-days");
    grid.classList.remove("is-weeks");
    var names = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"];
    names.forEach(function (name) {
      var span = document.createElement("span");
      span.className = "dow";
      span.textContent = name;
      grid.appendChild(span);
    });
    var first = new Date(dialogMonth.getFullYear(), dialogMonth.getMonth(), 1);
    var pad = (first.getDay() + 6) % 7;
    for (var i = 0; i < pad; i += 1) {
      var blank = document.createElement("span");
      blank.className = "blank";
      grid.appendChild(blank);
    }
    var cursor = first;
    while (cursor.getMonth() === dialogMonth.getMonth()) {
      grid.appendChild(dayButton(cursor));
      cursor = global.HorlogiumPlan.addDays(cursor, 1);
    }
  }

  function dayButton(date) {
    var button = document.createElement("button");
    button.type = "button";
    button.textContent = String(date.getDate());
    button.setAttribute("aria-label", "Move to " + global.HorlogiumPlan.formatWhen(date));
    if (dialogItem && dialogItem.start === global.HorlogiumPlan.iso(date)) button.setAttribute("aria-current", "date");
    button.addEventListener("click", function () {
      choose(global.HorlogiumPlan.moveSpan(
        global.HorlogiumPlan.parseIso(dialogItem.start),
        global.HorlogiumPlan.parseIso(dialogItem.end),
        date
      ));
    });
    return button;
  }

  function paintWeeks(grid) {
    grid.classList.remove("is-days");
    grid.classList.add("is-weeks");
    var first = new Date(dialogMonth.getFullYear(), dialogMonth.getMonth(), 1);
    var last = new Date(dialogMonth.getFullYear(), dialogMonth.getMonth() + 1, 0);
    var cursor = global.HorlogiumPlan.weekBounds(first).start;
    var guard = 0;
    while (cursor <= last && guard < 8) {
      grid.appendChild(weekButton(cursor));
      cursor = global.HorlogiumPlan.addDays(cursor, 7);
      guard += 1;
    }
  }

  function weekButton(monday) {
    var button = document.createElement("button");
    button.type = "button";
    var end = global.HorlogiumPlan.addDays(monday, 6);
    button.textContent = "Week of " + global.HorlogiumPlan.formatDay(monday);
    button.setAttribute("aria-label", "Move to the week of " + global.HorlogiumPlan.formatSpan(monday, end));
    button.addEventListener("click", function () {
      choose(global.HorlogiumPlan.moveToWeek(
        global.HorlogiumPlan.parseIso(dialogItem.start),
        global.HorlogiumPlan.parseIso(dialogItem.end),
        monday
      ));
    });
    return button;
  }

  function choose(span) {
    var item = dialogItem;
    if (!item || !span) return;
    var fields = {
      start: global.HorlogiumPlan.iso(span.start),
      end: global.HorlogiumPlan.iso(span.end)
    };
    var shifted = global.HorlogiumPlan.shiftRun(allItems(), item.id, span.start);
    var patches = shifted && shifted.length ? shifted : [{
      id: item.id,
      fields: fields,
      before: { start: item.start, end: item.end }
    }];
    if (fields.start === item.start && (!shifted || !shifted.length)) {
      closeMove();
      live(item.title + " is already there.");
      return;
    }
    dialog.hidden = true;
    dialogItem = null;
    api.commit(patches, false).then(function (session) {
      afterCommit(session, "Moved " + item.title + " to " + global.HorlogiumPlan.formatSpan(span.start, span.end) + ".");
    }, function (err) {
      live(err && err.message ? err.message : "The change was not saved.");
    });
  }

  function onDialogKey(event) {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      closeMove();
      return;
    }
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight" && event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
    var buttons = dialog.querySelectorAll("#move-grid button");
    if (!buttons.length) return;
    var current = document.activeElement;
    var index = -1;
    for (var i = 0; i < buttons.length; i += 1) if (buttons[i] === current) index = i;
    if (index < 0) return;
    var columns = dialogMode === "day" ? 7 : 1;
    var step = event.key === "ArrowLeft" ? -1 : event.key === "ArrowRight" ? 1 : event.key === "ArrowUp" ? -columns : columns;
    var next = index + step;
    if (next < 0 || next >= buttons.length) return;
    event.preventDefault();
    buttons[next].focus();
  }

  function watch(root, handlers) {
    api = {
      root: root,
      item: handlers.item,
      items: handlers.items || function () { return []; },
      itemsOn: handlers.itemsOn,
      commit: handlers.commit
    };
    root.addEventListener("click", onClick);
    root.addEventListener("pointerdown", onPointerDown);
    root.addEventListener("pointermove", onPointerMove);
    root.addEventListener("pointerup", onPointerUp);
    root.addEventListener("pointercancel", onPointerUp);
    document.addEventListener("keydown", onKey);
    var undo = document.getElementById("undo");
    if (undo) {
      undo.addEventListener("click", function () {
        var patches = handlers.undoPatches ? handlers.undoPatches() : null;
        if (!patches || !patches.length) {
          live("Nothing to undo.");
          return;
        }
        api.commit(patches, true).then(function () {
          live("Undone.");
        }, function (err) {
          live(err && err.message ? err.message : "The change was not saved.");
        });
      });
    }
  }

  function syncUndo(button, session) {
    if (!button) return;
    var on = !!(session && session.undo && session.undo.length);
    button.disabled = !on;
  }

  global.HorlogiumEdit = {
    watch: watch,
    syncUndo: syncUndo,
    openMove: openMove
  };
})(window);
