/* Audio tab — upload a recording and stream a local faster-whisper transcript. */

(() => {
  const app = document.getElementById("audio-app");
  if (!app) return;

  const form = document.getElementById("audio-form");
  const input = document.getElementById("audio-file");
  const drop = document.getElementById("audio-drop");
  const dropEmpty = document.getElementById("audio-drop-empty");
  const fileInfo = document.getElementById("audio-file-info");
  const fileName = document.getElementById("audio-file-name");
  const fileSize = document.getElementById("audio-file-size");
  const modelSelect = document.getElementById("audio-model");
  const runBtn = document.getElementById("audio-run");
  const stopBtn = document.getElementById("audio-stop");
  const clearBtn = document.getElementById("audio-clear");
  const status = document.getElementById("audio-status");
  const progress = document.getElementById("audio-progress");
  const progressBar = document.getElementById("audio-progress-bar");
  const progressLabel = document.getElementById("audio-progress-label");
  const output = document.getElementById("audio-text");
  const outputEmpty = document.getElementById("audio-text-empty");
  const meta = document.getElementById("audio-meta");
  const copyBtn = document.getElementById("audio-copy");

  const hasModels = !modelSelect.disabled;
  let controller = null;
  let busy = false;
  let transcript = "";

  const setStatus = (text, tone) => {
    status.textContent = text;
    status.className = "vision-status" + (tone ? ` is-${tone}` : "");
  };

  const fill = progressBar.querySelector("span");
  const showIndeterminate = (label) => {
    progress.hidden = false;
    progressLabel.textContent = label;
    progressBar.classList.add("is-indeterminate");
    fill.style.width = "";
  };
  const showPercent = (pct, label) => {
    progress.hidden = false;
    progressLabel.textContent = label;
    progressBar.classList.remove("is-indeterminate");
    fill.style.width = `${pct}%`;
  };
  const hideProgress = () => {
    progress.hidden = true;
    progressBar.classList.remove("is-indeterminate");
    fill.style.width = "";
  };

  const setBusy = (value) => {
    busy = value;
    runBtn.disabled = value || !hasModels;
    stopBtn.hidden = !value;
    input.disabled = value;
    modelSelect.disabled = value || !hasModels;
    clearBtn.disabled = value;
  };

  const renderText = (text) => {
    transcript = text || "";
    const has = Boolean(transcript.trim());
    outputEmpty.hidden = has;
    copyBtn.disabled = !has;
    output.textContent = transcript;
  };

  const formatBytes = (bytes) => bytes >= 1024 * 1024
    ? `${(bytes / (1024 * 1024)).toFixed(1)} MB`
    : `${Math.max(1, Math.round(bytes / 1024))} KB`;

  const clock = (seconds) => {
    const total = Math.max(0, Math.floor(seconds || 0));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = String(total % 60).padStart(2, "0");
    return h ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
  };

  const setFile = (file) => {
    if (!file) {
      fileInfo.hidden = true;
      dropEmpty.hidden = false;
      return;
    }
    fileName.textContent = file.name;
    fileSize.textContent = formatBytes(file.size);
    fileInfo.hidden = false;
    dropEmpty.hidden = true;
  };

  input.addEventListener("change", () => setFile(input.files[0] || null));

  ["dragenter", "dragover"].forEach((name) => {
    drop.addEventListener(name, (event) => { event.preventDefault(); drop.classList.add("is-drag"); });
  });
  ["dragleave", "drop"].forEach((name) => {
    drop.addEventListener(name, (event) => { event.preventDefault(); drop.classList.remove("is-drag"); });
  });
  drop.addEventListener("drop", (event) => {
    if (busy) return;
    const file = event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files[0];
    if (!file) return;
    const transfer = new DataTransfer();
    transfer.items.add(file);
    input.files = transfer.files;
    setFile(file);
  });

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

  const run = async () => {
    const file = input.files[0];
    if (!file) {
      setStatus("Choose an audio file first.", "error");
      input.focus();
      return;
    }
    const body = new FormData();
    body.append("audio", file);
    body.append("model", modelSelect.value);

    setBusy(true);
    renderText("");
    meta.hidden = true;
    setStatus("Uploading recording…", "");
    showIndeterminate("Uploading to Ultron…");

    controller = new AbortController();
    const segments = [];
    let duration = null;
    let buffer = "";
    let completed = false;
    try {
      const response = await fetch("/api/audio/transcribe", {
        method: "POST",
        body,
        headers: { Accept: "text/event-stream" },
        signal: controller.signal,
      });
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(data.error || `Request failed (${response.status}).`);
      }
      setStatus("Loading audio model and decoding the recording…", "");
      showIndeterminate("Loading model…");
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
          if (event) {
            if (event.name === "info") {
              duration = event.data.duration || null;
              const parts = [];
              if (event.data.language) parts.push(`Language: ${event.data.language}`);
              if (duration) parts.push(`Length: ${clock(duration)}`);
              meta.textContent = parts.join(" · ");
              meta.hidden = !parts.length;
              setStatus("Transcribing…", "");
              showIndeterminate("Listening…");
            } else if (event.name === "segment") {
              segments.push(event.data.text);
              renderText(segments.join("\n"));
              if (duration) {
                // Position of the last recognized segment in the recording.
                const pct = Math.min(100, Math.floor((event.data.end * 100) / duration));
                showPercent(pct, `${clock(event.data.end)} of ${clock(duration)}`);
              }
            } else if (event.name === "error") {
              throw new Error(event.data.error || "Transcription failed.");
            } else if (event.name === "done") {
              completed = true;
              renderText(event.data.text || segments.join("\n"));
            }
          }
          boundary = buffer.indexOf("\n\n");
        }
      }
      if (!completed) throw new Error("The transcription ended before it was complete.");
      setStatus("Complete.", "success");
      showPercent(100, "Complete.");
      window.setTimeout(hideProgress, 1200);
    } catch (error) {
      if (error.name === "AbortError") {
        setStatus(transcript.trim() ? "Stopped. Partial transcript kept." : "Stopped.", "error");
      } else {
        setStatus(error.message || "Transcription failed.", "error");
      }
      hideProgress();
    } finally {
      controller = null;
      setBusy(false);
    }
  };

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (!busy) run();
  });

  stopBtn.addEventListener("click", () => {
    if (controller) controller.abort();
  });

  clearBtn.addEventListener("click", () => {
    if (busy) return;
    input.value = "";
    setFile(null);
    renderText("");
    meta.hidden = true;
    hideProgress();
    setStatus("Ready.", "");
  });

  copyBtn.addEventListener("click", async () => {
    if (!transcript.trim()) return;
    try {
      await navigator.clipboard.writeText(transcript);
      Ultron.toast("Transcript copied.", "success");
    } catch {
      Ultron.toast("Clipboard access is unavailable in this browser.", "error");
    }
  });

  renderText("");
})();
