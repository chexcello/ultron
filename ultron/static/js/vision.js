/* Vision tab — show an image and hold a conversation about it with the
   main AI model (qwen3.5:2b by default). */

(() => {
  const app = document.getElementById("vision-app");
  if (!app) return;

  const $ = (id) => document.getElementById(id);
  const model = app.dataset.model || "AI model";
  const input = $("vision-image");
  const drop = $("vision-drop");
  const viewer = $("vision-viewer");
  const stage = $("vision-stage");
  const preview = $("vision-preview");
  const fileName = $("vision-file-name");
  const fileMeta = $("vision-file-meta");
  const zoomBtn = $("vision-zoom");
  const fullBtn = $("vision-full");
  const replaceBtn = $("vision-replace");
  const clearBtn = $("vision-clear");
  const quick = $("vision-quick");
  const thread = $("vision-thread");
  const empty = $("vision-empty");
  const form = $("vision-form");
  const prompt = $("vision-prompt");
  const thinkingBtn = $("vision-thinking");
  const runBtn = $("vision-run");
  const stopBtn = $("vision-stop");
  const status = $("vision-status");
  const saveBtn = $("vision-save");
  const newBtn = $("vision-new");
  const lightbox = $("vision-lightbox");
  const lightboxImg = $("vision-lightbox-img");

  const MAX_BYTES = 12 * 1024 * 1024;
  const MAX_SIDE = Number(app.dataset.maxImageSide) || 1568;
  const SENDABLE = new Set(["image/png", "image/jpeg", "image/webp"]);
  const DEFAULT_PROMPT = "Describe this image clearly and accurately. If there is text, transcribe it.";

  const state = {
    original: null,
    upload: null,
    url: null,
    turns: [],
    busy: false,
    controller: null,
    timer: 0,
    modelWarmup: null,
    modelWarmupPending: false,
    modelWarmupError: "",
    savedDocId: null,
  };

  let thinkingEnabled = false;
  thinkingBtn?.addEventListener("click", () => {
    if (state.busy) return;
    thinkingEnabled = !thinkingEnabled;
    thinkingBtn.setAttribute("aria-pressed", thinkingEnabled ? "true" : "false");
  });

  const formatBytes = (bytes) => bytes >= 1024 * 1024
    ? `${(bytes / (1024 * 1024)).toFixed(1)} MB`
    : `${Math.max(1, Math.round(bytes / 1024))} KB`;

  const setStatus = (text, tone) => {
    status.textContent = text;
    status.className = "vision-status" + (tone ? ` is-${tone}` : "");
  };

  const updateButtons = () => {
    const hasImage = Boolean(state.upload);
    const hasTurns = state.turns.some((turn) => turn.role === "assistant" && turn.content);
    runBtn.disabled = state.busy || !hasImage;
    runBtn.hidden = state.busy;
    stopBtn.hidden = !state.busy;
    if (thinkingBtn) thinkingBtn.disabled = state.busy;
    input.disabled = state.busy;
    clearBtn.disabled = state.busy;
    replaceBtn.classList.toggle("is-disabled", state.busy);
    quick.querySelectorAll("button").forEach((b) => { b.disabled = state.busy || !hasImage; });
    newBtn.disabled = state.busy || !state.turns.length;
    saveBtn.disabled = state.busy || !hasTurns;
    empty.hidden = state.turns.length > 0;
    thread.querySelectorAll("[data-regenerate]").forEach((b) => { b.disabled = state.busy; });
  };

  /* ---------- image handling ---------- */

  const loadImage = (url) => new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error("This image could not be opened. Try PNG, JPG, or WebP."));
    img.src = url;
  });

  const warmVisionModel = () => {
    if (state.modelWarmupPending) return state.modelWarmup;
    state.modelWarmupError = "";
    state.modelWarmupPending = true;
    state.modelWarmup = Ultron.api("/api/vision/warm", { method: "POST", body: {} })
      .then(() => true)
      .catch((error) => {
        state.modelWarmupError = error.message;
        return false;
      })
      .finally(() => { state.modelWarmupPending = false; });
    return state.modelWarmup;
  };

  // Re-encode images the model cannot take as they are: unsupported formats,
  // files over 12 MB, or very large dimensions that only slow a local model down.
  const prepareUpload = async (file, img) => {
    const width = img.naturalWidth;
    const height = img.naturalHeight;
    const longest = Math.max(width, height);
    if (SENDABLE.has(file.type) && file.size <= MAX_BYTES && longest <= MAX_SIDE) {
      return { blob: file, width, height, resized: false };
    }
    const scale = Math.min(1, MAX_SIDE / longest);
    const w = Math.max(1, Math.round(width * scale));
    const h = Math.max(1, Math.round(height * scale));
    const canvas = document.createElement("canvas");
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, w, h);
    ctx.drawImage(img, 0, 0, w, h);
    const outputType = longest > MAX_SIDE && SENDABLE.has(file.type) ? file.type : "image/jpeg";
    const quality = outputType === "image/jpeg" ? 0.9 : undefined;
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, outputType, quality));
    if (!blob) throw new Error("This image could not be prepared for the model.");
    return { blob, width: w, height: h, resized: true };
  };

  const setImage = async (file) => {
    if (!file) return;
    if (file.type && !file.type.startsWith("image/")) {
      setStatus("That file isn't an image.", "error");
      return;
    }
    const warmup = warmVisionModel();
    const url = URL.createObjectURL(file);
    let img;
    let prepared;
    try {
      img = await loadImage(url);
      prepared = await prepareUpload(file, img);
    } catch (error) {
      URL.revokeObjectURL(url);
      setStatus(error.message, "error");
      return;
    }
    if (state.url) URL.revokeObjectURL(state.url);
    const hadTurns = state.turns.length > 0;
    state.url = url;
    state.original = file;
    state.upload = prepared;
    preview.src = url;
    lightboxImg.src = url;
    fileName.textContent = file.name || "Pasted image";
    const parts = [`${img.naturalWidth}×${img.naturalHeight}`, formatBytes(file.size)];
    if (prepared.resized) parts.push(`sent as ${prepared.width}×${prepared.height}`);
    fileMeta.textContent = parts.join(" · ");
    setZoom(false);
    viewer.hidden = false;
    drop.hidden = true;
    resetThread();
    setStatus("Preparing the AI model while you compose your question…", "");
    warmup.then((ready) => {
      if (state.upload !== prepared || state.busy) return;
      setStatus(ready
        ? (hadTurns ? "New image. Conversation cleared." : "Ready. Choose a quick action or ask a question.")
        : `Model pre-load failed; it will load on demand: ${state.modelWarmupError}`,
      ready ? "" : "error");
    });
    updateButtons();
    prompt.focus();
  };

  const clearImage = () => {
    if (state.busy) return;
    if (state.url) URL.revokeObjectURL(state.url);
    state.url = null;
    state.original = null;
    state.upload = null;
    input.value = "";
    preview.removeAttribute("src");
    viewer.hidden = true;
    drop.hidden = false;
    resetThread();
    setStatus("Ready.", "");
    updateButtons();
  };

  input.addEventListener("change", () => {
    if (input.files[0]) setImage(input.files[0]);
    input.value = "";
  });
  clearBtn.addEventListener("click", clearImage);

  ["dragenter", "dragover"].forEach((name) => {
    app.addEventListener(name, (event) => {
      if (!event.dataTransfer || !Array.from(event.dataTransfer.types || []).includes("Files")) return;
      event.preventDefault();
      if (!state.busy) { drop.classList.add("is-drag"); viewer.classList.add("is-drag"); }
    });
  });
  ["dragleave", "drop"].forEach((name) => {
    app.addEventListener(name, (event) => {
      event.preventDefault();
      drop.classList.remove("is-drag");
      viewer.classList.remove("is-drag");
    });
  });
  app.addEventListener("drop", (event) => {
    if (state.busy) return;
    const file = event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files[0];
    if (file) setImage(file);
  });
  document.addEventListener("paste", (event) => {
    if (state.busy || !event.clipboardData) return;
    const item = Array.from(event.clipboardData.items || []).find((i) => i.kind === "file" && i.type.startsWith("image/"));
    if (!item) return;
    event.preventDefault();
    const blob = item.getAsFile();
    const ext = (blob.type.split("/")[1] || "png").replace("jpeg", "jpg");
    setImage(new File([blob], `pasted-image.${ext}`, { type: blob.type }));
  });

  const setZoom = (on) => {
    stage.classList.toggle("is-actual", on);
    zoomBtn.setAttribute("aria-pressed", String(on));
    zoomBtn.title = on ? "Fit to panel" : "Actual size";
  };
  zoomBtn.addEventListener("click", () => setZoom(!stage.classList.contains("is-actual")));
  preview.addEventListener("dblclick", () => setZoom(!stage.classList.contains("is-actual")));

  const openLightbox = () => {
    if (!state.url) return;
    lightbox.hidden = false;
    document.body.classList.add("has-lightbox");
    $("vision-lightbox-close").focus();
  };
  const closeLightbox = () => {
    lightbox.hidden = true;
    document.body.classList.remove("has-lightbox");
    fullBtn.focus();
  };
  fullBtn.addEventListener("click", openLightbox);
  $("vision-lightbox-close").addEventListener("click", closeLightbox);
  lightbox.addEventListener("click", (event) => { if (event.target === lightbox) closeLightbox(); });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !lightbox.hidden) closeLightbox();
  });

  /* ---------- conversation ---------- */

  const scrollThread = () => { thread.scrollTop = thread.scrollHeight; };

  const resetThread = () => {
    if (state.controller) state.controller.abort();
    state.turns = [];
    state.savedDocId = null;
    saveBtn.lastChild.textContent = " Save";
    thread.querySelectorAll(".vision-msg").forEach((el) => el.remove());
    updateButtons();
  };

  const addUserMessage = (text, label) => {
    const el = document.createElement("div");
    el.className = "vision-msg vision-msg--user";
    const body = document.createElement("div");
    body.className = "vision-msg__bubble";
    if (label) {
      const tag = document.createElement("b");
      tag.className = "vision-msg__tag";
      tag.textContent = label;
      const detail = document.createElement("span");
      detail.className = "vision-msg__prompt";
      detail.textContent = text;
      body.append(tag, detail);
    } else {
      body.textContent = text;
    }
    el.appendChild(body);
    thread.appendChild(el);
    return el;
  };

  const addAssistantMessage = () => {
    const el = document.createElement("div");
    el.className = "vision-msg vision-msg--assistant is-waiting";
    el.innerHTML = `
      <div class="vision-msg__head"><span class="vision-msg__model"></span><span class="vision-msg__time"></span></div>
      <div class="msg__thinking" hidden>
        <div class="msg__thinking-label">Thinking</div>
        <div class="msg__thinking-content"></div>
      </div>
      <div class="vision-msg__body msg__body"><span class="vision-typing"><i></i><i></i><i></i></span> <span class="vision-msg__wait">Loading the AI model…</span></div>
      <div class="vision-msg__actions" hidden>
        <button class="btn btn--small" type="button" data-copy>Copy</button>
        <button class="btn btn--small" type="button" data-regenerate>Regenerate</button>
      </div>`;
    el.querySelector(".vision-msg__model").textContent = model;
    thread.appendChild(el);
    return el;
  };

  const renderMarkdown = (container, text) => {
    if (window.UltronMarkdown) window.UltronMarkdown.render(container, text);
    else container.textContent = text;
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

  const ask = async (text, label) => {
    if (state.busy) return;
    if (!state.upload) {
      setStatus("Choose an image first.", "error");
      return;
    }
    const question = (text || "").trim() || DEFAULT_PROMPT;
    const history = state.turns
      .filter((turn) => turn.content && !turn.failed)
      .map((turn) => ({ role: turn.role, content: turn.content }));

    const userTurn = { role: "user", content: question, label: label || null };
    userTurn.el = addUserMessage(question, label);
    const assistantTurn = { role: "assistant", content: "", el: addAssistantMessage(), failed: false };
    state.turns.push(userTurn, assistantTurn);

    const body = new FormData();
    const uploadType = state.upload.blob.type || "image/jpeg";
    const uploadExtension = uploadType === "image/png" ? "png" : uploadType === "image/webp" ? "webp" : "jpg";
    body.append("image", state.upload.blob, state.upload.resized ? `image.${uploadExtension}` : (state.original.name || "image.png"));
    body.append("prompt", question);
    body.append("thinking", thinkingEnabled ? "1" : "0");
    if (history.length) body.append("history", JSON.stringify(history));

    state.busy = true;
    state.controller = new AbortController();
    updateButtons();
    scrollThread();
    setStatus("Waiting for the AI model…", "");

    const started = performance.now();
    const msgEl = assistantTurn.el;
    const thinkingWrap = msgEl.querySelector(".msg__thinking");
    const thinkingEl = msgEl.querySelector(".msg__thinking-content");
    const bodyEl = msgEl.querySelector(".vision-msg__body");
    const timeEl = msgEl.querySelector(".vision-msg__time");
    const waitEl = msgEl.querySelector(".vision-msg__wait");
    let firstToken = false;
    state.timer = window.setInterval(() => {
      const secs = Math.round((performance.now() - started) / 1000);
      timeEl.textContent = `${secs}s`;
      if (!firstToken && waitEl) {
        waitEl.textContent = secs < 4 ? "Loading the AI model…" : `Looking at the image… ${secs}s`;
      }
    }, 500);

    let answer = "";
    let completed = false;
    let pending = false;
    let pendingText = "";
    let streamText = null;
    let paintFrame = 0;
    const flushStreamText = () => {
      if (!pendingText) return;
      if (!streamText) {
        bodyEl.replaceChildren();
        streamText = document.createTextNode("");
        bodyEl.appendChild(streamText);
      }
      streamText.appendData(pendingText);
      pendingText = "";
    };
    const paint = () => {
      pending = false;
      paintFrame = 0;
      flushStreamText();
      const nearBottom = thread.scrollHeight - thread.scrollTop - thread.clientHeight < 120;
      if (nearBottom) scrollThread();
    };

    try {
      if (state.modelWarmup) {
        const ready = await state.modelWarmup;
        if (state.controller.signal.aborted) throw new DOMException("Stopped.", "AbortError");
        if (!ready) setStatus(`Model pre-load failed; trying on demand: ${state.modelWarmupError}`, "error");
      }
      const response = await fetch("/api/vision/ask", {
        method: "POST",
        body,
        headers: { Accept: "text/event-stream" },
        signal: state.controller.signal,
      });
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(data.error || `Request failed (${response.status}).`);
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let boundary = buffer.indexOf("\n\n");
        while (boundary !== -1) {
          const event = parseSse(buffer.slice(0, boundary));
          buffer = buffer.slice(boundary + 2);
          if (event && event.name === "thinking") {
            if (event.data.text) {
              if (thinkingWrap) thinkingWrap.hidden = false;
              if (thinkingEl) thinkingEl.textContent += event.data.text;
              setStatus("Thinking…", "");
              const nearBottom = thread.scrollHeight - thread.scrollTop - thread.clientHeight < 120;
              if (nearBottom) scrollThread();
            }
          } else if (event && event.name === "token") {
            if (!firstToken) {
              firstToken = true;
              msgEl.classList.remove("is-waiting");
              setStatus("Answering…", "");
            }
            const token = event.data.token || "";
            answer += token;
            pendingText += token;
            if (!pending) {
              pending = true;
              paintFrame = requestAnimationFrame(paint);
            }
          } else if (event && event.name === "error") {
            throw new Error(event.data.error || "The AI model could not answer.");
          } else if (event && event.name === "done") {
            answer = event.data.answer || answer;
            completed = true;
          }
          boundary = buffer.indexOf("\n\n");
        }
      }
      if (!completed) throw new Error("The answer ended before it was complete.");
      if (paintFrame) cancelAnimationFrame(paintFrame);
      pending = false;
      flushStreamText();
      assistantTurn.content = answer.trim();
      renderMarkdown(bodyEl, assistantTurn.content);
      const secs = ((performance.now() - started) / 1000).toFixed(1);
      timeEl.textContent = `${secs}s`;
      setStatus(`Answered in ${secs}s.`, "success");
    } catch (error) {
      const stopped = error.name === "AbortError";
      msgEl.classList.remove("is-waiting");
      if (answer.trim()) {
        assistantTurn.content = answer.trim();
        renderMarkdown(bodyEl, assistantTurn.content);
        const note = document.createElement("p");
        note.className = "vision-msg__note";
        note.textContent = stopped ? "Stopped early." : error.message;
        bodyEl.appendChild(note);
      } else {
        assistantTurn.failed = true;
        msgEl.classList.add("is-error");
        bodyEl.textContent = stopped ? "Stopped before the model answered." : (error.message || "The AI model could not answer.");
      }
      setStatus(stopped ? "Stopped." : "The AI model could not answer.", "error");
    } finally {
      window.clearInterval(state.timer);
      state.controller = null;
      state.busy = false;
      if (msgEl.isConnected) {
        const actions = msgEl.querySelector(".vision-msg__actions");
        actions.hidden = false;
        actions.querySelector("[data-copy]").hidden = !assistantTurn.content;
      }
      updateButtons();
      scrollThread();
    }
  };

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const text = prompt.value;
    if (state.busy || !state.upload) return;
    prompt.value = "";
    autosize();
    ask(text);
  });
  prompt.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      form.requestSubmit();
    }
  });
  const autosize = () => {
    prompt.style.height = "auto";
    prompt.style.height = `${Math.min(prompt.scrollHeight, 180)}px`;
  };
  prompt.addEventListener("input", autosize);

  quick.addEventListener("click", (event) => {
    const chip = event.target.closest("[data-prompt]");
    if (!chip || chip.disabled) return;
    ask(chip.dataset.prompt, chip.querySelector("b").textContent);
  });

  stopBtn.addEventListener("click", () => { if (state.controller) state.controller.abort(); });

  thread.addEventListener("click", async (event) => {
    const msgEl = event.target.closest(".vision-msg--assistant");
    if (!msgEl) return;
    const index = state.turns.findIndex((turn) => turn.el === msgEl);
    const turn = state.turns[index];
    if (!turn) return;
    if (event.target.closest("[data-copy]")) {
      try {
        await navigator.clipboard.writeText(turn.content);
        Ultron.toast("Answer copied.", "success");
      } catch {
        Ultron.toast("Clipboard access is unavailable in this browser.", "error");
      }
    } else if (event.target.closest("[data-regenerate]") && !state.busy) {
      // Drop this answer and everything after it, then ask the same question again.
      const userTurn = state.turns[index - 1];
      state.turns.splice(index - 1).forEach((t) => t.el && t.el.remove());
      ask(userTurn.content, userTurn.label);
    }
  });

  newBtn.addEventListener("click", () => {
    if (state.busy) return;
    resetThread();
    setStatus("New conversation about the same image.", "");
    prompt.focus();
  });

  saveBtn.addEventListener("click", async () => {
    if (state.savedDocId) {
      window.location.href = `/document-editor?doc=${state.savedDocId}`;
      return;
    }
    const name = state.original ? state.original.name : "image";
    const title = `Vision — ${name}`.slice(0, 200);
    const parts = [`# ${title}`, "", `*Model: ${model}*`, ""];
    state.turns.forEach((turn) => {
      if (!turn.content) return;
      if (turn.role === "user") parts.push(`**You${turn.label ? ` · ${turn.label}` : ""}:** ${turn.content}`, "");
      else parts.push(turn.content, "", "---", "");
    });
    saveBtn.disabled = true;
    try {
      const result = await Ultron.api("/api/documents", {
        method: "POST",
        body: { title, content: parts.join("\n").replace(/\n---\n\n$/, "\n"), format: "markdown" },
      });
      state.savedDocId = result.document.id;
      saveBtn.lastChild.textContent = " Open doc";
      Ultron.toast("Conversation saved to Documents.", "success");
    } catch (error) {
      Ultron.toast(error.message || "Could not save the conversation.", "error");
    } finally {
      updateButtons();
    }
  });

  updateButtons();
})();
