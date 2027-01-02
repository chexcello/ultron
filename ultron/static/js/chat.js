/* Chat — server-rendered history with streaming replies from Ollama. */

(() => {
  const app = document.getElementById("chat-app");
  if (!app) return;

  let conversationId = app.dataset.conversationId ? Number(app.dataset.conversationId) : null;
  const messagesEl = document.getElementById("chat-messages");
  const emptyEl = document.getElementById("chat-empty");
  const form = document.getElementById("chat-form");
  const input = document.getElementById("chat-input");
  const sendBtn = document.getElementById("chat-send");
  const stopBtn = document.getElementById("chat-stop");
  const thinkingBtn = document.getElementById("composer-thinking");
  const titleEl = document.getElementById("chat-title");
  const subtitleEl = document.getElementById("chat-subtitle");
  const deleteBtn = document.getElementById("delete-conversation");
  const renameBtn = document.getElementById("rename-conversation");
  const renameDialog = document.getElementById("rename-dialog");
  const renameForm = document.getElementById("rename-form");
  const renameInput = document.getElementById("rename-input");
  const renameSave = document.getElementById("rename-save");
  const renameCancel = document.getElementById("rename-cancel");
  const renameClose = document.getElementById("rename-close");
  const newBtn = document.getElementById("new-conversation");
  const connectionState = document.getElementById("chat-connection-state");
  const errorBanner = document.getElementById("chat-error");
  const rail = document.getElementById("chat-rail");
  const railToggle = document.getElementById("chat-rail-toggle");
  const railClose = document.getElementById("chat-rail-close");
  const railScrim = document.getElementById("chat-rail-scrim");

  let streaming = false;
  let activeController = null;
  let thinkingEnabled = thinkingBtn ? app.dataset.thinking === "1" : false;

  const syncThinkingButton = () => {
    if (!thinkingBtn) return;
    thinkingBtn.setAttribute("aria-pressed", thinkingEnabled ? "true" : "false");
    thinkingBtn.title = thinkingEnabled
      ? "Model thinking is on (slower, deeper reasoning). Click to turn off."
      : "Model thinking is off (faster). Click to turn on.";
  };
  syncThinkingButton();

  const autoResize = () => {
    input.style.height = "auto";
    input.style.height = `${Math.min(input.scrollHeight, 180)}px`;
  };

  const nearBottom = () =>
    messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight < 120;

  const scrollBottom = (force = false) => {
    if (force || nearBottom()) {
      messagesEl.scrollTop = messagesEl.scrollHeight;
    }
  };

  const hideEmpty = () => {
    if (emptyEl) emptyEl.hidden = true;
  };

  const setStreaming = (value) => {
    streaming = value;
    sendBtn.disabled = value;
    sendBtn.hidden = value;
    stopBtn.hidden = !value;
    messagesEl.setAttribute("aria-busy", value ? "true" : "false");
  };

  const addMessageActions = (message) => {
    if (!message || message.querySelector(".msg__actions")) return;
    const body = message.querySelector(".msg__body");
    if (!body) return;

    const actions = document.createElement("div");
    actions.className = "msg__actions";
    const copyButton = document.createElement("button");
    copyButton.type = "button";
    copyButton.className = "msg__action";
    copyButton.textContent = "Copy";
    copyButton.title = "Copy response";
    copyButton.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(body.dataset.rawText || body.textContent);
        copyButton.textContent = "Copied";
        window.setTimeout(() => { copyButton.textContent = "Copy"; }, 1200);
      } catch {
        Ultron.toast("Clipboard access is unavailable in this browser.", "error");
      }
    });
    actions.appendChild(copyButton);

    if (message.dataset.documentId) {
      const downloadButton = document.createElement("button");
      downloadButton.type = "button";
      downloadButton.className = "msg__action";
      downloadButton.textContent = "Download result";
      downloadButton.title = "Download the assistant response in the attached file's format";
      downloadButton.addEventListener("click", async () => {
        downloadButton.disabled = true;
        try {
          let content = body.dataset.rawText || body.textContent;
          const fenced = content.match(/^```[\w.+-]*\s*\n([\s\S]*?)\n```\s*$/);
          if (fenced) content = fenced[1];
          const response = await fetch(`/api/documents/${message.dataset.documentId}/export`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ content }),
          });
          if (!response.ok) {
            const data = await response.json().catch(() => ({}));
            throw new Error(data.error || `Download failed (${response.status}).`);
          }
          const blob = await response.blob();
          const disposition = response.headers.get("Content-Disposition") || "";
          const filename = disposition.match(/filename=\"?([^\";]+)\"?/i)?.[1] || "ultron-edited-file";
          const url = URL.createObjectURL(blob);
          const link = document.createElement("a");
          link.href = url;
          link.download = filename;
          link.click();
          window.setTimeout(() => URL.revokeObjectURL(url), 1000);
        } catch (error) {
          Ultron.toast(error.message, "error");
        } finally {
          downloadButton.disabled = false;
        }
      });
      actions.appendChild(downloadButton);
    }

    const assistantMessages = messagesEl.querySelectorAll(".msg--assistant:not(.msg--error)");
    if (message === assistantMessages[assistantMessages.length - 1] && conversationId) {
      const regenerateButton = document.createElement("button");
      regenerateButton.type = "button";
      regenerateButton.className = "msg__action";
      regenerateButton.textContent = "Regenerate";
      regenerateButton.title = "Regenerate response";
      regenerateButton.addEventListener("click", async () => {
        if (streaming) return;
        regenerateButton.disabled = true;
        try {
          await Ultron.api(`/api/conversations/${conversationId}/regenerate`, { method: "POST" });
          message.remove();
          await startStream(null);
        } catch (error) {
          regenerateButton.disabled = false;
          Ultron.toast(error.message, "error");
        }
      });
      actions.appendChild(regenerateButton);
    }
    message.appendChild(actions);
  };

  const renderAssistant = (message, text) => {
    const body = message.querySelector(".msg__body");
    body.dataset.rawText = text;
    window.UltronMarkdown.render(body, text);
    addMessageActions(message);
  };

  const renderStreamingText = (target, text) => {
    // Append only the newly received text. Replacing the full accumulated
    // response on every animation frame makes long streams increasingly costly.
    // Final Markdown rendering still happens once in renderAssistant() on done.
    const renderedLength = target.renderedLength || 0;
    const pending = text.slice(renderedLength);
    if (!pending) return;
    target.textSpan.classList.remove("is-markdown");
    target.textSpan.appendChild(document.createTextNode(pending));
    target.renderedLength = text.length;
  };

  const applyTitle = (title) => {
    if (!title) return;
    titleEl.textContent = title;
    app.dataset.conversationTitle = title;
    document.title = `${title} · ULTRON`;
    const activeThread = document.querySelector(".chat-rail .thread.is-active .thread__title");
    if (activeThread) activeThread.textContent = title;
  };

  const activateConversation = (conversation) => {
    conversationId = Number(conversation.id);
    app.dataset.conversationId = String(conversationId);
    app.dataset.conversationTitle = conversation.title || "New conversation";
    const url = new URL(`/chat/${conversationId}`, window.location.origin);
    const debugStream = new URLSearchParams(window.location.search).get("debug_stream");
    if (debugStream) url.searchParams.set("debug_stream", debugStream);
    window.history.pushState({ conversationId }, "", `${url.pathname}${url.search}`);

    applyTitle(conversation.title || "New conversation");
    if (subtitleEl && conversation.model) {
      subtitleEl.textContent = `${conversation.model} · local inference`;
    }
    const composerModel = document.getElementById("composer-model");
    if (composerModel && conversation.model) composerModel.textContent = conversation.model;
    renameBtn.hidden = false;
    deleteBtn.hidden = false;

    const threadList = rail?.querySelector(".chat-rail__list");
    if (threadList) {
      threadList.querySelector(".chat-rail__empty")?.remove();
      threadList.querySelectorAll(".thread").forEach((thread) => {
        thread.classList.remove("is-active");
      });
      const thread = document.createElement("a");
      thread.className = "thread is-active";
      thread.href = url.pathname;
      const threadTitle = document.createElement("span");
      threadTitle.className = "thread__title";
      threadTitle.textContent = conversation.title || "New conversation";
      const threadMeta = document.createElement("span");
      threadMeta.className = "thread__meta";
      const threadModel = document.createElement("span");
      threadModel.textContent = conversation.model || "";
      const threadUpdated = document.createElement("span");
      threadUpdated.textContent = "just now";
      threadMeta.append(threadModel, threadUpdated);
      thread.append(threadTitle, threadMeta);
      thread.addEventListener("click", () => setRail(false));
      threadList.prepend(thread);

      const threadCount = threadList.querySelectorAll(".thread").length;
      const railFoot = rail.querySelector(".chat-rail__foot");
      if (railFoot) {
        railFoot.textContent = `${String(threadCount).padStart(2, "0")} THREADS · LOCAL`;
      }
    }
  };

  const markThreadCurrent = () => {
    const activeMeta = document.querySelector(".chat-rail .thread.is-active .thread__meta span:last-child");
    if (activeMeta) activeMeta.textContent = "just now";
  };

  const createMessage = (role, text, documentId = null, documentTitle = "") => {
    const wrap = document.createElement("div");
    wrap.className = `msg msg--${role}`;
    if (documentId) wrap.dataset.documentId = documentId;

    const meta = document.createElement("div");
    meta.className = "msg__meta";

    const roleEl = document.createElement("span");
    roleEl.className = "msg__role";
    roleEl.textContent = role === "user" ? "YOU" : "ULTRON";

    const time = document.createElement("time");
    time.textContent = "just now";

    const body = document.createElement("div");
    body.className = "msg__body";
    body.textContent = text;

    meta.append(roleEl, time);
    if (documentId && documentTitle) {
      const attachment = document.createElement("span");
      attachment.className = "msg__attachment";
      attachment.textContent = `FILE · ${documentTitle}`;
      meta.appendChild(attachment);
      wrap.dataset.documentTitle = documentTitle;
    }
    wrap.append(meta, body);
    messagesEl.appendChild(wrap);
    hideEmpty();
    scrollBottom(true);

    return { wrap, body, time, roleEl };
  };

  const createStreamingMessage = () => {
    const message = createMessage("assistant", "");
    message.wrap.classList.add("is-streaming");

    const textSpan = document.createElement("span");
    textSpan.className = "msg__text";
    textSpan.hidden = true;
    const thinking = document.createElement("div");
    thinking.className = "msg__thinking";
    const thinkingStatus = document.createElement("div");
    thinkingStatus.className = "msg__thinking-status";
    thinkingStatus.setAttribute("role", "status");
    const thinkingLabel = document.createElement("span");
    thinkingLabel.className = "msg__thinking-label";
    thinkingLabel.textContent = "Thinking";
    const visualizer = document.createElement("span");
    visualizer.className = "msg__visualizer";
    visualizer.setAttribute("aria-hidden", "true");
    for (let index = 0; index < 3; index += 1) {
      visualizer.appendChild(document.createElement("i"));
    }
    thinkingStatus.append(thinkingLabel, visualizer);
    const thinkingContent = document.createElement("div");
    thinkingContent.className = "msg__thinking-content";
    thinkingContent.hidden = true;
    thinkingContent.setAttribute("aria-live", "off");
    thinking.append(thinkingStatus, thinkingContent);
    const cursor = document.createElement("span");
    cursor.className = "msg__cursor";
    cursor.hidden = true;
    cursor.setAttribute("aria-hidden", "true");

    message.body.append(thinking, textSpan, cursor);
    message.textSpan = textSpan;
    message.thinking = thinking;
    message.thinkingLabel = thinkingLabel;
    message.thinkingContent = thinkingContent;
    message.cursor = cursor;
    scrollBottom(true);
    return message;
  };

  const parseEvent = (raw) => {
    let eventName = "message";
    const dataLines = [];
    raw.split("\n").forEach((line) => {
      if (line.startsWith("event:")) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).replace(/^ /, ""));
      }
    });
    if (!dataLines.length) return null;
    try {
      return { event: eventName, data: JSON.parse(dataLines.join("\n")) };
    } catch {
      return null;
    }
  };

  const consumeStream = async (
    response,
    target,
    requestStartedAt,
    submittedAt,
    setupMetrics = {},
  ) => {
    if (!response.body) {
      throw new Error("Streaming is not supported by this browser.");
    }

    const streamStartedAt = performance.now();
    const streamMetrics = {
      requestToResponseMs: Math.round((streamStartedAt - requestStartedAt) * 100) / 100,
      submissionToResponseMs: Math.round((streamStartedAt - submittedAt) * 100) / 100,
      conversationCreationMs: setupMetrics.conversationCreationMs ?? null,
      firstSseByteMs: null,
      firstSseEventMs: null,
      firstSseTextMs: null,
      firstThinkingChunkMs: null,
      firstAnswerTextChunkMs: null,
      firstRenderFrameMs: null,
      firstVisibleRenderMs: null,
      firstThinkingFrameMs: null,
      firstThinkingRenderMs: null,
      firstTokenMs: null,
      tokenEvents: 0,
      characters: 0,
      renderFrames: 0,
      lastRenderAt: null,
      ollama: null,
      backend: null,
    };
    const debugStream = new URLSearchParams(window.location.search).get("debug_stream") === "1";
    const reportProgress = (stage) => {
      if (!debugStream) return;
      console.info("[ULTRON stream progress]", {
        stage,
        firstSseByteMs: streamMetrics.firstSseByteMs,
        firstSseEventMs: streamMetrics.firstSseEventMs,
        firstThinkingChunkMs: streamMetrics.firstThinkingChunkMs,
        firstAnswerTextChunkMs: streamMetrics.firstAnswerTextChunkMs,
        firstThinkingRenderMs: streamMetrics.firstThinkingRenderMs,
        firstRenderFrameMs: streamMetrics.firstRenderFrameMs,
        firstVisibleRenderMs: streamMetrics.firstVisibleRenderMs,
        backend: streamMetrics.backend,
        ollama: streamMetrics.ollama,
      });
    };
    const paintMeasurements = [];
    const scheduledPaints = new Set();
    const elapsedSinceSubmit = () =>
      Math.round((performance.now() - submittedAt) * 100) / 100;
    const measurePaint = (key, frameKey, mutationInAnimationFrame = false) => {
      if (!debugStream || streamMetrics[key] !== null || scheduledPaints.has(key)) return;
      scheduledPaints.add(key);
      const measurement = new Promise((resolve) => {
        const afterFrame = () => {
          if (streamMetrics[frameKey] === null) {
            streamMetrics[frameKey] = elapsedSinceSubmit();
          }
          window.requestAnimationFrame(() => {
            if (streamMetrics[key] === null) {
              streamMetrics[key] = elapsedSinceSubmit();
            }
            scheduledPaints.delete(key);
            reportProgress(key);
            resolve();
          });
        };
        if (mutationInAnimationFrame) {
          if (streamMetrics[frameKey] === null) {
            streamMetrics[frameKey] = elapsedSinceSubmit();
          }
          window.requestAnimationFrame(() => {
            if (streamMetrics[key] === null) {
              streamMetrics[key] = elapsedSinceSubmit();
            }
            scheduledPaints.delete(key);
            reportProgress(key);
            resolve();
          });
        } else {
          window.requestAnimationFrame(afterFrame);
        }
      });
      paintMeasurements.push(measurement);
    };
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let received = "";
    let completed = false;

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;

      if (value?.length && streamMetrics.firstSseByteMs === null) {
        streamMetrics.firstSseByteMs = elapsedSinceSubmit();
        reportProgress("firstSseByte");
      }
      buffer += decoder.decode(value, { stream: true });
      let boundary = buffer.indexOf("\n\n");

      while (boundary !== -1) {
        const raw = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        const event = parseEvent(raw);

        if (event) {
          if (streamMetrics.firstSseEventMs === null) {
            streamMetrics.firstSseEventMs = elapsedSinceSubmit();
          }
          if (event.event === "token") {
            if (event.data.token) {
              if (streamMetrics.firstTokenMs === null) {
                streamMetrics.firstTokenMs = Math.round((performance.now() - streamStartedAt) * 100) / 100;
                streamMetrics.firstAnswerTextChunkMs = elapsedSinceSubmit();
                reportProgress("firstAnswerTextChunk");
              }
              if (streamMetrics.firstSseTextMs === null) {
                streamMetrics.firstSseTextMs = elapsedSinceSubmit();
              }
              streamMetrics.tokenEvents += 1;
              streamMetrics.characters += event.data.token.length;
            }
            if (event.data.token && target.thinking) {
              target.thinking.remove();
              target.thinking = null;
              target.textSpan.hidden = false;
              target.cursor.hidden = false;
            }
            received += event.data.token || "";
            if (!target.hasRenderedToken && received) {
              // Paint the first token immediately. Waiting for a frame adds up
              // to one screen refresh of delay to the visible first token.
              target.hasRenderedToken = true;
              if (target.wrap.classList.contains("is-streaming")) {
                renderStreamingText(target, received);
                streamMetrics.renderFrames += 1;
                streamMetrics.lastRenderAt = Math.round((performance.now() - streamStartedAt) * 100) / 100;
                measurePaint(
                  "firstVisibleRenderMs",
                  "firstRenderFrameMs",
                  true,
                );
                scrollBottom();
              }
            } else if (!target.renderScheduled) {
              target.renderScheduled = true;
              window.requestAnimationFrame(() => {
                target.renderScheduled = false;
                if (!target.wrap.classList.contains("is-streaming")) return;
                renderStreamingText(target, received);
                streamMetrics.renderFrames += 1;
                streamMetrics.lastRenderAt = Math.round((performance.now() - streamStartedAt) * 100) / 100;
                scrollBottom();
              });
            }
          } else if (event.event === "status") {
            if (target.thinkingLabel) {
              target.thinkingLabel.textContent = event.data.message || "Working…";
            }
            scrollBottom();
          } else if (event.event === "thinking") {
            if (target.thinkingContent && event.data.text) {
              if (streamMetrics.firstThinkingChunkMs === null) {
                streamMetrics.firstThinkingChunkMs = elapsedSinceSubmit();
                reportProgress("firstThinkingChunk");
              }
              if (streamMetrics.firstSseTextMs === null) {
                streamMetrics.firstSseTextMs = elapsedSinceSubmit();
              }
              target.thinkingContent.hidden = false;
              target.thinkingContent.textContent += event.data.text;
              measurePaint("firstThinkingRenderMs", "firstThinkingFrameMs");
            }
            scrollBottom();
          } else if (event.event === "meta") {
            if (!conversationId && event.data.conversation_id) {
              activateConversation({
                id: event.data.conversation_id,
                title: event.data.title || "New conversation",
                model: event.data.model,
              });
            }
            applyTitle(event.data.title);
            streamMetrics.backend = event.data.backend_timings || null;
            streamMetrics.conversationCreationMs =
              streamMetrics.backend?.conversation_creation_ms ??
              streamMetrics.conversationCreationMs;
          } else if (event.event === "error") {
            throw new Error(event.data.error || "The local model returned an error.");
          } else if (event.event === "diagnostics") {
            streamMetrics.ollama = event.data;
            streamMetrics.backend = event.data.backend_timings || streamMetrics.backend;
          } else if (event.event === "done") {
            completed = true;
            if (event.data.content) {
              received = event.data.content;
            }
            if (event.data.id) target.wrap.dataset.messageId = event.data.id;
            if (event.data.document_id) target.wrap.dataset.documentId = event.data.document_id;
            target.cursor.remove();
            target.thinking?.remove();
            target.thinking = null;
            target.wrap.classList.remove("is-streaming");
            renderAssistant(target.wrap, received);
            if (received) {
              measurePaint("firstVisibleRenderMs", "firstRenderFrameMs");
            }
            applyTitle(event.data.title);
            markThreadCurrent();
          }
        }

        boundary = buffer.indexOf("\n\n");
      }
    }

    if (!completed) {
      throw new Error("The response ended before it was complete. Check Ollama and try again.");
    }

    scrollBottom();
    if (debugStream) {
      streamMetrics.totalMs = Math.round((performance.now() - streamStartedAt) * 100) / 100;
      streamMetrics.submissionToCompleteMs = elapsedSinceSubmit();
      Promise.all(paintMeasurements).then(() => {
        console.info("[ULTRON stream diagnostics]", streamMetrics);
        if (streamMetrics.ollama?.ollama_rounds) {
          console.table(streamMetrics.ollama.ollama_rounds);
        }
        if (streamMetrics.ollama?.prompt_breakdown) {
          console.info("[ULTRON prompt breakdown]", streamMetrics.ollama.prompt_breakdown);
        }
      });
    }
    return received;
  };

  const showStreamError = (target, message) => {
    target.cursor?.remove();
    target.thinking?.remove();
    target.textSpan.hidden = false;
    target.wrap.classList.add("msg--error");
    target.roleEl.textContent = "SYSTEM";
    target.time.textContent = "error";
    target.textSpan.textContent = message;
    errorBanner.textContent =
      "Generation failed. Your message is stored locally; retry when the engine is ready.";
    errorBanner.hidden = false;
    scrollBottom(true);
  };

  const startStream = async (
    content = null,
    documentId = null,
    submittedAt = performance.now(),
    setupMetrics = {},
  ) => {
    if (streaming || (!conversationId && !content)) return;
    errorBanner.hidden = true;
    const target = createStreamingMessage();
    if (documentId) target.wrap.dataset.documentId = documentId;
    activeController = new AbortController();
    setStreaming(true);

    try {
      const requestStartedAt = performance.now();
      const streamUrl = conversationId
        ? `/api/conversations/${conversationId}/stream`
        : "/api/conversations/stream";
      const response = await fetch(streamUrl, {
        method: "POST",
        signal: activeController.signal,
        headers: {
          "Content-Type": "application/json",
          Accept: "text/event-stream",
        },
        body: JSON.stringify({
          ...(content ? { content } : {}),
          document_id: documentId,
          thinking: thinkingEnabled,
        }),
      });
      const responseConversationId = response.headers.get("X-Conversation-Id");
      if (!conversationId && responseConversationId) {
        activateConversation({ id: Number(responseConversationId) });
      }

      if (!response.ok) {
        let message = `Request failed (${response.status}).`;
        try {
          const data = await response.json();
          if (data && data.error) message = data.error;
        } catch {
          /* keep the fallback */
        }
        throw new Error(message);
      }

      await consumeStream(
        response,
        target,
        requestStartedAt,
        submittedAt,
        setupMetrics,
      );
    } catch (error) {
      if (error.name === "AbortError") {
        const partial = target.textSpan.textContent.trim();
        target.cursor.remove();
        target.wrap.classList.remove("is-streaming");
        if (partial) {
          renderAssistant(target.wrap, partial);
          try {
            await Ultron.api(`/api/conversations/${conversationId}/partial`, {
              method: "POST",
              body: { content: partial },
            });
          } catch {
            Ultron.toast("Generation stopped; this partial response could not be saved.", "error");
          }
        } else {
          target.wrap.remove();
        }
      } else {
        showStreamError(target, error.message || "The local model request failed.");
      }
    } finally {
      activeController = null;
      setStreaming(false);
      input.focus();
    }
  };

    form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (streaming) return;

    const content = input.value.trim();
    if (!content) {
      input.focus();
      return;
    }
    const submittedAt = performance.now();

    if (!conversationId) {
      createMessage("user", content);
      input.value = "";
      autoResize();
      await startStream(content, null, submittedAt);
      return;
    }

    createMessage("user", content);
    input.value = "";
    autoResize();
    await startStream(content, null, submittedAt);
  });

  thinkingBtn?.addEventListener("click", async () => {
    const enabled = !thinkingEnabled;
    thinkingEnabled = enabled;
    syncThinkingButton();
    try {
      await Ultron.api("/api/settings/thinking", { method: "POST", body: { enabled } });
    } catch (error) {
      thinkingEnabled = !enabled;
      syncThinkingButton();
      Ultron.toast(error.message || "Could not save the thinking setting.", "error");
    }
  });


  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      if (!streaming) form.requestSubmit();
    }
  });

  input.addEventListener("input", autoResize);

  document.querySelectorAll("[data-prompt]").forEach((button) => {
    button.addEventListener("click", () => {
      input.value = button.dataset.prompt || "";
      input.focus();
      autoResize();
      input.setSelectionRange(input.value.length, input.value.length);
    });
  });

  newBtn.addEventListener("click", async () => {
    if (streaming) return;

    const hasMessages = messagesEl.querySelectorAll(".msg").length > 0;
    if (!conversationId || !hasMessages) {
      input.focus();
      return;
    }

    newBtn.disabled = true;
    try {
      const created = await Ultron.api("/api/conversations", {
        method: "POST",
        body: {},
      });
      messagesEl.querySelectorAll(".msg").forEach((message) => message.remove());
      if (emptyEl) emptyEl.hidden = false;
      errorBanner.hidden = true;
      activateConversation(created);
      input.value = "";
      autoResize();
      input.focus();
      newBtn.disabled = false;
    } catch (error) {
      newBtn.disabled = false;
      Ultron.toast(error.message, "error");
    }
  });

  deleteBtn.addEventListener("click", async () => {
    if (!conversationId) return;
    if (!window.confirm("Delete this conversation and all of its messages?")) return;

    deleteBtn.disabled = true;
    try {
      await Ultron.api(`/api/conversations/${conversationId}`, { method: "DELETE" });
      window.location.href = "/chat";
    } catch (error) {
      deleteBtn.disabled = false;
      Ultron.toast(error.message, "error");
    }
  });

  renameBtn.addEventListener("click", () => {
    if (!conversationId) return;
    renameInput.value = titleEl.textContent.trim();
    renameDialog.showModal();
    renameInput.focus();
    renameInput.select();
  });

  renameForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const nextTitle = renameInput.value.trim();
    if (!nextTitle) return;
    renameSave.disabled = true;
    try {
      const result = await Ultron.api(`/api/conversations/${conversationId}`, {
        method: "PATCH",
        body: { title: nextTitle.trim() },
      });
      applyTitle(result.conversation.title);
      renameDialog.close();
    } catch (error) {
      Ultron.toast(error.message, "error");
    } finally {
      renameSave.disabled = false;
    }
  });

  renameCancel.addEventListener("click", () => renameDialog.close());
  renameClose.addEventListener("click", () => renameDialog.close());

  stopBtn.addEventListener("click", () => activeController?.abort());

  const setRail = (open) => {
    app.classList.toggle("rail-open", open);
    if (railScrim) railScrim.hidden = !open;
  };

  railToggle?.addEventListener("click", () => setRail(!app.classList.contains("rail-open")));
  railClose?.addEventListener("click", () => setRail(false));
  railScrim?.addEventListener("click", () => setRail(false));
  rail?.querySelectorAll(".thread").forEach((thread) => {
    thread.addEventListener("click", () => setRail(false));
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && app.classList.contains("rail-open")) {
      setRail(false);
    }
  });
  window.addEventListener("popstate", () => window.location.reload());

  window.addEventListener("resize", () => {
    if (window.innerWidth > 1024) setRail(false);
  });

  messagesEl.querySelectorAll(".msg--user[data-document-title]").forEach((message) => {
    const meta = message.querySelector(".msg__meta");
    if (!meta || meta.querySelector(".msg__attachment")) return;
    const attachment = document.createElement("span");
    attachment.className = "msg__attachment";
    attachment.textContent = `FILE · ${message.dataset.documentTitle}`;
    meta.appendChild(attachment);
  });
  messagesEl.querySelectorAll(".msg--assistant:not(.msg--error)").forEach((message) => {
    const body = message.querySelector(".msg__body");
    const raw = body.textContent;
    body.dataset.rawText = raw;
    window.UltronMarkdown.render(body, raw);
    addMessageActions(message);
  });
  input.focus();
  window.requestAnimationFrame(() => scrollBottom(true));

  Ultron.api("/api/ollama/status").then((status) => {
    connectionState.classList.remove("is-checking", "is-error", "is-ok");
    connectionState.classList.add(status.available ? "is-ok" : "is-error");
    connectionState.textContent = status.available
      ? `Online · ${status.models.length} models`
      : "Ollama offline";
    connectionState.title = status.error || status.models.join(", ");
  }).catch((error) => {
    connectionState.classList.remove("is-checking", "is-ok");
    connectionState.classList.add("is-error");
    connectionState.textContent = "Status unavailable";
    connectionState.title = error.message;
  });

  const params = new URLSearchParams(window.location.search);
  if (params.get("autosend") === "1" && conversationId) {
    history.replaceState(null, "", window.location.pathname);
    const allMessages = messagesEl.querySelectorAll(".msg");
    const last = allMessages[allMessages.length - 1];
    if (last && last.classList.contains("msg--user")) {
      startStream(null).catch((error) => Ultron.toast(error.message, "error"));
    }
  }

  // Web search toggle chip
  const webChip = document.getElementById("chat-web-chip");
  let webSearchActive = (app.dataset.webSearch !== "0");
  if (webChip) {
    webChip.addEventListener("click", () => {
      webSearchActive = !webSearchActive;
      webChip.classList.toggle("is-active", webSearchActive);
      webChip.setAttribute("aria-pressed", webSearchActive ? "true" : "false");
    });
  }

})();
