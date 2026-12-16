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

  function toggleProfile() {
    var current = document.documentElement.getAttribute("data-profile");
    return applyProfile(current === "eink" ? "phone" : "eink");
  }

  function syncProfileButton() {
    var button = document.getElementById("profile-toggle") || document.getElementById("mode-toggle");
    if (!button) return;
    var eink = document.documentElement.getAttribute("data-profile") === "eink";
    button.textContent = eink ? "Phone" : "Eink";
    button.setAttribute("aria-pressed", eink ? "true" : "false");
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
    exportPlanId: exportPlanId,
    patchItem: patchItem,
    resolveProfile: resolveProfile,
    applyProfile: applyProfile,
    toggleProfile: toggleProfile,
    syncProfileButton: syncProfileButton,
    layoutFromViewport: layoutFromViewport,
    applyLayout: applyLayout,
    watchLayout: watchLayout,
    storedProfile: storedProfile
  };
})(window);
