const defaults = window.DEFAULTS || {};
const resolutions = window.RESOLUTIONS || [];

const statusEl = document.getElementById("status");
const resolutionChip = document.getElementById("resolutionChip");
const resetBtn = document.getElementById("resetBtn");

const pending = {};
let pendingTimer = null;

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

async function refreshStatus() {
  try {
    const response = await fetch("/status");
    const data = await response.json();
    if (!data.ok) {
      statusEl.textContent = "Camara no disponible";
      resolutionChip.textContent = "--";
      return;
    }
    statusEl.textContent = `Camara activa • ${data.width}x${data.height} • ${data.fps} fps`;
    resolutionChip.textContent = `${data.width}x${data.height}`;
  } catch (err) {
    statusEl.textContent = "Sin conexion con la camara";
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

populateResolutions();
attachInputHandlers();
loadConfig();
refreshStatus();
setInterval(refreshStatus, 2500);
