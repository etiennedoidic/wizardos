/* Plan my year. Overlay for any WizardOS page.
   Load /apps/seance/ui/seance.js. The sheet is #seance-plan.
   Profiles: localStorage wos.profile, or ?profile=phone|eink, set on
   <html data-profile>. Close hides the sheet (hidden attribute).
   Load posts to /api/seance/plan, which reads GET /api/intake/{id}.
   Accept posts to /api/seance/plan/accept, which calls
   POST /api/plan/generate. A missing route is an error on the sheet. */
(function () {
  "use strict";

  var PROFILE_KEY = "wos.profile";
  var ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,59}$/;
  var proposal = null;

  function text(value) {
    return value == null ? "" : String(value);
  }

  function number(value) {
    return typeof value === "number" && isFinite(value) ? String(value) : "0";
  }

  function ensureProfile() {
    var current = document.documentElement.getAttribute("data-profile");
    if (current === "phone" || current === "eink") return;
    var stored = "";
    try { stored = localStorage.getItem(PROFILE_KEY) || ""; } catch (err) { stored = ""; }
    document.documentElement.setAttribute("data-profile", stored === "eink" ? "eink" : "phone");
  }

  function ensureStyles() {
    var hrefs = [
      "/shell/css/base.css",
      "/shell/css/phone.css",
      "/shell/css/eink.css",
      "/apps/seance/ui/seance.css"
    ];
    hrefs.forEach(function (href) {
      var links = document.querySelectorAll('link[rel="stylesheet"]');
      for (var i = 0; i < links.length; i += 1) {
        var value = links[i].getAttribute("href") || "";
        if (value === href || (href.slice(-11) === "/seance.css" && value.slice(-10) === "seance.css")) {
          return;
        }
      }
      var link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = href;
      document.head.appendChild(link);
    });
  }

  function el(tag, className, content) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (content) node.textContent = content;
    return node;
  }

  function mount() {
    ensureProfile();
    ensureStyles();
    var sheet = document.getElementById("seance-plan");
    if (sheet) return sheet;
    sheet = document.createElement("section");
    sheet.id = "seance-plan";
    sheet.className = "sheet";
    sheet.setAttribute("aria-label", "Plan my year");

    var bar = el("header", "bar");
    var titles = el("div", "titles");
    titles.appendChild(el("p", "status", "Seance"));
    titles.appendChild(el("h1", "", "Plan my year"));
    bar.appendChild(titles);
    var tools = el("div", "row");
    var phone = el("button", "btn");
    phone.type = "button";
    phone.id = "seance-phone";
    phone.textContent = "Phone";
    phone.setAttribute("aria-pressed", "false");
    var eink = el("button", "btn");
    eink.type = "button";
    eink.id = "seance-eink";
    eink.textContent = "Eink";
    eink.setAttribute("aria-pressed", "false");
    var close = el("button", "btn");
    close.type = "button";
    close.id = "seance-close";
    close.textContent = "Close";
    tools.appendChild(phone);
    tools.appendChild(eink);
    tools.appendChild(close);
    bar.appendChild(tools);
    sheet.appendChild(bar);

    var form = document.createElement("form");
    form.className = "stack";
    form.id = "seance-form";
    var label = el("label", "", "Intake");
    label.htmlFor = "seance-intake";
    var field = document.createElement("input");
    field.className = "field";
    field.id = "seance-intake";
    field.name = "intake_id";
    field.autocomplete = "off";
    var load = el("button", "btn", "Load");
    load.type = "submit";
    load.id = "seance-load";
    form.appendChild(label);
    form.appendChild(field);
    form.appendChild(load);
    sheet.appendChild(form);

    var status = el("p", "status");
    status.id = "seance-status";
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");
    sheet.appendChild(status);

    var notice = el("p", "notice");
    notice.id = "seance-notice";
    notice.hidden = true;
    sheet.appendChild(notice);

    var error = el("p", "error");
    error.id = "seance-error";
    error.setAttribute("role", "alert");
    error.hidden = true;
    sheet.appendChild(error);

    var agent = el("div", "agent-box");
    agent.id = "seance-proposal";
    agent.hidden = true;
    agent.appendChild(el("span", "agent-label", "builtin"));
    var estimates = el("div");
    estimates.id = "seance-estimates";
    var plan = el("div");
    plan.id = "seance-year";
    agent.appendChild(el("h2", "", "Estimates"));
    agent.appendChild(estimates);
    agent.appendChild(el("h2", "", "Year"));
    agent.appendChild(plan);
    sheet.appendChild(agent);

    var accept = el("button", "btn primary", "Accept");
    accept.type = "button";
    accept.id = "seance-accept";
    accept.hidden = true;
    sheet.appendChild(accept);

    document.body.appendChild(sheet);
    return sheet;
  }

  function nodes() {
    return {
      sheet: document.getElementById("seance-plan"),
      field: document.getElementById("seance-intake"),
      load: document.getElementById("seance-load"),
      status: document.getElementById("seance-status"),
      notice: document.getElementById("seance-notice"),
      error: document.getElementById("seance-error"),
      proposal: document.getElementById("seance-proposal"),
      label: document.querySelector("#seance-proposal .agent-label"),
      estimates: document.getElementById("seance-estimates"),
      plan: document.getElementById("seance-year"),
      accept: document.getElementById("seance-accept"),
      phone: document.getElementById("seance-phone"),
      eink: document.getElementById("seance-eink")
    };
  }

  function applyProfile(profile) {
    var next = profile === "eink" ? "eink" : "phone";
    document.documentElement.setAttribute("data-profile", next);
    try { localStorage.setItem(PROFILE_KEY, next); } catch (err) { /* keep the attribute */ }
    var ui = nodes();
    if (ui.phone) ui.phone.setAttribute("aria-pressed", next === "phone" ? "true" : "false");
    if (ui.eink) ui.eink.setAttribute("aria-pressed", next === "eink" ? "true" : "false");
  }

  function clearError() {
    var ui = nodes();
    ui.error.hidden = true;
    ui.error.textContent = "";
  }

  function showError(message) {
    var ui = nodes();
    ui.error.hidden = false;
    ui.error.textContent = "Error: " + message;
    showTop();
  }

  function showTop() {
    var sheet = document.getElementById("seance-plan");
    if (sheet) sheet.scrollTop = 0;
  }

  function setBusy(busy, message) {
    var ui = nodes();
    ui.sheet.setAttribute("aria-busy", busy ? "true" : "false");
    ui.status.textContent = message || "";
    ui.load.disabled = busy;
    ui.accept.disabled = busy || !proposal;
    if (message) showTop();
  }

  function postJSON(url, body) {
    return fetch(url, {
      method: "POST",
      headers: {"content-type": "application/json", "accept": "application/json"},
      body: JSON.stringify(body),
      cache: "no-store"
    }).then(function (res) {
      return res.text().then(function (raw) {
        var data = null;
        if (raw) {
          try { data = JSON.parse(raw); } catch (err) { data = null; }
        }
        if (!res.ok) {
          var message = data && typeof data.message === "string" && data.message
            ? data.message
            : "The request failed (HTTP " + res.status + ").";
          if (!data && (res.status === 404 || res.status === 405)) {
            message = "That route is not available yet (HTTP " + res.status + ").";
          }
          throw new Error(message);
        }
        if (!data || typeof data !== "object" || Array.isArray(data)) {
          throw new Error("The response was not a JSON object.");
        }
        return data;
      });
    }, function () {
      throw new Error("The planner could not be reached.");
    });
  }

  function renderEstimates(list) {
    var ui = nodes();
    ui.estimates.textContent = "";
    if (!Array.isArray(list) || !list.length) {
      ui.estimates.appendChild(el("p", "", "No tasks on this intake."));
      return;
    }
    list.forEach(function (row) {
      row = row || {};
      var bits = [
        text(row.category),
        row.rank != null ? "rank " + row.rank : "",
        text(row.goal),
        text(row.task),
        number(row.minutes) + " min",
        "cost " + number(row.cost)
      ];
      if (row.minutes_source === "default" || row.cost_source === "default") {
        bits.push("default used where the intake had no guess");
      }
      ui.estimates.appendChild(el("p", "estimate", bits.filter(Boolean).join(" · ")));
    });
  }

  function renderPlan(plan) {
    var ui = nodes();
    ui.plan.textContent = "";
    plan = plan || {};
    var totals = plan.totals || {};
    ui.plan.appendChild(el(
      "p",
      "status",
      "From " + text(plan.start) + " · " + number(totals.minutes) + " min · cost " + number(totals.cost) + " (minor units)"
    ));
    var months = Array.isArray(plan.months) ? plan.months : [];
    var groups = {};
    months.forEach(function (month) {
      var quarter = String(month && month.quarter != null ? month.quarter : "");
      if (!groups[quarter]) groups[quarter] = [];
      groups[quarter].push(month || {});
    });
    Object.keys(groups).sort().forEach(function (quarter) {
      var section = el("section", "section");
      section.appendChild(el("h3", "", "Q" + quarter));
      groups[quarter].forEach(function (month) {
        var block = el("div", "month");
        block.appendChild(el(
          "p",
          "",
          text(month.label) + " · " + number(month.minutes) + " min · cost " + number(month.cost)
        ));
        var items = Array.isArray(month.items) ? month.items : [];
        if (!items.length) {
          block.appendChild(el("p", "", "Nothing scheduled."));
        }
        items.forEach(function (task) {
          task = task || {};
          block.appendChild(el(
            "p",
            "",
            [text(task.category), text(task.goal), text(task.task), number(task.minutes) + " min", "cost " + number(task.cost)].filter(Boolean).join(" · ")
          ));
        });
        section.appendChild(block);
      });
      ui.plan.appendChild(section);
    });
  }

  function showProposal(data) {
    var ui = nodes();
    proposal = data;
    var model = data.model || data.source || "builtin";
    var start = data.plan && data.plan.start ? data.plan.start : "";
    ui.label.textContent = model + (start ? " · " + start : "");
    if (data.notice) {
      ui.notice.hidden = false;
      ui.notice.textContent = data.notice;
    } else {
      ui.notice.hidden = true;
      ui.notice.textContent = "";
    }
    renderEstimates(data.estimates);
    renderPlan(data.plan);
    ui.proposal.hidden = false;
    ui.accept.hidden = false;
    ui.accept.disabled = false;
    ui.status.textContent = data.source === "builtin"
      ? "Review this plan. It was made by the built-in planner."
      : "Review this plan.";
    showTop();
  }

  function hideProposal() {
    var ui = nodes();
    proposal = null;
    ui.proposal.hidden = true;
    ui.accept.hidden = true;
    ui.notice.hidden = true;
    ui.notice.textContent = "";
    ui.estimates.textContent = "";
    ui.plan.textContent = "";
  }

  function load() {
    var ui = nodes();
    clearError();
    var intakeId = ui.field.value.trim();
    if (!ID_RE.test(intakeId)) {
      hideProposal();
      showError("Enter an intake id: letters, digits, '.', '_' or '-', up to 60 characters.");
      ui.status.textContent = "";
      return;
    }
    hideProposal();
    setBusy(true, "Loading intake " + intakeId + "…");
    postJSON("/api/seance/plan", {"intake_id": intakeId}).then(function (data) {
      setBusy(false, "");
      showProposal(data);
    }, function (err) {
      setBusy(false, "");
      showError(err && err.message ? err.message : "The intake could not be loaded.");
    });
  }

  function accept() {
    if (!proposal) return;
    var ui = nodes();
    clearError();
    setBusy(true, "Sending the plan…");
    postJSON("/api/seance/plan/accept", {
      intake_id: proposal.intake_id,
      model: proposal.model,
      estimates: proposal.estimates,
      plan: proposal.plan
    }).then(function (data) {
      proposal = null;
      ui.accept.disabled = true;
      ui.sheet.setAttribute("aria-busy", "false");
      ui.load.disabled = false;
      var upstream = data.upstream || "POST /api/plan/generate";
      var line = "Accepted. " + upstream + " has the plan.";
      if (data.generate && data.generate.status) {
        line += " Status: " + data.generate.status + ".";
      }
      ui.status.textContent = line;
      showTop();
    }, function (err) {
      setBusy(false, "Review this plan.");
      showError(err && err.message ? err.message : "The plan could not be saved.");
    });
  }

  function wire() {
    var ui = nodes();
    applyProfile(document.documentElement.getAttribute("data-profile"));
    document.getElementById("seance-form").addEventListener("submit", function (event) {
      event.preventDefault();
      load();
    });
    ui.accept.addEventListener("click", accept);
    ui.phone.addEventListener("click", function () { applyProfile("phone"); });
    ui.eink.addEventListener("click", function () { applyProfile("eink"); });
    document.getElementById("seance-close").addEventListener("click", function () {
      ui.sheet.hidden = true;
    });
    var opener = document.getElementById("open-seance");
    if (opener) {
      opener.addEventListener("click", function () {
        ui.sheet.hidden = false;
      });
    }
    var params = new URLSearchParams(location.search);
    var intakeId = params.get("intake");
    if (intakeId) {
      ui.field.value = intakeId;
      load();
    } else {
      ui.status.textContent = "Enter an intake id.";
    }
  }

  mount();
  wire();

  window.SeancePlan = {
    open: function () {
      var sheet = document.getElementById("seance-plan");
      if (sheet) sheet.hidden = false;
    }
  };
})();
