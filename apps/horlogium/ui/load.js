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
  var SAMPLE_LABEL = "Sample data";
  var UNSAVED_LABEL = "Sample data. Edits on this page are not saved.";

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

  /* GET /api/plan/items and PATCH /api/plan/items/{id}. A 404, a network
     failure, or a non-JSON body is "fallback": the page uses the fixtures
     and keeps edits in memory. */
  function getItems(from, to, plan) {
    var url = api("/api/plan/items" + query({ from: from, to: to, plan: plan || "" }));
    return read(url, "json").then(function (result) {
      if (!result || result.state !== "ok") return result || { state: "fallback" };
      try {
        var body = JSON.parse(result.text);
      } catch (err) {
        return { state: "fallback" };
      }
      if (!body || !Array.isArray(body.items)) return { state: "fallback" };
      return { state: "ok", body: body };
    });
  }

  function patchItem(id, fields, plan) {
    var url = api("/api/plan/items/" + encodeURIComponent(id) + query({ plan: plan || "" }));
    return read(url, "json", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(fields)
    }).then(function (result) {
      if (!result || result.state !== "ok") return result || { state: "fallback" };
      try {
        return { state: "ok", item: JSON.parse(result.text) };
      } catch (err) {
        return { state: "fallback" };
      }
    });
  }

  global.HorlogiumLoad = {
    FIXTURE_JSON: FIXTURE_JSON,
    FIXTURE_TSV: FIXTURE_TSV,
    SAMPLE_LABEL: SAMPLE_LABEL,
    UNSAVED_LABEL: UNSAVED_LABEL,
    api: api,
    decide: decide,
    read: read,
    loadFixture: loadFixture,
    getItems: getItems,
    patchItem: patchItem
  };
})(window);
