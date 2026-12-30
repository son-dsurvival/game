const state = {
  files: [],
  templates: [],
  selected: null,
  document: null,
  dirty: false,
  validation: null,
};

const $ = (id) => document.getElementById(id);

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.error || `Request failed (${response.status})`);
  return payload;
}

function toast(message, isError = false) {
  const element = $("toast");
  element.textContent = message;
  element.style.borderColor = isError ? "var(--bad)" : "var(--accent)";
  element.classList.add("show");
  window.clearTimeout(toast.timer);
  toast.timer = window.setTimeout(() => element.classList.remove("show"), 3800);
}

function escapeHtml(value) {
  return String(value).replace(/[&<>'"]/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;" }[char]));
}

async function loadCatalog() {
  const [files, templates] = await Promise.all([api("/api/files"), api("/api/templates")]);
  state.files = files.files;
  state.templates = templates.templates;
  renderFileList();
  populateTemplates();
  if (!state.selected && state.files.length) selectFile(state.files[0].name);
  if (state.selected && !state.files.some((item) => item.name === state.selected)) selectFile(state.files[0]?.name || null);
}

function renderFileList() {
  const filter = $("file-filter").value.trim().toLowerCase();
  const visible = state.files.filter((file) => file.name.toLowerCase().includes(filter));
  $("file-count").textContent = `${state.files.length} file${state.files.length === 1 ? "" : "s"}`;
  $("file-list").innerHTML = visible.length ? visible.map((file) => `
    <button class="file-item ${file.name === state.selected ? "active" : ""}" data-file="${escapeHtml(file.name)}">
      <span class="file-name">${escapeHtml(file.name)}</span>
      <span class="file-meta"><span class="dot ${file.protected ? "protected" : ""}"></span>${file.protected ? "protected" : (file.template || "manual review")}</span>
    </button>
  `).join("") : `<p class="muted">No matching files.</p>`;
  document.querySelectorAll(".file-item").forEach((button) => button.addEventListener("click", () => selectFile(button.dataset.file)));
}

function populateTemplates() {
  $("new-template").innerHTML = state.templates
    .filter((template) => template.name !== "status_stage.md")
    .map((template) => `<option value="${escapeHtml(template.name)}">${escapeHtml(template.name)}</option>`)
    .join("");
}

async function selectFile(name) {
  if (!name) return;
  if (state.dirty && !window.confirm("Discard unsaved changes?")) return;
  try {
    const payload = await api(`/api/files/${encodeURIComponent(name)}`);
    state.selected = name;
    state.document = payload.file;
    state.dirty = false;
    state.validation = null;
    $("empty-state").classList.add("hidden");
    $("editor-view").classList.remove("hidden");
    $("content-editor").value = state.document.content;
    renderEditor();
    renderFileList();
  } catch (error) { toast(error.message, true); }
}

function renderEditor() {
  const doc = state.document;
  const meta = state.files.find((file) => file.name === doc.name) || {};
  $("editor-title").textContent = doc.name;
  $("editor-path").textContent = `data/markdown_files/${doc.name}`;
  $("editor-status").textContent = state.dirty ? "Unsaved changes" : "Record editor";
  $("dirty-state").textContent = state.dirty ? "Unsaved changes" : "Loaded from disk";
  $("editor-badges").innerHTML = `${doc.template ? `<span class="badge">${escapeHtml(doc.template)}</span>` : "<span class=\"badge\">Manual review</span>"}${doc.protected ? '<span class="badge protected">Protected</span>' : '<span class="badge">Editable</span>'}`;
  $("content-editor").disabled = Boolean(doc.protected);
  $("approval-check").disabled = Boolean(doc.protected);
  $("save-btn").disabled = Boolean(doc.protected) || !state.validation?.valid || !$("approval-check").checked;
  renderGuidance(meta.template || doc.template);
  renderValidation(state.validation);
}

function renderGuidance(templateName) {
  const template = state.templates.find((item) => item.name === templateName);
  $("template-title").textContent = templateName || "No assigned template";
  $("template-source").textContent = template ? (template.source || JSON.stringify(template.guidance, null, 2)) : "No template assigned.";
  if (!template || !template.guidance || !Object.keys(template.guidance).length) {
    $("template-guidance").innerHTML = `<p class="muted">This file requires manual review because it has no machine-readable guidance contract.</p>`;
    return;
  }
  const guidance = template.guidance;
  const rows = Object.entries(guidance).filter(([key]) => key !== "how_to_write").map(([key, value]) => `<dt>${escapeHtml(key.replaceAll("_", " "))}</dt><dd>${escapeHtml(Array.isArray(value) ? value.join(", ") : value)}</dd>`).join("");
  $("template-guidance").innerHTML = `<p>${escapeHtml(guidance.how_to_write || guidance.purpose || "Follow this template contract.")}</p><dl>${rows}</dl>`;
}

function renderValidation(result) {
  const target = $("validation-result");
  if (!result) { target.innerHTML = ""; return; }
  const issues = [...(result.errors || []), ...(result.warnings || [])];
  const type = result.valid ? ((result.warnings || []).length ? "warn" : "good") : "bad";
  target.innerHTML = `<div class="validation-box ${type}"><strong>${result.valid ? "Template valid" : "Template validation failed"}</strong>${issues.length ? `<ul>${issues.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul>` : ""}</div>`;
}

async function validateCurrent() {
  if (!state.document) return;
  try {
    const result = await api("/api/files/validate", { method: "POST", body: JSON.stringify({ file: state.document.name, content: $("content-editor").value }) });
    state.validation = result;
    renderValidation(result);
    renderEditor();
    toast(result.valid ? "Template validation passed." : "Template validation found issues.", !result.valid);
  } catch (error) { toast(error.message, true); }
}

async function saveCurrent() {
  if (!state.document || !state.validation?.valid || !$("approval-check").checked) return;
  try {
    await api(`/api/files/${encodeURIComponent(state.document.name)}`, {
      method: "PUT",
      body: JSON.stringify({ content: $("content-editor").value, base_hash: state.document.hash, approved: true }),
    });
    toast(`Saved ${state.document.name} with backup created.`);
    await loadCatalog();
    await selectFile(state.document.name);
  } catch (error) { toast(error.message, true); }
}

function openModal() { $("add-modal").classList.remove("hidden"); $("add-error").classList.add("hidden"); }
function closeModal() { $("add-modal").classList.add("hidden"); }
function toggleKindFields() {
  const branch = $("record-kind").value === "branch";
  $("branch-fields").classList.toggle("hidden", !branch);
  $("standard-fields").classList.toggle("hidden", branch);
}

async function createFile() {
  const kind = $("record-kind").value;
  const payload = kind === "branch" ? { kind, owner: $("branch-owner").value, branch: $("branch-name").value } : { kind, filename: $("new-filename").value, template: $("new-template").value };
  try {
    const result = await api("/api/files/create", { method: "POST", body: JSON.stringify(payload) });
    closeModal();
    toast(`${result.message} Draft created from ${result.template}.`);
    await loadCatalog();
    await selectFile(result.file);
  } catch (error) { $("add-error").textContent = error.message; $("add-error").classList.remove("hidden"); }
}

function preview() {
  const panel = $("preview-panel");
  panel.classList.remove("hidden");
  $("preview-content").textContent = $("content-editor").value;
}

$("file-filter").addEventListener("input", renderFileList);
$("refresh-btn").addEventListener("click", () => loadCatalog().catch((error) => toast(error.message, true)));
$("add-file-btn").addEventListener("click", openModal);
$("close-modal-btn").addEventListener("click", closeModal);
$("cancel-add-btn").addEventListener("click", closeModal);
$("record-kind").addEventListener("change", toggleKindFields);
$("create-file-btn").addEventListener("click", createFile);
$("validate-btn").addEventListener("click", validateCurrent);
$("save-btn").addEventListener("click", saveCurrent);
$("preview-btn").addEventListener("click", preview);
$("close-preview-btn").addEventListener("click", () => $("preview-panel").classList.add("hidden"));
$("approval-check").addEventListener("change", renderEditor);
$("content-editor").addEventListener("input", () => {
  state.dirty = true;
  state.validation = null;
  renderEditor();
});

loadCatalog().catch((error) => toast(error.message, true));
