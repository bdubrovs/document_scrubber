/*
  The scrubber page's behaviour (served by scrubber/ui.py).

  Flow: load settings -> user picks files -> Scrub: check sizes against the
  server's limits, start a batch (the server returns its ID), upload each
  file with that ID, ask for a run with the ID -> show the results: a warning,
  then the Overview (a table of the files, then the suspected numbers), then
  one tab per file; a single file has no tabs.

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
    $("show").checked = s.show_originals;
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
async function scrub() {
  if (running || loading > 0 || chosen.length === 0) return;
  clearResults();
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
// Take away everything about an earlier run: its warning, list and results must
// not stand beside a new run's progress or error.
function clearResults() {
  $("results-section").hidden = true;
  $("run-error").hidden = true;
  $("readable").hidden = true;
  for (const id of ["files-overview", "suspects", "results", "summary", "result-tabs"]) $(id).replaceChildren();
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
  renderSuspects(result.suspects);
  if (tabbed) {
    renderOverview(result.files, names, result.run);
    setUpResultTabs(result.files, names);
  }
}

// The groups of suspected numbers, in the order they are shown.
const SUSPECT_GROUPS = [["likely", "Likely accounts"], ["possible_ssn", "Possible SSNs"], ["unsure", "Unsure"]];

// Draw one table per group that has numbers. suspects: {group: {total, items}};
// the server sends only the first items of a very long group, so say how many
// more there are.
function renderSuspects(suspects) {
  const groups = SUSPECT_GROUPS.filter(([key]) => suspects[key].total > 0);
  if (!groups.length) return;
  const box = el("div", null, "suspects");
  box.append(el("h3", "Suspected account numbers: not replaced"),
             el("p", "If any is an account number, add it to the dictionary and scrub again. " +
                     "Never add an SSN to the dictionary: it isn't an account."));
  for (const [key, title] of groups) {
    const { total, items } = suspects[key];
    box.append(el("h4", `${title} (${total})`));
    const table = el("table");
    const header = el("tr");
    ["Number", "Why", "Where"].forEach((h) => header.append(el("th", h)));
    table.append(header);
    for (const item of items) {
      let where = item.places.map((p) => `${p.file}: ${p.where}`).join("; ");
      if (item.more_places) where += ` (+${plural(item.more_places, "more place")})`;
      const row = el("tr");
      row.append(el("td", item.number, "num"), el("td", item.why), el("td", where));
      table.append(row);
    }
    box.append(table);
    if (total > items.length) box.append(el("p", `…and ${total - items.length} more, also still readable`));
  }
  $("suspects").append(box);
}

// How many places are shown directly; the rest open with a click.
const PLACES_SHOWN = 5;

// Build a table cell listing every place a repeated replacement was found.
// places is a Map of location string to how many times it appeared there.
function placesCell(places) {
  const td = el("td");
  const all = [];
  for (const [where, times] of places) {
    all.push(times > 1 ? `${where} (${times} times)` : where);
  }
  const shown = all.slice(0, PLACES_SHOWN);
  const rest = all.slice(PLACES_SHOWN);
  td.append(shown.join("; "));
  if (rest.length) {
    const details = el("details");
    const summary = el("summary", plural(rest.length, "more place"));
    details.append(summary, el("div", rest.join("; ")));
    td.append(details);
  }
  return td;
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
  for (const tab of ["scrub", "settings"]) {
    const selected = tab === name;
    $(`tab-${tab}`).setAttribute("aria-selected", String(selected));
    $(`tab-${tab}`).tabIndex = selected ? 0 : -1;
    $(`panel-${tab}`).hidden = !selected;
  }
  // Read the file again each time the tab opens, unless there are unsaved
  // changes, so the form shows edits made outside the page.
  if (name === "settings" && changedCount() === 0) loadEdit(true);
}

function setUpTabs() {
  const tabs = [$("tab-scrub"), $("tab-settings")];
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
    help: "Excel file with Account Number and Account ID columns." },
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
    help: "No run changes the dictionary now, so this has no effect." },
  { group: "SSNs" },
  { section: "ssn", key: "replacement", label: "Replace SSNs with", kind: "text",
    help: "Must not contain digits." },
  { section: "ssn", key: "keywords", label: "SSN words", kind: "list",
    help: "Words that mark a plain 9-digit number as an SSN, separated by commas." },
  { group: "Results" },
  { section: "report", key: "show_originals", label: "Show full original numbers in results", kind: "yesno",
    help: "Masked otherwise. The default for each run; you can still change it on the Scrub tab." },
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
    $("edit-status").textContent = result.changed.length
      ? `Saved ${plural(result.changed.length, "change")}. The next run uses them.` : "Nothing to save.";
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

// ------------------------------------------------------------------ start
setUpDrop();
setUpTabs();
setUpEdit();
$("scrub").addEventListener("click", scrub);
loadSettings();
renderChosen();
