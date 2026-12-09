// Page logic: form, live checks, preview, and saving the generated file.
// All label logic lives in labels.py (run by worker.js); this file only does UI.
// Output rule: one PDF is saved as it is; several PDFs are saved as one ZIP file.
"use strict";

const FIELDS = [
  "project_code", "short_code", "participants", "sessions", "samples",
  "label_width_mm", "label_height_mm", "printer_dpi",
];
const RADIOS = { pdf_per: ["participant", "session"], text_layout: ["two_lines", "one_line"] };
const DEFAULTS = {
  project_code: "BinIntMel",
  short_code: "BIM",
  participants: "001",
  sessions: "A-D",
  samples: "1-9",
  label_width_mm: "28",
  label_height_mm: "14",
  printer_dpi: "300",
  pdf_per: "participant",
  text_layout: "two_lines",
};
const STORAGE_KEY = "salivette-labels-form-v3"; // new key: everyone starts from the new defaults

const $ = (id) => document.getElementById(id);
const form = $("form");
const fmt = (n) => n.toLocaleString("en-US");
const plural = (n, word) => `${fmt(n)} ${word}${n === 1 ? "" : "s"}`;

// ---------------------------------------------------------------------------
// Worker communication
// ---------------------------------------------------------------------------
const worker = new Worker("worker.js?v=__BUILD__"); // __BUILD__: set by tools/build_site.py
const pending = new Map(); // id -> {resolve, reject, onEvent}
let nextId = 1;
let workerReady = false;

function rpc(cmd, args, onEvent) {
  const id = nextId++;
  return new Promise((resolve, reject) => {
    pending.set(id, { resolve, reject, onEvent });
    worker.postMessage({ id, cmd, args });
  });
}

worker.onmessage = ({ data }) => {
  if (data.type === "ready") {
    workerReady = true;
    setStatus("ready", "Ready");
    scheduleCheck(0);
    return;
  }
  if (data.type === "init-error") {
    setStatus("error", "Could not start. Check your internet connection and reload the page.");
    console.error(data.error);
    return;
  }
  const entry = pending.get(data.id);
  if (!entry) return;
  if (data.type === "progress") {
    entry.onEvent?.(data);
  } else {
    pending.delete(data.id);
    if ("error" in data) entry.reject(new Error(data.error));
    else entry.resolve(data.result);
  }
};
worker.onerror = (e) => {
  setStatus("error", "The generator stopped unexpectedly. Reload the page.");
  console.error(e);
};

function setStatus(kind, text) {
  $("status").className = `status status-${kind}`;
  $("status-text").textContent = text;
}

// ---------------------------------------------------------------------------
// Form state (remembered in this browser)
// ---------------------------------------------------------------------------
function readForm() {
  const values = Object.fromEntries(FIELDS.map((f) => [f, form.elements[f].value]));
  for (const r of Object.keys(RADIOS)) values[r] = form.elements[r].value;
  return values;
}

function loadForm() {
  let saved = {};
  try {
    saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}");
  } catch {
    saved = {}; // corrupt storage: start from the defaults
  }
  const values = { ...DEFAULTS, ...saved };
  for (const f of FIELDS) form.elements[f].value = values[f];
  if (!form.elements.printer_dpi.value) form.elements.printer_dpi.value = DEFAULTS.printer_dpi; // unknown saved value
  for (const [r, options] of Object.entries(RADIOS)) {
    form.elements[r].value = options.includes(values[r]) ? values[r] : DEFAULTS[r];
  }
}

function saveForm() {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(readForm()));
}

// ---------------------------------------------------------------------------
// Live checks and preview
// ---------------------------------------------------------------------------
let lastCheck = null; // result of the latest finished check
let checkSeq = 0;
let checkTimer = null;
let previewUrl = null;
let busy = false;

function scheduleCheck(delay = 250) {
  clearTimeout(checkTimer);
  lastCheck = null;
  updateGenerateButton();
  for (const id of ["output", "summary"]) $(id).classList.add("stale"); // until the check is back
  checkTimer = setTimeout(runCheck, delay);
}

async function runCheck() {
  if (!workerReady) return;
  const seq = ++checkSeq;
  let result;
  try {
    result = await rpc("check", readForm());
  } catch (err) {
    showResult("error", `Checking the settings failed: ${err.message}`);
    return;
  }
  if (seq !== checkSeq) return; // a newer check is on its way
  lastCheck = result;
  for (const id of ["output", "summary"]) $(id).classList.remove("stale");
  showIssues(result.issues);
  showSummary(result.summary, result.ok);
  updateGenerateButton();
  if (result.ok) {
    const png = await rpc("preview");
    if (seq !== checkSeq) return;
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = URL.createObjectURL(new Blob([png], { type: "image/png" }));
    $("preview-img").src = previewUrl;
    $("preview-img").hidden = false;
    $("preview-empty").hidden = true;
  } else {
    $("preview-img").hidden = true;
    $("preview-empty").hidden = false;
    $("preview-empty").textContent = "Fix the highlighted settings to see the label.";
  }
}

const LABEL_FIELDS = ["label_width_mm", "label_height_mm", "printer_dpi", "text_layout"];

function updateLabelSummary() {
  const v = readForm();
  const layout = v.text_layout === "one_line" ? "one line" : "two lines";
  $("label-summary").textContent = `${v.label_width_mm} × ${v.label_height_mm} mm · ${v.printer_dpi} dpi · ${layout}`;
}

function showIssues(issues) {
  // Open the label settings when one of them has a problem, so it is not hidden.
  if (issues.some((i) => LABEL_FIELDS.includes(i.field) && i.level === "error")) $("label-step").open = true;
  for (const box of form.querySelectorAll(".field")) {
    const name = box.dataset.field;
    const mine = issues.filter((i) => i.field === name);
    const list = box.querySelector(".messages");
    list.replaceChildren(
      ...mine.map((i) => {
        const li = document.createElement("li");
        li.className = i.level;
        li.textContent = i.message;
        return li;
      }),
    );
    box.classList.toggle("has-error", mine.some((i) => i.level === "error"));
  }
}

function showSummary(s, ok) {
  const summary = $("summary");
  if (!s) {
    summary.replaceChildren();
    $("example-qr").textContent = "–";
    $("example-printed").textContent = "–";
    $("output").hidden = true;
    return;
  }
  $("example-qr").textContent = s.example_qr;
  $("example-printed").textContent = s.example_printed;
  const big = document.createElement("span");
  big.className = "big";
  big.textContent = plural(s.labels, "label");
  const detail = document.createElement("p");
  detail.textContent = `${plural(s.participants, "participant")} × ${plural(s.sessions, "session")} × ${plural(s.samples, "sample")}`;
  summary.replaceChildren(big, detail);
  if (s.layout) {
    const [w, h] = s.layout.label_mm;
    const size = document.createElement("p");
    size.textContent =
      `Label ${w} × ${h} mm · QR code ${s.layout.qr_mm} mm · text ${s.layout.font_mm.join(" and ")} mm`;
    summary.append(size);
  }

  const perParticipant = s.participants;
  const perSession = s.participants * s.sessions;
  const describe = (pdfs, labelsEach) =>
    pdfs === 1 ? `1 PDF with ${plural(labelsEach, "label")}` : `${plural(pdfs, "PDF")}, ${plural(labelsEach, "label")} each`;
  $("participant-desc").textContent = describe(perParticipant, s.sessions * s.samples);
  $("session-desc").textContent = describe(perSession, s.samples);

  $("output").hidden = !ok;
  if (ok) {
    $("output-name").textContent = s.output_name;
    $("output-desc").textContent = s.is_zip
      ? `One ZIP file containing ${plural(s.pdfs, "PDF")}`
      : `One PDF with ${plural(s.labels_per_pdf, "label")}`;
  }
}

function updateGenerateButton() {
  $("generate").disabled = !(workerReady && lastCheck?.ok && !busy);
}

// ---------------------------------------------------------------------------
// Output folder (File System Access API: Chrome and Edge)
// ---------------------------------------------------------------------------
const folderSupported = "showDirectoryPicker" in window && window.isSecureContext;
let folderHandle = null;

$(folderSupported ? "folder-supported" : "folder-unsupported").hidden = false;

$("choose-folder").addEventListener("click", async () => {
  try {
    folderHandle = await window.showDirectoryPicker({ id: "salivette-labels", mode: "readwrite" });
  } catch (err) {
    if (err.name === "AbortError") return; // the user closed the picker
    showResult("error", `Could not open the folder: ${err.message}`);
    return;
  }
  showFolder();
});

$("clear-folder").addEventListener("click", () => {
  folderHandle = null;
  showFolder();
});

function showFolder() {
  const name = $("folder-name");
  name.textContent = folderHandle ? folderHandle.name : "Your downloads folder";
  name.classList.toggle("folder-chosen", Boolean(folderHandle));
  $("choose-folder").textContent = folderHandle ? "Change folder…" : "Choose folder…";
  $("clear-folder").hidden = !folderHandle;
}

async function fileExists(name) {
  try {
    await folderHandle.getFileHandle(name);
    return true;
  } catch (err) {
    if (err.name === "NotFoundError") return false;
    throw err;
  }
}

function confirmReplace(name, folderName) {
  $("confirm-text").textContent = `“${name}” already exists in “${folderName}”. Replace it?`;
  const dialog = $("confirm");
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "ok"), { once: true });
    dialog.showModal();
  });
}

async function writeToFolder(folder, name, bytes) {
  const handle = await folder.getFileHandle(name, { create: true });
  const writable = await handle.createWritable();
  await writable.write(bytes);
  await writable.close();
}

function download(name, bytes) {
  const type = name.endsWith(".zip") ? "application/zip" : "application/pdf";
  const url = URL.createObjectURL(new Blob([bytes], { type }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

// ---------------------------------------------------------------------------
// Generate
// ---------------------------------------------------------------------------
function setBusy(on) {
  busy = on;
  form.classList.toggle("busy", on);
  for (const f of FIELDS) form.elements[f].disabled = on;
  for (const name of Object.keys(RADIOS)) for (const r of form.elements[name]) r.disabled = on;
  $("choose-folder").disabled = on;
  $("clear-folder").disabled = on;
  $("cancel").hidden = !on;
  $("cancel").disabled = false;
  $("progress").hidden = !on;
  updateGenerateButton();
}

function showResult(kind, text) {
  const box = $("result");
  box.hidden = !text;
  box.className = `result ${kind}`;
  box.textContent = text || "";
}

function setProgress(done, total, text) {
  $("progress-bar").style.width = `${total ? (100 * done) / total : 0}%`;
  $("progress-text").textContent = text;
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!lastCheck?.ok || busy) return;
  const { output_name: name, is_zip: isZip, pdfs } = lastCheck.summary;
  const folder = folderHandle;
  showResult("", "");

  if (folder) {
    try {
      if ((await folder.requestPermission({ mode: "readwrite" })) !== "granted") {
        showResult("error", "The browser did not allow saving to this folder. Choose the folder again.");
        return;
      }
      if ((await fileExists(name)) && !(await confirmReplace(name, folder.name))) return;
    } catch (err) {
      showResult("error", `Could not use the folder: ${err.message}`);
      return;
    }
  }

  setBusy(true);
  setProgress(0, pdfs, "Starting…");
  const onEvent = (msg) => {
    setProgress(
      msg.done,
      msg.total,
      msg.packing ? "Packing the ZIP file…" : `Making PDF ${fmt(msg.done)} of ${fmt(msg.total)}`,
    );
  };

  try {
    const outcome = await rpc("generate", null, onEvent);
    if (outcome.cancelled) {
      showResult("info", "Stopped. No file was saved.");
      return;
    }
    if (outcome.name !== name) throw new Error(`expected ${name}, got ${outcome.name}`);
    if (folder) await writeToFolder(folder, name, outcome.bytes);
    else download(name, outcome.bytes);
    const where = folder ? `in “${folder.name}”` : "to your downloads folder";
    showResult(
      "ok",
      isZip ? `Done: ${name} with ${plural(pdfs, "PDF")} saved ${where}.` : `Done: ${name} saved ${where}.`,
    );
  } catch (err) {
    showResult("error", `Something went wrong, and no file may have been saved: ${err.message}`);
  } finally {
    setBusy(false);
  }
});

$("cancel").addEventListener("click", () => {
  worker.postMessage({ cmd: "cancel" });
  $("cancel").disabled = true;
  $("progress-text").textContent = "Stopping…";
});

// ---------------------------------------------------------------------------
// Start
// ---------------------------------------------------------------------------
loadForm();
updateLabelSummary();
showFolder();
for (const f of FIELDS) {
  form.elements[f].addEventListener(f === "printer_dpi" ? "change" : "input", () => {
    saveForm();
    updateLabelSummary();
    showResult("", "");
    scheduleCheck();
  });
}
for (const name of Object.keys(RADIOS)) {
  for (const r of form.elements[name]) {
    r.addEventListener("change", () => {
      saveForm();
      updateLabelSummary();
      showResult("", "");
      scheduleCheck(0);
    });
  }
}
