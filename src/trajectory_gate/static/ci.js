// The "Add it to your CI" page: fill in the workflow and the rules file from four answers, and price a check.
// The same checks, substitution and sums as ci_page.py, which writes the page with the defaults filled in.
// Runs only in the browser; nothing typed here is sent anywhere.
(function (root) {
  "use strict";

  var CASES_RE = /^[A-Za-z_][A-Za-z0-9._-]*(\/[A-Za-z_][A-Za-z0-9._-]*)*$/;
  var AGENT_RE = /^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*(:[A-Za-z_][A-Za-z0-9_]*)?$/;
  var YAML_WORDS = /^(y|yes|n|no|true|false|on|off|null)$/i;

  function fill(template, placeholder, values) {
    Object.keys(placeholder).forEach(function (name) {
      template = template.split(placeholder[name]).join(values[name] === undefined ? "" : String(values[name]));
    });
    return template;
  }

  function whole(text, low, high) {
    return /^[0-9]+$/.test(text) && Number(text) >= low && Number(text) <= high;
  }

  function problems(values, data) {
    var out = {};
    var cases = values.cases || "", agent = values.agent || "";
    if (!cases || cases.length > 100 || !CASES_RE.test(cases) || YAML_WORDS.test(cases)) {
      out.cases = "A folder inside the repository, such as cases or tests/cases: letters, digits, . _ - and /, each part starting with a letter or _.";
    }
    if (!agent || agent.length > 100 || !AGENT_RE.test(agent) || YAML_WORDS.test(agent)) {
      out.agent = "A Python module, or module:object, such as my_agent.gate or my_agent.gate:target.";
    }
    if (!whole(values.runs || "", 1, data.runsMax)) out.runs = "A whole number from 1 to " + data.runsMax + ".";
    if (data.models.indexOf(values.model) < 0) out.model = "One of the models in the list.";
    if (!whole(values.count || "", 1, data.countMax)) out.count = "A whole number from 1 to " + data.countMax + ".";
    return out;
  }

  function estimate(values, data) {
    var each = data.cost.per_replay * data.cost.factors[values.model];
    var n = Number(values.count), runs = Number(values.runs);
    var low = n * runs * each;
    return { check: low, check_high: n * Math.max(runs, data.runsMax) * each, nightly: low * data.nights,
             record: n * each, calibrate: n * 30 * each };
  }

  function money(usd) {
    if (usd < 0.01) return "$" + usd.toFixed(4);
    if (usd < 100) return "$" + usd.toFixed(2);
    return "$" + Math.round(usd).toLocaleString("en-US");
  }

  function commands(values, data) {
    var c = values.cases, a = values.agent, m = values.model, i = data.install;
    return {
      init: "uvx --from " + i + " tg init --cases " + c + " --agent " + a + " --model " + m,
      record: "export ANTHROPIC_API_KEY=...   # your key, in your shell only\nTG_MODEL=" + m + " uv run --with " + i + " tg record --agent " + a + " --cases " + c,
      calibrate: "TG_MODEL=" + m + " uv run --with " + i + " tg calibrate --agent " + a + " --cases " + c + " --rules trajectory-rules.yaml --runs 30",
      commit: "git add " + c + " trajectory-rules.yaml .github/workflows/trajectory-gate.yml\ngit commit -m \"ci: gate the agent's tool calls\""
    };
  }

  var api = { fill: fill, problems: problems, estimate: estimate, money: money, commands: commands };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (typeof document === "undefined") return;

  var blob = document.getElementById("ci-data");
  var form = document.getElementById("ci-form");
  if (!blob || !form) return;
  var data = JSON.parse(blob.textContent);
  var names = ["cases", "agent", "runs", "model", "count"];
  var last = {};

  function read() {
    var v = {};
    names.forEach(function (n) { v[n] = form.elements[n].value.trim(); });
    return v;
  }

  function update() {
    var v = read();
    var bad = problems(v, data);
    names.forEach(function (n) {
      var input = form.elements[n], err = document.getElementById("ci-" + n + "-error");
      if (bad[n]) { err.textContent = bad[n]; err.hidden = false; input.setAttribute("aria-invalid", "true"); }
      else { err.hidden = true; err.textContent = ""; input.removeAttribute("aria-invalid"); }
    });
    // Fill in from the last good answer to each question, so one typo does not blank the files.
    names.forEach(function (n) { if (!bad[n]) last[n] = v[n]; });
    var good = {};
    names.forEach(function (n) { good[n] = last[n]; });
    document.getElementById("out-workflow").textContent = fill(data.workflow, data.placeholder, good);
    document.getElementById("out-rules").textContent = fill(data.rules, data.placeholder, good);
    var cmd = commands(good, data);
    document.querySelectorAll("[data-cmd]").forEach(function (el) { el.textContent = cmd[el.dataset.cmd]; });
    document.querySelectorAll("[data-val]").forEach(function (el) { el.textContent = good[el.dataset.val]; });
    var est = estimate(good, data);
    document.querySelectorAll("[data-est]").forEach(function (el) { el.textContent = money(est[el.dataset.est]); });
  }

  names.forEach(function (n) { last[n] = form.elements[n].value.trim(); });
  form.addEventListener("input", update);
  form.addEventListener("submit", function (e) { e.preventDefault(); });

  var said = document.querySelector(".copy-state");
  document.querySelectorAll("[data-copy]").forEach(function (button) {
    button.addEventListener("click", function () {
      var text = document.getElementById("out-" + button.dataset.copy).textContent;
      var name = button.parentNode.querySelector("h3").textContent;
      if (!navigator.clipboard) { said.textContent = "Copying is not available here; select the text instead."; return; }
      navigator.clipboard.writeText(text).then(function () { said.textContent = "Copied " + name + "."; },
        function () { said.textContent = "The browser did not allow copying; select the text instead."; });
    });
  });
  update();
})(this);
