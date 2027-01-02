/* Settings — live Ollama connection check, appearance sync, and AJAX persistence. */

(() => {
  const form = document.getElementById("settings-form");
  if (!form) return;

  const urlInput = document.getElementById("ollama_url");
  const modelSelect = document.getElementById("default_model");
  const testButton = document.getElementById("test-connection");
  const state = document.getElementById("connection-state");
  const modelsHost = document.getElementById("connection-models");
  const temperature = document.getElementById("temperature");
  const temperatureOutput = document.getElementById("temperature-output");
  const saveButton = document.getElementById("settings-submit");

  temperature.addEventListener("input", () => {
    temperatureOutput.textContent = Number(temperature.value).toFixed(1);
  });

  // AJAX save to prevent page reload and form state reset
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    saveButton.disabled = true;
    saveButton.textContent = "Saving…";

    const formData = new FormData(form);

    try {
      const response = await fetch(form.action, {
        method: "POST",
        body: formData,
        headers: { Accept: "application/json" },
      });

      const data = await response.json().catch(() => ({}));

      if (!response.ok || !data.ok) {
        throw new Error(data.error || "Failed to save settings.");
      }

      // Update document root data attributes immediately
      const themeVal = formData.get("theme");
      const accentVal = formData.get("accent");
      const fontVal = formData.get("font");
      if (themeVal) document.documentElement.dataset.theme = themeVal;
      if (accentVal) document.documentElement.dataset.accent = accentVal;
      if (fontVal) document.documentElement.dataset.font = fontVal;

      // The sidebar engine card is shared across pages and otherwise stays stale
      // after an AJAX settings save until the next full page render.
      const defaultModel = formData.get("default_model");
      if (defaultModel) {
        const engineModel = document.getElementById("engine-model");
        if (engineModel) engineModel.textContent = defaultModel;
      }

      if (defaultModel) {
        savedModel = defaultModel;
        refreshAiRows();
      }
      Ultron.toast(data.message || "Settings saved locally.", "success");
    } catch (error) {
      Ultron.toast(error.message || "Could not save settings.", "error");
    } finally {
      saveButton.disabled = false;
      saveButton.textContent = "Save settings";
    }
  });

  testButton.addEventListener("click", async () => {
    const url = urlInput.value.trim();
    if (!url) {
      urlInput.focus();
      return;
    }

    testButton.disabled = true;
    testButton.textContent = "Checking…";
    state.className = "engine-check__state";
    state.textContent = "Contacting Ollama…";
    modelsHost.hidden = true;
    modelsHost.replaceChildren();

    try {
      const status = await Ultron.api(`/api/ollama/status?url=${encodeURIComponent(url)}`);

      if (!status.available) {
        state.classList.add("is-error");
        state.textContent = "Offline — start it with: ollama serve";
        state.title = status.error || "";
        updateModelOptions(status);
        return;
      }

      state.classList.add("is-ok");
      state.textContent = `Online · ${status.models.length} model${status.models.length === 1 ? "" : "s"} installed`;
      state.title = status.models.join(", ");

      status.models.forEach((name) => {
        const chip = document.createElement("span");
        chip.className = "engine-model is-installed";
        chip.textContent = name;
        modelsHost.appendChild(chip);
      });

      updateModelOptions(status);

      modelsHost.hidden = false;
    } catch (error) {
      state.classList.add("is-error");
      state.textContent = error.message;
    } finally {
      testButton.disabled = false;
      testButton.textContent = "Test connection";
    }
  });

  // Ollama treats "name" and "name:latest" as the same model.
  const baseModel = (name) => String(name || "").replace(/:latest$/, "");
  const sameModel = (a, b) => Boolean(a) && baseModel(a) === baseModel(b);

  // The main AI model picker: the qwen3.5 tiers (installed or not), then any
  // other installed models, then the saved choice.
  const updateModelOptions = (status) => {
    const models = status.ai_options;
    if (Array.isArray(models) && models.length) {
      const selected = modelSelect.value;
      modelSelect.replaceChildren();
      models.forEach((model) => {
        const option = document.createElement("option");
        option.value = model.id;
        option.textContent = `${model.label} — ${model.note}`;
        option.selected = sameModel(model.id, selected);
        option.disabled = !model.installed && !option.selected;
        modelSelect.appendChild(option);
      });
      if (selected && !models.some((model) => sameModel(model.id, selected))) {
        const option = document.createElement("option");
        option.value = selected;
        option.textContent = `${selected} — not installed`;
        option.selected = true;
        modelSelect.appendChild(option);
      }
      if (window.UltronSelects && typeof window.UltronSelects.refresh === "function") {
        window.UltronSelects.refresh(modelSelect);
      }
    }
    (status.lineup || []).forEach(renderAiRow);
    if (status.ocr) renderOcrRow(status.ocr);
    if (status.router) renderRouterRow(status.router);
  };

  const aiHost = document.getElementById("ai-models");
  const ocrHost = document.getElementById("ocr-models");
  const routerHost = document.getElementById("router-models");
  const pullState = document.getElementById("model-pull-state");
  let savedModel = modelSelect.value;
  const installing = new Set();

  const renderAiRow = (row) => {
    const el = aiHost?.querySelector(`[data-ai-model="${row.id}"]`);
    if (!el || installing.has(row.id)) return;
    const selected = sameModel(row.id, savedModel);
    el.dataset.state = row.installed ? "installed" : "not_installed";
    el.querySelector('[data-role="state"]').textContent = row.installed ? (selected ? "In use" : "Installed") : "Not installed";
    el.querySelector('[data-ai-action="install"]').hidden = row.installed;
    el.querySelector('[data-ai-action="remove"]').hidden = !row.installed || selected;
  };

  const renderOcrRow = (row) => {
    const el = ocrHost?.querySelector(`[data-ocr-model="${row.id}"]`);
    if (!el || installing.has(row.id)) return;
    el.dataset.state = row.installed ? "installed" : "not_installed";
    el.querySelector('[data-role="state"]').textContent = row.installed ? "Installed" : "Not installed";
    el.querySelector('[data-ai-action="install"]').hidden = row.installed;
    el.querySelector('[data-ai-action="remove"]').hidden = !row.installed;
  };

  const renderRouterRow = (row) => {
    const el = routerHost?.querySelector(`[data-router-model="${row.id}"]`);
    if (!el || installing.has(row.id)) return;
    el.dataset.state = row.installed ? "installed" : "not_installed";
    el.querySelector('[data-role="state"]').textContent = row.installed ? "Installed" : "Not installed";
    el.querySelector('[data-ai-action="install"]').hidden = row.installed;
    el.querySelector('[data-ai-action="remove"]').hidden = !row.installed;
  };

  const refreshAiRows = async () => {
    try {
      const status = await Ultron.api(`/api/ollama/status?url=${encodeURIComponent(urlInput.value.trim())}`);
      updateModelOptions(status);
      const missing = document.getElementById("ai-model-missing");
      if (missing && (status.lineup || []).some((row) => row.installed && sameModel(row.id, savedModel))) missing.hidden = true;
    } catch (error) {
      /* The connection check reports errors; nothing to add here. */
    }
  };

  const installAiModel = async (row, model) => {
    const bar = row.querySelector('[data-role="bar"]');
    const fill = bar.querySelector("span");
    const label = row.querySelector('[data-role="label"]');
    const progress = row.querySelector('[data-role="progress"]');
    const stateEl = row.querySelector('[data-role="state"]');
    const button = row.querySelector('[data-ai-action="install"]');
    const isOcr = Boolean(row.dataset.ocrModel || row.dataset.routerModel);
    installing.add(model);
    button.disabled = true;
    row.dataset.state = "downloading";
    stateEl.textContent = "Downloading…";
    progress.hidden = false;
    bar.classList.add("is-indeterminate");
    fill.style.width = "";
    label.textContent = "Connecting to Ollama…";
    pullState.textContent = "";
    try {
      const response = await fetch("/api/ollama/pull", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
        body: JSON.stringify({ model }),
      });
      if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        throw new Error(error.error || `Install request failed (${response.status}).`);
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let complete = false;
      while (!complete) {
        const { value, done } = await reader.read();
        buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
        const blocks = buffer.split("\n\n");
        buffer = blocks.pop() || "";
        for (const block of blocks) {
          const event = block.match(/^event:\s*(\S+)/m)?.[1];
          const line = block.match(/^data:\s*(.*)$/m)?.[1];
          if (event === "done") complete = true;
          else if (event === "error") throw new Error(JSON.parse(line || "{}").error || "Model install failed.");
          else if (line) {
            const update = JSON.parse(line);
            if (update.total && update.completed != null) {
              // Ollama's own byte counts for the current layer.
              const pct = Math.min(100, Math.floor((update.completed * 100) / update.total));
              bar.classList.remove("is-indeterminate");
              fill.style.width = `${pct}%`;
              label.textContent = `${pct}% · ${(update.completed / 1e9).toFixed(2)} of ${(update.total / 1e9).toFixed(2)} GB`;
            } else if (update.status) {
              bar.classList.add("is-indeterminate");
              label.textContent = update.status;
            }
          }
        }
        if (done) break;
      }
      if (!complete) throw new Error("The download stopped before it finished.");
      pullState.className = "engine-check__state is-ok";
      pullState.textContent = `${model} installed.${isOcr || sameModel(model, modelSelect.value) ? "" : " Pick it as the main AI model and save to use it."}`;
    } catch (error) {
      pullState.className = "engine-check__state is-error";
      pullState.textContent = error.message || "Could not install model.";
    } finally {
      installing.delete(model);
      button.disabled = false;
      progress.hidden = true;
      await refreshAiRows();
    }
  };

  const handleModelAction = async (event) => {
    const button = event.target.closest("[data-ai-action]");
    if (!button) return;
    const row = button.closest("[data-ai-model], [data-ocr-model], [data-router-model]");
    if (!row) return;
    const model = row.dataset.aiModel || row.dataset.ocrModel || row.dataset.routerModel;
    if (button.dataset.aiAction === "install") {
      installAiModel(row, model);
      return;
    }
    if (!window.confirm(`Remove ${model} from Ollama? You can install it again later.`)) return;
    button.disabled = true;
    try {
      const result = await Ultron.api("/api/ollama/remove", { method: "POST", body: { model } });
      pullState.className = "engine-check__state is-ok";
      pullState.textContent = result.message || `${model} removed.`;
    } catch (error) {
      pullState.className = "engine-check__state is-error";
      pullState.textContent = error.message || "Could not remove the model.";
    } finally {
      button.disabled = false;
      await refreshAiRows();
    }
  };

  aiHost?.addEventListener("click", handleModelAction);
  ocrHost?.addEventListener("click", handleModelAction);
  routerHost?.addEventListener("click", handleModelAction);

  // Live appearance preview
  const themeSelect = document.getElementById("theme");
  const accentSelect = document.getElementById("accent");
  const fontSelect = document.getElementById("font");

  if (themeSelect) {
    themeSelect.addEventListener("change", () => {
      document.documentElement.dataset.theme = themeSelect.value;
    });
  }
  if (accentSelect) {
    accentSelect.addEventListener("change", () => {
      document.documentElement.dataset.accent = accentSelect.value;
    });
  }
  if (fontSelect) {
    fontSelect.addEventListener("change", () => {
      document.documentElement.dataset.font = fontSelect.value;
    });
  }

  // Restore JSON trigger
  const restoreTrigger = document.getElementById("restore-trigger-btn");
  const restoreForm = document.getElementById("restore-form");
  const restoreFileInput = document.getElementById("restore-file-input");

  if (restoreTrigger && restoreForm && restoreFileInput) {
    restoreTrigger.addEventListener("click", () => {
      restoreFileInput.click();
    });
    restoreFileInput.addEventListener("change", () => {
      if (!restoreFileInput.files.length) return;
      const file = restoreFileInput.files[0];
      if (confirm(`Restoring from "${file.name}" will replace the current workspace data with the backup. Continue?`)) {
        restoreForm.submit();
      } else {
        restoreFileInput.value = "";
      }
    });
  }

  const resetButton = document.getElementById("reset-everything-btn");
  resetButton?.addEventListener("click", async () => {
    const confirmed = window.confirm(
      "Reset everything? This permanently deletes all conversations, documents, tasks, events, projects, memories, and other saved workspace data, and restores default settings. Export a backup first if you may need anything later."
    );
    if (!confirmed) return;

    resetButton.disabled = true;
    try {
      await Ultron.api("/settings/reset", { method: "POST", body: {} });
      window.location.href = "/settings";
    } catch (error) {
      resetButton.disabled = false;
      Ultron.toast(error.message || "Could not reset the workspace.", "error");
    }
  });

  // Audio transcription models (faster-whisper) — install, cancel, uninstall.
  const audioHost = document.getElementById("audio-models");
  if (audioHost) {
    const STATE_LABELS = {
      installed: "Installed",
      downloading: "Downloading…",
      unavailable: "Unavailable",
      not_installed: "Not installed",
    };
    const audioSelect = document.getElementById("audio_model");
    const lastStatus = {};
    let pollTimer = null;

    const mb = (bytes) => `${(bytes / (1024 * 1024)).toFixed(bytes >= 100 * 1024 * 1024 ? 0 : 1)} MB`;

    const renderRow = (model) => {
      const row = audioHost.querySelector(`[data-audio-model="${model.id}"]`);
      if (!row) return;
      row.dataset.state = model.state;
      row.querySelector('[data-role="state"]').textContent = STATE_LABELS[model.state] || model.state;
      row.querySelector('[data-audio-action="install"]').hidden = model.state !== "not_installed";
      row.querySelector('[data-audio-action="cancel"]').hidden = model.state !== "downloading";
      row.querySelector('[data-audio-action="uninstall"]').hidden = model.state !== "installed";

      const progress = row.querySelector('[data-role="progress"]');
      const bar = row.querySelector('[data-role="bar"]');
      const fill = bar.querySelector("span");
      const label = row.querySelector('[data-role="label"]');
      const job = model.download;
      if (model.state === "downloading" && job) {
        progress.hidden = false;
        if (job.total) {
          // Real byte counts from disk; no estimated percentages.
          const pct = Math.min(100, Math.floor((job.downloaded * 100) / job.total));
          bar.classList.remove("is-indeterminate");
          fill.style.width = `${pct}%`;
          label.textContent = `${pct}% · ${mb(job.downloaded)} of ${mb(job.total)}`;
        } else {
          bar.classList.add("is-indeterminate");
          fill.style.width = "";
          label.textContent = job.downloaded ? `${mb(job.downloaded)} downloaded` : "Starting download…";
        }
      } else {
        progress.hidden = true;
      }

      const previous = lastStatus[model.id];
      if (previous === "downloading" && job) {
        if (job.status === "installed") Ultron.toast(`${model.label} audio model installed.`, "success");
        else if (job.status === "failed") Ultron.toast(job.error || `${model.label} download failed.`, "error");
        else if (job.status === "cancelled") Ultron.toast(`${model.label} download cancelled.`, "success");
      }
      lastStatus[model.id] = model.state;

      if (audioSelect) {
        const option = [...audioSelect.options].find((item) => item.value === model.id);
        if (option) {
          option.disabled = !model.installed;
          option.textContent = `${model.label} — ${model.note}${model.installed ? "" : " · not installed"}`;
        }
      }
    };

    const refreshAudio = async () => {
      try {
        const status = await Ultron.api("/api/audio/models");
        status.models.forEach(renderRow);
        if (audioSelect) {
          const current = [...audioSelect.options].find((item) => item.value === audioSelect.value);
          if (current && current.disabled) {
            const firstInstalled = [...audioSelect.options].find((item) => !item.disabled);
            if (firstInstalled) audioSelect.value = firstInstalled.value;
          }
          if (window.UltronSelects && typeof window.UltronSelects.refresh === "function") {
            window.UltronSelects.refresh(audioSelect);
          }
        }
        const downloading = status.models.some((model) => model.state === "downloading");
        window.clearTimeout(pollTimer);
        if (downloading) pollTimer = window.setTimeout(refreshAudio, 1000);
      } catch (error) {
        window.clearTimeout(pollTimer);
        pollTimer = window.setTimeout(refreshAudio, 3000);
      }
    };

    audioHost.querySelectorAll("[data-audio-model]").forEach((row) => {
      lastStatus[row.dataset.audioModel] = row.dataset.state;
    });

    audioHost.addEventListener("click", async (event) => {
      const button = event.target.closest("[data-audio-action]");
      if (!button) return;
      const row = button.closest("[data-audio-model]");
      const id = row.dataset.audioModel;
      const action = button.dataset.audioAction;
      const name = row.querySelector(".audio-model__name").textContent;
      if (action === "uninstall" && !window.confirm(`Uninstall the ${name} audio model? You can download it again later.`)) return;
      button.disabled = true;
      try {
        await Ultron.api(`/api/audio/models/${encodeURIComponent(id)}/${action}`, { method: "POST", body: {} });
        if (action === "uninstall") Ultron.toast(`${name} audio model removed.`, "success");
        if (action === "install") lastStatus[id] = "downloading";
      } catch (error) {
        Ultron.toast(error.message || "Audio model action failed.", "error");
      } finally {
        button.disabled = false;
        refreshAudio();
      }
    });

    if (audioHost.querySelector('[data-state="downloading"]')) refreshAudio();
  }

  // Image models (stable-diffusion.cpp) — install, resume, cancel, uninstall.
  const imageHost = document.getElementById("image-models");
  if (imageHost) {
    const STATE_LABELS = {
      installed: "Installed",
      downloading: "Downloading…",
      unavailable: "Unavailable",
      not_installed: "Not installed",
    };
    const mb = (bytes) => (bytes >= 1024 * 1024 * 1024
      ? `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`
      : `${(bytes / (1024 * 1024)).toFixed(bytes >= 100 * 1024 * 1024 ? 0 : 1)} MB`);
    const sizeText = (row) => (row.approx_mb >= 1024 ? `~${(row.approx_mb / 1024).toFixed(1)} GB` : `~${row.approx_mb} MB`);
    const select = document.getElementById("image_model");
    const lastStatus = {};
    let pollTimer = null;

    const renderRow = (model) => {
      const row = imageHost.querySelector(`[data-model-id="${model.id}"]`);
      if (!row) return;
      row.dataset.state = model.state;
      row.querySelector('[data-role="state"]').textContent = STATE_LABELS[model.state] || model.state;
      const install = row.querySelector('[data-model-action="install"]');
      install.hidden = model.state !== "not_installed";
      install.textContent = model.partial_bytes ? "Resume" : "Install";
      row.querySelector('[data-model-action="cancel"]').hidden = model.state !== "downloading";
      row.querySelector('[data-model-action="uninstall"]').hidden = model.state !== "installed";
      row.querySelector(".audio-model__meta").textContent = `${sizeText(model)} · ${model.note}`;

      const progress = row.querySelector('[data-role="progress"]');
      const bar = row.querySelector('[data-role="bar"]');
      const fill = bar.querySelector("span");
      const label = row.querySelector('[data-role="label"]');
      const job = model.download;
      if (model.state === "downloading" && job) {
        progress.hidden = false;
        if (job.total) {
          // Real byte counts as they arrive; no estimated percentages.
          const pct = Math.min(100, Math.floor((job.downloaded * 100) / job.total));
          bar.classList.remove("is-indeterminate");
          fill.style.width = `${pct}%`;
          label.textContent = `${pct}% · ${mb(job.downloaded)} of ${mb(job.total)}`;
        } else {
          bar.classList.add("is-indeterminate");
          fill.style.width = "";
          label.textContent = job.downloaded ? `${mb(job.downloaded)} downloaded` : "Starting download…";
        }
      } else if (model.state === "not_installed" && job && job.status === "failed") {
        progress.hidden = false;
        bar.classList.remove("is-indeterminate");
        fill.style.width = "0%";
        label.textContent = job.error || "Download failed.";
      } else {
        progress.hidden = true;
      }

      const previous = lastStatus[model.id];
      if (previous === "downloading" && job) {
        if (job.status === "installed") Ultron.toast(`${model.label} image model installed.`, "success");
        else if (job.status === "failed") Ultron.toast(job.error || `${model.label} download failed.`, "error");
        else if (job.status === "cancelled") Ultron.toast(`${model.label} download cancelled.`, "success");
      }
      lastStatus[model.id] = model.state;

      if (select) {
        const option = [...select.options].find((item) => item.value === model.id);
        if (option) {
          option.disabled = !model.installed;
          option.textContent = `${model.label} — ${model.note}${model.installed ? "" : " · not installed"}`;
        }
      }
    };

    const refresh = async () => {
      try {
        const status = await Ultron.api("/api/image/models");
        status.models.forEach(renderRow);
        if (select) {
          const current = [...select.options].find((item) => item.value === select.value);
          if (current && current.disabled) {
            const firstInstalled = [...select.options].find((item) => !item.disabled);
            if (firstInstalled) select.value = firstInstalled.value;
          }
          if (window.UltronSelects && typeof window.UltronSelects.refresh === "function") {
            window.UltronSelects.refresh(select);
          }
        }
        const downloading = status.models.some((model) => model.state === "downloading");
        window.clearTimeout(pollTimer);
        if (downloading) pollTimer = window.setTimeout(refresh, 1000);
      } catch (error) {
        window.clearTimeout(pollTimer);
        pollTimer = window.setTimeout(refresh, 3000);
      }
    };

    imageHost.querySelectorAll("[data-model-id]").forEach((row) => {
      lastStatus[row.dataset.modelId] = row.dataset.state;
    });

    imageHost.addEventListener("click", async (event) => {
      const button = event.target.closest("[data-model-action]");
      if (!button) return;
      const row = button.closest("[data-model-id]");
      const id = row.dataset.modelId;
      const action = button.dataset.modelAction;
      const name = row.querySelector(".audio-model__name").textContent;
      if (action === "uninstall" && !window.confirm(`Uninstall the ${name} image model? You can download it again later.`)) return;
      button.disabled = true;
      try {
        await Ultron.api(`/api/image/models/${encodeURIComponent(id)}/${action}`, { method: "POST", body: {} });
        if (action === "uninstall") Ultron.toast(`${name} image model removed.`, "success");
        if (action === "install") lastStatus[id] = "downloading";
      } catch (error) {
        Ultron.toast(error.message || "Model action failed.", "error");
      } finally {
        button.disabled = false;
        refresh();
      }
    });

    if (imageHost.querySelector('[data-state="downloading"]')) refresh();
  }
})();
