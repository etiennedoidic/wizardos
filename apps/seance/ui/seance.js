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

/* Planning Seance and step breakdown. Results replace the status line.
   There is no model transcript and no streaming preview. */
(function () {
  "use strict";

  var fitProposal = null;
  var stepProposal = null;

  function text(value) {
    if (value && typeof value === "object" && typeof value.text === "string") return value.text;
    return value == null ? "" : String(value);
  }

  function el(tag, className, content) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (content) node.textContent = content;
    return node;
  }

  function mount() {
    if (document.getElementById("seance-fit")) return;
    var sheet = document.createElement("section");
    sheet.id = "seance-fit";
    sheet.className = "sheet";
    sheet.hidden = true;
    sheet.setAttribute("aria-label", "Planning Seance");

    var bar = el("header", "bar");
    var titles = el("div", "titles");
    titles.appendChild(el("p", "status", "Seance"));
    titles.appendChild(el("h1", "", "Planning Seance"));
    bar.appendChild(titles);
    var tools = el("div", "row");
    tools.appendChild(profileButton("fit-phone", "Phone"));
    tools.appendChild(profileButton("fit-eink", "Eink"));
    var close = el("button", "btn", "Close");
    close.type = "button";
    close.id = "fit-close";
    tools.appendChild(close);
    bar.appendChild(tools);
    sheet.appendChild(bar);

    var fit = document.createElement("form");
    fit.id = "fit-form";
    fit.className = "stack";
    fit.appendChild(labelFor("fit-intake", "Intake"));
    fit.appendChild(field("fit-intake", "year"));
    fit.appendChild(labelFor("fit-resolution", "Resolution"));
    fit.appendChild(resolutionSelect("fit-resolution"));
    fit.appendChild(labelFor("fit-text", "Note or tasks"));
    var area = document.createElement("textarea");
    area.id = "fit-text";
    area.className = "field";
    fit.appendChild(area);
    var fitButton = el("button", "btn primary", "Fit into schedule");
    fitButton.type = "submit";
    fitButton.id = "fit-load";
    fit.appendChild(fitButton);
    sheet.appendChild(fit);

    sheet.appendChild(live("fit-status"));
    sheet.appendChild(note("fit-notice"));
    sheet.appendChild(alertBox("fit-error"));
    var fitBox = el("div", "agent-box");
    fitBox.id = "fit-proposal";
    fitBox.hidden = true;
    fitBox.appendChild(el("span", "agent-label", "builtin"));
    var fitItems = el("div");
    fitItems.id = "fit-items";
    fitBox.appendChild(fitItems);
    sheet.appendChild(fitBox);
    var fitApply = el("button", "btn primary", "Apply decisions");
    fitApply.type = "button";
    fitApply.id = "fit-apply";
    fitApply.hidden = true;
    sheet.appendChild(fitApply);

    sheet.appendChild(el("h2", "", "Break a task into steps"));
    var steps = document.createElement("form");
    steps.id = "steps-form";
    steps.className = "stack";
    steps.appendChild(labelFor("steps-intake", "Intake"));
    steps.appendChild(field("steps-intake", "year"));
    steps.appendChild(labelFor("steps-resolution", "Resolution"));
    steps.appendChild(resolutionSelect("steps-resolution"));
    steps.appendChild(labelFor("steps-title", "Task"));
    steps.appendChild(field("steps-title", ""));
    var stepButton = el("button", "btn", "Propose steps");
    stepButton.type = "submit";
    stepButton.id = "steps-load";
    steps.appendChild(stepButton);
    sheet.appendChild(steps);
    sheet.appendChild(live("steps-status"));
    sheet.appendChild(note("steps-notice"));
    sheet.appendChild(alertBox("steps-error"));
    var stepBox = el("div", "agent-box");
    stepBox.id = "steps-proposal";
    stepBox.hidden = true;
    stepBox.appendChild(el("span", "agent-label", "builtin"));
    var stepItems = el("div");
    stepItems.id = "steps-items";
    stepBox.appendChild(stepItems);
    sheet.appendChild(stepBox);
    var stepApply = el("button", "btn primary", "Apply decisions");
    stepApply.type = "button";
    stepApply.id = "steps-apply";
    stepApply.hidden = true;
    sheet.appendChild(stepApply);

    document.body.appendChild(sheet);
  }

  function profileButton(id, label) {
    var button = el("button", "btn", label);
    button.type = "button";
    button.id = id;
    button.setAttribute("aria-pressed", "false");
    return button;
  }

  function labelFor(id, content) {
    var node = el("label", "", content);
    node.htmlFor = id;
    return node;
  }

  function field(id, value) {
    var input = document.createElement("input");
    input.id = id;
    input.className = "field";
    input.value = value;
    input.autocomplete = "off";
    return input;
  }

  function resolutionSelect(id) {
    var select = document.createElement("select");
    select.id = id;
    select.className = "field";
    ["minute", "hour", "day", "week", "month"].forEach(function (name) {
      var option = document.createElement("option");
      option.value = name;
      option.textContent = name;
      select.appendChild(option);
    });
    return select;
  }

  function live(id) {
    var node = el("p", "status");
    node.id = id;
    node.setAttribute("role", "status");
    node.setAttribute("aria-live", "polite");
    return node;
  }

  function note(id) {
    var node = el("p", "notice");
    node.id = id;
    node.hidden = true;
    return node;
  }

  function alertBox(id) {
    var node = el("p", "error");
    node.id = id;
    node.hidden = true;
    node.setAttribute("role", "alert");
    return node;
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

  function showError(id, message) {
    var node = document.getElementById(id);
    node.hidden = false;
    node.textContent = "Error: " + message;
  }

  function clearError(id) {
    var node = document.getElementById(id);
    node.hidden = true;
    node.textContent = "";
  }

  function showNotice(id, message) {
    var node = document.getElementById(id);
    if (!message) {
      node.hidden = true;
      node.textContent = "";
      return;
    }
    node.hidden = false;
    node.textContent = message;
  }

  function renderItems(listId, items, mode) {
    var list = document.getElementById(listId);
    list.textContent = "";
    (items || []).forEach(function (item) {
      var block = el("div", "item");
      block.dataset.key = item.key;
      var bits = [text(item.title), item.display ? text(item.display) : (item.minutes || 0) + " min"];
      if (item.fits === false) bits.push("does not fit");
      block.appendChild(el("p", "", bits.filter(Boolean).join(" · ")));
      if (item.start) {
        block.appendChild(el("p", "when", item.start + " to " + (item.end || item.start)));
      }
      if (item.reason) block.appendChild(el("p", "", text(item.reason)));
      var row = el("div", "row");
      ["accept", "edit", "reject"].forEach(function (action) {
        var button = el("button", "btn", action);
        button.type = "button";
        button.dataset.action = action;
        button.setAttribute("aria-pressed", "false");
        button.addEventListener("click", function () {
          block.dataset.decision = action;
          row.querySelectorAll("button").forEach(function (peer) {
            peer.setAttribute("aria-pressed", peer === button ? "true" : "false");
          });
          var editor = block.querySelector(".edit-row");
          if (editor) editor.hidden = action !== "edit";
        });
        row.appendChild(button);
      });
      block.appendChild(row);
      var editor = el("div", "edit-row stack");
      editor.hidden = true;
      var title = document.createElement("input");
      title.className = "field edit-title";
      title.value = text(item.title);
      var minutes = document.createElement("input");
      minutes.className = "field edit-minutes";
      minutes.type = "number";
      minutes.min = "0";
      minutes.step = "1";
      minutes.value = String(item.minutes || 0);
      editor.appendChild(title);
      editor.appendChild(minutes);
      if (mode === "fit") {
        var start = document.createElement("input");
        start.className = "field edit-start";
        start.value = item.start || "";
        var end = document.createElement("input");
        end.className = "field edit-end";
        end.value = item.end || "";
        editor.appendChild(start);
        editor.appendChild(end);
      }
      block.appendChild(editor);
      list.appendChild(block);
    });
  }

  function decisionsFrom(listId, mode) {
    var decisions = [];
    document.querySelectorAll("#" + listId + " .item").forEach(function (block) {
      if (!block.dataset.decision) return;
      var decision = {key: block.dataset.key, action: block.dataset.decision};
      if (decision.action === "edit") {
        decision.title = block.querySelector(".edit-title").value;
        decision.minutes = Number(block.querySelector(".edit-minutes").value);
        if (mode === "fit") {
          var start = block.querySelector(".edit-start").value.trim();
          var end = block.querySelector(".edit-end").value.trim();
          if (start) decision.start = start;
          if (end) decision.end = end;
        }
      }
      decisions.push(decision);
    });
    return decisions;
  }

  function showFit(data) {
    fitProposal = data;
    var box = document.getElementById("fit-proposal");
    box.hidden = false;
    box.querySelector(".agent-label").textContent = data.model || data.source || "builtin";
    showNotice("fit-notice", data.notice || "");
    renderItems("fit-items", data.items, "fit");
    document.getElementById("fit-apply").hidden = false;
    document.getElementById("fit-status").textContent = "Review this fit. Accept, edit, or reject each item.";
  }

  function showSteps(data) {
    stepProposal = data;
    var box = document.getElementById("steps-proposal");
    box.hidden = false;
    box.querySelector(".agent-label").textContent = data.model || data.source || "builtin";
    showNotice("steps-notice", data.notice || "");
    var sprint = data.sprint && data.sprint.display ? " Sprint " + text(data.sprint.display) + "." : "";
    renderItems("steps-items", data.steps, "steps");
    document.getElementById("steps-apply").hidden = false;
    document.getElementById("steps-status").textContent = "Review these steps." + sprint;
  }

  function loadFit(event) {
    event.preventDefault();
    clearError("fit-error");
    fitProposal = null;
    document.getElementById("fit-proposal").hidden = true;
    document.getElementById("fit-apply").hidden = true;
    document.getElementById("fit-status").textContent = "Fitting this into the schedule.";
    postJSON("/api/seance/fit", {
      intake_id: document.getElementById("fit-intake").value.trim(),
      resolution: document.getElementById("fit-resolution").value,
      text: document.getElementById("fit-text").value
    }).then(showFit, function (err) {
      document.getElementById("fit-status").textContent = "";
      showError("fit-error", err && err.message ? err.message : "The fit could not be prepared.");
    });
  }

  function applyFit() {
    if (!fitProposal) return;
    clearError("fit-error");
    document.getElementById("fit-status").textContent = "Saving the decisions.";
    postJSON("/api/seance/fit/review", {
      proposal_id: fitProposal.proposal_id,
      decisions: decisionsFrom("fit-items", "fit")
    }).then(function (data) {
      fitProposal = null;
      document.getElementById("fit-apply").hidden = true;
      document.getElementById("fit-status").textContent = "Saved. Action " + (data.action_id || "") + ".";
    }, function (err) {
      showError("fit-error", err && err.message ? err.message : "The fit could not be saved.");
    });
  }

  function loadSteps(event) {
    event.preventDefault();
    clearError("steps-error");
    stepProposal = null;
    document.getElementById("steps-proposal").hidden = true;
    document.getElementById("steps-apply").hidden = true;
    document.getElementById("steps-status").textContent = "Preparing steps.";
    postJSON("/api/seance/steps", {
      intake_id: document.getElementById("steps-intake").value.trim(),
      resolution: document.getElementById("steps-resolution").value,
      title: document.getElementById("steps-title").value
    }).then(showSteps, function (err) {
      document.getElementById("steps-status").textContent = "";
      showError("steps-error", err && err.message ? err.message : "The steps could not be prepared.");
    });
  }

  /* Applied steps can be reversed with POST /api/seance/actions/{id}/undo. */
  function applySteps() {
    if (!stepProposal) return;
    clearError("steps-error");
    document.getElementById("steps-status").textContent = "Saving the decisions.";
    postJSON("/api/seance/steps/review", {
      proposal_id: stepProposal.proposal_id,
      decisions: decisionsFrom("steps-items", "steps")
    }).then(function (data) {
      stepProposal = null;
      document.getElementById("steps-apply").hidden = true;
      document.getElementById("steps-status").textContent = "Saved. Action " + (data.action_id || "") + ".";
    }, function (err) {
      showError("steps-error", err && err.message ? err.message : "The steps could not be saved.");
    });
  }

  function applyProfile(profile) {
    var next = profile === "eink" ? "eink" : "phone";
    document.documentElement.setAttribute("data-profile", next);
    try { localStorage.setItem("wos.profile", next); } catch (err) { /* keep the attribute */ }
    var phone = document.getElementById("fit-phone");
    var eink = document.getElementById("fit-eink");
    if (phone) phone.setAttribute("aria-pressed", next === "phone" ? "true" : "false");
    if (eink) eink.setAttribute("aria-pressed", next === "eink" ? "true" : "false");
  }

  function openPlanning(textValue) {
    mount();
    var sheet = document.getElementById("seance-fit");
    sheet.hidden = false;
    if (typeof textValue === "string") document.getElementById("fit-text").value = textValue;
    applyProfile(document.documentElement.getAttribute("data-profile"));
  }

  mount();
  document.getElementById("fit-form").addEventListener("submit", loadFit);
  document.getElementById("fit-apply").addEventListener("click", applyFit);
  document.getElementById("steps-form").addEventListener("submit", loadSteps);
  document.getElementById("steps-apply").addEventListener("click", applySteps);
  document.getElementById("fit-close").addEventListener("click", function () {
    document.getElementById("seance-fit").hidden = true;
  });
  document.getElementById("fit-phone").addEventListener("click", function () { applyProfile("phone"); });
  document.getElementById("fit-eink").addEventListener("click", function () { applyProfile("eink"); });
  var opener = document.getElementById("open-planning");
  if (opener) opener.addEventListener("click", function () { openPlanning(); });
  applyProfile(document.documentElement.getAttribute("data-profile"));

  var previous = window.SeancePlan || {};
  previous.openPlanning = openPlanning;
  window.SeancePlan = previous;
})();
