// Runs Python (Pyodide) in a background thread so the page stays responsive.
// Messages in:  {id, cmd, args}   Messages out: {id, result} | {id, error} | {type: ...}
"use strict";

const PYODIDE_VERSION = "0.29.5";
const QRCODE_VERSION = "8.2"; // same as uv.lock
importScripts(`https://cdn.jsdelivr.net/pyodide/v${PYODIDE_VERSION}/full/pyodide.js`);

let labels = null;
let cancelRequested = false;

async function init() {
  const pyodide = await loadPyodide();
  await pyodide.loadPackage(["pillow", "micropip"]);
  await pyodide.pyimport("micropip").install(`qrcode==${QRCODE_VERSION}`);
  const response = await fetch("labels.py?v=__BUILD__"); // __BUILD__: set by tools/build_site.py
  if (!response.ok) throw new Error(`Could not load labels.py (HTTP ${response.status})`);
  pyodide.FS.writeFile("labels.py", await response.text());
  labels = pyodide.pyimport("labels");
}

const toBytes = (pyBytes) => {
  const arr = pyBytes.toJs();
  pyBytes.destroy?.();
  return arr;
};

const yieldToMessages = () => new Promise((resolve) => setTimeout(resolve, 0));

// Makes the output file: the PDF itself when there is one, otherwise a ZIP of all PDFs.
async function generate(id) {
  cancelRequested = false;
  const total = labels.web_pdf_count();
  const name = labels.web_output_name();
  if (total === 1) {
    postMessage({ type: "progress", id, done: 0, total });
    return { cancelled: false, name, bytes: toBytes(labels.web_single_pdf()) };
  }
  for (let i = 0; i < total; i++) {
    await yieldToMessages(); // lets a "cancel" message arrive
    if (cancelRequested) return { cancelled: true };
    labels.web_zip_add(i);
    postMessage({ type: "progress", id, done: i + 1, total });
  }
  postMessage({ type: "progress", id, done: total, total, packing: true });
  await yieldToMessages();
  if (cancelRequested) return { cancelled: true };
  return { cancelled: false, name, bytes: toBytes(labels.web_zip_finish()) };
}

const ready = init().then(
  () => postMessage({ type: "ready" }),
  (err) => postMessage({ type: "init-error", error: String(err) }),
);

// Commands run strictly one after another (a check must never change the
// settings while a generation is running); only "cancel" jumps the queue.
let queue = ready;
self.onmessage = ({ data }) => {
  if (data.cmd === "cancel") {
    cancelRequested = true;
    return;
  }
  queue = queue.then(() => handle(data));
};

async function handle({ id, cmd, args }) {
  try {
    let result;
    if (cmd === "check") result = JSON.parse(labels.web_check(JSON.stringify(args)));
    else if (cmd === "preview") {
      const bytes = toBytes(labels.web_preview());
      postMessage({ id, result: bytes }, [bytes.buffer]);
      return;
    } else if (cmd === "generate") {
      result = await generate(id);
      postMessage({ id, result }, result.bytes ? [result.bytes.buffer] : []);
      return;
    }
    else throw new Error(`Unknown command ${cmd}`);
    postMessage({ id, result });
  } catch (err) {
    postMessage({ id, error: String(err) });
  }
}
