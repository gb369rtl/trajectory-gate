// The hosted try-it's form: choose a build, a model and the cases, see the estimate, start the check.
// The key stays in this tab (sessionStorage) and goes to the server only in the X-Anthropic-Key header
// of the request that starts a check; never in a URL, a cookie or the browser's long-lived storage.
(function () {
  "use strict";
  var blob = document.getElementById("try-data");
  var form = document.getElementById("try-form");
  if (!blob || !form) return;
  var data = JSON.parse(blob.textContent);
  var KEY = "tg-anthropic-key", MINE = "tg-my-checks";
  var keyPanel = document.getElementById("key-panel"), keyInput = document.getElementById("key");
  var model = document.getElementById("model"), cap = document.getElementById("cap");
  var estimate = document.getElementById("estimate"), startBtn = document.getElementById("start");
  var state = document.getElementById("start-state");

  function store() { try { return window.sessionStorage; } catch (e) { return null; } }
  function val(name) { var el = form.querySelector("input[name='" + name + "']:checked"); return el ? el.value : null; }
  function onKey() { return val("mode") === "key"; }
  function picked(set) {
    return Array.prototype.map.call(form.querySelectorAll("input[name='case-" + set + "']:checked"), function (b) { return b.value; });
  }
  function money(usd) { return usd < 0.01 ? "$" + usd.toFixed(4) : "$" + usd.toFixed(2); }

  if (store() && store().getItem(KEY)) keyInput.value = store().getItem(KEY);
  Object.keys(data.defaults).forEach(function (set) {
    data.defaults[set].forEach(function (c) { var box = document.getElementById("case-" + set + "-" + c); if (box) box.checked = true; });
  });
  var params = new URLSearchParams(location.search);
  var b = params.get("build") && document.getElementById("build-" + params.get("build"));
  if (b) b.checked = true;
  var asked = params.get("set");
  if (asked && data.sets[asked]) {
    document.getElementById("mode-" + (data.sets[asked].on === "key" ? "key" : data.standIn)).checked = true;
    document.getElementById("set-" + asked).checked = true;
  }

  function sync() {
    var key = onKey(), current = val("set"), first = null;
    keyPanel.hidden = !key;
    form.querySelectorAll("#builds .option").forEach(function (opt) {  // a build shown on the stand-in only is not offered on a key
      var fits = !opt.dataset.on || (opt.dataset.on === "key") === key, input = opt.querySelector("input");
      opt.hidden = !fits;
      input.disabled = !fits;
      if (!fits && input.checked) document.getElementById("build-unchanged").checked = true;
    });
    form.querySelectorAll("#sets .option").forEach(function (opt) {
      var fits = (opt.dataset.on === "key") === key, input = opt.querySelector("input");
      opt.hidden = !fits;
      input.disabled = !fits;
      if (fits && !first) first = input;
    });
    if (!current || (data.sets[current].on === "key") !== key) { first.checked = true; current = first.value; }
    Object.keys(data.sets).forEach(function (set) {
      var fs = document.getElementById("cases-" + set);
      if (fs) fs.hidden = !(key && set === current);
    });
    var cases = key ? picked(current) : data.sets[current].cases, n = cases.length;
    if (key) {
      form.querySelectorAll("input[name='case-" + current + "']").forEach(function (box) {
        box.disabled = !box.checked && n >= data.keyCases;
      });
    }
    if (!key) {
      estimate.textContent = "All " + n + " cases of the set, at least " + n * 5 + " replays, on the stand-in: no model is called and nothing is spent.";
    } else if (!n) {
      estimate.textContent = "Choose at least one case.";
    } else {
      var each = data.basis.per_replay * data.basis.factors[model.value], limit = Number(cap.value);
      estimate.textContent = n + (n === 1 ? " case" : " cases") + ": at least " + n * 5 + " replays, about " + money(n * 5 * each) +
        " on your key; at most " + n * 30 + " if every case deviates and is re-run, about " + money(n * 30 * each) + ". " +
        (limit >= data.capMin && limit <= data.capMax ? "It stops before a call could pass your cap of $" + limit.toFixed(2) + ". "
          : "Set a cap from $" + data.capMin.toFixed(2) + " to $" + data.capMax.toFixed(2) + ". ") +
        "Measured: " + money(data.basis.per_replay) + " a replay of this agent on Claude Haiku 5.5 (" + data.basis.date + ")" +
        (model.value === "claude-haiku-5-5" ? "." : ", scaled by list price for " + data.models[model.value] + ".");
    }
  }

  function mine() {
    var list = [];
    try { list = JSON.parse((store() && store().getItem(MINE)) || "[]"); } catch (e) { list = []; }
    return Array.isArray(list) ? list : [];
  }
  function showMine() {
    var ol = document.getElementById("mine"), none = document.getElementById("mine-none"), list = mine();
    if (!ol) return;
    ol.textContent = "";
    list.forEach(function (c) {
      var li = document.createElement("li"), a = document.createElement("a");
      a.href = "/runs/" + encodeURIComponent(c.id) + "/";
      a.textContent = c.label;
      li.appendChild(a);
      var when = document.createElement("p");
      when.className = "sub";
      when.textContent = "started " + c.at;
      li.appendChild(when);
      ol.appendChild(li);
    });
    if (none) none.hidden = list.length > 0;
  }
  function remember(id, label) {
    var list = mine();
    list.unshift({ id: id, label: label, at: new Date().toISOString().slice(11, 16) + " UTC" });
    try { store().setItem(MINE, JSON.stringify(list.slice(0, 10))); } catch (e) { /* a private window may refuse; nothing is lost */ }
  }

  form.addEventListener("change", sync);
  form.addEventListener("input", sync);
  document.getElementById("forget").addEventListener("click", function () {
    keyInput.value = "";
    if (store()) store().removeItem(KEY);
    state.textContent = "The key is forgotten in this tab.";
    keyInput.focus();
  });

  form.addEventListener("submit", function (e) {
    e.preventDefault();
    var key = onKey(), set = val("set"), build = val("build");
    var body = { build: build, set: set, model: key ? model.value : data.standIn, cases: key ? picked(set) : [],
                 cap_usd: key ? Number(cap.value) : 0, rules: val("rules") || "route" };
    var headers = { "Content-Type": "application/json" };
    if (key) {
      var k = keyInput.value.trim();
      if (!k) { state.textContent = "Paste your Anthropic API key, or choose the stand-in, which needs none."; keyInput.focus(); return; }
      headers["X-Anthropic-Key"] = k;
      if (store()) store().setItem(KEY, k);
    }
    var label = document.querySelector("label[for='build-" + build + "']").textContent + ", " +
      (key ? data.models[model.value] : "the stand-in") + ", " + (key ? body.cases.length : data.sets[set].cases.length) + " cases";
    startBtn.disabled = true;
    state.textContent = key ? "Checking the key with Anthropic…" : "Starting…";
    fetch("/api/runs", { method: "POST", headers: headers, body: JSON.stringify(body), credentials: "same-origin" }).then(function (r) {
      return r.json().then(function (answer) {
        if (!r.ok) { startBtn.disabled = false; state.textContent = answer.error || "The check could not start."; return; }
        remember(answer.id, label);
        location.href = answer.url;
      });
    }).catch(function () {
      startBtn.disabled = false;
      state.textContent = "The server did not answer. It may be starting up; try again in a few seconds.";
    });
  });

  sync();
  showMine();
})();
