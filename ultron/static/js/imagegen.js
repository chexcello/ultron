/* ============================================================
   ultron — Image tab: local text-to-image with stable-diffusion.cpp
   ============================================================ */

(() => {
  const app = document.getElementById("image-app");
  if (!app) return;

  const $ = (id) => document.getElementById(id);
  const form = $("image-form");
  const prompt = $("image-prompt");
  const negative = $("image-negative");
  const negativeField = $("image-negative-field");
  const negativeHint = $("image-negative-hint");
  const modelSelect = $("image-model");
  const width = $("image-width");
  const height = $("image-height");
  const steps = $("image-steps");
  const cfg = $("image-cfg");
  const sampler = $("image-sampler");
  const seed = $("image-seed");
  const lowmem = $("image-lowmem");
  const runButton = $("image-run");
  const stopButton = $("image-stop");
  const status = $("image-status");
  const progress = $("image-progress");
  const bar = $("image-progress-bar");
  const barLabel = $("image-progress-label");
  const empty = $("image-empty");
  const result = $("image-result");
  const meta = $("image-meta");
  const download = $("image-download");
  const reuse = $("image-reuse");
  const gallery = $("image-gallery");
  const galleryEmpty = $("image-gallery-empty");
  const deviceBadge = $("image-device");

  let models = [];
  try { models = JSON.parse(app.dataset.models || "[]"); } catch { models = []; }
  const modelById = (id) => models.find((model) => model.id === id);

  const state = { controller: null, current: null, images: [] };

  const setStatus = (text, kind) => {
    status.textContent = text;
    status.classList.toggle("is-error", kind === "error");
    status.classList.toggle("is-success", kind === "success");
  };
  const showIndeterminate = (label) => {
    progress.hidden = false;
    bar.classList.add("is-indeterminate");
    bar.querySelector("span").style.width = "";
    barLabel.textContent = label;
  };
  const showPercent = (pct, label) => {
    progress.hidden = false;
    bar.classList.remove("is-indeterminate");
    bar.querySelector("span").style.width = `${pct}%`;
    barLabel.textContent = label;
  };
  const hideProgress = () => { progress.hidden = true; };

  // Whether the page can generate at all (engine and a model installed).
  // Read once from the server-rendered button, before setBusy changes it.
  const canRun = !runButton.disabled;
  const hasInstalled = models.some((m) => m.installed);

  const setBusy = (busy) => {
    // Update the fields first: the Generate button depends on their final
    // state, not on the state left over from the run that just ended.
    [prompt, negative, modelSelect, width, height, steps, cfg, sampler, seed, lowmem].forEach((el) => {
      if (el && !(el === modelSelect && !hasInstalled)) el.disabled = busy;
    });
    runButton.disabled = busy || !canRun || !modelSelect.value;
    stopButton.hidden = !busy;
  };

  const updateNegative = () => {
    const model = modelById(modelSelect.value);
    const guided = Number(cfg.value) > 1;
    negative.disabled = !guided || Boolean(state.controller);
    negativeField.classList.toggle("is-muted", !guided);
    negativeHint.textContent = guided
      ? "Things to avoid in the image."
      : (model && model.negative_prompt === false
        ? `${model.label} is distilled to run without guidance, so negative prompts have no effect.`
        : "Raise Guidance above 1 to use a negative prompt.");
  };

  const applyDefaults = () => {
    const model = modelById(modelSelect.value);
    if (!model) return;
    const d = model.defaults;
    width.value = String(d.width);
    height.value = String(d.height);
    steps.value = String(d.steps);
    cfg.value = String(d.cfg_scale);
    sampler.value = d.sampler;
    updateNegative();
    if (window.UltronSelects && typeof window.UltronSelects.refresh === "function") {
      [width, height, sampler].forEach((el) => window.UltronSelects.refresh(el));
    }
  };

  const describe = (image) => {
    const parts = [image.model_label, `${image.width}×${image.height}`, `${image.steps} step${image.steps === 1 ? "" : "s"}`,
      `guidance ${image.cfg_scale}`, `seed ${image.seed}`];
    if (image.seconds) parts.push(`${image.seconds} s`);
    if (image.device) parts.push(image.device);
    return parts.join(" · ");
  };

  const show = (image) => {
    state.current = image;
    empty.hidden = true;
    result.hidden = false;
    result.src = image.url;
    result.alt = image.prompt;
    meta.hidden = false;
    meta.textContent = describe(image);
    download.hidden = false;
    download.href = image.url;
    download.setAttribute("download", `ultron-${image.id}.png`);
    reuse.hidden = false;
    gallery.querySelectorAll(".image-thumb").forEach((el) => el.classList.toggle("is-active", el.dataset.id === image.id));
  };

  const renderGallery = () => {
    gallery.querySelectorAll(".image-thumb").forEach((el) => el.remove());
    galleryEmpty.hidden = state.images.length > 0;
    state.images.forEach((image) => {
      const item = document.createElement("div");
      item.className = "image-thumb";
      item.dataset.id = image.id;
      if (state.current && state.current.id === image.id) item.classList.add("is-active");
      const open = document.createElement("button");
      open.type = "button";
      open.className = "image-thumb__open";
      open.title = image.prompt;
      const img = document.createElement("img");
      img.src = image.url;
      img.alt = image.prompt;
      img.loading = "lazy";
      open.appendChild(img);
      open.addEventListener("click", () => show(image));
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "image-thumb__delete";
      remove.title = "Delete image";
      remove.setAttribute("aria-label", "Delete image");
      remove.textContent = "×";
      remove.addEventListener("click", async () => {
        if (!window.confirm("Delete this image from the gallery?")) return;
        try {
          await Ultron.api(`/api/image/gallery/${encodeURIComponent(image.id)}`, { method: "DELETE" });
          state.images = state.images.filter((other) => other.id !== image.id);
          if (state.current && state.current.id === image.id) {
            state.current = null;
            result.hidden = true;
            result.removeAttribute("src");
            meta.hidden = true;
            download.hidden = true;
            reuse.hidden = true;
            empty.hidden = false;
          }
          renderGallery();
        } catch (error) {
          Ultron.toast(error.message || "Could not delete the image.", "error");
        }
      });
      item.append(open, remove);
      gallery.appendChild(item);
    });
  };

  const loadGallery = async () => {
    try {
      const data = await Ultron.api("/api/image/gallery");
      state.images = data.images || [];
      renderGallery();
    } catch {
      galleryEmpty.textContent = "Could not load the gallery.";
    }
  };

  const parseSse = (raw) => {
    let name = "message";
    const lines = [];
    raw.split("\n").forEach((line) => {
      if (line.startsWith("event:")) name = line.slice(6).trim();
      else if (line.startsWith("data:")) lines.push(line.slice(5).replace(/^ /, ""));
    });
    if (!lines.length) return null;
    try { return { name, data: JSON.parse(lines.join("\n")) }; } catch { return null; }
  };

  const STAGES = { loading: "Loading model…", sampling: "Generating", decoding: "Decoding image", saving: "Saving…" };

  const handleEvent = (event) => {
    const data = event.data || {};
    if (event.name === "meta") {
      state.label = data.label;
      setStatus(`Loading ${data.label}…`, "");
    } else if (event.name === "device") {
      if (deviceBadge && data.label) deviceBadge.textContent = `${data.label} · stable-diffusion.cpp`;
      if (data.fallback) setStatus(`The GPU could not be used, retrying on the CPU… (${data.fallback})`, "");
      else setStatus(`Loading ${state.label || "the model"} on the ${data.gpu ? "GPU" : "CPU"}…`, "");
    } else if (event.name === "progress") {
      if ((data.stage === "sampling" || data.stage === "decoding") && data.total) {
        const pct = data.total ? Math.floor((data.step * 100) / data.total) : 0;
        setStatus(data.stage === "sampling" ? "Generating…" : "Decoding the image…", "");
        showPercent(pct, `${STAGES[data.stage]} · step ${data.step} of ${data.total}`);
      } else {
        if (data.stage === "decoding") setStatus("Decoding the image…", "");
        showIndeterminate(STAGES[data.stage] || "Working…");
      }
    } else if (event.name === "done") {
      return data.image;
    } else if (event.name === "error") {
      throw new Error(data.error || "Image generation failed.");
    }
    return null;
  };

  const run = async () => {
    const text = prompt.value.trim();
    if (!text) {
      setStatus("Describe the image you want first.", "error");
      prompt.focus();
      return;
    }
    const body = {
      prompt: text,
      negative_prompt: negative.value.trim(),
      model: modelSelect.value,
      width: Number(width.value),
      height: Number(height.value),
      steps: Number(steps.value),
      cfg_scale: Number(cfg.value),
      sampler: sampler.value,
      seed: seed.value === "" ? -1 : Number(seed.value),
      low_memory: lowmem.checked,
    };
    state.controller = new AbortController();
    setBusy(true);
    setStatus("Starting…", "");
    showIndeterminate("Loading model…");
    let image = null;
    let buffer = "";
    try {
      const response = await fetch("/api/image/generate", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
        body: JSON.stringify(body),
        signal: state.controller.signal,
      });
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(data.error || `Request failed (${response.status}).`);
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let boundary = buffer.indexOf("\n\n");
        while (boundary !== -1) {
          const event = parseSse(buffer.slice(0, boundary));
          buffer = buffer.slice(boundary + 2);
          if (event) image = handleEvent(event) || image;
          boundary = buffer.indexOf("\n\n");
        }
      }
      if (!image) throw new Error("Image generation ended before the image was ready.");
      state.images.unshift(image);
      renderGallery();
      show(image);
      setStatus(`Done in ${image.seconds} s.`, "success");
      showPercent(100, "Complete.");
      window.setTimeout(hideProgress, 1200);
    } catch (error) {
      setStatus(error.name === "AbortError" ? "Stopped." : (error.message || "Image generation failed."), "error");
      hideProgress();
    } finally {
      state.controller = null;
      setBusy(false);
      updateNegative();
    }
  };

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (!state.controller) run();
  });
  prompt.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      if (!state.controller) run();
    }
  });
  stopButton.addEventListener("click", async () => {
    stopButton.disabled = true;
    setStatus("Stopping…", "");
    try {
      await Ultron.api("/api/image/generate/cancel", { method: "POST", body: {} });
    } catch { /* already finished */ }
    if (state.controller) state.controller.abort();
    stopButton.disabled = false;
  });
  modelSelect.addEventListener("change", applyDefaults);
  cfg.addEventListener("input", updateNegative);
  $("image-reset").addEventListener("click", applyDefaults);
  reuse.addEventListener("click", () => {
    const image = state.current;
    if (!image) return;
    prompt.value = image.prompt;
    negative.value = image.negative_prompt || "";
    if (modelById(image.model) && modelById(image.model).installed) modelSelect.value = image.model;
    width.value = String(image.width);
    height.value = String(image.height);
    steps.value = String(image.steps);
    cfg.value = String(image.cfg_scale);
    sampler.value = image.sampler;
    seed.value = String(image.seed);
    $("image-advanced").open = true;
    updateNegative();
    if (window.UltronSelects && typeof window.UltronSelects.refresh === "function") {
      [modelSelect, width, height, sampler].forEach((el) => window.UltronSelects.refresh(el));
    }
    prompt.focus();
  });

  applyDefaults();
  setBusy(false);
  loadGallery();
})();
