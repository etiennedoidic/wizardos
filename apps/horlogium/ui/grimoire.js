/* Grimoire note loop. Helpers copy core.note_loop. Keep them in step.
   A missing route uses the fixtures and the Sample data label.
   Run Scarab now and thread send stay off when AI is off. */
(function (global) {
  "use strict";

  var SECTION_ORDER = ["etienne", "formatted", "agent"];
  var SECTION_FOLDERS = { etienne: "etienne/", formatted: "formatted/", agent: "agent/" };
  var SECTION_KINDS = { etienne: "user", formatted: "formatted", agent: "agent" };
  var PAGES = ["notes", "note", "proposals", "thread"];

  var state = {
    sample: false,
    ai: "off",
    view: "notes",
    page: 0,
    tree: { sections: [] },
    note: null,
    selectedId: "",
    proposals: [],
    messages: [],
    runStatus: ""
  };

  function text(value) {
    return value == null ? "" : String(value).trim();
  }

  function destinationLabel(proposal) {
    if (!proposal) return "";
    var labeled = text(proposal.destination_label);
    if (labeled) return labeled;
    var kind = text(proposal.kind).toLowerCase().replace(/-/g, "_");
    var dest = text(proposal.destination).toLowerCase().replace(/-/g, "_");
    var token = kind || dest;
    if (token === "schedule" || token === "date" || token === "planner" || token === "plan") return "Planner";
    if (token === "todo" || token === "to_do" || token === "task" || token === "task_wizard" || token === "taskwizard" || token === "horlogium" || token === "tasks") {
      return "Task Wizard";
    }
    if (token === "delete") return "Grimoire";
    return text(proposal.destination || proposal.kind);
  }

  function scarabAvailability(status) {
    if (status === 405) return "ready";
    if (typeof status === "number" && status >= 200 && status < 300) return "ready";
    return "off";
  }

  function undoConflict(status) {
    return status === 409;
  }

  function bucketSection(raw, user) {
    var bucket = text(raw && raw.author_bucket).toLowerCase();
    if (bucket === "user") return "etienne";
    if (bucket === "formatted" || bucket === "agent") return bucket;
    var folder = text((raw && (raw.folder || raw.path)) || "");
    if (folder.indexOf(user + "/") === 0 || folder === user) return "etienne";
    if (folder.indexOf("formatted") === 0) return "formatted";
    if (folder.indexOf("agent") === 0) return "agent";
    return "";
  }

  function noteEntry(raw) {
    if (!raw || typeof raw !== "object") return null;
    var id = text(raw.id);
    if (!id) return null;
    var author = text(raw.author);
    if (!author && raw.metadata) author = text(raw.metadata.author);
    if (!author) author = text(raw.by).toLowerCase() === "human" || !text(raw.by) ? "human" : "agent";
    return {
      id: id,
      title: text(raw.title) || id,
      path: text(raw.path),
      author: author,
      folder: text(raw.folder),
      author_bucket: text(raw.author_bucket)
    };
  }

  function sectionOf(sectionId, rawNotes, raw) {
    var notes = [];
    (rawNotes || []).forEach(function (item) {
      var entry = noteEntry(item);
      if (entry) notes.push(entry);
    });
    var folder = SECTION_FOLDERS[sectionId] || sectionId + "/";
    var title = folder;
    var kind = SECTION_KINDS[sectionId] || sectionId;
    if (raw) {
      folder = text(raw.folder) || folder;
      title = text(raw.title) || folder;
      kind = text(raw.kind) || kind;
    }
    return { id: sectionId, folder: folder, title: title, kind: kind, notes: notes };
  }

  function parseTree(payload) {
    var found = {};
    var user = payload && text(payload.user) ? text(payload.user) : "etienne";
    if (payload && Array.isArray(payload.notes) && !Array.isArray(payload.sections)) {
      var grouped = { etienne: [], formatted: [], agent: [] };
      payload.notes.forEach(function (item) {
        var sectionId = bucketSection(item, user);
        if (grouped[sectionId]) grouped[sectionId].push(item);
      });
      SECTION_ORDER.forEach(function (sectionId) {
        var folder = sectionId === "etienne" ? user + "/" : SECTION_FOLDERS[sectionId];
        found[sectionId] = sectionOf(sectionId, grouped[sectionId], {
          folder: folder,
          title: folder,
          kind: SECTION_KINDS[sectionId]
        });
      });
    } else if (payload && Array.isArray(payload.sections)) {
      payload.sections.forEach(function (item) {
        if (!item) return;
        var sectionId = text(item.id || item.folder).replace(/\/$/, "");
        if (SECTION_ORDER.indexOf(sectionId) !== -1) found[sectionId] = sectionOf(sectionId, item.notes, item);
      });
    } else if (payload && typeof payload === "object") {
      SECTION_ORDER.forEach(function (sectionId) {
        var raw = payload[sectionId] || payload[SECTION_FOLDERS[sectionId]];
        if (raw && Array.isArray(raw.notes)) found[sectionId] = sectionOf(sectionId, raw.notes, raw);
        else if (Array.isArray(raw)) found[sectionId] = sectionOf(sectionId, raw);
      });
    }
    var sections = SECTION_ORDER.map(function (sectionId) {
      return found[sectionId] || sectionOf(sectionId, []);
    });
    if (user !== "etienne") {
      sections[0].folder = user + "/";
      sections[0].title = user + "/";
    }
    return { sections: sections, user: user };
  }

  function parseScarabNote(raw) {
    if (!raw || typeof raw !== "object") return null;
    var line = text(raw.text);
    if (!line) return null;
    var actionId = raw.action_id;
    if (actionId == null || actionId === "") actionId = raw.id;
    return {
      text: line,
      action_id: actionId == null ? "" : String(actionId),
      at: text(raw.at),
      by: text(raw.by) || "llm_written"
    };
  }

  function parseNote(payload) {
    if (!payload || typeof payload !== "object") return null;
    var id = text(payload.id);
    if (!id) return null;
    var folder = text(payload.folder);
    var section = bucketSection(payload, "etienne");
    if (!section) {
      section = text(payload.section || folder).replace(/\/$/, "");
      if (SECTION_ORDER.indexOf(section) === -1) {
        var path = text(payload.path);
        var head = path ? path.split("/")[0] : "";
        section = head === "etienne" || folder.indexOf("etienne") === 0 ? "etienne" : (SECTION_ORDER.indexOf(head) !== -1 ? head : "etienne");
      }
    }
    var body = typeof payload.content === "string" ? payload.content : (typeof payload.text === "string" ? payload.text : (typeof payload.body === "string" ? payload.body : text(payload.body)));
    var author = text(payload.author);
    if (!author && payload.metadata) author = text(payload.metadata.author);
    if (!author) author = text(payload.by).toLowerCase() === "human" || !text(payload.by) ? "human" : "agent";
    return {
      id: id,
      title: text(payload.title) || id,
      section: section,
      folder: folder || SECTION_FOLDERS[section],
      path: text(payload.path),
      author: author,
      author_bucket: text(payload.author_bucket),
      body: body,
      created: text(payload.created),
      updated: text(payload.updated),
      version: payload.version,
      category: text(payload.category),
      kind: text(payload.kind),
      provenance: text(payload.provenance || payload.by),
      scarab_note: parseScarabNote(payload.scarab_note)
    };
  }

  function parseProposals(payload) {
    var rows = [];
    if (Array.isArray(payload)) rows = payload;
    else if (payload && Array.isArray(payload.proposals)) rows = payload.proposals;
    var found = [];
    rows.forEach(function (item) {
      if (!item || typeof item !== "object") return;
      var id = text(item.id);
      if (!id) return;
      var summary = text(item.summary || item.text || item.title || item.body);
      found.push({
        id: id,
        kind: text(item.kind),
        title: text(item.title) || summary || id,
        text: summary,
        destination: text(item.destination || item.kind),
        destination_label: destinationLabel(item),
        note_id: text(item.note_id || item.source_note_id),
        status: text(item.status) || "pending",
        payload: item.payload && typeof item.payload === "object" ? item.payload : {}
      });
    });
    return found;
  }

  function openProposals(proposals) {
    return (proposals || []).filter(function (item) {
      var status = text(item.status).toLowerCase();
      return status === "" || status === "open" || status === "pending";
    });
  }

  function parseThread(payload) {
    var rows = [];
    if (Array.isArray(payload)) rows = payload;
    else if (payload && Array.isArray(payload.messages)) rows = payload.messages;
    var found = [];
    rows.forEach(function (item) {
      if (!item || typeof item !== "object") return;
      var id = text(item.id);
      var body = typeof item.text === "string" ? item.text : text(item.text);
      if (!id && !body) return;
      var role = text(item.role).toLowerCase();
      if (role !== "user" && role !== "scarab" && role !== "agent") {
        role = text(item.by).indexOf("llm") === 0 ? "scarab" : "user";
      }
      if (role === "agent") role = "scarab";
      var choices = Array.isArray(item.choices) ? item.choices.map(text).filter(Boolean) : [];
      var kind = text(item.kind) || "message";
      var proposal = item.proposal && typeof item.proposal === "object" ? item.proposal : null;
      if (proposal && text(proposal.kind) === "delete") kind = "delete_confirm";
      found.push({
        id: id || "msg-" + (found.length + 1),
        role: role,
        kind: kind,
        text: body,
        choices: choices,
        note_id: text(item.note_id),
        created_at: text(item.created_at),
        proposal_id: proposal ? text(proposal.id) : "",
        requires_confirm: !!item.requires_confirm || kind === "delete_confirm" || kind === "unsure_filing" || kind === "question"
      });
    });
    return found;
  }

  function humanMarker(note) {
    if (!note) return null;
    var author = text(note.author).toLowerCase();
    var provenance = text(note.provenance).toLowerCase();
    var section = text(note.section).toLowerCase();
    if (author === "human" && provenance !== "llm_written" && provenance !== "llm_formatted" && section === "etienne") {
      return null;
    }
    if (provenance === "llm_formatted" || section === "formatted" || author === "system") return "✦ formatted";
    if (author === "agent" || provenance === "llm_written" || section === "agent") return "✦ drafted";
    return null;
  }

  function scarabMarker() {
    return "✦ Scarab";
  }

  function live(message) {
    var node = document.getElementById("live");
    if (node) node.textContent = message || "";
  }

  function setStatus(message) {
    var node = document.getElementById("status");
    if (node) node.textContent = message || "";
  }

  function showSample(on) {
    var node = document.getElementById("sample");
    if (!node) return;
    node.hidden = !on;
    node.textContent = global.HorlogiumLoad.SAMPLE_LABEL;
  }

  function eink() {
    return document.documentElement.getAttribute("data-profile") === "eink";
  }

  function button(className, label, onClick) {
    var node = document.createElement("button");
    node.type = "button";
    node.className = className || "";
    node.textContent = label;
    if (onClick) node.addEventListener("click", onClick);
    return node;
  }

  function keepQuery(file) {
    if (global.HorlogiumPlan && HorlogiumPlan.pageHref) return HorlogiumPlan.pageHref(file);
    return file;
  }

  function bindNav() {
    ["day-link", "week-link", "year-link", "review-link", "grimoire-link"].forEach(function (id) {
      var link = document.getElementById(id);
      if (!link) return;
      var file = link.getAttribute("href") || "";
      link.href = keepQuery(file.split("?")[0]);
    });
  }

  function setView(view) {
    if (view !== "notes" && view !== "proposals" && view !== "thread") view = "notes";
    state.view = view;
    ["notes", "proposals", "thread"].forEach(function (name) {
      var tab = document.getElementById("tab-" + name);
      var panel = document.getElementById("panel-" + name);
      if (tab) tab.setAttribute("aria-pressed", name === view ? "true" : "false");
      if (panel && !eink()) panel.hidden = name !== view;
    });
    paintPages();
  }

  function paintPages() {
    var panels = {
      notes: document.getElementById("panel-notes"),
      proposals: document.getElementById("panel-proposals"),
      thread: document.getElementById("panel-thread")
    };
    var tree = document.getElementById("tree");
    var reader = document.getElementById("reader");
    var label = document.getElementById("page-label");
    if (!eink()) {
      if (tree) tree.hidden = false;
      if (reader) reader.hidden = false;
      Object.keys(panels).forEach(function (name) {
        if (panels[name]) panels[name].hidden = name !== state.view;
      });
      if (label) label.textContent = "Page 1";
      return;
    }
    if (state.page < 0) state.page = 0;
    if (state.page > PAGES.length - 1) state.page = PAGES.length - 1;
    var page = PAGES[state.page];
    if (panels.notes) panels.notes.hidden = page !== "notes" && page !== "note";
    if (panels.proposals) panels.proposals.hidden = page !== "proposals";
    if (panels.thread) panels.thread.hidden = page !== "thread";
    if (tree) tree.hidden = page !== "notes";
    if (reader) reader.hidden = page !== "note";
    if (label) label.textContent = "Page " + (state.page + 1);
    if (page === "notes" || page === "note") state.view = "notes";
    if (page === "proposals") state.view = "proposals";
    if (page === "thread") state.view = "thread";
    ["notes", "proposals", "thread"].forEach(function (name) {
      var tab = document.getElementById("tab-" + name);
      if (tab) tab.setAttribute("aria-pressed", name === state.view ? "true" : "false");
    });
  }

  function paintAi() {
    var off = state.ai !== "ready";
    var run = document.getElementById("run-scarab");
    var send = document.getElementById("thread-send");
    var input = document.getElementById("thread-input");
    var banner = document.getElementById("ai-state");
    if (run) {
      run.disabled = off;
      run.textContent = off ? "AI is off" : "Run Scarab now";
    }
    if (send) {
      send.disabled = off;
      send.textContent = off ? "AI is off" : "Send";
    }
    if (input) input.disabled = off;
    if (banner) banner.hidden = !off;
  }

  function paintTree() {
    var root = document.getElementById("tree");
    if (!root) return;
    root.replaceChildren();
    (state.tree.sections || []).forEach(function (section) {
      var box = document.createElement("section");
      box.className = "note-section";
      box.dataset.section = section.id;
      var heading = document.createElement("h2");
      heading.textContent = section.title || section.folder;
      box.appendChild(heading);
      var list = document.createElement("ul");
      (section.notes || []).forEach(function (note) {
        var item = document.createElement("li");
        var pick = button("note-pick", note.title, function () {
          openNote(note.id);
        });
        pick.dataset.id = note.id;
        if (note.id === state.selectedId) pick.setAttribute("aria-current", "true");
        item.appendChild(pick);
        list.appendChild(item);
      });
      if (!(section.notes || []).length) {
        var empty = document.createElement("li");
        empty.className = "quiet";
        empty.textContent = "No notes.";
        list.appendChild(empty);
      }
      box.appendChild(list);
      root.appendChild(box);
    });
  }

  function paintNote() {
    var root = document.getElementById("reader");
    if (!root) return;
    root.replaceChildren();
    var note = state.note;
    if (!note) {
      var hint = document.createElement("p");
      hint.className = "quiet";
      hint.textContent = "Select a note.";
      root.appendChild(hint);
      return;
    }
    var title = document.createElement("h2");
    title.textContent = note.title;
    root.appendChild(title);
    var section = document.createElement("span");
    section.className = "section-badge";
    section.textContent = note.folder || note.section;
    root.appendChild(section);
    var author = document.createElement("span");
    author.className = "author-badge";
    author.textContent = note.author || "human";
    root.appendChild(author);
    var marker = humanMarker(note);
    if (marker) {
      var mark = document.createElement("span");
      mark.className = "provenance";
      mark.textContent = marker;
      mark.title = "Agent text";
      root.appendChild(mark);
    }
    var meta = document.createElement("p");
    meta.className = "note-meta";
    var bits = [];
    if (note.category) bits.push(note.category);
    if (note.kind) bits.push(note.kind);
    if (note.created) bits.push(note.created);
    if (note.version != null && note.version !== "") bits.push("version " + note.version);
    meta.textContent = bits.join(" · ");
    root.appendChild(meta);
    var human = document.createElement("div");
    human.className = note.author === "human" && note.section === "etienne" ? "human-block" : "agent-block";
    var body = document.createElement("p");
    body.className = "note-body";
    body.textContent = note.body || "";
    human.appendChild(body);
    root.appendChild(human);
    if (note.scarab_note && note.scarab_note.text) {
      root.appendChild(paintScarabLine(note));
    }
  }

  function paintScarabLine(note) {
    var line = note.scarab_note;
    var box = document.createElement("div");
    box.className = "scarab-line";
    box.dataset.actionId = line.action_id || "";
    var mark = document.createElement("span");
    mark.className = "provenance";
    mark.textContent = scarabMarker();
    mark.title = "Scarab filing note";
    box.appendChild(mark);
    var body = document.createElement("p");
    body.className = "note-body";
    body.textContent = line.text;
    box.appendChild(body);
    if (line.at) {
      var when = document.createElement("p");
      when.className = "note-meta";
      when.textContent = line.at;
      box.appendChild(when);
    }
    var actions = document.createElement("div");
    actions.className = "scarab-line-actions";
    var undo = button("undo-scarab", "Undo", function () {
      undoFiling(note);
    });
    if (!line.action_id) undo.disabled = true;
    actions.appendChild(undo);
    box.appendChild(actions);
    return box;
  }

  function paintProposals() {
    var root = document.getElementById("proposal-list");
    if (!root) return;
    root.replaceChildren();
    var rows = openProposals(state.proposals);
    if (!rows.length) {
      var empty = document.createElement("li");
      empty.className = "quiet";
      empty.textContent = "No open proposals.";
      root.appendChild(empty);
      return;
    }
    rows.forEach(function (proposal) {
      var item = document.createElement("li");
      item.dataset.id = proposal.id;
      var title = document.createElement("strong");
      title.textContent = proposal.title;
      item.appendChild(title);
      var dest = document.createElement("p");
      dest.className = "dest-label";
      dest.textContent = "Goes to " + (proposal.destination_label || destinationLabel(proposal));
      item.appendChild(dest);
      var body = document.createElement("p");
      body.textContent = proposal.text;
      item.appendChild(body);
      var actions = document.createElement("div");
      actions.className = "proposal-actions";
      actions.appendChild(button("accept-proposal is-default", "Accept", function () {
        decideProposal(proposal, "accept");
      }));
      actions.appendChild(button("dismiss-proposal", "Dismiss", function () {
        decideProposal(proposal, "dismiss");
      }));
      item.appendChild(actions);
      root.appendChild(item);
    });
  }

  function paintThread() {
    var root = document.getElementById("thread-list");
    if (!root) return;
    root.replaceChildren();
    (state.messages || []).forEach(function (message) {
      var item = document.createElement("li");
      item.className = message.role === "user" ? "role-user" : "role-scarab";
      item.dataset.id = message.id;
      var who = document.createElement("p");
      who.className = "note-meta";
      who.textContent = message.role === "user" ? "You" : "Scarab";
      item.appendChild(who);
      if (message.role !== "user") {
        var mark = document.createElement("span");
        mark.className = "provenance";
        mark.textContent = scarabMarker();
        item.appendChild(mark);
      }
      var body = document.createElement("p");
      body.className = "note-body";
      body.textContent = message.text;
      item.appendChild(body);
      if (message.kind === "unsure_filing" && message.choices.length) {
        var choices = document.createElement("div");
        choices.className = "choice-row";
        message.choices.forEach(function (choice) {
          var pick = button("file-choice", "File under " + choice, function () {
            sendThread("File " + (message.note_id || "this note") + " under " + choice + ".", {
              in_reply_to: message.id,
              choice: choice
            });
          });
          if (state.ai !== "ready") pick.disabled = true;
          choices.appendChild(pick);
        });
        item.appendChild(choices);
      }
      if (message.kind === "delete_confirm") {
        var row = document.createElement("div");
        row.className = "choice-row";
        var ask = button("ask-delete", "Review delete", function () {
          confirmDelete(message);
        });
        row.appendChild(ask);
        item.appendChild(row);
      }
      if (message.kind === "question") {
        var hint = document.createElement("p");
        hint.className = "quiet";
        hint.textContent = "Reply below to refile this note. Nothing moves until you send.";
        item.appendChild(hint);
      }
      root.appendChild(item);
    });
  }

  function paint() {
    showSample(state.sample);
    paintAi();
    paintTree();
    paintNote();
    paintProposals();
    paintThread();
    paintPages();
    var ready = state.sample ? "Sample notes are open." : "Notes are open.";
    if (state.runStatus) ready = state.runStatus;
    setStatus(ready);
  }

  function openNote(id) {
    state.selectedId = id;
    return global.HorlogiumLoad.getGrimoireNote(id).then(function (result) {
      if (result && result.sample) state.sample = true;
      state.note = parseNote(result && result.body);
      if (eink()) state.page = 1;
      paint();
    });
  }

  function undoFiling(note) {
    var actionId = note && note.scarab_note ? note.scarab_note.action_id : "";
    if (!actionId) return;
    global.HorlogiumLoad.postUndo(actionId).then(function (result) {
      if (undoConflict(result && result.status)) {
        live("Changed elsewhere.");
        setStatus("Changed elsewhere.");
        return;
      }
      if (result && result.status >= 200 && result.status < 300) {
        note.scarab_note = null;
        live("Filing line undone.");
        paint();
        return;
      }
      if (state.sample || !result || result.status === 0 || result.status === 404) {
        note.scarab_note = null;
        live("Filing line undone on this page. Sample data is not saved.");
        paint();
        return;
      }
      live("The filing line could not be undone.");
    });
  }

  function decideProposal(proposal, action) {
    var send = action === "accept"
      ? global.HorlogiumLoad.postProposalAccept(proposal.id)
      : global.HorlogiumLoad.postProposalDismiss(proposal.id);
    send.then(function (result) {
      var ok = result && result.status >= 200 && result.status < 300;
      var missing = !result || result.status === 0 || result.status === 404;
      if (!ok && !missing) {
        live(action === "accept" ? "The proposal could not be accepted." : "The proposal could not be dismissed.");
        return;
      }
      state.proposals = state.proposals.map(function (row) {
        if (row.id !== proposal.id) return row;
        var next = {};
        Object.keys(row).forEach(function (key) { next[key] = row[key]; });
        next.status = action === "accept" ? "accepted" : "dismissed";
        return next;
      });
      live(action === "accept" ? "Proposal accepted." : "Proposal dismissed.");
      if (missing) state.sample = true;
      paint();
    });
  }

  function sendThread(message, extra) {
    if (state.ai !== "ready") {
      live("AI is off");
      return;
    }
    var payload = { text: text(message) };
    extra = extra || {};
    Object.keys(extra).forEach(function (key) {
      if (extra[key] != null && extra[key] !== "") payload[key] = extra[key];
    });
    if (!payload.text) return;
    global.HorlogiumLoad.postScarabThread(payload).then(function (result) {
      if (!result || result.status === 404 || result.status === 503 || result.status === 0) {
        state.ai = "off";
        paintAi();
        live("AI is off");
        return;
      }
      if (result.status < 200 || result.status >= 300) {
        live("The message could not be sent.");
        return;
      }
      var input = document.getElementById("thread-input");
      if (input) input.value = "";
      refreshLoop();
    });
  }

  function runScarab() {
    if (state.ai !== "ready") {
      live("AI is off");
      return;
    }
    setStatus("Running Scarab…");
    global.HorlogiumLoad.postScarabRun().then(function (result) {
      if (!result || result.status === 404 || result.status === 503 || result.status === 0) {
        state.ai = "off";
        state.runStatus = "AI is off";
        paint();
        return;
      }
      if (result.status < 200 || result.status >= 300) {
        state.runStatus = "Scarab could not run.";
        paint();
        return;
      }
      state.runStatus = "Scarab finished.";
      refreshLoop();
    });
  }

  function focusables(root) {
    return [].filter.call(root.querySelectorAll("button, textarea, input, select, a"), function (node) {
      return !node.disabled && node.offsetParent !== null;
    });
  }

  function confirmDelete(message) {
    var shade = document.getElementById("confirm-shade");
    var root = document.getElementById("confirm-dialog");
    if (!shade || !root) return;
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
    title.id = "confirm-title";
    title.className = "title-knockout";
    title.textContent = "Delete note";
    bar.appendChild(closeBox);
    bar.appendChild(title);
    root.appendChild(bar);
    var body = document.createElement("div");
    body.className = "window-body";
    var prompt = document.createElement("p");
    prompt.className = "prompt";
    prompt.textContent = message.text || "Delete this note?";
    var actions = document.createElement("div");
    actions.className = "dialog-actions";
    var yes = button("confirm-delete is-default", "Open proposals", function () {
      close();
      setView("proposals");
      live("Accept the delete proposal to remove the note. Nothing is deleted until you Accept.");
    });
    if (state.ai !== "ready") yes.disabled = true;
    var no = button("cancel-delete", "Cancel", function () {
      close();
    });
    actions.appendChild(yes);
    actions.appendChild(no);
    body.appendChild(prompt);
    body.appendChild(actions);
    root.appendChild(body);
    shade.hidden = false;
    yes.focus();
  }

  function refreshLoop() {
    var load = global.HorlogiumLoad;
    return Promise.all([
      load.getGrimoireTree(),
      load.getScarabProposals(),
      load.getScarabThread(),
      load.probeScarab()
    ]).then(function (parts) {
      state.sample = !!(parts[0].sample || parts[1].sample || parts[2].sample);
      state.tree = parseTree(parts[0].body);
      state.proposals = parseProposals(parts[1].body);
      state.messages = parseThread(parts[2].body);
      state.ai = scarabAvailability(parts[3]);
      if (state.selectedId) {
        return load.getGrimoireNote(state.selectedId).then(function (noteResult) {
          if (noteResult && noteResult.sample) state.sample = true;
          state.note = parseNote(noteResult && noteResult.body);
          paint();
        });
      }
      paint();
    });
  }

  function startView() {
    var params = new URLSearchParams(global.location.search);
    var view = params.get("view");
    if (view === "proposals" || view === "thread" || view === "notes") setView(view);
    else setView("notes");
    if (eink()) {
      if (view === "proposals") state.page = 2;
      else if (view === "thread") state.page = 3;
      else state.page = 0;
    }
  }

  function bind() {
    bindNav();
    var notes = document.getElementById("tab-notes");
    var proposals = document.getElementById("tab-proposals");
    var thread = document.getElementById("tab-thread");
    if (notes) notes.addEventListener("click", function () { setView("notes"); if (eink()) { state.page = 0; paintPages(); } });
    if (proposals) proposals.addEventListener("click", function () { setView("proposals"); if (eink()) { state.page = 2; paintPages(); } });
    if (thread) thread.addEventListener("click", function () { setView("thread"); if (eink()) { state.page = 3; paintPages(); } });
    var run = document.getElementById("run-scarab");
    if (run) run.addEventListener("click", runScarab);
    var form = document.getElementById("thread-form");
    if (form) {
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        var input = document.getElementById("thread-input");
        sendThread(input ? input.value : "");
      });
    }
    var prev = document.getElementById("page-prev");
    var next = document.getElementById("page-next");
    if (prev) prev.addEventListener("click", function () {
      state.page -= 1;
      paintPages();
    });
    if (next) next.addEventListener("click", function () {
      state.page += 1;
      paintPages();
    });
    var profileButton = document.getElementById("profile-toggle");
    if (profileButton && profileButton.tagName === "SELECT") {
      profileButton.addEventListener("change", function () {
        HorlogiumLoad.setProfile(profileButton.value);
        paintPages();
      });
    }
    if (global.HorlogiumLoad) HorlogiumLoad.watchLayout(paintPages);
  }

  global.HorlogiumGrimoire = {
    parseTree: parseTree,
    parseNote: parseNote,
    parseProposals: parseProposals,
    parseThread: parseThread,
    destinationLabel: destinationLabel,
    scarabAvailability: scarabAvailability,
    undoConflict: undoConflict,
    humanMarker: humanMarker,
    scarabMarker: scarabMarker,
    openProposals: openProposals
  };

  bind();
  startView();
  refreshLoop().then(function () {
    var params = new URLSearchParams(global.location.search);
    var noteId = params.get("note") || "etienne-workbench-top";
    return openNote(noteId);
  });
})(window);
