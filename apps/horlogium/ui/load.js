/* Shared loader for the year sheet and the today list.
   decide() copies core.horlogium.document_decision. Keep them
   in step. A 404, a network failure, or a body that is not JSON or TSV
   (an HTML error page, for example) is "fallback": the pages use
   fixtures/plan.json and fixtures/plan.tsv, the same files year.html
   already ships. A non-404 failure with the expected content type is
   "error". The body is parsed only after decide() returns "ok" or, for
   an API error message, "error" with a JSON content type. */
(function (global) {
  "use strict";

  var FIXTURE_JSON = "fixtures/plan.json";
  var FIXTURE_TSV = "fixtures/plan.tsv";
  var FIXTURE_ITEMS = "fixtures/items.json";
  var FIXTURE_DAY = "fixtures/schedule-day.json";
  var FIXTURE_WEEK = "fixtures/schedule-week.json";
  var FIXTURE_FREE = "fixtures/free-hours.json";
  var FIXTURE_AGENT = "fixtures/agent-changes.json";
  var FIXTURE_TREE = "fixtures/grimoire-tree.json";
  var FIXTURE_NOTES = "fixtures/grimoire-notes.json";
  var FIXTURE_PROPOSALS = "fixtures/scarab-proposals.json";
  var FIXTURE_THREAD = "fixtures/scarab-thread.json";
  var SAMPLE_LABEL = "Sample data";
  var UNSAVED_LABEL = "Sample data. Edits on this page are not saved.";
  var PROFILE_KEY = "wos.profile";

  function api(path) {
    var host = "";
    var cfg = global.HORLOGIUM_CONFIG;
    if (cfg && typeof cfg.host === "string") host = cfg.host.replace(/\/$/, "");
    return host + path;
  }

  function mediaType(contentType) {
    return String(contentType || "").split(";")[0].trim().toLowerCase();
  }

  function expected(media, kind) {
    if (!media) return false;
    if (kind === "json") return media === "application/json" || media.slice(-5) === "+json";
    return media === "text/tab-separated-values" || media === "text/plain" || media === "text/tsv";
  }

  function decide(status, contentType, kind) {
    if (kind !== "json" && kind !== "tsv") throw new Error("kind must be json or tsv");
    if (typeof status !== "number") return "fallback";
    if (status === 404) return "fallback";
    var media = mediaType(contentType);
    if (media === "text/html" || media === "application/xhtml+xml" || !expected(media, kind)) {
      return "fallback";
    }
    if (status < 200 || status >= 300) return "error";
    return "ok";
  }

  function read(url, kind, init) {
    var options = { cache: "no-store" };
    if (init) {
      Object.keys(init).forEach(function (key) { options[key] = init[key]; });
    }
    return fetch(url, options).then(function (res) {
      var decision = decide(res.status, res.headers.get("Content-Type"), kind);
      if (decision === "fallback") return { state: "fallback" };
      return res.text().then(function (text) {
        if (decision === "error") {
          var message = "The plan could not be loaded.";
          try {
            var body = JSON.parse(text);
            if (body && body.message) message = String(body.message);
          } catch (err) {
            message = "The plan could not be loaded.";
          }
          return { state: "error", message: message };
        }
        return { state: "ok", text: text };
      });
    }, function () {
      return { state: "fallback" };
    });
  }

  function loadFixture() {
    return Promise.all([
      read(FIXTURE_JSON, "json"),
      read(FIXTURE_TSV, "tsv")
    ]).then(function (parts) {
      if (parts[0].state !== "ok" && parts[1].state !== "ok") {
        throw new Error("Could not load the sample plan.");
      }
      return {
        jsonText: parts[0].state === "ok" ? parts[0].text : "",
        tsvText: parts[1].state === "ok" ? parts[1].text : ""
      };
    });
  }

  function query(params) {
    var parts = [];
    Object.keys(params).forEach(function (key) {
      if (params[key] == null || params[key] === "") return;
      parts.push(encodeURIComponent(key) + "=" + encodeURIComponent(params[key]));
    });
    return parts.length ? "?" + parts.join("&") : "";
  }

  /* GET /api/plan/items?from=&to=&intake_id= returns {from, to, items}.
     A 404, a network failure, or a non-JSON body is "fallback".
     PATCH /api/plan/items/{id} returns the status and the raw body.
     Peon #3 may answer 409 JSON or a plain-text error; those are not
     a missing API. */
  function getItems(from, to, plan) {
    var url = api("/api/plan/items" + query({
      from: from,
      to: to,
      intake_id: plan || ""
    }));
    return read(url, "json").then(function (result) {
      if (!result || result.state !== "ok") return result || { state: "fallback" };
      try {
        var body = JSON.parse(result.text);
      } catch (err) {
        return { state: "fallback" };
      }
      if (!body || !Array.isArray(body.items) || typeof body.from !== "string" || typeof body.to !== "string") {
        return { state: "fallback" };
      }
      return { state: "ok", body: body };
    });
  }

  /* POST /api/plan/generate returns id "plan-<intake_id>".
     The year sheet loads GET /api/plan/<that id>.json. An id that
     already starts with "plan-" is kept. */
  function exportPlanId(id) {
    var text = String(id || "").trim();
    if (!text) return "";
    if (text.indexOf("plan-") === 0) return text;
    return "plan-" + text;
  }

  /* GET /api/plan/items?task_id=1,2 returns {task_id, items} and does
     not require from and to. A 404, an error, or a non-JSON body is
     "fallback". Items whose task_id is not one of the requested ids
     are dropped. No remaining match is "miss". */
  function getItemsByTask(taskId) {
    var url = api("/api/plan/items" + query({ task_id: taskId }));
    return read(url, "json").then(function (result) {
      if (!result || result.state !== "ok") return { state: "fallback", items: [] };
      var body;
      try {
        body = JSON.parse(result.text);
      } catch (err) {
        return { state: "fallback", items: [] };
      }
      if (!body || !Array.isArray(body.items)) return { state: "fallback", items: [] };
      var wanted = {};
      String(taskId).split(",").forEach(function (part) {
        var id = part.trim();
        if (id) wanted[id] = true;
      });
      var matched = body.items.filter(function (item) {
        return item && item.task_id != null && wanted[String(item.task_id)];
      });
      if (!matched.length) return { state: "miss", items: [] };
      return { state: "ok", items: matched };
    });
  }

  function loadItemFixture() {
    return read(FIXTURE_ITEMS, "json").then(function (result) {
      if (!result || result.state !== "ok") return [];
      try {
        var body = JSON.parse(result.text);
      } catch (err) {
        return [];
      }
      if (Array.isArray(body)) return body;
      return body && Array.isArray(body.items) ? body.items : [];
    });
  }

  function readJsonOk(url) {
    return read(url, "json").then(function (result) {
      if (!result || result.state !== "ok") return result || { state: "fallback" };
      try {
        return { state: "ok", body: JSON.parse(result.text) };
      } catch (err) {
        return { state: "fallback" };
      }
    });
  }

  /* GET /api/schedule/day?date= → {date, resolution, blocks}.
     A 404 or a body without blocks is the fixture, filtered to that date.
     An empty block list is a real empty day. */
  function getScheduleDay(day, intakeId) {
    var url = api("/api/schedule/day" + query({ date: day, intake_id: intakeId || "" }));
    return readJsonOk(url).then(function (result) {
      if (result && result.state === "ok" && result.body && Array.isArray(result.body.blocks)) {
        return { state: "ok", body: result.body, sample: false };
      }
      return readJsonOk(FIXTURE_DAY).then(function (fix) {
        var body = fix && fix.state === "ok" ? fix.body : { date: day, resolution: "hour", blocks: [] };
        if (!body || !Array.isArray(body.blocks)) body = { date: day, resolution: "hour", blocks: [] };
        var blocks = body.date && day && body.date !== day ? [] : body.blocks;
        return {
          state: "fallback",
          body: { date: day, resolution: body.resolution || "hour", blocks: blocks },
          sample: true
        };
      });
    });
  }

  /* GET /api/schedule/week?start= → {start, end, dates, resolution, blocks}.
     blocks is one flat list. The page groups it. */
  function getScheduleWeek(start, intakeId) {
    var url = api("/api/schedule/week" + query({ start: start, intake_id: intakeId || "" }));
    return readJsonOk(url).then(function (result) {
      if (result && result.state === "ok" && result.body && Array.isArray(result.body.blocks)) {
        return { state: "ok", body: result.body, sample: false };
      }
      return readJsonOk(FIXTURE_WEEK).then(function (fix) {
        var body = fix && fix.state === "ok" ? fix.body : { start: start, resolution: "hour", blocks: [] };
        if (!body || !Array.isArray(body.blocks)) body = { start: start, resolution: "hour", blocks: [] };
        return { state: "fallback", body: body, sample: true };
      });
    });
  }

  function readStatus(url, method, payload) {
    return fetch(url, {
      method: method,
      cache: "no-store",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload || {})
    }).then(function (res) {
      return res.text().then(function (text) {
        var body = null;
        try { body = JSON.parse(text); } catch (err) { body = null; }
        return { status: res.status, text: text, body: body };
      });
    }, function () {
      return { status: 0, text: "", body: null };
    });
  }

  /* PATCH /api/tasks/{id}/steps/{step_id} with {done, base_version}.
     A missing base_version is HTTP 400. */
  function postCheck(taskId, stepId, done, baseVersion) {
    var url = api("/api/tasks/" + encodeURIComponent(taskId) + "/steps/" + encodeURIComponent(stepId));
    return readStatus(url, "PATCH", { done: !!done, base_version: baseVersion });
  }

  /* POST /api/schedule/day {date, free, intake_id}.
     A 404 keeps the choice for this page and the Sample data label. */
  function postFreeDay(day, intakeId) {
    return readStatus(api("/api/schedule/day"), "POST", {
      date: day,
      free: true,
      intake_id: intakeId || ""
    });
  }

  /* POST /api/seance. 404 or 503 (WOS_AI=off) means AI is off. */
  function probeSeance() {
    return fetch(api("/api/seance"), { method: "GET", cache: "no-store" }).then(function (res) {
      return res.status;
    }, function () {
      return null;
    });
  }

  function postSeance(day) {
    return fetch(api("/api/seance"), {
      method: "POST",
      cache: "no-store",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ prompt: "Plan " + day + ".", context_note_ids: [] })
    }).then(function (res) {
      return res.text().then(function (text) {
        return { status: res.status, text: text };
      });
    }, function () {
      return { status: 0, text: "" };
    });
  }

  /* free_hours_per_week on GET /api/intake/{id}. The fixture is 28. */
  function getFreeHours(plan) {
    var url = api("/api/intake/" + encodeURIComponent(plan || ""));
    return readJsonOk(url).then(function (result) {
      if (result && result.state === "ok" && result.body && typeof result.body.free_hours_per_week === "number") {
        return {
          state: "ok",
          hours: result.body.free_hours_per_week,
          version: typeof result.body.version === "number" ? result.body.version : null,
          sample: false
        };
      }
      return readJsonOk(FIXTURE_FREE).then(function (fix) {
        var hours = fix && fix.body && typeof fix.body.free_hours_per_week === "number" ? fix.body.free_hours_per_week : 28;
        var version = fix && fix.body && typeof fix.body.version === "number" ? fix.body.version : null;
        return { state: "fallback", hours: hours, version: version, sample: true };
      });
    });
  }

  function actionList(body) {
    if (Array.isArray(body)) return body;
    if (body && Array.isArray(body.actions)) return body.actions;
    return null;
  }

  /* GET /api/llm_actions returns {actions, limit}, newest first.
     A bare list still parses. */
  function getAgentChanges() {
    return readJsonOk(api("/api/llm_actions")).then(function (result) {
      var actions = result && result.state === "ok" ? actionList(result.body) : null;
      if (actions) return { state: "ok", actions: actions, sample: false };
      return readJsonOk(FIXTURE_AGENT).then(function (fix) {
        var listed = fix ? actionList(fix.body) : null;
        return { state: "fallback", actions: listed || [], sample: true };
      });
    });
  }

  /* POST /api/llm_actions/{id}/undo. HTTP 409 means the target changed. */
  function postUndo(id) {
    var url = api("/api/llm_actions/" + encodeURIComponent(id) + "/undo");
    return fetch(url, {
      method: "POST",
      cache: "no-store",
      headers: { "Content-Type": "application/json" },
      body: "{}"
    }).then(function (res) {
      return res.text().then(function (text) {
        return { status: res.status, text: text };
      });
    }, function () {
      return { status: 0, text: "" };
    });
  }

  /* POST /api/grimoire/inbox, else the caller PATCHes plan item notes. */
  function postDecision(taskId, text) {
    return read(api("/api/grimoire/inbox"), "json", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ task_id: taskId, title: "Decision", body: text })
    });
  }

  function fixtureJson(path) {
    return readJsonOk(path).then(function (result) {
      if (result && result.state === "ok") return result.body;
      return null;
    });
  }

  /* GET /api/grimoire/tree. 404, 503, or a missing body uses the fixture. */
  function getGrimoireTree() {
    return readJsonOk(api("/api/grimoire/tree")).then(function (result) {
      if (result && result.state === "ok" && result.body) {
        return { state: "ok", body: result.body, sample: false };
      }
      return fixtureJson(FIXTURE_TREE).then(function (body) {
        return { state: "fallback", body: body || { user: "etienne", notes: [] }, sample: true };
      });
    });
  }

  /* GET /api/grimoire/notes/{id}. */
  function getGrimoireNote(id) {
    var url = api("/api/grimoire/notes/" + encodeURIComponent(id));
    return readJsonOk(url).then(function (result) {
      if (result && result.state === "ok" && result.body && result.body.id) {
        return { state: "ok", body: result.body, sample: false };
      }
      return fixtureJson(FIXTURE_NOTES).then(function (body) {
        var notes = body && body.notes ? body.notes : [];
        var note = null;
        if (Array.isArray(notes)) {
          for (var i = 0; i < notes.length; i += 1) {
            if (notes[i] && String(notes[i].id) === String(id)) {
              note = notes[i];
              break;
            }
          }
        } else if (notes && notes[id]) {
          note = notes[id];
        }
        return { state: "fallback", body: note, sample: true };
      });
    });
  }

  /* GET /api/scarab/proposals. Viewing still works from the fixture. */
  function getScarabProposals() {
    return readJsonOk(api("/api/scarab/proposals")).then(function (result) {
      if (result && result.state === "ok" && result.body) {
        return { state: "ok", body: result.body, sample: false };
      }
      return fixtureJson(FIXTURE_PROPOSALS).then(function (body) {
        return { state: "fallback", body: body || { proposals: [] }, sample: true };
      });
    });
  }

  function postProposal(id, action) {
    var url = api("/api/scarab/proposals/" + encodeURIComponent(id) + "/" + action);
    return readStatus(url, "POST", {});
  }

  function postProposalAccept(id) {
    return postProposal(id, "accept");
  }

  function postProposalDismiss(id) {
    return postProposal(id, "dismiss");
  }

  /* GET /api/scarab/thread. Existing messages stay readable when AI is off. */
  function getScarabThread() {
    return readJsonOk(api("/api/scarab/thread")).then(function (result) {
      if (result && result.state === "ok" && result.body) {
        return { state: "ok", body: result.body, sample: false };
      }
      return fixtureJson(FIXTURE_THREAD).then(function (body) {
        return { state: "fallback", body: body || { messages: [] }, sample: true };
      });
    });
  }

  function postScarabThread(payload) {
    return readStatus(api("/api/scarab/thread"), "POST", payload || {});
  }

  /* GET /api/scarab/run. 404 or 503 (WOS_AI=off) means AI is off. */
  function probeScarab() {
    return fetch(api("/api/scarab/run"), { method: "GET", cache: "no-store" }).then(function (res) {
      return res.status;
    }, function () {
      return null;
    });
  }

  function postScarabRun() {
    return readStatus(api("/api/scarab/run"), "POST", {});
  }

  function patchItem(id, fields) {
    var url = api("/api/plan/items/" + encodeURIComponent(id));
    return fetch(url, {
      method: "PATCH",
      cache: "no-store",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(fields || {})
    }).then(function (res) {
      return res.text().then(function (text) {
        return {
          status: res.status,
          contentType: res.headers.get("Content-Type") || "",
          text: text
        };
      });
    }, function () {
      return { status: 0, contentType: "", text: "" };
    });
  }

  /* data-profile is phone or eink, stored at wos.profile.
     ?profile= overrides and is written back. Legacy ?mode=eink maps
     to data-profile="eink". data-layout is print, desktop, or mobile
     and is not the profile. */
  function storedProfile() {
    try {
      return localStorage.getItem(PROFILE_KEY) || "";
    } catch (err) {
      return "";
    }
  }

  function resolveProfile(search) {
    var params = new URLSearchParams(search || "");
    var profile = params.get("profile");
    if (profile !== "phone" && profile !== "eink") profile = "";
    if (!profile && params.get("mode") === "eink") profile = "eink";
    var fromQuery = profile !== "";
    if (!profile) profile = storedProfile();
    if (profile !== "phone" && profile !== "eink") profile = "";
    return { profile: profile, persist: fromQuery };
  }

  function applyProfile(profile) {
    if (profile === "phone" || profile === "eink") {
      document.documentElement.setAttribute("data-profile", profile);
      try { localStorage.setItem(PROFILE_KEY, profile); } catch (err) { /* private window */ }
    }
    syncProfileButton();
    return profile;
  }

  function setProfile(profile) {
    if (profile === "phone" || profile === "eink") return applyProfile(profile);
    document.documentElement.removeAttribute("data-profile");
    try { localStorage.removeItem(PROFILE_KEY); } catch (err) { /* private window */ }
    syncProfileButton();
    return "";
  }

  function toggleProfile() {
    var current = document.documentElement.getAttribute("data-profile");
    return applyProfile(current === "eink" ? "phone" : "eink");
  }

  function syncProfileButton() {
    var button = document.getElementById("profile-toggle") || document.getElementById("mode-toggle");
    if (!button) return;
    var profile = document.documentElement.getAttribute("data-profile") || "";
    if (button.tagName === "SELECT") {
      button.value = profile === "phone" || profile === "eink" ? profile : "";
      return;
    }
    var eink = profile === "eink";
    button.textContent = eink ? "Phone" : "Eink";
    button.setAttribute("aria-pressed", eink ? "true" : "false");
  }

  function bindChrome() {
    var help = document.querySelector(".help-toggle");
    var hint = document.getElementById("hint");
    if (help && hint && !help.dataset.bound) {
      help.dataset.bound = "1";
      hint.hidden = true;
      help.addEventListener("click", function () {
        var open = hint.hidden;
        hint.hidden = !open;
        help.setAttribute("aria-expanded", open ? "true" : "false");
      });
    }
    syncProfileButton();
  }

  function layoutFromViewport(search) {
    var params = new URLSearchParams(search || (global.location ? global.location.search : ""));
    var layout = params.get("layout");
    if (layout === "print" || layout === "desktop" || layout === "mobile") return layout;
    if (global.matchMedia && global.matchMedia("(max-width: 800px)").matches) return "mobile";
    return "desktop";
  }

  function applyLayout(layout) {
    if (layout !== "print" && layout !== "desktop" && layout !== "mobile") layout = "desktop";
    document.documentElement.setAttribute("data-layout", layout);
    return layout;
  }

  function watchLayout(onChange) {
    function current() {
      return layoutFromViewport();
    }
    applyLayout(current());
    global.addEventListener("resize", function () {
      if (new URLSearchParams(global.location.search).get("layout")) return;
      var next = current();
      if (document.documentElement.getAttribute("data-layout") === next) return;
      applyLayout(next);
      if (onChange) onChange(next);
    });
    global.addEventListener("beforeprint", function () {
      document.documentElement.setAttribute(
        "data-layout-restore",
        document.documentElement.getAttribute("data-layout") || "desktop"
      );
      applyLayout("print");
    });
    global.addEventListener("afterprint", function () {
      applyLayout(document.documentElement.getAttribute("data-layout-restore") || current());
    });
  }

  global.HorlogiumLoad = {
    FIXTURE_JSON: FIXTURE_JSON,
    FIXTURE_TSV: FIXTURE_TSV,
    FIXTURE_ITEMS: FIXTURE_ITEMS,
    FIXTURE_DAY: FIXTURE_DAY,
    FIXTURE_WEEK: FIXTURE_WEEK,
    FIXTURE_FREE: FIXTURE_FREE,
    FIXTURE_AGENT: FIXTURE_AGENT,
    FIXTURE_TREE: FIXTURE_TREE,
    FIXTURE_NOTES: FIXTURE_NOTES,
    FIXTURE_PROPOSALS: FIXTURE_PROPOSALS,
    FIXTURE_THREAD: FIXTURE_THREAD,
    SAMPLE_LABEL: SAMPLE_LABEL,
    UNSAVED_LABEL: UNSAVED_LABEL,
    PROFILE_KEY: PROFILE_KEY,
    api: api,
    decide: decide,
    read: read,
    loadFixture: loadFixture,
    loadItemFixture: loadItemFixture,
    getItems: getItems,
    getItemsByTask: getItemsByTask,
    getScheduleDay: getScheduleDay,
    getScheduleWeek: getScheduleWeek,
    postCheck: postCheck,
    postFreeDay: postFreeDay,
    probeSeance: probeSeance,
    postSeance: postSeance,
    getFreeHours: getFreeHours,
    getAgentChanges: getAgentChanges,
    postUndo: postUndo,
    postDecision: postDecision,
    getGrimoireTree: getGrimoireTree,
    getGrimoireNote: getGrimoireNote,
    getScarabProposals: getScarabProposals,
    postProposalAccept: postProposalAccept,
    postProposalDismiss: postProposalDismiss,
    getScarabThread: getScarabThread,
    postScarabThread: postScarabThread,
    probeScarab: probeScarab,
    postScarabRun: postScarabRun,
    exportPlanId: exportPlanId,
    patchItem: patchItem,
    resolveProfile: resolveProfile,
    applyProfile: applyProfile,
    setProfile: setProfile,
    toggleProfile: toggleProfile,
    syncProfileButton: syncProfileButton,
    bindChrome: bindChrome,
    layoutFromViewport: layoutFromViewport,
    applyLayout: applyLayout,
    watchLayout: watchLayout,
    storedProfile: storedProfile
  };
  bindChrome();
})(window);
