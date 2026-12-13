/* Notes — fast capture, search, color, pin, archive, and trash. */

(() => {
  const grid = document.getElementById("notes-grid");
  if (!grid) return;

  const dialog = document.getElementById("note-dialog");
  const form = document.getElementById("note-form");
  const titleInput = document.getElementById("note-title");
  const contentInput = document.getElementById("note-content");
  const labelsInput = document.getElementById("note-labels");
  const colorInput = document.getElementById("note-color");
  const pinnedInput = document.getElementById("note-pinned");
  const idInput = document.getElementById("note-id");
  const queryInput = document.getElementById("notes-query");
  const empty = document.getElementById("notes-empty");
  const errorBox = document.getElementById("note-error");
  const saveButton = document.getElementById("note-save");
  const lengthLabel = document.getElementById("note-length");
  const view = document.querySelector(".notes-view.is-active")?.dataset.view || "all";
  const initialNote = new URLSearchParams(window.location.search).get("note");
  let notesById = new Map();
  let openedFromUrl = false;
  let debounceTimer = 0;

  const updateLength = () => {
    lengthLabel.textContent = `${contentInput.value.length.toLocaleString()} / 10,000`;
  };
  const showError = (message) => {
    errorBox.textContent = message;
    errorBox.hidden = !message;
  };
  const labelsFromInput = () => [...new Set(labelsInput.value.split(",").map((item) => item.trim().replace(/^#/, "")).filter(Boolean))];
  const dateLabel = (value) => {
    if (!value) return "";
    const date = new Date(value.replace(" ", "T"));
    if (Number.isNaN(date.getTime())) return "";
    return new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" }).format(date);
  };

  const button = (label, action, ariaLabel, className = "") => {
    const node = document.createElement("button");
    node.type = "button";
    node.className = `note-card__action ${className}`.trim();
    node.dataset.action = action;
    node.setAttribute("aria-label", ariaLabel);
    node.title = ariaLabel;
    node.textContent = label;
    return node;
  };

  const renderNote = (note) => {
    const card = document.createElement("article");
    card.className = `note-card note-card--${note.color || "default"}${note.pinned ? " is-pinned" : ""}`;
    card.dataset.noteId = note.id;

    const head = document.createElement("div");
    head.className = "note-card__head";
    const date = document.createElement("time");
    date.textContent = dateLabel(note.updated_at);
    head.appendChild(date);
    if (view !== "trash") {
      head.appendChild(button(note.pinned ? "◆" : "◇", "pin", note.pinned ? "Unpin note" : "Pin note", note.pinned ? "is-on" : ""));
    }
    card.appendChild(head);

    const openButton = document.createElement("button");
    openButton.type = "button";
    openButton.className = "note-card__open";
    openButton.setAttribute("aria-label", `Open note ${note.title || "Untitled note"}`);
    if (note.title) {
      const title = document.createElement("h2");
      title.className = "note-card__title";
      title.textContent = note.title;
      openButton.appendChild(title);
    }
    if (note.content) {
      const content = document.createElement("p");
      content.className = "note-card__content";
      content.textContent = note.content;
      openButton.appendChild(content);
    }
    if (note.labels?.length) {
      const labels = document.createElement("div");
      labels.className = "note-card__labels";
      note.labels.forEach((value) => {
        const chip = document.createElement("span");
        chip.textContent = value;
        labels.appendChild(chip);
      });
      openButton.appendChild(labels);
    }
    if (!note.title && !note.content && !note.labels?.length) openButton.textContent = "Empty note";
    card.appendChild(openButton);

    const foot = document.createElement("div");
    foot.className = "note-card__foot";
    if (view === "trash") {
      foot.append(button("↶", "restore", "Restore note"), button("×", "permanent", "Delete forever", "is-danger"));
    } else {
      foot.append(
        button("✎", "edit", "Edit note"),
        button(note.archived ? "↥" : "↧", "archive", note.archived ? "Unarchive note" : "Archive note"),
        button("×", "trash", "Move to trash", "is-danger"),
      );
    }
    card.appendChild(foot);
    return card;
  };

  const setViewCounts = (totals) => {
    Object.entries(totals || {}).forEach(([key, value]) => {
      const count = document.querySelector(`.notes-view[data-view="${key}"] span`);
      if (count) count.textContent = value;
    });
  };

  const load = async () => {
    grid.setAttribute("aria-busy", "true");
    try {
      const params = new URLSearchParams({ view });
      if (queryInput.value.trim()) params.set("q", queryInput.value.trim());
      const result = await Ultron.api(`/api/notes?${params}`);
      const notes = result.notes || [];
      notesById = new Map(notes.map((note) => [String(note.id), note]));
      grid.replaceChildren(...notes.map(renderNote));
      document.getElementById("notes-result-count").textContent = `${notes.length} NOTE${notes.length === 1 ? "" : "S"}`;
      empty.hidden = notes.length > 0;
      empty.textContent = queryInput.value.trim()
        ? "No notes match that search."
        : ({ all: "Nothing here yet. Capture a thought before it slips away.", pinned: "Pin a note to keep it close.", archive: "Archived notes will show up here.", trash: "Your trash is empty." }[view]);
      setViewCounts(result.totals);
      if (initialNote && !openedFromUrl) {
        openedFromUrl = true;
        const note = notesById.get(initialNote);
        if (note) openNote(note);
      }
    } catch (error) {
      Ultron.toast(error.message, "error");
    } finally {
      grid.removeAttribute("aria-busy");
    }
  };

  const updateUrl = () => {
    const params = new URLSearchParams();
    if (view !== "all") params.set("view", view);
    if (queryInput.value.trim()) params.set("q", queryInput.value.trim());
    const query = params.toString();
    history.replaceState(null, "", `${window.location.pathname}${query ? `?${query}` : ""}`);
  };

  const openNote = (note = null) => {
    const isTrash = view === "trash";
    idInput.value = note?.id || "";
    titleInput.value = note?.title || "";
    contentInput.value = note?.content || "";
    labelsInput.value = (note?.labels || []).join(", ");
    colorInput.value = note?.color || "default";
    pinnedInput.checked = Boolean(note?.pinned);
    document.getElementById("note-dialog-title").textContent = note ? "Edit note" : "New note";
    document.getElementById("note-dialog-id").textContent = note ? `#${note.id}` : "";
    document.getElementById("note-archive").hidden = !note || isTrash;
    document.getElementById("note-trash").hidden = !note || isTrash;
    document.getElementById("note-restore").hidden = !note || !isTrash;
    document.getElementById("note-permanent-delete").hidden = !note || !isTrash;
    saveButton.hidden = isTrash;
    [titleInput, contentInput, labelsInput, colorInput, pinnedInput].forEach((input) => { input.disabled = isTrash; });
    showError("");
    updateLength();
    Ultron.openDialog(dialog);
    window.setTimeout(() => (note ? contentInput : titleInput).focus(), 20);
  };

  const save = async (event) => {
    event?.preventDefault();
    const payload = {
      title: titleInput.value.trim(), content: contentInput.value,
      labels: labelsFromInput(), color: colorInput.value, pinned: pinnedInput.checked,
    };
    if (!payload.title && !payload.content.trim()) {
      showError("Add a title or some note text first.");
      titleInput.focus();
      return;
    }
    saveButton.disabled = true;
    saveButton.textContent = "Saving…";
    showError("");
    try {
      const noteId = idInput.value;
      await Ultron.api(noteId ? `/api/notes/${noteId}` : "/api/notes", {
        method: noteId ? "PATCH" : "POST", body: payload,
      });
      dialog.close();
      if (!noteId && queryInput.value) {
        queryInput.value = "";
        updateUrl();
      }
      await load();
    } catch (error) {
      showError(error.message);
    } finally {
      saveButton.disabled = false;
      saveButton.textContent = "Save";
    }
  };

  const mutate = async (noteId, action) => {
    const note = notesById.get(String(noteId));
    if (!note) return;
    try {
      if (action === "pin") {
        await Ultron.api(`/api/notes/${noteId}`, { method: "PATCH", body: { pinned: !note.pinned } });
      } else if (action === "archive") {
        await Ultron.api(`/api/notes/${noteId}`, { method: "PATCH", body: { archived: !note.archived } });
      } else if (action === "trash") {
        await Ultron.api(`/api/notes/${noteId}`, { method: "DELETE" });
      } else if (action === "restore") {
        await Ultron.api(`/api/notes/${noteId}/restore`, { method: "POST" });
      } else if (action === "permanent") {
        if (!window.confirm("Delete this note forever? This cannot be undone.")) return;
        await Ultron.api(`/api/notes/${noteId}?permanent=1`, { method: "DELETE" });
      } else if (action === "edit") {
        openNote(note);
        return;
      }
      if (!dialog.open || idInput.value !== String(noteId)) await load();
      else dialog.close(), await load();
    } catch (error) {
      Ultron.toast(error.message, "error");
    }
  };

  document.getElementById("note-new").addEventListener("click", () => openNote());
  form.addEventListener("submit", save);
  contentInput.addEventListener("input", updateLength);
  queryInput.addEventListener("input", () => {
    window.clearTimeout(debounceTimer);
    debounceTimer = window.setTimeout(() => { updateUrl(); load(); }, 180);
  });
  document.getElementById("note-archive").addEventListener("click", async () => mutate(idInput.value, "archive"));
  document.getElementById("note-trash").addEventListener("click", async () => mutate(idInput.value, "trash"));
  document.getElementById("note-restore").addEventListener("click", async () => mutate(idInput.value, "restore"));
  document.getElementById("note-permanent-delete").addEventListener("click", async () => mutate(idInput.value, "permanent"));
  grid.addEventListener("click", (event) => {
    const card = event.target.closest(".note-card");
    if (!card) return;
    const actionButton = event.target.closest("[data-action]");
    if (actionButton) {
      event.stopPropagation();
      mutate(card.dataset.noteId, actionButton.dataset.action);
      return;
    }
    const note = notesById.get(card.dataset.noteId);
    if (note) openNote(note);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "/" && !event.target.matches("input,textarea,[contenteditable=true]")) {
      event.preventDefault();
      queryInput.focus();
    }
  });

  load();
})();
