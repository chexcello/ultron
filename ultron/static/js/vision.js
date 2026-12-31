/* Vision tab — upload an image and stream a local vision-model answer. */

(() => {
  const app = document.getElementById("vision-app");
  if (!app) return;

  const form = document.getElementById("vision-form");
  const input = document.getElementById("vision-image");
  const drop = document.getElementById("vision-drop");
  const preview = document.getElementById("vision-preview");
  const dropEmpty = document.getElementById("vision-drop-empty");
  const prompt = document.getElementById("vision-prompt");
  const runBtn = document.getElementById("vision-run");
  const stopBtn = document.getElementById("vision-stop");
  const clearBtn = document.getElementById("vision-clear");
  const status = document.getElementById("vision-status");
  const progress = document.getElementById("vision-progress");
  const progressBar = document.getElementById("vision-progress-bar");
  const progressLabel = document.getElementById("vision-progress-label");
  const answer = document.getElementById("vision-answer-body");
  const answerEmpty = document.getElementById("vision-answer-empty");
  const copyBtn = document.getElementById("vision-copy");

  let controller = null;
  let busy = false;
  let lastAnswer = "";

  const setStatus = (text, tone) => {
    status.textContent = text;
    status.className = "vision-status" + (tone ? ` is-${tone}` : "");
  };

  const showProgress = (label, mode) => {
    progress.hidden = false;
    progressLabel.textContent = label;
    progressBar.classList.toggle("is-indeterminate", mode !== "determinate");
    const fill = progressBar.querySelector("span");
    if (mode === "determinate") fill.style.width = "100%";
    else fill.style.width = "";
  };

  const hideProgress = () => {
    progress.hidden = true;
    progressBar.classList.remove("is-indeterminate");
    progressBar.querySelector("span").style.width = "";
  };

  const setBusy = (value) => {
    busy = value;
    runBtn.disabled = value;
    stopBtn.hidden = !value;
    input.disabled = value;
    prompt.disabled = value;
    clearBtn.disabled = value;
  };

  const renderAnswer = (text) => {
    lastAnswer = text || "";
    answerEmpty.hidden = Boolean(lastAnswer.trim());
    copyBtn.disabled = !lastAnswer.trim();
    if (!lastAnswer.trim()) {
      answer.replaceChildren();
      return;
    }
    if (window.UltronMarkdown) window.UltronMarkdown.render(answer, lastAnswer);
    else answer.textContent = lastAnswer;
  };

  const setPreview = (file) => {
    if (!file) {
      preview.hidden = true;
      preview.removeAttribute("src");
      dropEmpty.hidden = false;
      return;
    }
    const url = URL.createObjectURL(file);
    preview.src = url;
    preview.hidden = false;
    dropEmpty.hidden = true;
    preview.onload = () => URL.revokeObjectURL(url);
  };

  input.addEventListener("change", () => setPreview(input.files[0] || null));

  ["dragenter", "dragover"].forEach((name) => {
    drop.addEventListener(name, (event) => { event.preventDefault(); drop.classList.add("is-drag"); });
  });
  ["dragleave", "drop"].forEach((name) => {
    drop.addEventListener(name, (event) => { event.preventDefault(); drop.classList.remove("is-drag"); });
  });
  drop.addEventListener("drop", (event) => {
    const file = event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files[0];
    if (!file) return;
    const transfer = new DataTransfer();
    transfer.items.add(file);
    input.files = transfer.files;
    setPreview(file);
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
      setStatus("Choose an image first.", "error");
      input.focus();
      return;
    }
    const body = new FormData();
    body.append("image", file);
    body.append("prompt", prompt.value.trim() || "Describe this image clearly and accurately. If there is text, transcribe it.");

    setBusy(true);
    renderAnswer("");
    setStatus("Sending image to Ultron…", "");
    showProgress("Sending image to the local model…", "indeterminate");

    controller = new AbortController();
    let buffer = "";
    let text = "";
    let completed = false;
    try {
      const response = await fetch("/api/vision/ask", {
        method: "POST",
        body,
        headers: { Accept: "text/event-stream" },
        signal: controller.signal,
      });
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(data.error || `Request failed (${response.status}).`);
      }
      setStatus("Vision model is analyzing the image…", "");
      showProgress("Analyzing image… progress is model-dependent.", "indeterminate");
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
            if (event.name === "token") {
              text += event.data.token || "";
              renderAnswer(text);
              setStatus("Receiving answer…", "");
            } else if (event.name === "error") {
              throw new Error(event.data.error || "Vision request failed.");
            } else if (event.name === "done") {
              completed = true;
              text = event.data.answer || text;
              renderAnswer(text);
            }
          }
          boundary = buffer.indexOf("\n\n");
        }
      }
      if (!completed) throw new Error("The vision response ended before it was complete.");
      setStatus("Complete.", "success");
      showProgress("Complete.", "determinate");
      window.setTimeout(hideProgress, 1200);
    } catch (error) {
      if (error.name === "AbortError") {
        setStatus(text.trim() ? "Stopped. Partial answer kept." : "Stopped.", "error");
        showProgress("Stopped.", "determinate");
      } else {
        setStatus(error.message || "Vision request failed.", "error");
        showProgress("Failed.", "determinate");
        if (!text.trim()) renderAnswer("");
      }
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
    prompt.value = "";
    setPreview(null);
    renderAnswer("");
    hideProgress();
    setStatus("Ready.", "");
  });

  copyBtn.addEventListener("click", async () => {
    if (!lastAnswer.trim()) return;
    try {
      await navigator.clipboard.writeText(lastAnswer);
      Ultron.toast("Answer copied.", "success");
    } catch {
      Ultron.toast("Clipboard access is unavailable in this browser.", "error");
    }
  });

  renderAnswer("");
})();
