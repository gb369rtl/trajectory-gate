// tg serve: link the same step across lines, and run the check with live progress.
(function () {
  "use strict";

  // Hover or focus a station: the same approved step lights up on every line of its diagram.
  function clearLinks() {
    document.querySelectorAll("g.step.linked").forEach(function (g) { g.classList.remove("linked"); });
  }
  function link(e) {
    var g = e.target.closest && e.target.closest("g.step[data-step]");
    clearLinks();
    if (!g) return;
    g.ownerSVGElement.querySelectorAll('g.step[data-step="' + g.dataset.step + '"]').forEach(function (x) { x.classList.add("linked"); });
  }
  document.addEventListener("mouseover", link);
  document.addEventListener("focusin", link);

  // Opening a failing case at #diverge: focus that section so keyboard and screen-reader users land there too.
  if (location.hash === "#diverge") {
    var d = document.getElementById("diverge");
    if (d) d.focus({ preventScroll: true });
  }

  var panel = document.querySelector("[data-run]");
  if (!panel) return;
  var runBtn = panel.querySelector('[data-action="run"]');
  var stopBtn = panel.querySelector('[data-action="stop"]');
  var state = panel.querySelector(".run-state");
  var rail = panel.querySelector(".rail");
  var total = 0, decided = 0, source = null;

  function say(text) { state.textContent = text; }
  function running(on) {
    runBtn.disabled = on;
    stopBtn.hidden = !on;
    stopBtn.disabled = false;
    rail.hidden = !on && !rail.children.length;
  }
  function drawRail(n) {
    rail.textContent = "";
    for (var i = 0; i < n; i++) rail.appendChild(document.createElement("li"));
    rail.hidden = false;
  }
  var WORD = { pass: "passed", fail: "failed", inconclusive: "inconclusive", error: "error", deviated: "deviated, decided when all cases are in" };

  function listen() {
    if (source) source.close();
    source = new EventSource("/api/check/events");
    source.addEventListener("start", function (e) {
      var d = JSON.parse(e.data);
      total = d.cases.length; decided = 0;
      drawRail(total);
      say("Running: 0 of " + total + " cases decided.");
    });
    source.addEventListener("case", function (e) {
      var d = JSON.parse(e.data);
      var li = rail.children[decided];
      if (li) { li.className = d.status; li.title = d.case + ": " + (WORD[d.status] || d.status); }
      decided += 1;
      say("Running: " + decided + " of " + total + " cases decided. Last: " + d.case + ", " + (WORD[d.status] || d.status) + ".");
    });
    source.addEventListener("done", function (e) {
      var d = JSON.parse(e.data);
      source.close();
      var text = d.verdict === "inconclusive" ? "Check inconclusive: " + d.inconclusive + " of " + d.cases + " cases could not be decided"
        : d.passed ? "Check passed" : "Check failed: " + d.failed + " of " + d.cases + " cases drifted";
      say(text + ". Loading the report…");
      location.reload();
    });
    source.addEventListener("stopped", function (e) {
      source.close(); running(false); say(JSON.parse(e.data).message);
    });
    source.addEventListener("failed", function (e) {
      source.close(); running(false); say(JSON.parse(e.data).message);
    });
    source.onerror = function () {
      // The browser reconnects by itself; say so rather than going quiet.
      if (source.readyState === EventSource.CONNECTING) say("Lost the connection to the server; reconnecting…");
    };
  }

  runBtn.addEventListener("click", function () {
    running(true);
    say("Starting the check…");
    fetch("/api/check", { method: "POST" }).then(function (r) {
      return r.json().then(function (body) {
        if (!r.ok) { running(false); say(body.error || "The check could not start."); return; }
        listen();
      });
    }).catch(function () { running(false); say("The server did not answer. Is tg serve still running?"); });
  });

  stopBtn.addEventListener("click", function () {
    stopBtn.disabled = true;
    say("Stopping after the replays already under way…");
    fetch("/api/check/stop", { method: "POST" }).then(function (r) {
      if (!r.ok) return r.json().then(function (b) { say(b.error); });
    });
  });

  if (panel.dataset.running === "true") {
    total = rail.children.length;
    decided = rail.querySelectorAll("li[class]").length;
    // Events replay from the start of the run, so redraw from them.
    listen();
  }
})();
