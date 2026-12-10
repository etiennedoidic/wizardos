// Pensieve intake: one question per screen, localStorage autosave, text export.
// Vanilla JS, no dependencies.
(function () {
  "use strict";

  var STORAGE_KEY = "pensieve.intake.v1";
  var QUESTIONS_URL = "questions.json";
  var DEBOUNCE_MS = 500;

  var questions = [];
  var index = 0; // questions.length means the "end of intake" screen
  var answers = {}; // question id -> string
  var saveTimer = null;
  var userNavigated = false;

  var el = {
    resume: document.querySelector(".intake-resume"),
    progress: document.querySelector(".intake-progress"),
    question: document.querySelector(".intake-question"),
    questionText: document.querySelector(".intake-question-text"),
    hint: document.querySelector(".intake-hint"),
    example: document.querySelector(".intake-example"),
    answer: document.getElementById("intake-answer"),
    done: document.querySelector(".intake-done"),
    back: document.querySelector(".intake-back"),
    skip: document.querySelector(".intake-skip"),
    next: document.querySelector(".intake-next"),
    exportBtn: document.querySelector(".intake-export"),
    error: document.querySelector(".intake-error")
  };

  // ---- storage ----------------------------------------------------------

  function loadState() {
    try {
      var raw = window.localStorage.getItem(STORAGE_KEY);
      if (!raw) return null;
      var data = JSON.parse(raw);
      if (!data || typeof data !== "object") return null;
      return data;
    } catch (e) {
      return null;
    }
  }

  function saveState() {
    if (saveTimer !== null) {
      clearTimeout(saveTimer);
      saveTimer = null;
    }
    captureCurrentAnswer();
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify({
        version: 1,
        index: index,
        answers: answers,
        savedAt: new Date().toISOString()
      }));
    } catch (e) {
      // Storage full or disabled: keep working in memory.
    }
  }

  function scheduleSave() {
    if (saveTimer !== null) clearTimeout(saveTimer);
    saveTimer = setTimeout(saveState, DEBOUNCE_MS);
  }

  function captureCurrentAnswer() {
    if (index < questions.length) {
      answers[questions[index].id] = el.answer.value;
    }
  }

  // ---- rendering --------------------------------------------------------

  function setOptional(node, label, value) {
    if (value) {
      node.textContent = label + value;
      node.hidden = false;
    } else {
      node.textContent = "";
      node.hidden = true;
    }
  }

  function render() {
    var total = questions.length;
    var atEnd = index >= total;

    el.question.hidden = atEnd;
    // The resume line only matters on load; hide it once the user moves on.
    if (userNavigated) el.resume.hidden = true;
    el.done.hidden = !atEnd;

    if (atEnd) {
      el.progress.textContent = "question " + total + " of " + total;
      el.skip.disabled = true;
      el.next.disabled = true;
      el.back.disabled = total === 0;
      return;
    }

    var q = questions[index];
    el.progress.textContent = "question " + (index + 1) + " of " + total;
    el.questionText.textContent = q.text || "";
    setOptional(el.hint, "Hint: ", q.hint);
    setOptional(el.example, "Example: ", q.example);
    el.answer.value = answers[q.id] || "";

    // TODO(repeat_per_category): category semantics are not defined yet.
    // Exposed as a data attribute so the shell / future logic can act on it.
    el.question.setAttribute("data-question-id", q.id);
    el.question.setAttribute("data-repeat-per-category", q.repeat_per_category ? "true" : "false");

    el.back.disabled = index === 0;
    el.skip.disabled = false;
    el.next.disabled = false;
  }

  function goTo(newIndex) {
    userNavigated = true;
    captureCurrentAnswer();
    index = Math.max(0, Math.min(newIndex, questions.length));
    render();
    saveState();
    if (index < questions.length) el.answer.focus();
  }

  // ---- export -----------------------------------------------------------

  function buildExportText() {
    captureCurrentAnswer();
    var parts = [];
    questions.forEach(function (q, i) {
      var a = answers[q.id];
      parts.push("Question " + (i + 1) + ": " + (q.text || q.id));
      parts.push(a && a.trim() ? a : "(no answer)");
      parts.push("");
    });
    return parts.join("\n");
  }

  function exportText() {
    var blob = new Blob([buildExportText()], { type: "text/plain;charset=utf-8" });
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url;
    a.download = "pensieve-intake.txt";
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
  }

  // ---- wiring -----------------------------------------------------------

  el.answer.addEventListener("input", function () {
    captureCurrentAnswer();
    scheduleSave();
  });
  el.back.addEventListener("click", function () { goTo(index - 1); });
  el.skip.addEventListener("click", function () { goTo(index + 1); });
  el.next.addEventListener("click", function () { goTo(index + 1); });
  el.exportBtn.addEventListener("click", exportText);

  window.addEventListener("pagehide", saveState);
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "hidden") saveState();
  });

  function showError(msg) {
    el.error.textContent = msg;
    el.error.hidden = false;
  }

  function normalizeQuestions(data) {
    var list = Array.isArray(data) ? data : (data && Array.isArray(data.questions) ? data.questions : null);
    if (!list) throw new Error("questions.json must be an array or { \"questions\": [...] }");
    return list.map(function (q, i) {
      q = q || {};
      return {
        id: String(q.id != null ? q.id : "q" + (i + 1)),
        text: q.text || "",
        hint: q.hint || "",
        example: q.example || "",
        repeat_per_category: q.repeat_per_category === true
      };
    });
  }

  fetch(QUESTIONS_URL, { cache: "no-cache" })
    .then(function (res) {
      if (!res.ok) throw new Error("Could not load " + QUESTIONS_URL + " (" + res.status + ")");
      return res.json();
    })
    .then(function (data) {
      questions = normalizeQuestions(data);
      var saved = loadState();
      var resumed = false;
      if (saved) {
        if (saved.answers && typeof saved.answers === "object") answers = saved.answers;
        if (typeof saved.index === "number") {
          index = Math.max(0, Math.min(saved.index, questions.length));
        }
        var hasAnswers = Object.keys(answers).some(function (k) {
          return typeof answers[k] === "string" && answers[k].trim() !== "";
        });
        resumed = index > 0 || hasAnswers;
      }
      render();
      if (resumed) el.resume.hidden = false;
    })
    .catch(function (err) {
      showError(err.message || String(err));
    });
})();
