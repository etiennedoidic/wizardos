/* Week lanes. Items come from GET /api/plan/items. Writes are PATCH,
   then a reload. A missing API keeps edits in memory. */
(function () {
  "use strict";

  var session = null;
  var page = 0;
  var root = document.getElementById("lanes");
  var modeButton = document.getElementById("mode-toggle");
  var modeLocked = false;

  function view() {
    var day = HorlogiumPlan.selectedDate();
    var bounds = HorlogiumPlan.weekBounds(day);
    return {
      day: day,
      from: HorlogiumPlan.iso(bounds.start),
      to: HorlogiumPlan.iso(bounds.end)
    };
  }

  function pageSize() {
    if (document.documentElement.getAttribute("data-mode") !== "eink") return 0;
    var rows = Math.floor((window.innerHeight - 460) / 240);
    return rows < 1 ? 1 : rows;
  }

  function paint() {
    var current = view();
    document.getElementById("when").textContent = HorlogiumPlan.formatWhen(current.day);
    document.getElementById("range").textContent = HorlogiumPlan.formatSpan(
      HorlogiumPlan.parseIso(current.from),
      HorlogiumPlan.parseIso(current.to)
    );
    document.title = "Horlogium — Week of " + HorlogiumPlan.formatDay(HorlogiumPlan.parseIso(current.from));
    HorlogiumBoard.renderLegend(document.getElementById("legend"), session.items);
    var info = HorlogiumBoard.renderLanes(root, {
      items: session.items,
      days: HorlogiumPlan.eachIso(current.from, current.to),
      conflicts: session.conflicts,
      selected: HorlogiumPlan.iso(current.day),
      page: page,
      pageSize: pageSize()
    });
    page = info.page;
    document.getElementById("page-label").textContent = "Page " + (info.page + 1) + " of " + info.pages;
    document.getElementById("page-prev").disabled = info.page <= 0;
    document.getElementById("page-next").disabled = info.page >= info.pages - 1;
    var sample = document.getElementById("sample");
    sample.hidden = !session.sample;
    if (session.sample) sample.textContent = HorlogiumLoad.UNSAVED_LABEL;
    HorlogiumEdit.syncUndo(document.getElementById("undo"), session);
    var dayIso = HorlogiumPlan.iso(current.day);
    document.getElementById("day-link").href = HorlogiumPlan.pageHref("today.html", dayIso);
    document.getElementById("week-link").href = HorlogiumPlan.pageHref("week.html", dayIso);
    document.getElementById("year-link").href = HorlogiumPlan.pageHref("year.html", dayIso);
  }

  function load() {
    var current = view();
    return HorlogiumPlan.loadRange(HorlogiumPlan.planId(), current.from, current.to).then(function (next) {
      session = next;
      paint();
    }).catch(function (err) {
      document.getElementById("live").textContent = err && err.message ? err.message : "The plan could not be loaded.";
    });
  }

  function commit(patches, asUndo) {
    return HorlogiumPlan.commit(session, patches, asUndo).then(function (next) {
      session = next;
      paint();
    });
  }

  function pool() {
    return (session && (session.allItems || session.items)) || [];
  }

  HorlogiumEdit.watch(document.querySelector("main"), {
    item: function (id) {
      var items = pool();
      for (var i = 0; i < items.length; i += 1) if (items[i].id === id) return items[i];
      return null;
    },
    itemsOn: function (date) {
      return pool().filter(function (item) { return item.start <= date && item.end >= date; });
    },
    commit: commit,
    undoPatches: function () {
      if (!session || !session.undo) return null;
      return session.undo.map(function (patch) {
        return { id: patch.id, fields: patch.fields, before: {} };
      });
    }
  });

  function shift(days) {
    var next = HorlogiumPlan.addDays(HorlogiumPlan.selectedDate(), days);
    var params = new URLSearchParams(location.search);
    params.set("date", HorlogiumPlan.iso(next));
    params.set("plan", HorlogiumPlan.planId());
    history.pushState(null, "", "?" + params.toString());
    page = 0;
    load();
  }

  document.getElementById("prev-week").addEventListener("click", function () { shift(-7); });
  document.getElementById("next-week").addEventListener("click", function () { shift(7); });
  document.getElementById("page-prev").addEventListener("click", function () {
    page -= 1;
    paint();
  });
  document.getElementById("page-next").addEventListener("click", function () {
    page += 1;
    paint();
  });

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
    if (session) paint();
  }

  modeButton.addEventListener("click", function () {
    modeLocked = true;
    var next = document.documentElement.getAttribute("data-mode") === "eink" ? "paper" : "eink";
    applyMode(next, true);
  });

  var initial = new URLSearchParams(location.search).get("mode");
  modeLocked = initial === "eink" || initial === "paper" || initial === "color";
  applyMode(document.documentElement.getAttribute("data-mode"), false);
  load();
})();
