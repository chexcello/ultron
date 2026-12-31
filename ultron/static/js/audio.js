/* Audio tab — play a recording, stream a local whisper.cpp transcript,
   and jump through it by timestamp. */

(() => {
  const app = document.getElementById("audio-app");
  if (!app) return;

  const $ = (id) => document.getElementById(id);
  const form = $("audio-form");
  const input = $("audio-file");
  const drop = $("audio-drop");
  const player = $("audio-player");
  const audio = $("audio-element");
  const fileName = $("audio-file-name");
  const fileMeta = $("audio-file-meta");
  const wave = $("audio-wave");
  const canvas = $("audio-canvas");
  const waveHover = $("audio-wave-hover");
  const waveNote = $("audio-wave-note");
  const playBtn = $("audio-play");
  const backBtn = $("audio-back");
  const fwdBtn = $("audio-fwd");
  const speedBtn = $("audio-speed");
  const muteBtn = $("audio-mute");
  const volume = $("audio-volume");
  const currentLabel = $("audio-current");
  const durationLabel = $("audio-duration");
  const modelSelect = $("audio-model");
  const runBtn = $("audio-run");
  const stopBtn = $("audio-stop");
  const clearBtn = $("audio-clear");
  const status = $("audio-status");
  const progress = $("audio-progress");
  const progressBar = $("audio-progress-bar");
  const progressLabel = $("audio-progress-label");
  const scrollBox = $("audio-scroll");
  const list = $("audio-segments");
  const empty = $("audio-text-empty");
  const meta = $("audio-meta");
  const toolbar = $("audio-toolbar");
  const search = $("audio-search");
  const searchCount = $("audio-search-count");
  const followBtn = $("audio-follow");
  const stampsBtn = $("audio-stamps");
  const copyBtn = $("audio-copy");
  const saveBtn = $("audio-save");

  const hasModels = !modelSelect.disabled;
  const SPEEDS = [1, 1.25, 1.5, 2, 0.75];
  const WAVE_BUCKETS = 1600;
  const WAVE_MAX_SECONDS = 60 * 60;
  const WAVE_MAX_BYTES = 300 * 1024 * 1024;

  const state = {
    file: null,
    url: null,
    playable: false,
    duration: 0,
    peaks: null,
    segments: [],
    covered: 0,
    language: null,
    model: null,
    active: -1,
    follow: true,
    stamps: true,
    matches: [],
    matchIndex: -1,
    savedDocId: null,
    busy: false,
    controller: null,
    loadToken: 0,
    enginePct: 0,
  };

  /* ---------- formatting ---------- */

  const clock = (seconds) => {
    const total = Math.max(0, Math.floor(seconds || 0));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = String(total % 60).padStart(2, "0");
    return h ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
  };
  const subtitleTime = (seconds, separator) => {
    const ms = Math.max(0, Math.round((seconds || 0) * 1000));
    const h = String(Math.floor(ms / 3600000)).padStart(2, "0");
    const m = String(Math.floor((ms % 3600000) / 60000)).padStart(2, "0");
    const s = String(Math.floor((ms % 60000) / 1000)).padStart(2, "0");
    return `${h}:${m}:${s}${separator}${String(ms % 1000).padStart(3, "0")}`;
  };
  const formatBytes = (bytes) => bytes >= 1024 * 1024
    ? `${(bytes / (1024 * 1024)).toFixed(1)} MB`
    : `${Math.max(1, Math.round(bytes / 1024))} KB`;
  const baseName = () => (state.file ? state.file.name.replace(/\.[^.]+$/, "") : "transcript") || "transcript";

  /* ---------- status and progress ---------- */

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
    state.busy = value;
    runBtn.disabled = value || !hasModels;
    stopBtn.hidden = !value;
    input.disabled = value;
    modelSelect.disabled = value || !hasModels;
    clearBtn.disabled = value;
    $("audio-replace").classList.toggle("is-disabled", value);
    updateTools();
  };

  /* ---------- waveform ---------- */

  const computePeaks = (buffer) => {
    const data = buffer.getChannelData(0);
    const size = Math.max(1, Math.floor(data.length / WAVE_BUCKETS));
    const peaks = new Float32Array(WAVE_BUCKETS);
    let max = 0;
    for (let b = 0; b < WAVE_BUCKETS; b += 1) {
      const start = b * size;
      const end = Math.min(data.length, start + size);
      let peak = 0;
      for (let i = start; i < end; i += 4) {
        const v = Math.abs(data[i]);
        if (v > peak) peak = v;
      }
      peaks[b] = peak;
      if (peak > max) max = peak;
    }
    if (max > 0) for (let b = 0; b < WAVE_BUCKETS; b += 1) peaks[b] = Math.sqrt(peaks[b] / max);
    return peaks;
  };

  const loadWaveform = async (file, token) => {
    waveNote.hidden = false;
    waveNote.textContent = "Reading waveform…";
    if (file.size > WAVE_MAX_BYTES || (state.duration && state.duration > WAVE_MAX_SECONDS)) {
      waveNote.textContent = "Waveform skipped for long recordings. Seeking still works.";
      return;
    }
    const Offline = window.OfflineAudioContext || window.webkitOfflineAudioContext;
    if (!Offline) {
      waveNote.textContent = "";
      waveNote.hidden = true;
      return;
    }
    try {
      const bytes = await file.arrayBuffer();
      if (token !== state.loadToken) return;
      // A low sample rate keeps memory small even for long recordings.
      const context = new Offline(1, 8000, 8000);
      const decoded = await context.decodeAudioData(bytes);
      if (token !== state.loadToken) return;
      state.peaks = computePeaks(decoded);
      if (!state.duration) state.duration = decoded.duration;
      waveNote.hidden = true;
      draw();
    } catch {
      if (token !== state.loadToken) return;
      waveNote.textContent = "Waveform unavailable for this format. Seeking still works.";
    }
  };

  const css = getComputedStyle(document.documentElement);
  const color = (name, fallback) => (css.getPropertyValue(name) || "").trim() || fallback;
  const COLORS = {
    played: color("--accent", "#22d3ee"),
    covered: "rgba(150, 190, 196, 0.55)",
    pending: "rgba(120, 130, 150, 0.28)",
    active: "rgba(34, 211, 238, 0.10)",
    head: color("--accent-bright", "#67e8f9"),
  };

  const draw = () => {
    const rect = wave.getBoundingClientRect();
    if (!rect.width) return;
    const dpr = window.devicePixelRatio || 1;
    const width = Math.round(rect.width);
    const height = Math.round(rect.height);
    if (canvas.width !== width * dpr || canvas.height !== height * dpr) {
      canvas.width = width * dpr;
      canvas.height = height * dpr;
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);
    const duration = state.duration || 0;
    const now = audio.currentTime || 0;
    const x = (t) => (duration ? (t / duration) * width : 0);

    const seg = state.segments[state.active];
    if (seg && duration) {
      ctx.fillStyle = COLORS.active;
      ctx.fillRect(x(seg.start), 0, Math.max(2, x(seg.end) - x(seg.start)), height);
    }

    const bar = 2;
    const gap = 1;
    const count = Math.floor(width / (bar + gap));
    const mid = height / 2;
    for (let i = 0; i < count; i += 1) {
      const left = i * (bar + gap);
      const t = duration ? ((left + bar / 2) / width) * duration : 0;
      let amp = 0.08;
      if (state.peaks) {
        const from = Math.floor((i / count) * state.peaks.length);
        const to = Math.max(from + 1, Math.floor(((i + 1) / count) * state.peaks.length));
        for (let p = from; p < to; p += 1) if (state.peaks[p] > amp) amp = state.peaks[p];
      }
      const h = Math.max(2, amp * (height - 8));
      if (duration && t <= now) ctx.fillStyle = COLORS.played;
      else if (state.covered && t <= state.covered) ctx.fillStyle = COLORS.covered;
      else ctx.fillStyle = COLORS.pending;
      ctx.fillRect(left, mid - h / 2, bar, h);
    }

    if (duration) {
      ctx.fillStyle = COLORS.head;
      ctx.fillRect(Math.min(width - 1, x(now)), 0, 1, height);
    }
  };

  if (window.ResizeObserver) new ResizeObserver(() => draw()).observe(wave);

  /* ---------- playback ---------- */

  const timeAt = (clientX) => {
    const rect = wave.getBoundingClientRect();
    const ratio = Math.min(1, Math.max(0, (clientX - rect.left) / rect.width));
    return ratio * (state.duration || 0);
  };

  const seek = (seconds, play = false) => {
    if (!state.playable || !state.duration) return;
    audio.currentTime = Math.min(Math.max(0, seconds), state.duration);
    syncTime();
    if (play) audio.play().catch(() => {});
  };

  const syncTime = () => {
    const now = audio.currentTime || 0;
    currentLabel.textContent = clock(now);
    wave.setAttribute("aria-valuenow", String(Math.floor(now)));
    wave.setAttribute("aria-valuetext", clock(now));
    setActive(findSegment(now));
    draw();
  };

  let frame = 0;
  const loop = () => {
    syncTime();
    frame = audio.paused ? 0 : requestAnimationFrame(loop);
  };

  const setPlaying = (playing) => {
    playBtn.querySelector(".audio-play__play").hidden = playing;
    playBtn.querySelector(".audio-play__pause").hidden = !playing;
    playBtn.setAttribute("aria-label", playing ? "Pause" : "Play");
    playBtn.title = playing ? "Pause (Space)" : "Play (Space)";
  };

  const togglePlay = () => {
    if (!state.playable) return;
    if (audio.paused) audio.play().catch(() => {});
    else audio.pause();
  };

  audio.addEventListener("play", () => {
    setPlaying(true);
    if (!frame) frame = requestAnimationFrame(loop);
  });
  audio.addEventListener("pause", () => { setPlaying(false); syncTime(); });
  audio.addEventListener("ended", () => { setPlaying(false); syncTime(); });
  audio.addEventListener("seeked", syncTime);
  audio.addEventListener("loadedmetadata", () => {
    if (Number.isFinite(audio.duration) && audio.duration > 0) {
      state.duration = audio.duration;
      state.playable = true;
      durationLabel.textContent = clock(state.duration);
      wave.setAttribute("aria-valuemax", String(Math.floor(state.duration)));
      updateFileMeta();
      setControlsEnabled(true);
      draw();
    }
  });
  audio.addEventListener("error", () => {
    if (!state.file) return;
    state.playable = false;
    setControlsEnabled(false);
    waveNote.hidden = false;
    waveNote.textContent = "This browser can't play this format. You can still transcribe it.";
  });

  const setControlsEnabled = (enabled) => {
    [playBtn, backBtn, fwdBtn, speedBtn, muteBtn, volume].forEach((el) => { el.disabled = !enabled; });
    wave.classList.toggle("is-disabled", !enabled);
  };

  playBtn.addEventListener("click", togglePlay);
  backBtn.addEventListener("click", () => seek(audio.currentTime - 5));
  fwdBtn.addEventListener("click", () => seek(audio.currentTime + 5));
  speedBtn.addEventListener("click", () => {
    const next = SPEEDS[(SPEEDS.indexOf(audio.playbackRate) + 1) % SPEEDS.length] || 1;
    audio.playbackRate = next;
    speedBtn.textContent = `${next}×`;
  });
  muteBtn.addEventListener("click", () => {
    audio.muted = !audio.muted;
    muteBtn.setAttribute("aria-pressed", String(audio.muted));
    muteBtn.classList.toggle("is-muted", audio.muted);
  });
  volume.addEventListener("input", () => {
    audio.volume = Number(volume.value);
    if (audio.muted && audio.volume > 0) muteBtn.click();
  });

  let dragging = false;
  wave.addEventListener("pointerdown", (event) => {
    if (!state.playable) return;
    dragging = true;
    wave.setPointerCapture(event.pointerId);
    seek(timeAt(event.clientX));
  });
  wave.addEventListener("pointermove", (event) => {
    if (!state.duration) return;
    const t = timeAt(event.clientX);
    const rect = wave.getBoundingClientRect();
    waveHover.hidden = false;
    waveHover.textContent = clock(t);
    waveHover.style.left = `${Math.min(rect.width - 24, Math.max(24, event.clientX - rect.left))}px`;
    if (dragging) seek(t);
  });
  wave.addEventListener("pointerup", () => { dragging = false; });
  wave.addEventListener("pointerleave", () => { waveHover.hidden = true; });
  wave.addEventListener("keydown", (event) => {
    if (event.key === "ArrowLeft") { event.preventDefault(); seek(audio.currentTime - 5); }
    if (event.key === "ArrowRight") { event.preventDefault(); seek(audio.currentTime + 5); }
    if (event.key === "Home") { event.preventDefault(); seek(0); }
    if (event.key === "End") { event.preventDefault(); seek(state.duration); }
  });

  document.addEventListener("keydown", (event) => {
    if (player.hidden || !state.playable || event.ctrlKey || event.metaKey || event.altKey) return;
    const target = event.target;
    if (target.closest && target.closest("input, textarea, select, [contenteditable], button, .select")) return;
    if (event.key === " " || event.key === "k") { event.preventDefault(); togglePlay(); }
    else if (target === wave) return;
    else if (event.key === "ArrowLeft") { event.preventDefault(); seek(audio.currentTime - 5); }
    else if (event.key === "ArrowRight") { event.preventDefault(); seek(audio.currentTime + 5); }
    else if (event.key === "m") muteBtn.click();
  });

  /* ---------- file selection ---------- */

  const updateFileMeta = () => {
    if (!state.file) return;
    const parts = [formatBytes(state.file.size)];
    if (state.duration) parts.push(clock(state.duration));
    if (state.language) parts.push(state.language.toUpperCase());
    fileMeta.textContent = parts.join(" · ");
  };

  const resetTranscript = () => {
    state.segments = [];
    state.covered = 0;
    state.language = null;
    state.model = null;
    state.active = -1;
    state.enginePct = 0;
    state.savedDocId = null;
    list.innerHTML = "";
    meta.hidden = true;
    search.value = "";
    applySearch();
    updateTools();
  };

  const setFile = (file) => {
    audio.pause();
    if (state.url) URL.revokeObjectURL(state.url);
    state.loadToken += 1;
    state.file = file;
    state.url = null;
    state.peaks = null;
    state.duration = 0;
    state.playable = false;
    resetTranscript();
    setPlaying(false);
    currentLabel.textContent = "0:00";
    durationLabel.textContent = "0:00";
    if (!file) {
      audio.removeAttribute("src");
      audio.load();
      player.hidden = true;
      drop.hidden = false;
      return;
    }
    state.url = URL.createObjectURL(file);
    audio.src = state.url;
    audio.playbackRate = 1;
    speedBtn.textContent = "1×";
    fileName.textContent = file.name;
    updateFileMeta();
    setControlsEnabled(false);
    player.hidden = false;
    drop.hidden = true;
    const token = state.loadToken;
    // Wait briefly for the duration so very long files skip waveform decoding.
    const start = () => loadWaveform(file, token);
    if (audio.readyState >= 1) start();
    else {
      let started = false;
      const once = () => { if (!started) { started = true; start(); } };
      audio.addEventListener("loadedmetadata", once, { once: true });
      audio.addEventListener("error", once, { once: true });
      window.setTimeout(once, 1500);
    }
    requestAnimationFrame(draw);
    setStatus("Ready.", "");
  };

  input.addEventListener("change", () => {
    if (input.files[0]) setFile(input.files[0]);
  });

  ["dragenter", "dragover"].forEach((name) => {
    app.addEventListener(name, (event) => {
      if (!event.dataTransfer || !Array.from(event.dataTransfer.types || []).includes("Files")) return;
      event.preventDefault();
      if (!state.busy) drop.classList.add("is-drag");
    });
  });
  ["dragleave", "drop"].forEach((name) => {
    app.addEventListener(name, (event) => { event.preventDefault(); drop.classList.remove("is-drag"); });
  });
  app.addEventListener("drop", (event) => {
    if (state.busy) return;
    const file = event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files[0];
    if (!file) return;
    const transfer = new DataTransfer();
    transfer.items.add(file);
    input.files = transfer.files;
    setFile(file);
  });

  /* ---------- transcript list ---------- */

  const findSegment = (t) => {
    const segs = state.segments;
    let lo = 0;
    let hi = segs.length - 1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (t < segs[mid].start) hi = mid - 1;
      else if (t >= segs[mid].end) lo = mid + 1;
      else return mid;
    }
    return -1;
  };

  const scrollToRow = (row) => {
    const box = scrollBox.getBoundingClientRect();
    const r = row.getBoundingClientRect();
    if (r.top < box.top + 8 || r.bottom > box.bottom - 8) {
      scrollBox.scrollTo({ top: scrollBox.scrollTop + (r.top - box.top) - box.height / 3, behavior: "smooth" });
    }
  };

  const setActive = (index) => {
    if (index === state.active) return;
    const previous = list.children[state.active];
    if (previous) previous.classList.remove("is-active");
    state.active = index;
    const row = list.children[index];
    if (row) {
      row.classList.add("is-active");
      if (state.follow && !audio.paused) scrollToRow(row);
    }
  };

  const escapeHtml = (text) => text.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  const renderRowText = (row, text, query) => {
    const span = row.querySelector(".audio-seg__text");
    if (!query) { span.textContent = text; return false; }
    const lower = text.toLowerCase();
    let at = lower.indexOf(query);
    if (at === -1) { span.textContent = text; return false; }
    let html = "";
    let last = 0;
    while (at !== -1) {
      html += escapeHtml(text.slice(last, at)) + "<mark>" + escapeHtml(text.slice(at, at + query.length)) + "</mark>";
      last = at + query.length;
      at = lower.indexOf(query, last);
    }
    span.innerHTML = html + escapeHtml(text.slice(last));
    return true;
  };

  const appendSegment = (segment) => {
    const index = state.segments.length;
    state.segments.push(segment);
    const row = document.createElement("li");
    row.className = "audio-seg";
    row.dataset.index = String(index);
    row.innerHTML = '<button type="button" class="audio-seg__time"></button><span class="audio-seg__text"></span>';
    const stamp = row.querySelector(".audio-seg__time");
    stamp.textContent = clock(segment.start);
    stamp.title = `Play from ${clock(segment.start)}`;
    stamp.setAttribute("aria-label", `Play from ${clock(segment.start)}`);
    const query = search.value.trim().toLowerCase();
    if (renderRowText(row, segment.text, query)) state.matches.push(index);
    else if (query) row.classList.add("is-dim");
    list.appendChild(row);
    if (query) updateSearchCount();
  };

  list.addEventListener("click", (event) => {
    const row = event.target.closest(".audio-seg");
    if (!row) return;
    if (!event.target.closest(".audio-seg__time") && window.getSelection && String(window.getSelection()).trim()) return;
    const segment = state.segments[Number(row.dataset.index)];
    if (segment) seek(segment.start + 0.01, true);
  });

  /* ---------- search ---------- */

  const updateSearchCount = () => {
    const query = search.value.trim();
    if (!query) { searchCount.textContent = ""; return; }
    const total = state.matches.length;
    searchCount.textContent = total
      ? `${state.matchIndex >= 0 ? state.matchIndex + 1 : 0}/${total}`
      : "0";
  };

  const applySearch = () => {
    const query = search.value.trim().toLowerCase();
    state.matches = [];
    state.matchIndex = -1;
    Array.from(list.children).forEach((row, index) => {
      const hit = renderRowText(row, state.segments[index].text, query);
      row.classList.toggle("is-dim", Boolean(query) && !hit);
      row.classList.remove("is-match");
      if (hit) state.matches.push(index);
    });
    updateSearchCount();
  };

  const nextMatch = (direction = 1) => {
    if (!state.matches.length) return;
    const old = list.children[state.matches[state.matchIndex]];
    if (old) old.classList.remove("is-match");
    state.matchIndex = (state.matchIndex + direction + state.matches.length) % state.matches.length;
    const index = state.matches[state.matchIndex];
    const row = list.children[index];
    row.classList.add("is-match");
    scrollToRow(row);
    seek(state.segments[index].start + 0.01);
    updateSearchCount();
  };

  let searchTimer = 0;
  search.addEventListener("input", () => {
    window.clearTimeout(searchTimer);
    searchTimer = window.setTimeout(applySearch, 120);
  });
  search.addEventListener("keydown", (event) => {
    if (event.key === "Enter") { event.preventDefault(); applySearch(); nextMatch(event.shiftKey ? -1 : 1); }
    if (event.key === "Escape") { search.value = ""; applySearch(); }
  });

  /* ---------- toggles, copy, export, save ---------- */

  const setToggle = (button, value) => button.setAttribute("aria-pressed", String(value));
  followBtn.addEventListener("click", () => {
    state.follow = !state.follow;
    setToggle(followBtn, state.follow);
    if (state.follow && list.children[state.active]) scrollToRow(list.children[state.active]);
  });
  stampsBtn.addEventListener("click", () => {
    state.stamps = !state.stamps;
    setToggle(stampsBtn, state.stamps);
  });

  const plainText = (withStamps) => state.segments
    .map((s) => (withStamps ? `[${clock(s.start)}] ${s.text}` : s.text))
    .join("\n");

  const exporters = {
    txt: () => plainText(state.stamps),
    srt: () => state.segments
      .map((s, i) => `${i + 1}\n${subtitleTime(s.start, ",")} --> ${subtitleTime(s.end, ",")}\n${s.text}\n`)
      .join("\n"),
    vtt: () => "WEBVTT\n\n" + state.segments
      .map((s) => `${subtitleTime(s.start, ".")} --> ${subtitleTime(s.end, ".")}\n${s.text}\n`)
      .join("\n"),
  };
  const MIME = { txt: "text/plain", srt: "application/x-subrip", vtt: "text/vtt" };

  toolbar.addEventListener("click", (event) => {
    const button = event.target.closest("[data-export]");
    if (!button || !state.segments.length) return;
    const kind = button.dataset.export;
    const blob = new Blob([exporters[kind]()], { type: `${MIME[kind]};charset=utf-8` });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = `${baseName()}.${kind}`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  });

  copyBtn.addEventListener("click", async () => {
    if (!state.segments.length) return;
    try {
      await navigator.clipboard.writeText(plainText(state.stamps));
      Ultron.toast(state.stamps ? "Transcript copied with timestamps." : "Transcript copied.", "success");
    } catch {
      Ultron.toast("Clipboard access is unavailable in this browser.", "error");
    }
  });

  saveBtn.addEventListener("click", async () => {
    if (state.savedDocId) {
      window.location.href = `/document-editor?doc=${state.savedDocId}`;
      return;
    }
    if (!state.segments.length || state.busy) return;
    const details = [];
    if (state.language) details.push(`Language: ${state.language.toUpperCase()}`);
    if (state.duration) details.push(`Length: ${clock(state.duration)}`);
    if (state.model) details.push(`Model: whisper.cpp ${state.model}`);
    const lines = state.segments.map((s) => `**[${clock(s.start)}]** ${s.text}`);
    const title = `Transcript — ${baseName()}`.slice(0, 200);
    const content = `# ${title}\n\n${details.length ? `*${details.join(" · ")}*\n\n` : ""}${lines.join("\n\n")}\n`;
    saveBtn.disabled = true;
    try {
      const result = await Ultron.api("/api/documents", { method: "POST", body: { title, content, format: "markdown" } });
      state.savedDocId = result.document.id;
      saveBtn.lastChild.textContent = " Open doc";
      saveBtn.title = "Open the saved transcript in Documents";
      Ultron.toast("Transcript saved to Documents.", "success");
    } catch (error) {
      Ultron.toast(error.message || "Could not save the transcript.", "error");
    } finally {
      saveBtn.disabled = false;
    }
  });

  const updateTools = () => {
    const has = state.segments.length > 0;
    empty.hidden = has;
    toolbar.hidden = !has;
    copyBtn.disabled = !has;
    saveBtn.disabled = !has || state.busy;
    if (!state.savedDocId) saveBtn.lastChild.textContent = " Save";
  };

  const renderMeta = () => {
    const parts = [];
    if (state.language) parts.push(`Language: ${state.language.toUpperCase()}`);
    if (state.duration) parts.push(`Length: ${clock(state.duration)}`);
    if (state.segments.length) parts.push(`${state.segments.length} line${state.segments.length === 1 ? "" : "s"}`);
    meta.textContent = parts.join(" · ");
    meta.hidden = !parts.length;
  };

  /* ---------- transcription ---------- */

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
    const file = state.file;
    if (!file) {
      setStatus("Choose an audio file first.", "error");
      return;
    }
    const body = new FormData();
    body.append("audio", file);
    body.append("model", modelSelect.value);

    resetTranscript();
    setBusy(true);
    setStatus("Uploading recording…", "");
    showIndeterminate("Uploading to Ultron…");
    draw();

    state.controller = new AbortController();
    let buffer = "";
    let completed = false;
    try {
      const response = await fetch("/api/audio/transcribe", {
        method: "POST",
        body,
        headers: { Accept: "text/event-stream" },
        signal: state.controller.signal,
      });
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(data.error || `Request failed (${response.status}).`);
      }
      setStatus("Decoding the recording and loading the audio model…", "");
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
          if (event) handleEvent(event, () => { completed = true; });
          boundary = buffer.indexOf("\n\n");
        }
      }
      if (!completed) throw new Error("The transcription ended before it was complete.");
      state.covered = state.duration || state.covered;
      setStatus(`Complete · ${state.segments.length} lines.`, "success");
      showPercent(100, "Complete.");
      window.setTimeout(hideProgress, 1200);
    } catch (error) {
      if (error.name === "AbortError") {
        setStatus(state.segments.length ? "Stopped. Partial transcript kept." : "Stopped.", "error");
      } else {
        setStatus(error.message || "Transcription failed.", "error");
      }
      hideProgress();
    } finally {
      state.controller = null;
      setBusy(false);
      draw();
    }
  };

  const showProgress = () => {
    const total = state.duration;
    const covered = total ? Math.min(100, Math.floor((state.covered * 100) / total)) : 0;
    const pct = Math.max(covered, state.enginePct);
    if (!pct) return;
    showPercent(pct, total ? `${pct}% · ${clock(Math.max(state.covered, (pct / 100) * total))} of ${clock(total)}` : `${pct}%`);
  };

  const handleEvent = (event, markDone) => {
    const data = event.data || {};
    if (event.name === "meta") {
      state.model = data.label || data.model || null;
    } else if (event.name === "info") {
      if (data.duration && !state.duration) state.duration = data.duration;
      // whisper.cpp reports the language once it has detected it.
      if (data.language) state.language = data.language;
      updateFileMeta();
      renderMeta();
      setStatus("Transcribing…", "");
      if (!state.segments.length && !state.enginePct) showIndeterminate("Listening…");
    } else if (event.name === "progress") {
      state.enginePct = Math.max(state.enginePct, Math.min(100, Number(data.percent) || 0));
      showProgress();
    } else if (event.name === "segment") {
      appendSegment({ start: Number(data.start) || 0, end: Number(data.end) || 0, text: String(data.text || "").trim() });
      state.covered = Number(data.end) || state.covered;
      updateTools();
      renderMeta();
      showProgress();
      if (!audio.paused) setActive(findSegment(audio.currentTime));
      draw();
    } else if (event.name === "error") {
      throw new Error(data.error || "Transcription failed.");
    } else if (event.name === "done") {
      markDone();
    }
  };

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (!state.busy) run();
  });
  stopBtn.addEventListener("click", async () => {
    if (!state.controller) return;
    stopBtn.disabled = true;
    // Stop whisper.cpp on the server, then close the stream.
    try { await Ultron.api("/api/audio/transcribe/cancel", { method: "POST", body: {} }); } catch { /* already finished */ }
    if (state.controller) state.controller.abort();
    stopBtn.disabled = false;
  });
  clearBtn.addEventListener("click", () => {
    if (state.busy) return;
    input.value = "";
    setFile(null);
    hideProgress();
    setStatus("Ready.", "");
  });

  updateTools();
})();
