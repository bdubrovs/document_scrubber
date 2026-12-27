/*
  The scrubber page's behaviour (served by scrubber/ui.py).

  Flow: load settings -> user picks files -> Scrub: check sizes against the
  server's limits, start a batch (the server returns its ID), upload each
  file with that ID, ask for a run with the ID -> show the results: a warning,
  then the Overview (a table of the files, then the suspected numbers), then
  one tab per file; a single file has no tabs.

  In that list the person approves, changes or denies each number. Nothing is
  sent until Scrub again: it uploads the same files as a new batch, then sends
  the decisions as positions in the list (never numbers) with the run's ID.
  The answer replaces the results. Decisions that aren't sent are only on the
  page and can be undone.

  The Dictionary tab lists the account numbers in the dictionary, filtered
  by a search box. It reloads when the tab opens, on each key press (200 ms
  delay), and when the Show checkbox or Try again is clicked. Numbers are
  masked until Show is ticked. Add, Remove and Undo each send the version of
  the list on screen, then load it again; their messages are always masked.

  The Settings tab loads every setting as written in the settings file,
  shows a form built from FIELDS below, and saves only on Save. Only the
  fields changed on the page are sent, so an edit made to the file in a text
  editor (or another tab) in the meantime is never undone. The server
  checks every value again and reports bad ones by "section.key".

  Every request carries the secret from <meta name="token"> in the
  X-Scrubber-Token header. Everything from the server is shown as plain
  text (textContent, never parsed as HTML), so a file name can't inject HTML.
*/
"use strict";

const token = document.querySelector('meta[name="token"]').content;
const $ = (id) => document.getElementById(id);
let chosen = [];      // File objects the user picked
let running = false;
let loading = 0;      // settings requests still waiting for their answer
let limits = null;    // the server's upload limits, from /api/settings
let lastFiles = [];   // the files of the results shown, to scrub them again
let lastDecision = -Infinity;  // when a button in the list was last clicked, see tooSoon()
let resultTabs = [];  // [{tab, panel}], Overview first; empty when the run had one file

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
    error.problems = data.problems;  // settings save: {"section.key": reason}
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
// Fill in the Scrub tab from the settings file. Scrub waits for the answer: a
// run started before it would have no mode, or the one from before a save.
async function loadSettings() {
  loading++;
  renderChosen();
  try {
    const s = await api("/api/settings");
    $("settings-error").hidden = true;
    $("s-dictionary").textContent = s.dictionary;
    $("s-output").textContent = s.output_folder;
    $("s-file").textContent = s.settings_file;
    document.querySelector(`input[name="mode"][value="${s.mode}"]`).checked = true;
    limits = s.limits;
    $("supported").textContent = `Supported: ${s.supported.join(", ")}. Up to ${limits.files} files, ` +
      `${megabytes(limits.file_bytes)} each, ${megabytes(limits.run_bytes)} in all.`;
  } catch (error) {
    $("settings-error").textContent = `${error.message}. Fix it in the Settings tab.`;
    $("settings-error").hidden = false;
  } finally {
    loading--;
    renderChosen();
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
  $("scrub").disabled = running || loading > 0 || chosen.length === 0;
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
// Start a batch and upload these files into it; returns the batch's ID.
async function sendFiles(files, progress) {
  const { batch } = await api("/api/clear", { method: "POST" });
  for (let i = 0; i < files.length; i++) {
    progress.textContent = `Sending file ${i + 1} of ${files.length}…`;
    try {
      await api(`/api/upload?name=${encodeURIComponent(files[i].name)}&batch=${encodeURIComponent(batch)}`, {
        method: "POST",
        headers: { "Content-Type": "application/octet-stream" },
        body: files[i],
      });
    } catch (error) {
      // A TypeError: the browser couldn't read the file or reach the server.
      if (!(error instanceof TypeError)) throw error;
      throw new Error(`Couldn't send ${files[i].name}. It may have been changed, moved or deleted since ` +
        "you chose it, or the scrubber was stopped. Choose the file again.");
    }
  }
  return batch;
}

async function scrub() {
  if (running || loading > 0 || chosen.length === 0) return;
  clearResults();
  lastFiles = [];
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
    const batch = await sendFiles(chosen, progress);
    progress.textContent = "Scrubbing…";
    // No mode is chosen while the settings file has a mistake: send none, and
    // the server uses the file's own, or names the mistake.
    const mode = document.querySelector('input[name="mode"]:checked');
    const options = {
      batch,
      mode: mode ? mode.value : null,
      show_originals: $("show").checked,
    };
    const result = await api("/api/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(options),
    });
    showResults(result);
    if (!result.error) {  // keep the files chosen if nothing was done
      lastFiles = chosen;
      chosen = [];
    }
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
// Take away everything about an earlier run: its warning, list and results must
// not stand beside a new run's progress or error.
function clearResults() {
  $("results-section").hidden = true;
  $("run-error").hidden = true;
  $("readable").hidden = true;
  for (const id of ["confirmed", "files-overview", "suspects", "results", "summary", "result-tabs"]) $(id).replaceChildren();
  $("progress").textContent = "";
  // Reset the tab state so a one-file run after a multi-file run looks right.
  resultTabs = [];
  $("result-tabs").hidden = true;
  $("result-view").classList.remove("tabbed");
  // Remove ARIA attributes added by setUpResultTabs; overview becomes a plain div.
  $("overview").hidden = false;
  $("overview").removeAttribute("role");
  $("overview").removeAttribute("aria-labelledby");
  $("overview").removeAttribute("tabindex");
}

function showResults(result) {
  clearResults();
  $("results-section").hidden = false;
  const box = $("results");
  $("readable").textContent = result.readable_note;
  $("readable").hidden = !result.readable_note;
  if (result.error) {
    $("run-error").textContent = result.error;
    $("run-error").hidden = false;
    $("summary").textContent = "Nothing was written.";
    return;
  }
  const tabbed = result.files.length > 1;
  const names = resultNames(result.files);
  let ssn = 0, accounts = 0, failed = 0, skipped = 0, warned = 0;
  result.files.forEach((file, index) => {
    for (const r of file.replacements) (r.kind === "ssn" ? ssn++ : accounts++);
    if (file.status === "failed") failed++;
    if (file.status === "skipped") skipped++;
    if (file.warnings.length) warned++;
    box.append(renderFile(file, result.run, names[index], tabbed));
  });
  const parts = [`${plural(result.files.length, "file")}`, `${plural(ssn, "SSN")} and ${plural(accounts, "account number")} replaced`];
  if (skipped) parts.push(`${skipped} skipped`);
  if (failed) parts.push(`${failed} failed`);
  if (warned) parts.push(`${plural(warned, "file")} with warnings`);
  const summary = $("summary");
  summary.replaceChildren(el("span", parts.join(" · ") + ". "));
  summary.append(el("span", `Saved in ${result.output_folder}.`));
  if (result.show_originals) summary.append(el("br"), el("strong", "Full original numbers are shown below."));
  if (result.confirmed) showConfirmed(result.confirmed);
  renderSuspects(result);
  if (tabbed) {
    renderOverview(result.files, names, result.run);
    setUpResultTabs(result.files, names);
  }
}

// The groups of suspected numbers, in the order they are shown.
const SUSPECT_GROUPS = [["likely", "Likely accounts"], ["possible_ssn", "Possible SSNs"], ["unsure", "Unsure"]];

// What the numbers of each group look like.
const TYPES = { likely: "account", possible_ssn: "SSN", unsure: "account" };

// What a row says once it is decided.
const DECIDED = { account: "Will be added as an account", ssn: "Will be hidden as an SSN", denied: "Denied, stays readable" };

// Whether this click comes right after another one in the list. The first
// click of a double click puts Undo, or another button, under the pointer; the
// second must not press it. The same goes for a key that is held down.
function tooSoon() {
  const now = performance.now();
  const soon = now - lastDecision < 400;
  lastDecision = now;
  return soon;
}

function button(text, label, onClick, className) {
  const node = el("button", text, className);
  node.type = "button";
  if (label) node.setAttribute("aria-label", label);
  node.addEventListener("click", onClick);
  return node;
}

function suspectTable() {
  const table = el("table");
  const header = el("tr");
  ["Number", "Type", "Where", "Decision"].forEach((h) => header.append(el("th", h)));
  table.append(header);
  return table;
}

// Draw the list: one table per group. A number denied now stays in its row with
// Undo beside it; those denied before the last Scrub again are folded away below.
// Each row is built once and later only moved, so what was opened stays open.
// The server sends only the first items of a very long group, so say how many
// more there are.
function renderSuspects(result) {
  const rows = [];  // {item, group, decision, folded, row, cell, type, ownId} for every number shown
  if (!result.denied.length && !SUSPECT_GROUPS.some(([key]) => result.suspects[key].total)) return;
  const oneFile = result.files.length === 1;
  const box = el("div", null, "suspects");
  box.append(el("h3", "Suspected numbers: not replaced"), el("p", "Nothing changes until you click Scrub again. " +
    "An account you approve gets the next ACCT ID, unless you type one, such as SMITH-1."));

  const groups = SUSPECT_GROUPS.map(([key, title]) => {
    const { total, items } = result.suspects[key];
    const group = { key, title, total, part: el("div"), heading: el("h4"), table: suspectTable() };
    group.part.append(group.heading, group.table);
    if (total > items.length) group.part.append(el("p", `…and ${total - items.length} more, also still readable`));
    box.append(group.part);
    items.forEach((item) => rows.push(suspectRow(item, group, oneFile, null)));
    return group;
  });
  const denied = el("details", null, "denied");
  const deniedTitle = el("summary");
  const deniedTable = suspectTable();
  denied.append(deniedTitle, deniedTable);
  for (const item of result.denied) {
    const group = groups.find((g) => g.key === item.group);
    group.total++;  // the server counts only the others
    rows.push(suspectRow(item, group, oneFile, "denied"));
  }
  rows.sort((a, b) => a.item.pick - b.item.pick);

  const again = button("", null, () => confirmDecisions(result.run, rows, box, again, status, problem, update), "primary");
  // Only for screen readers: on the screen each row shows its own decision.
  const status = el("span", null, "read-aloud");
  status.setAttribute("role", "status");
  const problem = el("p", null, "error");
  problem.setAttribute("role", "alert");
  problem.hidden = true;
  const actions = el("div", null, "actions");
  actions.append(again, status);
  box.append(denied, actions, problem);

  // Put a row where its decision says, with the buttons that fit.
  function place(entry) {
    const { item, group, decision, row, cell } = entry;
    const table = entry.folded ? deniedTable : group.table;
    const next = rows.find((r) => r !== entry && r.row.parentNode === table && r.item.pick > item.pick);
    table.insertBefore(row, next ? next.row : null);
    cell.replaceChildren();
    // What it looks like, or what it was approved as or changed to.
    entry.type.textContent = { account: "account", ssn: "SSN" }[decision] || TYPES[group.key];
    const about = `${item.number}, ${placeText(item.places[0], oneFile)}`;
    const add = (text, label, choice, className) =>
      cell.append(button(text, label, () => { if (!running && !tooSoon()) decide(entry, choice); }, className));
    if (decision) {
      cell.append(el("span", DECIDED[decision]));
      add("Undo", `Undo ${about}`, null);
      if (decision === "account") cell.append(ownIdField(entry, about));
      return;
    }
    const names = { account: "an account", ssn: "an SSN" };
    const suggested = group.key === "possible_ssn" ? "ssn" : "account";
    const other = suggested === "ssn" ? "account" : "ssn";
    if (item[suggested]) add("Approve", `Approve ${about}, as ${names[suggested]}`, suggested, "approve");
    if (item[other]) {
      const text = other === "ssn" ? "Change to SSN" : "Change to account";
      add(text, `${text}: ${about}`, other);
    }
    add("Deny", `Deny ${about}`, "denied", "deny");
  }

  // Carry out a click, say what it did, and keep the focus in the row: on Undo,
  // or on its first button after an Undo. Undo also takes a row out of the fold.
  function decide(entry, choice) {
    entry.decision = choice;
    entry.folded = false;
    place(entry);
    update();
    problem.hidden = true;
    status.textContent = `${entry.item.number}: ${choice ? DECIDED[choice].toLowerCase().replace("ssn", "SSN") : "undecided"}.`;
    entry.cell.querySelector("button").focus();
  }

  // Bring the headings, the denied line and the main button up to date.
  function update() {
    const count = (choice) => rows.filter((r) => r.decision === choice).length;
    for (const group of groups) {
      const listed = group.total - rows.filter((r) => r.group === group && r.folded).length;
      group.heading.textContent = `${group.title} (${listed})`;
      group.part.hidden = listed === 0;
    }
    const folded = rows.filter((r) => r.folded).length;
    denied.hidden = folded === 0;
    deniedTitle.textContent = `Denied (${folded}): still readable in the copies`;
    const parts = [];
    if (count("account")) parts.push(`add ${plural(count("account"), "account")}`);
    if (count("ssn")) parts.push(`hide ${plural(count("ssn"), "SSN")}`);
    again.textContent = parts.length ? `Scrub again: ${parts.join(", ")}` : "Scrub again";
    // Denying alone changes no copy, so there is nothing to scrub again for.
    again.disabled = running || !parts.length;
  }

  rows.forEach(place);
  update();
  $("suspects").append(box);
}

// The field for an ID of the person's own. What is typed is kept in the row,
// so it is still there after an error, or after Undo and Approve.
function ownIdField(entry, about) {
  const label = el("label", "ID (optional)");
  const input = el("input");
  input.type = "text";
  input.autocomplete = "off";
  input.spellcheck = false;
  input.value = entry.ownId;
  input.setAttribute("aria-label", `ID (optional) for ${about}`);
  input.addEventListener("input", () => { entry.ownId = input.value; });
  label.append(input);
  return label;
}

// The file is only named when there are several.
function placeText(place, oneFile) {
  return oneFile ? place.where : `${place.file}: ${place.where}`;
}

// One row of the list: the number, its type and one place. Why it is
// listed and all its other places are folded away.
function suspectRow(item, group, oneFile, decision) {
  const row = el("tr");
  const where = el("td");
  const more = el("details");
  const others = item.places.length - 1;
  more.append(el("summary", placeText(item.places[0], oneFile) + (others ? ` (+${others})` : "")),
              el("p", `Why: ${item.why}.`));
  // Every other place, added when the row is first opened: there can be
  // thousands.
  const list = el("div");
  more.append(list);
  more.addEventListener("toggle", () => {
    if (!list.childNodes.length) list.append(...item.places.slice(1).map((p) => el("p", placeText(p, oneFile))));
  });
  if (!item[group.key === "possible_ssn" ? "ssn" : "account"]) {
    more.append(el("p", "This can't be approved as it stands. If it is an account, add the right number on the Dictionary tab."));
  }
  where.append(more);
  if (item.twin) {
    where.append(el("p", "Another number here looks the same. To tell them apart, tick “Show original numbers” and scrub again."));
  }
  const cell = el("div", null, "decision");
  const last = el("td");
  last.append(cell);
  const type = el("td");  // place() fills it in
  row.append(el("td", item.number, "num"), type, where, last);
  // folded: it came denied from the server, so it sits in the folded list.
  return { item, group, decision, folded: decision === "denied", row, cell, type, ownId: "" };
}

// Send the same files again with every decision, and show the new results.
// If anything goes wrong the decisions stay, so the click can be repeated.
async function confirmDecisions(run, rows, box, again, status, problem, update) {
  if (running || !lastFiles.length) return;
  if (loading > 0) {  // else this scrub could still use the old settings
    problem.textContent = "The settings are still being saved or loaded. Click again in a moment.";
    problem.hidden = false;
    return;
  }
  running = true;
  renderChosen();
  problem.hidden = true;
  box.querySelectorAll("button, input").forEach((b) => { b.disabled = true; });
  const picks = (choice) => rows.filter((r) => r.decision === choice).map((r) => r.item.pick);
  const ids = rows.filter((r) => r.decision === "account").map((r) => r.ownId.trim());  // same order as the accounts
  let result = null;
  try {
    status.textContent = "Scrubbing again…";
    const batch = await sendFiles(lastFiles, again);  // the button shows the progress
    again.textContent = "Scrubbing…";
    result = await api("/api/confirm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ batch, run, accounts: picks("account"), ids, ssns: picks("ssn"), denied: picks("denied") }),
    });
  } catch (error) {
    status.textContent = "";
    problem.textContent = error.message;
    problem.hidden = false;
  } finally {
    running = false;
    renderChosen();
  }
  if (result) {
    showResults(result);
    $("confirmed").focus();
  } else {
    box.querySelectorAll("button, input").forEach((b) => { b.disabled = false; });
    update();
    again.focus();
  }
}

// Say what Scrub again did.
function showConfirmed(confirmed) {
  const box = $("confirmed");
  if (confirmed.accounts.length) {
    box.append(el("p", `Added to the dictionary: ${confirmed.accounts.map((a) => `${a.number} is ${a.id}`).join(", ")}.` +
      (confirmed.backup ? ` Backup of the dictionary as it was: ${confirmed.backup}.` : "")));
  }
  if (confirmed.ssns) {
    box.append(el("p", `${plural(confirmed.ssns, "SSN")} replaced. ${confirmed.ssns === 1 ? "It isn't" : "They aren't"} ` +
      "saved, so the next Scrub lists " + (confirmed.ssns === 1 ? "it" : "them") + " again."));
  }
  for (const name of confirmed.old_copies) {
    box.append(el("p", `An earlier copy may still show a number you approved: ${name}. Delete it from the output folder.`));
  }
}

// Build a table cell listing every place a repeated replacement was found.
// places is a Map of location string to how many times it appeared there.
function placesCell(places) {
  const all = [...places].map(([where, times]) => (times > 1 ? `${where} (${times} times)` : where));
  return el("td", all.join("; "));
}

// Build the replacements table with one row per distinct number.
// Groups replacements by r.row (the server's row number), so a number
// replaced many times becomes one table row with a count and its places.
function renderReplacements(replacements) {
  // Group by row number, keeping the order of first appearance.
  const groups = new Map();
  for (const r of replacements) {
    if (!groups.has(r.row)) {
      groups.set(r.row, { first: r, times: 0, places: new Map() });
    }
    const g = groups.get(r.row);
    g.times++;
    g.places.set(r.location, (g.places.get(r.location) || 0) + 1);
  }

  // Find look-alikes: groups that share [kind, original, replacement].
  // Two different numbers can mask to the same visible digits, so we label
  // each group with its position among groups that look the same.
  const lookAlikeMap = new Map();
  for (const g of groups.values()) {
    const key = JSON.stringify([g.first.kind, g.first.original, g.first.replacement]);
    if (!lookAlikeMap.has(key)) lookAlikeMap.set(key, []);
    lookAlikeMap.get(key).push(g);
  }

  const table = el("table");
  const header = el("tr");
  ["Original", "Replaced with", "Type", "Times", "Where"].forEach((h) => header.append(el("th", h)));
  table.append(header);

  for (const g of groups.values()) {
    const { first, times, places } = g;
    const row = el("tr");
    const origCell = el("td", first.original, "num");
    const key = JSON.stringify([first.kind, first.original, first.replacement]);
    const siblings = lookAlikeMap.get(key);
    if (siblings.length > 1) {
      const i = siblings.indexOf(g) + 1;
      origCell.append(el("span", ` look-alike ${i} of ${siblings.length}`, "hint"));
    }
    row.append(
      origCell,
      el("td", first.replacement, "num"),
      el("td", first.kind === "ssn" ? "SSN" : "account"),
      el("td", String(times)),
      placesCell(places)
    );
    table.append(row);
  }

  const div = el("div", null, "wide");
  div.append(table);
  if ([...lookAlikeMap.values()].some((v) => v.length > 1)) {
    div.append(el("p", "Look-alikes are different numbers whose visible digits are the same.", "hint"));
  }
  return div;
}

// The line with a file's download link, and the hidden line under it that says
// why a download failed. run: the run's ID, which the link names, so that it
// stops working (404) after a newer run instead of fetching another run's file.
// label: what a screen reader says instead of text, when text needs context.
function downloadLink(file, run, text, label) {
  const link = el("a", text);
  if (label) link.setAttribute("aria-label", label);
  link.href = `/api/download/${encodeURIComponent(run)}/${file.download}?t=${encodeURIComponent(token)}`;
  // No "download" name here: file.name may be masked, and an empty one made
  // the WebKit test build on Windows save the file as "0" (not seen in
  // Safari itself). The server sends it as an attachment, with its real
  // name, so the page stays open.
  const line = el("p");
  const problem = el("p", null, "error");
  problem.hidden = true;
  problem.setAttribute("role", "alert");
  link.addEventListener("click", (event) => checkDownload(event, link, problem));
  line.append(link);
  return [line, problem];
}

// One file's results: status, message, download, replacements and warnings.
// run: the run's ID, for the download link. name: the file's name as
// resultNames() gives it. tabbed: whether this run has tabs, so the hint can
// say where the list of suspected numbers is.
function renderFile(file, run, name, tabbed) {
  const section = el("section", null, "file");
  const head = el("div", null, "file-head");
  head.append(el("h3", name), el("span", file.status, `status ${file.status}`));
  section.append(head);
  if (file.message) section.append(el("p", file.message));
  if (file.download !== null) section.append(...downloadLink(file, run, "Download scrubbed copy"));
  // Tell the user how many numbers are still readable and where to find the list.
  if (file.readable > 0) {
    section.append(el("p",
      `${plural(file.readable, "suspected number")} still readable in this copy or its name; ` +
      `see the list ${tabbed ? "on the Overview tab" : "above"}.`,
      "hint"));
  }
  if (file.status === "ok" && file.replacements.length === 0) section.append(el("p", "Nothing replaced."));
  if (file.replacements.length) section.append(renderReplacements(file.replacements));
  if (file.warnings.length) {
    const list = el("ul", null, "warnings");
    file.warnings.forEach((w) => list.append(el("li", w)));
    section.append(list);
  }
  return section;
}

// Ask the server whether the file is still there before the browser goes to
// fetch it: an error answer would open in place of the results.
async function checkDownload(event, link, problem) {
  if (link.checked) {  // the second click, made below: let the browser download
    link.checked = false;
    return;
  }
  event.preventDefault();
  problem.hidden = true;
  try {
    await api(`${link.getAttribute("href")}&check=1`);
    link.checked = true;
    link.click();
  } catch (error) {
    problem.textContent = `Can't download this file: ${error.message}.`;
    problem.hidden = false;
  }
}

// --------------------------------------------------------------- result tabs
// Return display names for the files. When masking makes two names equal,
// every copy gets " (file N)" appended so the user can tell them apart.
function resultNames(files) {
  const count = new Map();
  for (const f of files) count.set(f.name, (count.get(f.name) || 0) + 1);
  return files.map((f, i) => count.get(f.name) > 1 ? `${f.name} (file ${i + 1})` : f.name);
}

// Return the second line shown on a file's tab: status word or counts.
function tabNote(file) {
  if (file.status === "failed") return "failed";
  if (file.status === "skipped") return "skipped";
  const parts = [`${file.replacements.length} replaced`];
  if (file.warnings.length > 0) parts.push(plural(file.warnings.length, "warning"));
  if (file.readable > 0) parts.push(`${file.readable} still readable`);
  return parts.join(" \u00b7 ");
}

// Where a file goes in the Overview's table: failed files first, then skipped
// ones, then those with warnings, then the rest.
function problemRank(file) {
  if (file.status === "failed") return 0;
  if (file.status === "skipped") return 1;
  return file.warnings.length ? 2 : 3;
}

// The Overview's table: one row per file, problem files first, so nobody has
// to open every tab to find them. A file's name opens its tab.
function renderOverview(files, names, run) {
  const table = el("table");
  const header = el("tr");
  ["File", "Status", "SSNs", "Accounts", "Still readable", "Warnings", "Copy"].forEach((h) => header.append(el("th", h)));
  table.append(header);
  // index is the file's place in the run, which its tab goes by. The sort is
  // stable: files of one rank keep the run's order.
  const order = files.map((file, index) => ({ file, index }))
    .sort((a, b) => problemRank(a.file) - problemRank(b.file));
  for (const { file, index } of order) {
    const open = el("button", names[index], "link");
    open.type = "button";
    open.addEventListener("click", () => showResult(index + 1, true));
    const nameCell = el("td");
    nameCell.append(open);
    if (file.message) nameCell.append(el("div", file.message, "hint"));
    const statusCell = el("td");
    statusCell.append(el("span", file.status, `status ${file.status}`));
    // Every replacement counts, also repeats that share a row on the file's
    // tab. Files without a scrubbed copy have nothing to count.
    const ssns = file.replacements.filter((r) => r.kind === "ssn").length;
    const counts = [ssns, file.replacements.length - ssns, file.readable, file.warnings.length];
    const copyCell = el("td");
    if (file.download !== null) {
      copyCell.append(...downloadLink(file, run, "Download", `Download scrubbed copy of ${names[index]}`));
    }
    const row = el("tr");
    row.append(nameCell, statusCell, ...counts.map((n) => el("td", file.status === "ok" ? String(n) : "")), copyCell);
    table.append(row);
  }
  // A long table scrolls in its own box, which the keyboard can reach.
  const box = el("div", null, "files-list");
  box.setAttribute("role", "region");
  box.setAttribute("aria-label", "Files in this run");
  box.tabIndex = 0;
  box.append(table);
  // The columns count in two ways, so say which.
  $("files-overview").append(el("h3", "Files"),
    el("p", "SSNs and Accounts count every replacement. Still readable counts each number once.", "hint"), box);
}

// Build the vertical tab list. Panels are the Overview and each file section.
function setUpResultTabs(files, names) {
  const list = $("result-tabs");
  const panelEls = [$("overview"), ...$("results").children];

  for (let n = 0; n < panelEls.length; n++) {
    const panel = panelEls[n];
    const isOverview = (n === 0);
    const label = isOverview ? "Overview" : names[n - 1];
    const file = isOverview ? null : files[n - 1];

    // Give every panel its id and ARIA panel role.
    if (!isOverview) panel.id = `result-panel-${n}`;
    panel.setAttribute("role", "tabpanel");
    panel.setAttribute("aria-labelledby", `result-tab-${n}`);
    panel.tabIndex = 0;

    // Build the tab button.
    const tab = el("button");
    tab.type = "button";
    tab.setAttribute("role", "tab");
    tab.id = `result-tab-${n}`;
    tab.setAttribute("aria-controls", panel.id);
    tab.setAttribute("title", label);
    tab.append(el("span", label, "tab-name"));

    if (file) {
      const noteClass = "tab-note" + (file.status === "failed" ? " failed" :
                                      file.status === "skipped" ? " skipped" :
                                      file.warnings.length ? " warned" : "");
      tab.append(el("span", tabNote(file), noteClass));
    }

    // Click: show this panel.
    tab.addEventListener("click", () => showResult(n));
    // Arrow keys move between tabs; Home/End jump to the ends.
    tab.addEventListener("keydown", (event) => {
      const total = resultTabs.length;
      let next = n;
      if (event.key === "ArrowDown") next = (n + 1) % total;
      else if (event.key === "ArrowUp") next = (n - 1 + total) % total;
      else if (event.key === "Home") next = 0;
      else if (event.key === "End") next = total - 1;
      else return;
      event.preventDefault();
      showResult(next, true);
    });

    list.append(tab);
    resultTabs.push({ tab, panel });
  }

  list.hidden = false;
  $("result-view").classList.add("tabbed");
  showResult(0);
}

// Update the tab strip and show the chosen panel.
function showResult(index, focus = false) {
  for (let i = 0; i < resultTabs.length; i++) {
    const { tab, panel } = resultTabs[i];
    const selected = (i === index);
    tab.setAttribute("aria-selected", String(selected));
    tab.tabIndex = selected ? 0 : -1;
    panel.hidden = !selected;
  }
  if (focus) resultTabs[index].tab.focus();
  // If the user has scrolled down through a long file, bring the warning (or
  // the top of the result area) back into view when they switch tabs.
  const top = $("readable").hidden ? $("result-view") : $("readable");
  if (top.getBoundingClientRect().top < 0) top.scrollIntoView();
}

// ------------------------------------------------------------------- tabs
function showTab(name) {
  for (const tab of ["scrub", "dictionary", "settings"]) {
    const selected = tab === name;
    $(`tab-${tab}`).setAttribute("aria-selected", String(selected));
    $(`tab-${tab}`).tabIndex = selected ? 0 : -1;
    $(`panel-${tab}`).hidden = !selected;
  }
  // Load the dictionary whenever that tab comes into view.
  if (name === "dictionary") loadDictionary();
  // Read the file again each time the tab opens, unless there are unsaved
  // changes, so the form shows edits made outside the page.
  if (name === "settings" && changedCount() === 0) loadEdit(true);
}

function setUpTabs() {
  const tabs = [$("tab-scrub"), $("tab-dictionary"), $("tab-settings")];
  tabs.forEach((tab, index) => {
    tab.addEventListener("click", () => showTab(tab.id.slice(4)));
    // Left and right arrows move between tabs, as in other tab lists.
    tab.addEventListener("keydown", (event) => {
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
      const next = tabs[(index + (event.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length];
      next.focus();
      showTab(next.id.slice(4));
    });
  });
}

// --------------------------------------------------------- settings editor
// Every setting the form shows, in order. kind: text, list (comma-separated
// words), number (min/max), choice (options), yesno (a checkbox).
const FIELDS = [
  { group: "Files and folders" },
  { section: "paths", key: "dictionary", label: "Account dictionary", kind: "text",
    help: "Excel file with Account Number and Account ID columns. It is checked before it is saved." },
  { section: "paths", key: "output_folder", label: "Output folder", kind: "text",
    help: "Where scrubbed copies are saved. Originals are never changed." },
  { group: "Account numbers" },
  { section: "accounts", key: "mode", label: "Replace accounts in the dictionary with", kind: "choice",
    options: [["dictionary", "IDs from the dictionary (ACCT1)"], ["last3", "Only their last 3 digits (*****789)"]],
    help: "The default for each run; you can still change it on the Scrub tab." },
  { section: "accounts", key: "keywords", label: "Account words", kind: "list",
    help: "Words that mark a nearby number as an account number, separated by commas." },
  { section: "accounts", key: "exclude_keywords", label: "Not-an-account words", kind: "list",
    help: "Words that mean a nearby number is not an account number. May be empty." },
  { section: "accounts", key: "min_digits", label: "Shortest suspected account number", kind: "number", min: 4, max: 30,
    help: "Digits, 4 to 30. Numbers already in the dictionary are always found." },
  { section: "accounts", key: "max_digits", label: "Longest suspected account number", kind: "number", min: 4, max: 30,
    help: "Digits, 4 to 30; not less than the shortest." },
  { section: "accounts", key: "with_letters", label: "Suspected account numbers with letters (AB1234567)", kind: "choice",
    options: [["off", "Don't list"], ["column", "List in account number columns"],
              ["review", "Also after an account word and in lists"],
              ["keyword", "Same as the one above (older name)"]],
    help: "They are listed, not replaced. Ones already in the dictionary are always replaced." },
  { section: "accounts", key: "backup_dictionary", label: "Back up the dictionary before the scrubber changes it", kind: "yesno",
    help: "Used when you change accounts on the Dictionary tab or add them on the Scrub tab." },
  { group: "SSNs" },
  { section: "ssn", key: "replacement", label: "Replace SSNs with", kind: "text",
    help: "Must not contain digits." },
  { section: "ssn", key: "keywords", label: "SSN words", kind: "list",
    help: "Words that mark a plain 9-digit number as an SSN, separated by commas." },
  { group: "Results" },
  { section: "report", key: "show_originals", label: "Show full original numbers in the command line's report", kind: "yesno",
    help: "Masked otherwise. On this page, use the checkbox on the Scrub tab instead." },
  { section: "report", key: "review_numbers", label: "Also list long numbers with no label", kind: "yesno" },
];
const YES = ["yes", "true", "on", "1"];
const NO = ["no", "false", "off", "0"];
let editSaved = null;   // {section: {key: text}} as last read from the file

const fieldId = (f) => `set-${f.section}-${f.key}`;

function buildEditForm(values, defaults) {
  const box = $("edit-fields");
  box.replaceChildren();
  let group = null;
  for (const f of FIELDS) {
    if (f.group) {
      group = el("fieldset", null, "group");
      group.append(el("legend", f.group));
      box.append(group);
      continue;
    }
    const raw = values[f.section][f.key];
    const row = el("div", null, "field");
    const id = fieldId(f);
    let input;
    if (f.kind === "yesno") {
      input = el("input");
      input.type = "checkbox";
      input.checked = YES.includes(raw.toLowerCase());
      const label = el("label", null, "check");
      label.append(input, " ", f.label);
      label.htmlFor = id;
      row.append(label);
    } else {
      const label = el("label", f.label);
      label.htmlFor = id;
      if (f.kind === "choice") {
        input = el("select");
        if (!f.options.some(([v]) => v === raw.toLowerCase())) input.append(new Option(raw, raw));
        for (const [value, text] of f.options) input.append(new Option(text, value));
        input.value = f.options.some(([v]) => v === raw.toLowerCase()) ? raw.toLowerCase() : raw;
      } else {
        input = el("input");
        input.type = f.kind === "number" ? "number" : "text";
        if (f.kind === "number") { input.min = f.min; input.max = f.max; input.step = 1; }
        input.value = raw;
        input.spellcheck = false;
        input.autocomplete = "off";
      }
      row.append(label, input);
    }
    input.id = id;
    const def = defaults[f.section][f.key];
    const hint = el("p", (f.help ? f.help + " " : "") + `Default: ${def === "" ? "(empty)" : def}.`, "hint");
    hint.id = `${id}-hint`;
    const problem = el("p", null, "error field-error");
    problem.id = `${id}-error`;
    problem.hidden = true;
    input.setAttribute("aria-describedby", `${hint.id} ${problem.id}`);
    input.addEventListener("input", editChanged);
    input.addEventListener("change", editChanged);
    row.append(hint, problem);
    group.append(row);
  }
}

// The form's values as setting texts. A yes/no keeps the file's own word
// (true, on, 1...) when its state didn't change, so it isn't counted as a change.
function editValues() {
  const values = {};
  for (const f of FIELDS) {
    if (f.group) continue;
    const input = $(fieldId(f));
    const before = editSaved[f.section][f.key];
    let text;
    if (f.kind === "yesno") {
      const was = before.toLowerCase();
      if (input.checked) text = YES.includes(was) ? before : "yes";
      else text = NO.includes(was) ? before : "no";
    } else {
      text = input.value.trim();
    }
    (values[f.section] = values[f.section] || {})[f.key] = text;
  }
  return values;
}

// Only the settings whose text differs from the file as last read. Save sends
// just these: sending every field would write this page's older copy over
// edits made to the file since then.
function changedValues() {
  const changed = {};
  if (!editSaved) return changed;
  const now = editValues();
  for (const f of FIELDS) {
    if (f.group || now[f.section][f.key] === editSaved[f.section][f.key]) continue;
    (changed[f.section] = changed[f.section] || {})[f.key] = now[f.section][f.key];
  }
  return changed;
}

// How many settings have unsaved changes on the page.
function changedCount() {
  return Object.values(changedValues()).reduce((n, keys) => n + Object.keys(keys).length, 0);
}

function editChanged() {
  const count = changedCount();
  $("edit-save").disabled = count === 0;
  $("edit-discard").disabled = count === 0;
  $("edit-status").textContent = count ? `${plural(count, "unsaved change")}.` : "";
}

function showProblems(problems) {
  let first = null;
  for (const f of FIELDS) {
    if (f.group) continue;
    const box = $(`${fieldId(f)}-error`);
    const reason = problems[`${f.section}.${f.key}`];
    box.textContent = reason ? `${f.label} ${reason}.` : "";
    box.hidden = !reason;
    $(fieldId(f)).setAttribute("aria-invalid", reason ? "true" : "false");
    if (reason && !first) first = $(fieldId(f));
  }
  const general = problems[""];
  $("edit-error").textContent = general || "";
  $("edit-error").hidden = !general;
  return first;
}

// Read the settings file and rebuild the form. keepEdits: leave the form alone
// if the user started changing it while the file was being read.
async function loadEdit(keepEdits = false) {
  $("edit-load-error").hidden = true;
  try {
    const data = await api("/api/settings/edit");
    if (keepEdits && changedCount() > 0) return;
    $("edit-file").textContent = data.settings_file;
    editSaved = data.values;
    buildEditForm(data.values, data.defaults);
    if (Object.keys(data.problems).length) {
      showProblems(data.problems);
      $("edit-status").textContent = "The settings file has problems; fix them below and save.";
    } else {
      editChanged();
    }
  } catch (error) {
    $("edit-load-error").textContent = error.message;
    $("edit-load-error").hidden = false;
  }
}

async function saveEdit(event) {
  event.preventDefault();
  if (!editSaved) return;
  loading++;  // no run until the Scrub tab has the saved settings
  renderChosen();
  $("edit-save").disabled = true;
  $("edit-status").textContent = "Saving…";
  try {
    const result = await api("/api/settings/save", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ values: changedValues() }),
    });
    showProblems({});
    await loadEdit();
    let saved = result.changed.length
      ? `Saved ${plural(result.changed.length, "change")}. The next run uses them.` : "Nothing to save.";
    // Only there when another dictionary was chosen, checked and saved.
    if (result.accounts !== undefined) {
      saved += ` The dictionary lists ${plural(result.accounts, "account")}.`;
      switchDictionary();
    }
    $("edit-status").textContent = saved;
    loadSettings();  // the Scrub tab shows the new paths and defaults
  } catch (error) {
    $("edit-status").textContent = "";
    if (error.problems) {
      const first = showProblems(error.problems);
      $("edit-error").textContent = error.message;
      $("edit-error").hidden = false;
      if (first) first.focus();
    } else {
      $("edit-error").textContent = error.message;
      $("edit-error").hidden = false;
    }
    editChanged();
  } finally {
    loading--;
    renderChosen();
  }
}

function setUpEdit() {
  $("edit-form").addEventListener("submit", saveEdit);
  $("edit-discard").addEventListener("click", () => { showProblems({}); loadEdit(); });
}

// ------------------------------------------------------------- dictionary
// State for the dictionary tab: version for optimistic concurrency,
// asked to discard answers from stale requests, and busy to block concurrent
// changes.
let dictVersion = null;
let dictAsked = 0;
let dictBusy = false;
let dictShown = null;  // path of the dictionary whose list was loaded last

// Forget the last result, its Undo button and the last error.
function clearDictMessages() {
  $("dict-status").replaceChildren();
  $("dict-error").hidden = true;
}

// Another dictionary was saved in the settings: drop everything typed or shown
// for the old one, then load the new one.
function switchDictionary() {
  clearDictMessages();
  $("dict-number").value = "";
  $("dict-id").value = "";
  $("dict-search").value = "";
  $("dict-entries").replaceChildren();
  loadDictionary();
}

// Load the dictionary from the server and render the account list. A counter
// (dictAsked) lets a later call discard the answer from an earlier one that
// arrived after it.
async function loadDictionary() {
  const asked = ++dictAsked;
  const search = $("dict-search").value;
  const show = $("dict-show").checked;
  try {
    const data = await api("/api/dictionary/list", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ search, show_originals: show }),
    });
    if (asked !== dictAsked) return;  // a newer request supersedes this one
    $("dict-load-error").hidden = true;
    $("dict-retry").hidden = true;
    $("dict-list").hidden = false;
    // Another dictionary than the one shown (settings.ini can also be edited
    // outside the page): messages about the old one no longer apply.
    if (dictShown !== null && dictShown !== data.dictionary) clearDictMessages();
    dictShown = data.dictionary;
    $("dict-file").textContent = data.dictionary;
    dictVersion = data.version;
    // Hint tells the user what ID the next account gets.
    $("dict-hint").textContent = `Leave the ID empty to get ${data.next_id}, or type your own, such as SMITH-1. Leading zeros and dashes in the number don't matter. Never add an SSN.`;
    // Enable Add only when we have a version and no change is running.
    $("dict-add").disabled = dictBusy;
    const { found, total, entries } = data;
    // Build the count message in four forms: no accounts, all shown,
    // filtered, and filtered with more out of view.
    let countText;
    if (total === 0) {
      countText = "No accounts yet.";
    } else if (!search.trim()) {
      countText = plural(total, "account");
    } else {
      countText = `${found} of ${plural(total, "account")}`;
    }
    if (found > entries.length) {
      countText += ` Only the first ${entries.length.toLocaleString("en")} are shown; search to find others.`;
    }
    $("dict-count").textContent = countText;
    renderEntries(entries);
  } catch (error) {
    if (asked !== dictAsked) return;
    $("dict-load-error").textContent = error.message;
    $("dict-load-error").hidden = false;
    $("dict-retry").hidden = false;
    $("dict-list").hidden = true;
    // Nothing is shown any more, so nothing may be changed: a change needs
    // the version of a list that the person can see.
    $("dict-entries").replaceChildren();
    dictVersion = null;
    // Disable Add: without a version the server would refuse the request.
    $("dict-add").disabled = true;
  }
}

// Draw the account list as a table with one row per entry. The number
// column uses class "num" for the fixed-width font. replaceChildren drops
// whatever was there; every string goes through textContent, never parsed.
// Remove buttons are disabled when dictBusy, so a reload during a change
// never re-enables them while the change is still running.
function renderEntries(entries) {
  const table = el("table");
  const header = el("tr");
  ["Account number", "Account ID", ""].forEach((h) => header.append(el("th", h)));
  table.append(header);
  for (const entry of entries) {
    const row = el("tr");
    // The Remove handler captures dictVersion at click time, so a list that
    // reloads between render and click can't pair an old row with a new version.
    const removeBtn = button("Remove", `Remove ${entry.number}, ${entry.id}`,
      () => removeAccount(entry));
    removeBtn.disabled = dictBusy;
    const actionCell = el("td");
    actionCell.append(removeBtn);
    row.append(el("td", entry.number, "num"), el("td", entry.id), actionCell);
    table.append(row);
  }
  $("dict-entries").replaceChildren(table);
}

// Guard a dictionary change: take the busy lock, disable the form and row
// buttons, run work(), reload the list, then release. Focus goes to focusId,
// unless the person has moved on to another field.
// If work() throws, its message is shown in #dict-error; the list still
// reloads so the tab stays consistent. The status bar is never touched here,
// so callers set it themselves.
async function changeDictionary(work, focusId) {
  if (dictBusy) return;
  dictBusy = true;
  const focusBefore = document.activeElement;
  $("dict-add").disabled = true;
  for (const btn of $("dict-entries").querySelectorAll("button")) btn.disabled = true;
  $("dict-error").hidden = true;
  let refused = false;
  try {
    await work();
  } catch (error) {
    refused = true;
    $("dict-error").textContent = error.message;
    $("dict-error").hidden = false;
  }
  // Always reload so the list reflects what was changed (or wasn't).
  await loadDictionary();
  dictBusy = false;
  // Re-enable everything: renderEntries made buttons disabled (dictBusy was true).
  $("dict-add").disabled = dictVersion === null;
  for (const btn of $("dict-entries").querySelectorAll("button")) btn.disabled = false;
  // Someone who has gone on to another field meanwhile, such as the search
  // box, stays there: moving them would send what they type to Undo.
  const focusNow = document.activeElement;
  if (focusNow && focusNow !== document.body && focusNow !== focusBefore) return;
  // After a refused Add, the person stays in the field they pressed Enter in.
  if (refused && focusNow === $("dict-id")) return;
  // After a refused Remove there is no Undo to go to, and the clicked button
  // was redrawn: the search box keeps a keyboard user near the list.
  ($(focusId) || $("dict-search")).focus();
}

// A number for a message: only its last 3 characters, like the server masks
// it. Messages stay after "Show full account numbers" is unticked, so they
// never hold a full number, whatever the list shows.
function masked(number) {
  return "*".repeat(Math.max(0, number.length - 3)) + number.slice(-3);
}

// Submit the Add form: send the number, the person's own ID if they typed one,
// and the version; show what was added. Both fields are cleared on success;
// the text and focus stay after an error.
async function addAccount(event) {
  event.preventDefault();
  const number = $("dict-number").value.trim();
  const id = $("dict-id").value.trim();
  const version = dictVersion;  // capture at submit time
  await changeDictionary(async () => {
    const data = await api("/api/dictionary/add", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ version, number, id }),
    });
    // Build the status: number and ID, an optional note, an optional backup.
    let statusText = `Added: ${data.number} is ${data.id}. Later runs replace it in every file.`;
    if (data.note) statusText += ` ${data.note}`;
    if (data.backup) statusText += ` Backup of the dictionary as it was: ${data.backup}.`;
    $("dict-number").value = "";
    $("dict-id").value = "";
    $("dict-status").replaceChildren(el("p", statusText));
  }, "dict-number");
}

// Click Remove on a row: send the row number and version captured at click
// time, so a list reload between render and click can't mismatch them.
function removeAccount(entry) {
  if (tooSoon()) return;
  const version = dictVersion;  // capture at click time
  const number = masked(entry.number);
  changeDictionary(async () => {
    const data = await api("/api/dictionary/remove", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ version, row: entry.row }),
    });
    const undoBtn = button("Undo", `Undo removing ${number}`, () => undoRemoval(data.undo));
    undoBtn.id = "dict-undo";
    let statusText = `Removed ${number} (${entry.id}). Later runs leave this number readable.`;
    // Only ACCT IDs are given out automatically, and never twice. Another ID
    // can be typed again, so the person has to know not to.
    statusText += /^ACCT\d+$/i.test(entry.id)
      ? " Its ID won't be given to another account."
      : " Don't give its ID to another account: copies you already made contain it.";
    if (data.backup) statusText += ` Backup of the dictionary as it was: ${data.backup}.`;
    $("dict-status").replaceChildren(el("p", statusText), undoBtn);
  }, "dict-undo");
}

// Click the Undo button after a Remove: put the file back; on error, the
// Undo button stays so the click can be repeated after closing Excel.
function undoRemoval(token) {
  if (tooSoon()) return;
  changeDictionary(async () => {
    const data = await api("/api/dictionary/undo", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ undo: token }),
    });
    $("dict-status").replaceChildren(el("p", `Put back: ${data.id}.`));
  }, "dict-search");
}

// Wire the search box, the Show checkbox, the form and the Try again button.
// The search debounces to 200 ms so we don't send on every keystroke;
// the Show checkbox, retry and form submit fire at once.
function setUpDictionary() {
  let searchTimer = null;
  $("dict-search").addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(loadDictionary, 200);
  });
  $("dict-show").addEventListener("change", loadDictionary);
  $("dict-retry").addEventListener("click", loadDictionary);
  $("dict-form").addEventListener("submit", addAccount);
}

// ------------------------------------------------------------------ start
setUpDrop();
setUpTabs();
setUpEdit();
setUpDictionary();
$("scrub").addEventListener("click", scrub);
loadSettings();
renderChosen();
