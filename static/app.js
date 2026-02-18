const defaults = window.DEFAULTS || {};
const resolutions = window.RESOLUTIONS || [];

const statusEl = document.getElementById("status");
const resolutionChip = document.getElementById("resolutionChip");
const resetBtn = document.getElementById("resetBtn");
const sourceSelect = document.getElementById("source_id");
const sourceNameInput = document.getElementById("source_name");
const sourceUrlInput = document.getElementById("source_url");
const addSourceBtn = document.getElementById("addSourceBtn");
const removeSourceBtn = document.getElementById("removeSourceBtn");
const navPrev = document.getElementById("navPrev");
const navNext = document.getElementById("navNext");

const pending = {};
let pendingTimer = null;
let cachedSources = [];
let requestedSourceId = null;

function formatValue(key, value) {
  if (typeof value === "number") {
    if (["contrast", "gamma", "saturation", "clahe", "sharpness", "denoise"].includes(key)) {
      return value.toFixed(2);
    }
    if (["exposure"].includes(key)) {
      return value.toFixed(1);
    }
    return String(Math.round(value));
  }
  return String(value);
}

function updateValueLabel(key, value) {
  const label = document.querySelector(`.value[data-for='${key}']`);
  if (label) {
    label.textContent = formatValue(key, value);
  }
}

function applyConfig(config) {
  Object.entries(config).forEach(([key, value]) => {
    const el = document.querySelector(`[data-key='${key}']`);
    if (!el) return;
    if (el.type === "checkbox") {
      el.checked = Boolean(value);
    } else {
      el.value = value;
    }
    updateValueLabel(key, Number(value));
  });

  updateToggleStates();
}

function updateToggleStates() {
  const autoExposure = document.getElementById("auto_exposure");
  const exposure = document.getElementById("exposure");
  const gain = document.getElementById("gain");

  if (autoExposure && exposure && gain) {
    exposure.disabled = autoExposure.checked;
    gain.disabled = autoExposure.checked;
  }

  const autoWb = document.getElementById("auto_white_balance");
  const whiteBalance = document.getElementById("white_balance");
  if (autoWb && whiteBalance) {
    whiteBalance.disabled = autoWb.checked;
  }
}

function setLocalOnlyControls(isLocal) {
  const ids = [
    "resolution",
    "fps",
    "auto_exposure",
    "exposure",
    "gain",
    "auto_white_balance",
    "white_balance",
  ];
  if (!isLocal) {
    ids.forEach((id) => {
      const el = document.getElementById(id);
      if (el) {
        el.disabled = true;
      }
    });
    return;
  }
  ids.forEach((id) => {
    const el = document.getElementById(id);
    if (el) {
      el.disabled = false;
    }
  });
  updateToggleStates();
}

function queueUpdate(key, value) {
  pending[key] = value;
  updateValueLabel(key, Number(value));
  if (pendingTimer) {
    clearTimeout(pendingTimer);
  }
  pendingTimer = setTimeout(() => {
    sendUpdates();
  }, 120);
}

async function sendUpdates() {
  const payload = { ...pending };
  Object.keys(pending).forEach((key) => delete pending[key]);
  try {
    const response = await fetch("/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await response.json();
    if (!data.ok) {
      statusEl.textContent = "Error al aplicar ajustes";
    }
  } catch (err) {
    statusEl.textContent = "No se pudo contactar al servidor";
  }
}

function attachInputHandlers() {
  const inputs = document.querySelectorAll("[data-key]");
  inputs.forEach((input) => {
    if (input.tagName === "SELECT") {
      input.addEventListener("change", (event) => {
        queueUpdate(event.target.dataset.key, event.target.value);
      });
      return;
    }

    if (input.type === "checkbox") {
      input.addEventListener("change", (event) => {
        queueUpdate(event.target.dataset.key, event.target.checked);
        updateToggleStates();
      });
      return;
    }

    input.addEventListener("input", (event) => {
      queueUpdate(event.target.dataset.key, parseFloat(event.target.value));
    });
  });
}

function populateResolutions() {
  const select = document.getElementById("resolution");
  if (!select) return;
  select.innerHTML = "";
  resolutions.forEach((res) => {
    const option = document.createElement("option");
    option.value = res;
    option.textContent = res;
    select.appendChild(option);
  });
}

function updateRemoveState() {
  if (!removeSourceBtn || !sourceSelect) return;
  const selected = sourceSelect.value || "";
  removeSourceBtn.disabled = !selected.startsWith("net:");
}

async function loadSources() {
  if (!sourceSelect) return;
  try {
    const response = await fetch("/sources");
    const data = await response.json();
    const sources = data.sources || [];
    cachedSources = sources;
    sourceSelect.innerHTML = "";
    if (sources.length === 0) {
      const option = document.createElement("option");
      option.value = "";
      option.textContent = "Sin fuentes";
      sourceSelect.appendChild(option);
      sourceSelect.disabled = true;
      updateNavigation(null);
      return;
    }
    const localGroup = document.createElement("optgroup");
    localGroup.label = "Locales (USB)";
    const httpGroup = document.createElement("optgroup");
    httpGroup.label = "HTTP";
    sources.forEach((source) => {
      const option = document.createElement("option");
      option.value = source.id;
      const detail = source.detail ? ` • ${source.detail}` : "";
      option.textContent = `${source.name}${detail}`;
      if (source.type === "http") {
        httpGroup.appendChild(option);
      } else {
        localGroup.appendChild(option);
      }
    });
    if (localGroup.children.length) {
      sourceSelect.appendChild(localGroup);
    }
    if (httpGroup.children.length) {
      sourceSelect.appendChild(httpGroup);
    }
    sourceSelect.disabled = false;
    if (data.active !== undefined && data.active !== null) {
      sourceSelect.value = String(data.active);
    }
    updateNavigation(sourceSelect.value);
    updateRemoveState();
  } catch (err) {
    statusEl.textContent = "No se pudo listar fuentes";
  }
}

async function refreshStatus() {
  try {
    const response = await fetch("/status");
    const data = await response.json();
    if (!data.ok) {
      statusEl.textContent = data.error ? data.error : "Fuente no disponible";
      resolutionChip.textContent = "--";
      return;
    }
    const name = data.source_label || data.source_id || "Fuente activa";
    statusEl.textContent = `${name} • ${data.width}x${data.height} • ${data.fps} fps`;
    resolutionChip.textContent = `${data.width}x${data.height}`;
    if (sourceSelect && data.source_id) {
      sourceSelect.value = String(data.source_id);
      updateRemoveState();
      updateNavigation(String(data.source_id));
    }
    setLocalOnlyControls(data.source_type === "local");
  } catch (err) {
    statusEl.textContent = "Sin conexion con la fuente";
  }
}

async function loadConfig() {
  try {
    const response = await fetch("/config");
    const config = await response.json();
    applyConfig({ ...defaults, ...config });
  } catch (err) {
    applyConfig(defaults);
  }
}

function updateNavigation(activeId) {
  if (!navPrev || !navNext) return;
  if (!cachedSources.length || !activeId) {
    navPrev.classList.add("disabled");
    navNext.classList.add("disabled");
    navPrev.href = "#";
    navNext.href = "#";
    return;
  }
  const ids = cachedSources.map((item) => item.id);
  const currentIndex = ids.indexOf(activeId);
  if (currentIndex === -1 || ids.length === 1) {
    navPrev.classList.add("disabled");
    navNext.classList.add("disabled");
    navPrev.href = "#";
    navNext.href = "#";
    return;
  }
  const prevIndex = (currentIndex - 1 + ids.length) % ids.length;
  const nextIndex = (currentIndex + 1) % ids.length;
  navPrev.href = `/viewer?source_id=${encodeURIComponent(ids[prevIndex])}`;
  navNext.href = `/viewer?source_id=${encodeURIComponent(ids[nextIndex])}`;
  navPrev.classList.remove("disabled");
  navNext.classList.remove("disabled");
}

resetBtn.addEventListener("click", async () => {
  try {
    const response = await fetch("/reset", { method: "POST" });
    const data = await response.json();
    if (data.ok) {
      applyConfig(data.config);
    }
  } catch (err) {
    statusEl.textContent = "No se pudo restablecer";
  }
});

if (sourceSelect) {
  sourceSelect.addEventListener("change", async (event) => {
    const sourceId = event.target.value;
    if (sourceId === "") return;
    statusEl.textContent = "Cambiando fuente...";
    try {
      const response = await fetch("/select_source", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: sourceId }),
      });
      const data = await response.json();
      if (!data.ok) {
        statusEl.textContent = "No se pudo cambiar de fuente";
        return;
      }
      setTimeout(() => {
        refreshStatus();
      }, 500);
      updateNavigation(sourceId);
    } catch (err) {
      statusEl.textContent = "No se pudo cambiar de fuente";
    }
  });
}

if (addSourceBtn) {
  addSourceBtn.addEventListener("click", async () => {
    const name = sourceNameInput ? sourceNameInput.value.trim() : "";
    const url = sourceUrlInput ? sourceUrlInput.value.trim() : "";
    if (!url) {
      statusEl.textContent = "Ingresa una URL HTTP valida";
      return;
    }
    statusEl.textContent = "Agregando fuente HTTP...";
    try {
      const response = await fetch("/sources", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, url }),
      });
      const data = await response.json();
      if (!data.ok) {
        statusEl.textContent = "No se pudo agregar la fuente";
        return;
      }
      if (sourceNameInput) sourceNameInput.value = "";
      if (sourceUrlInput) sourceUrlInput.value = "";
      await loadSources();
      if (data.id && sourceSelect) {
        sourceSelect.value = data.id;
        updateRemoveState();
      }
      statusEl.textContent = "Fuente HTTP agregada";
    } catch (err) {
      statusEl.textContent = "No se pudo agregar la fuente";
    }
  });
}

if (removeSourceBtn) {
  removeSourceBtn.addEventListener("click", async () => {
    if (!sourceSelect) return;
    const sourceId = sourceSelect.value;
    if (!sourceId.startsWith("net:")) return;
    statusEl.textContent = "Eliminando fuente...";
    try {
      const response = await fetch("/sources/remove", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: sourceId }),
      });
      const data = await response.json();
      if (!data.ok) {
        statusEl.textContent = "No se pudo eliminar la fuente";
        return;
      }
      await loadSources();
      statusEl.textContent = "Fuente eliminada";
    } catch (err) {
      statusEl.textContent = "No se pudo eliminar la fuente";
    }
  });
}

populateResolutions();
attachInputHandlers();
requestedSourceId = new URLSearchParams(window.location.search).get("source_id");
loadSources().then(async () => {
  if (requestedSourceId) {
    try {
      await fetch("/select_source", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: requestedSourceId }),
      });
      await loadSources();
    } catch (err) {
      statusEl.textContent = "No se pudo seleccionar la fuente";
    }
  }
  refreshStatus();
});
loadConfig();
setInterval(refreshStatus, 2500);
