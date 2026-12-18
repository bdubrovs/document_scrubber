/*
  The scrubber page's behaviour (served by scrubber/ui.py).

  Flow: load settings -> user picks files -> Scrub: check sizes against the
  server's limits, start a batch (the server returns its ID), upload each
  file with that ID, ask for a run with the ID -> show the results.

  Every request carries the secret from <meta name="token"> in the
  X-Scrubber-Token header. Everything from the server is shown as plain
  text (textContent, never parsed as HTML), so a file name can't inject HTML.
*/
"use strict";

const token = document.querySelector('meta[name="token"]').content;
const $ = (id) => document.getElementById(id);
let chosen = [];      // File objects the user picked
let running = false;
let limits = null;    // the server's upload limits, from /api/settings

// ---------------------------------------------------------------- helpers
function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = String(text);
  if (className) node.className = className;
  return node;
}

async function api(path, options = {}) {
  const headers = Object.assign({ "X-Scrubber-Token": token }, options.headers || {});
  const response = await fetch(path, Object.assign({}, options, { headers }));
  let data = {};
  try { data = await response.json(); } catch (e) { /* not JSON */ }
  if (!response.ok) {
    const error = new Error(data.error || `request failed (${response.status})`);
    error.status = response.status;  // quit() tells "refused" from "gone"
    throw error;
  }
  return data;
}

function plural(n, word) { return `${n} ${word}${n === 1 ? "" : "s"}`; }

function megabytes(bytes) {
  const mb = Math.round(bytes / (1024 * 1024));
  return mb >= 1024 && mb % 1024 === 0 ? `${mb / 1024} GB` : `${mb} MB`;
}

// The server's limits, checked before sending anything (the server checks
// again). Returns a message, or "" when the files fit.
function limitProblem(files) {
  if (!limits) return "";
  if (files.length > limits.files) return `Too many files: choose at most ${limits.files}.`;
  const big = files.find((f) => f.size > limits.file_bytes);
  if (big) return `${big.name} is larger than ${megabytes(limits.file_bytes)}.`;
  const total = files.reduce((sum, f) => sum + f.size, 0);
  if (total > limits.run_bytes) return `These files are larger than ${megabytes(limits.run_bytes)} in all.`;
  return "";
}

// --------------------------------------------------------------- settings
async function loadSettings() {
  try {
    const s = await api("/api/settings");
    $("s-dictionary").textContent = s.dictionary;
    $("s-output").textContent = s.output_folder;
    $("s-file").textContent = s.settings_file;
    document.querySelector(`input[name="mode"][value="${s.mode}"]`).checked = true;
    $("show").checked = s.show_originals;
    limits = s.limits;
    $("supported").textContent = `Supported: ${s.supported.join(", ")}. Up to ${limits.files} files, ` +
      `${megabytes(limits.file_bytes)} each, ${megabytes(limits.run_bytes)} in all.`;
  } catch (error) {
    $("settings-error").textContent = error.message;
    $("settings-error").hidden = false;
  }
}

// ------------------------------------------------------------ file choice
function addFiles(files) {
  for (const file of files) {
    if (!chosen.some((f) => f.name === file.name && f.size === file.size && f.lastModified === file.lastModified)) {
      chosen.push(file);
    }
  }
  renderChosen();
}

function renderChosen() {
  const list = $("chosen");
  list.replaceChildren();
  chosen.forEach((file, index) => {
    const item = el("li");
    item.append(el("span", file.name));
    const remove = el("button", "Remove", "quiet");
    remove.type = "button";
    remove.setAttribute("aria-label", `Remove ${file.name}`);
    remove.addEventListener("click", () => { chosen.splice(index, 1); renderChosen(); });
    item.append(remove);
    list.append(item);
  });
  $("scrub").disabled = running || chosen.length === 0;
  $("quit").disabled = running;  // the server refuses Quit during a run
}

function setUpDrop() {
  const drop = $("drop");
  $("picker").addEventListener("change", (event) => { addFiles(event.target.files); event.target.value = ""; });
  drop.addEventListener("dragover", (event) => { event.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", (event) => {
    event.preventDefault();
    drop.classList.remove("over");
    addFiles(event.dataTransfer.files);
  });
}

// -------------------------------------------------------------------- run
async function scrub() {
  if (running || chosen.length === 0) return;
  $("run-error").hidden = true;
  const problem = limitProblem(chosen);
  if (problem) {
    $("results-section").hidden = false;
    $("run-error").textContent = problem;
    $("run-error").hidden = false;
    return;
  }
  running = true;
  renderChosen();
  const progress = $("progress");
  try {
    const { batch } = await api("/api/clear", { method: "POST" });
    for (let i = 0; i < chosen.length; i++) {
      progress.textContent = `Sending file ${i + 1} of ${chosen.length}…`;
      await api(`/api/upload?name=${encodeURIComponent(chosen[i].name)}&batch=${encodeURIComponent(batch)}`, {
        method: "POST",
        headers: { "Content-Type": "application/octet-stream" },
        body: chosen[i],
      });
    }
    progress.textContent = "Scrubbing…";
    const options = {
      batch,
      mode: document.querySelector('input[name="mode"]:checked').value,
      show_originals: $("show").checked,
    };
    const result = await api("/api/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(options),
    });
    showResults(result);
    if (!result.error) chosen = [];  // keep the files if nothing was done
    progress.textContent = result.error ? "" : "Done.";
  } catch (error) {
    $("results-section").hidden = false;
    $("run-error").textContent = error.message;
    $("run-error").hidden = false;
    progress.textContent = "";
  } finally {
    running = false;
    renderChosen();
  }
}

// ---------------------------------------------------------------- results
function showResults(result) {
  $("results-section").hidden = false;
  const box = $("results");
  box.replaceChildren();
  if (result.error) {
    $("run-error").textContent = result.error;
    $("run-error").hidden = false;
    $("summary").textContent = "Nothing was written.";
    return;
  }
  let ssn = 0, accounts = 0, review = 0, failed = 0, skipped = 0;
  for (const file of result.files) {
    for (const r of file.replacements) (r.kind === "ssn" ? ssn++ : accounts++);
    review += file.review.length + file.review_more;
    if (file.status === "failed") failed++;
    if (file.status === "skipped") skipped++;
    box.append(renderFile(file, result.run));
  }
  const parts = [`${plural(result.files.length, "file")}`, `${plural(ssn, "SSN")} and ${plural(accounts, "account number")} replaced`];
  if (review) parts.push(`${plural(review, "long number")} to review`);
  if (skipped) parts.push(`${skipped} skipped`);
  if (failed) parts.push(`${failed} failed`);
  const summary = $("summary");
  summary.replaceChildren(el("span", parts.join(" · ") + ". "));
  summary.append(el("span", `Saved in ${result.output_folder}.`));
  if (result.dictionary_note) summary.append(el("br"), el("span", result.dictionary_note));
  if (result.show_originals) summary.append(el("br"), el("strong", "Full original numbers are shown below."));
}

// run: the run's ID; download links name it, so they stop working (404)
// after a newer run instead of fetching another run's file.
function renderFile(file, run) {
  const section = el("section", null, "file");
  const head = el("div", null, "file-head");
  head.append(el("h3", file.name), el("span", file.status, `status ${file.status}`));
  section.append(head);
  if (file.message) section.append(el("p", file.message));
  if (file.download !== null) {
    const link = el("a", "Download scrubbed copy");
    link.href = `/api/download/${encodeURIComponent(run)}/${file.download}?t=${encodeURIComponent(token)}`;
    link.download = file.name;
    const line = el("p");
    line.append(link);
    section.append(line);
  }
  if (file.status === "ok" && file.replacements.length === 0) section.append(el("p", "Nothing to scrub."));
  if (file.replacements.length) {
    const table = el("table");
    const header = el("tr");
    ["Where", "Type", "Original", "Replaced with"].forEach((h) => header.append(el("th", h)));
    table.append(header);
    for (const r of file.replacements) {
      const row = el("tr");
      const replaced = el("td", r.replacement, "num");
      if (r.new) replaced.append(" ", el("span", "new, added to dictionary", "new"));
      row.append(el("td", r.location), el("td", r.kind === "ssn" ? "SSN" : "account"),
                 el("td", r.original, "num"), replaced);
      table.append(row);
    }
    section.append(table);
  }
  if (file.warnings.length) {
    const list = el("ul", null, "warnings");
    file.warnings.forEach((w) => list.append(el("li", w)));
    section.append(list);
  }
  if (file.review.length || file.review_more) {
    const review = el("div", null, "review");
    review.append(el("h4", "Numbers to review"),
                  el("p", "Left unchanged. If any is an account number, add it to the dictionary (or add its label to the keywords in settings) and scrub again."));
    const table = el("table");
    const header = el("tr");
    ["Where", "Number"].forEach((h) => header.append(el("th", h)));
    table.append(header);
    for (const item of file.review) {
      const row = el("tr");
      row.append(el("td", item.location), el("td", item.number, "num"));
      table.append(row);
    }
    review.append(table);
    if (file.review_more) review.append(el("p", `…and ${file.review_more} more.`));
    section.append(review);
  }
  return section;
}

// ------------------------------------------------------------------- quit
async function quit() {
  try {
    await api("/api/quit", { method: "POST" });
  } catch (error) {
    // Refused (409: a run in another tab) means the server is still
    // running: say so. Anything else means it is already gone.
    if (error.status === 409) {
      $("run-error").textContent = `Not stopped: ${error.message}`;
      $("run-error").hidden = false;
      $("results-section").hidden = false;
      return;
    }
  }
  document.querySelector("main").replaceChildren(
    el("h1", "Document scrubber stopped"),
    el("p", "You can close this tab. Run python -m scrubber.ui to start it again."));
}

// ------------------------------------------------------------------ start
setUpDrop();
$("scrub").addEventListener("click", scrub);
$("quit").addEventListener("click", quit);
loadSettings();
renderChosen();
