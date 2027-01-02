(() => {
  const app = document.getElementById("scheduled-tasks-app");
  if (!app || !window.Ultron) return;

  const { api, toast } = window.Ultron;
  const form = document.getElementById("scheduled-task-form");
  const list = document.getElementById("scheduled-task-list");
  const frequency = document.getElementById("task-frequency");
  const filterButtons = [...document.querySelectorAll("[data-task-filter]")];
  const formTitle = document.getElementById("task-form-title");
  const submitButton = document.getElementById("task-submit");
  const resetButton = document.getElementById("task-form-reset");
  const count = document.getElementById("task-count");
  const refreshState = document.getElementById("task-refresh-state");
  const initialTasksNode = document.getElementById("scheduled-tasks-initial");
  let editingId = null;
  let activeFilter = "all";
  let tasks = initialTasksNode ? JSON.parse(initialTasksNode.textContent || "[]") : [];
  let loading = false;
  let notificationTargetHandled = false;
  let renderedTaskSnapshot = "";
  const renderedCards = new Map();
  const renderedTaskVersions = new Map();

  const field = (name) => form.elements.namedItem(name);
  const snapshot = (value) => JSON.stringify(value, (key, item) => {
    if (!item || typeof item !== "object" || Array.isArray(item)) return item;
    return Object.keys(item).sort().reduce((ordered, itemKey) => {
      ordered[itemKey] = item[itemKey];
      return ordered;
    }, {});
  });
  const node = (tag, className = "", text = "") => {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text) element.textContent = text;
    return element;
  };
  const dateLabel = (value, timezone) => {
    if (!value) return "Not scheduled";
    const parsed = new Date(value);
    if (Number.isNaN(parsed.getTime())) return value;
    const parts = Object.fromEntries(new Intl.DateTimeFormat("en-GB", {
      timeZone: timezone, day: "2-digit", month: "short", year: "numeric",
      hour: "2-digit", minute: "2-digit", hourCycle: "h23",
    }).formatToParts(parsed).map((part) => [part.type, part.value]));
    return `${parts.day} ${parts.month} ${parts.year} · ${parts.hour}:${parts.minute}`;
  };
  const scheduleLabel = (task) => {
    const schedule = task.schedule || {};
    if (task.schedule_type === "once") return "One time";
    if (task.schedule_type === "daily") return `Daily at ${schedule.time}`;
    if (task.schedule_type === "weekly") {
      const names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
      return `${schedule.weekdays.map((day) => names[day]).join(", ")} at ${schedule.time}`;
    }
    if (task.schedule_type === "monthly") return `Monthly on day ${schedule.day} at ${schedule.time}`;
    return `Every ${schedule.interval_minutes} minutes`;
  };
  const defaultRunDate = () => {
    const parts = Object.fromEntries(new Intl.DateTimeFormat("en-US", {
      timeZone: "Asia/Jakarta", year: "numeric", month: "2-digit", day: "2-digit",
    }).formatToParts(new Date()).map((part) => [part.type, part.value]));
    return `${parts.year}-${parts.month}-${parts.day}`;
  };
  const dateInput = field("date");
  const timeInput = field("time");
  const datePicker = document.getElementById("task-date-picker");
  const timePicker = document.getElementById("task-time-picker");
  const dateDays = datePicker.querySelector("[data-date-days]");
  const dateMonthLabel = datePicker.querySelector("[data-date-month-label]");
  const timeHours = timePicker.querySelector("[data-time-hours]");
  const timeMinutes = timePicker.querySelector("[data-time-minutes]");
  let calendarMonth = null;
  let pendingHour = 7;
  let pendingMinute = 0;
  const pad = (value) => String(value).padStart(2, "0");
  const dateValue = (date) => `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
  const parseDateValue = (value) => {
    const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value || "");
    return match ? new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3])) : null;
  };
  const closePickers = (restoreFocus = false) => {
    const activeInput = !datePicker.hidden ? dateInput : !timePicker.hidden ? timeInput : null;
    datePicker.hidden = true;
    timePicker.hidden = true;
    dateInput.setAttribute("aria-expanded", "false");
    timeInput.setAttribute("aria-expanded", "false");
    if (restoreFocus) (activeInput || dateInput).focus();
  };

  function renderDateCalendar() {
    if (!calendarMonth) return;
    const year = calendarMonth.getFullYear();
    const month = calendarMonth.getMonth();
    const selected = dateInput.value;
    const minimum = defaultRunDate();
    dateMonthLabel.textContent = new Intl.DateTimeFormat(undefined, {
      month: "long", year: "numeric",
    }).format(calendarMonth);
    dateDays.replaceChildren();
    const first = new Date(year, month, 1);
    const offset = (first.getDay() + 6) % 7;
    for (let index = 0; index < 42; index += 1) {
      const current = new Date(year, month, index - offset + 1);
      const key = dateValue(current);
      const day = node("button", "task-date-day", String(current.getDate()));
      day.type = "button";
      day.dataset.dateValue = key;
      day.setAttribute("aria-label", new Intl.DateTimeFormat(undefined, {
        dateStyle: "full",
      }).format(current));
      day.setAttribute("aria-pressed", String(key === selected));
      if (current.getMonth() !== month) day.classList.add("is-outside");
      if (key === selected) day.classList.add("is-selected");
      if (key < minimum) day.disabled = true;
      dateDays.appendChild(day);
    }
    const monthKey = `${year}-${pad(month + 1)}`;
    datePicker.querySelector('[data-date-month="-1"]').disabled = monthKey <= minimum.slice(0, 7);
  }

  function renderTimeOptions() {
    timeHours.replaceChildren();
    timeMinutes.replaceChildren();
    for (let hour = 0; hour < 24; hour += 1) {
      const option = node("button", "task-time-option", pad(hour));
      option.type = "button";
      option.dataset.timeHour = String(hour);
      option.setAttribute("aria-pressed", String(hour === pendingHour));
      if (hour === pendingHour) option.classList.add("is-selected");
      timeHours.appendChild(option);
    }
    for (let minute = 0; minute < 60; minute += 1) {
      const option = node("button", "task-time-option", pad(minute));
      option.type = "button";
      option.dataset.timeMinute = String(minute);
      option.setAttribute("aria-pressed", String(minute === pendingMinute));
      if (minute === pendingMinute) option.classList.add("is-selected");
      timeMinutes.appendChild(option);
    }
  }

  function openDatePicker() {
    closePickers();
    const selected = parseDateValue(dateInput.value) || parseDateValue(defaultRunDate());
    calendarMonth = new Date(selected.getFullYear(), selected.getMonth(), 1);
    renderDateCalendar();
    datePicker.hidden = false;
    dateInput.setAttribute("aria-expanded", "true");
  }

  function openTimePicker() {
    closePickers();
    const match = /^(\d{2}):(\d{2})$/.exec(timeInput.value);
    pendingHour = match ? Number(match[1]) : 7;
    pendingMinute = match ? Number(match[2]) : 0;
    renderTimeOptions();
    timePicker.hidden = false;
    timeInput.setAttribute("aria-expanded", "true");
  }

  datePicker.addEventListener("click", (event) => {
    const control = event.target.closest("button");
    if (!control) return;
    if (control.dataset.dateMonth) {
      const direction = control.dataset.dateMonth;
      calendarMonth.setMonth(calendarMonth.getMonth() + Number(control.dataset.dateMonth));
      renderDateCalendar();
      datePicker.querySelector(`[data-date-month="${direction}"]`).focus();
    } else if (control.dataset.dateValue) {
      dateInput.value = control.dataset.dateValue;
      closePickers(true);
    } else if (control.hasAttribute("data-date-today")) {
      dateInput.value = defaultRunDate();
      closePickers(true);
    }
  });
  timePicker.addEventListener("click", (event) => {
    const control = event.target.closest("button");
    if (!control) return;
    if (control.dataset.timeHour !== undefined) {
      pendingHour = Number(control.dataset.timeHour);
      renderTimeOptions();
      timeHours.querySelector(`[data-time-hour="${pendingHour}"]`).focus();
    } else if (control.dataset.timeMinute !== undefined) {
      pendingMinute = Number(control.dataset.timeMinute);
      renderTimeOptions();
      timeMinutes.querySelector(`[data-time-minute="${pendingMinute}"]`).focus();
    } else if (control.hasAttribute("data-time-done")) {
      timeInput.value = `${pad(pendingHour)}:${pad(pendingMinute)}`;
      closePickers(true);
    }
  });
  dateInput.addEventListener("click", openDatePicker);
  timeInput.addEventListener("click", openTimePicker);
  document.querySelectorAll("[data-picker-open]").forEach((trigger) => {
    trigger.addEventListener("click", () => {
      (trigger.dataset.pickerOpen === "date" ? openDatePicker : openTimePicker)();
    });
  });
  [dateInput, timeInput].forEach((input) => {
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        (input === dateInput ? openDatePicker : openTimePicker)();
      }
    });
  });
  document.addEventListener("click", (event) => {
    if (!event.target.closest(".task-picker-control")) closePickers();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && (!datePicker.hidden || !timePicker.hidden)) {
      closePickers(true);
    }
  });

  async function openNotificationTarget() {
    const params = new URLSearchParams(window.location.search);
    const taskId = Number(params.get("task"));
    if (!taskId) {
      notificationTargetHandled = true;
      return;
    }
    const card = [...list.querySelectorAll("[data-task-id]")]
      .find((item) => Number(item.dataset.taskId) === taskId);
    const history = card?.querySelector(".task-card__history");
    if (!history) {
      notificationTargetHandled = true;
      return;
    }
    notificationTargetHandled = true;
    const runId = params.get("run");
    history.open = true;
    await history.loadRuns(runId);
    const run = runId && [...history.querySelectorAll("[data-run-id]")]
      .find((item) => item.dataset.runId === runId);
    (run || history).scrollIntoView({ behavior: "smooth", block: "center" });
  }
  const currentStatus = (task) => {
    if (["queued", "running", "retrying"].includes(task.current_run_status)) return "running";
    return task.state;
  };
  const button = (label, action, kind = "") => {
    const element = node("button", `btn btn--small${kind ? ` ${kind}` : ""}`, label);
    element.type = "button";
    element.dataset.action = action;
    return element;
  };

  function showScheduleFields() {
    const kind = frequency.value;
    document.querySelector(".task-date-field").hidden = kind !== "once";
    document.querySelector(".task-weekday-field").hidden = kind !== "weekly";
    document.querySelector(".task-monthday-field").hidden = kind !== "monthly";
    document.querySelector(".task-interval-field").hidden = kind !== "interval";
    document.querySelector(".task-time-field").hidden = kind === "interval";
    field("date").required = kind === "once";
    field("time").required = kind !== "interval";
  }

  function schedulePayload() {
    const kind = field("schedule_type").value;
    if (kind === "once") return { date: field("date").value, time: field("time").value };
    if (kind === "daily") return { time: field("time").value };
    if (kind === "weekly") return {
      time: field("time").value,
      weekdays: [...field("weekdays").selectedOptions].map((option) => Number(option.value)),
    };
    if (kind === "monthly") return { time: field("time").value, day: Number(field("day").value) };
    return { interval_minutes: Number(field("interval_minutes").value) };
  }

  function renderRun(run) {
    const item = node("article", "task-run");
    item.id = `task-run-${run.id}`;
    item.dataset.runId = run.id;
    const heading = node("div", "task-run__head");
    const statusLabels = {
      queued: "Queued", running: "In progress", retrying: "Retrying",
      completed: "Completed", failed: "Failed", cancelled: "Cancelled",
    };
    heading.append(
      node("strong", "", statusLabels[run.status] || "Task run"),
      node("time", "", dateLabel(run.started_at || run.created_at, "UTC")),
    );
    item.appendChild(heading);
    if (run.progress) item.appendChild(node("div", "task-run__body", run.progress));
    if (run.result) item.appendChild(node("div", "task-run__result", run.result));
    const document = run.result?.match(/Saved to Documents as document #(\d+)/);
    const legacyReport = run.result?.match(/Saved to Research as report #(\d+)/);
    if (document || legacyReport) {
      const link = node(
        "a", "btn btn--small",
        document ? "Open in Document Editor" : "Open earlier Research report",
      );
      link.href = document
        ? `/document-editor?doc=${document[1]}`
        : `/research/view/${legacyReport[1]}`;
      item.appendChild(link);
    }
    if (run.error) item.appendChild(node("div", "task-run__body task-run__error", run.error));
    if (["failed", "cancelled"].includes(run.status)) {
      const retry = button("Retry", "retry");
      retry.dataset.runId = run.id;
      item.appendChild(retry);
    }
    return item;
  }

  function initializeHistory(task, history) {
    const historyList = history.querySelector(".task-card__history-list");
    history.loadRuns = async (targetRunId = "") => {
      const targetIsLoaded = targetRunId
        && [...history.querySelectorAll("[data-run-id]")]
          .some((item) => item.dataset.runId === targetRunId);
      if (history.dataset.loaded === "true" && (!targetRunId || targetIsLoaded)) return;
      if (history.loadPromise) return history.loadPromise;
      history.loadPromise = (async () => {
        history.dataset.loaded = "true";
        historyList.replaceChildren();
        try {
          const query = targetRunId ? `?run=${encodeURIComponent(targetRunId)}` : "";
          const response = await api(`/api/scheduled-tasks/${task.id}${query}`);
          const runs = response.task.runs || [];
          if (!runs.length) historyList.appendChild(node("p", "task-muted", "No executions yet."));
          runs.forEach((run) => historyList.appendChild(renderRun(run)));
        } catch (error) {
          history.dataset.loaded = "false";
          historyList.appendChild(node("p", "task-run__error", error.message));
        } finally {
          history.loadPromise = null;
        }
      })();
      return history.loadPromise;
    };
    history.addEventListener("toggle", () => {
      if (!history.open) return;
      const params = new URLSearchParams(window.location.search);
      const targetRunId = Number(params.get("task")) === task.id ? params.get("run") : "";
      history.loadRuns(targetRunId || "");
    });
  }

  function renderTask(task) {
    const status = currentStatus(task);
    const card = node("article", "panel task-card");
    card.dataset.taskId = task.id;
    card.dataset.status = status;
    const head = node("div", "task-card__head");
    const details = node("div", "task-card__title");
    details.append(node("h3", "", task.title), node("p", "", task.instruction));
    const statusLabel = status === "running"
      ? "In progress"
      : status.charAt(0).toUpperCase() + status.slice(1);
    head.append(details, node("span", `task-state task-state--${status}`, statusLabel));
    card.appendChild(head);

    const meta = node("div", "task-card__meta");
    meta.append(
      node("span", "", scheduleLabel(task)),
      node("span", "", task.next_run_at
        ? `Next: ${dateLabel(task.next_run_at, task.timezone)}`
        : task.state === "completed" ? "No future runs" : "Next run is not set"),
      node("span", "", task.timezone),
    );
    if (task.last_run_at) meta.append(node("span", "", `Last run: ${dateLabel(task.last_run_at, "UTC")}`));
    card.appendChild(meta);
    if (status === "running" && task.current_progress) {
      card.appendChild(node("div", "task-card__progress", task.current_progress));
    }

    const actions = node("div", "task-card__actions");
    actions.appendChild(button("Run now", "run-now"));
    if (task.state === "paused") actions.appendChild(button("Resume", "resume"));
    else if (task.state === "active") actions.appendChild(button("Pause", "pause"));
    actions.appendChild(button("Edit", "edit"));
    if (status === "running") actions.appendChild(button("Cancel run", "cancel"));
    actions.appendChild(button("Delete", "delete", "btn--danger"));
    card.appendChild(actions);

    const history = node("details", "task-card__history");
    const summary = node("summary", "", "Execution history");
    history.appendChild(summary);
    const historyList = node("div", "task-card__history-list");
    history.appendChild(historyList);
    initializeHistory(task, history);
    card.appendChild(history);
    return card;
  }

  function hydrateInitialCards() {
    const taskById = new Map(tasks.map((task) => [String(task.id), task]));
    list.querySelectorAll(".task-card[data-task-id]").forEach((card) => {
      const id = card.dataset.taskId;
      const task = taskById.get(id);
      if (!task) return;
      renderedCards.set(id, card);
      renderedTaskVersions.set(id, snapshot(task));
      const next = card.querySelector("[data-task-next]");
      if (next) {
        const nextLabel = task.next_run_at
          ? `Next: ${dateLabel(task.next_run_at, task.timezone)}`
          : task.state === "completed" ? "No future runs" : "Next run is not set";
        if (next.textContent.trim() !== nextLabel) next.textContent = nextLabel;
      }
      const lastRun = card.querySelector("[data-task-last-run]");
      if (lastRun && task.last_run_at) {
        const lastLabel = `Last run: ${dateLabel(task.last_run_at, "UTC")}`;
        if (lastRun.textContent.trim() !== lastLabel) lastRun.textContent = lastLabel;
      }
      const status = currentStatus(task);
      if (card.dataset.status !== status) updateTaskCard(card, task);
      const history = card.querySelector(".task-card__history");
      if (history) initializeHistory(task, history);
    });
  }

  function updateTaskCard(card, task) {
    const status = currentStatus(task);
    card.dataset.status = status;
    const details = card.querySelector(".task-card__title");
    const heading = details.querySelector("h3");
    const instruction = details.querySelector("p");
    if (heading.textContent !== task.title) heading.textContent = task.title;
    if (instruction.textContent !== task.instruction) instruction.textContent = task.instruction;
    const badge = card.querySelector(".task-state");
    badge.className = `task-state task-state--${status}`;
    const statusLabel = status === "running"
      ? "In progress"
      : status.charAt(0).toUpperCase() + status.slice(1);
    if (badge.textContent !== statusLabel) badge.textContent = statusLabel;
    const meta = card.querySelector(".task-card__meta");
    const metaNodes = [
      node("span", "", scheduleLabel(task)),
      node("span", "", task.next_run_at
        ? `Next: ${dateLabel(task.next_run_at, task.timezone)}`
        : task.state === "completed" ? "No future runs" : "Next run is not set"),
      node("span", "", task.timezone),
    ];
    if (task.last_run_at) metaNodes.push(node("span", "", `Last run: ${dateLabel(task.last_run_at, "UTC")}`));
    meta.replaceChildren(...metaNodes);
    let progress = card.querySelector(".task-card__progress");
    if (status === "running" && task.current_progress) {
      if (!progress) {
        progress = node("div", "task-card__progress");
        card.insertBefore(progress, card.querySelector(".task-card__actions"));
      }
      if (progress.textContent !== task.current_progress) progress.textContent = task.current_progress;
    } else if (progress) {
      progress.remove();
    }
    const actions = card.querySelector(".task-card__actions");
    const actionNodes = [button("Run now", "run-now")];
    if (task.state === "paused") actionNodes.push(button("Resume", "resume"));
    else if (task.state === "active") actionNodes.push(button("Pause", "pause"));
    actionNodes.push(button("Edit", "edit"));
    if (status === "running") actionNodes.push(button("Cancel run", "cancel"));
    actionNodes.push(button("Delete", "delete", "btn--danger"));
    actions.replaceChildren(...actionNodes);
  }

  function render() {
    const visible = tasks.filter((task) => activeFilter === "all" || currentStatus(task) === activeFilter);
    const taskIds = new Set(tasks.map((task) => String(task.id)));
    const visibleIds = new Set(visible.map((task) => String(task.id)));
    renderedCards.forEach((card, id) => {
      if (!taskIds.has(id)) {
        card.remove();
        renderedCards.delete(id);
        renderedTaskVersions.delete(id);
      } else {
        card.hidden = !visibleIds.has(id);
      }
    });

    if (!visible.length) {
      let empty = list.querySelector(".task-empty");
      if (!empty) {
        empty = node("div", "panel task-empty");
        list.appendChild(empty);
      }
      empty.textContent = activeFilter === "all" ? "No scheduled tasks yet." : `No ${activeFilter} tasks.`;
    } else {
      list.querySelector(".task-empty")?.remove();
      let position = list.firstElementChild;
      visible.forEach((task) => {
        const id = String(task.id);
        const taskSnapshot = snapshot(task);
        let card = renderedCards.get(id);
        if (!card) {
          card = renderTask(task);
          renderedCards.set(id, card);
          renderedTaskVersions.set(id, taskSnapshot);
        } else if (renderedTaskVersions.get(id) !== taskSnapshot) {
          updateTaskCard(card, task);
          renderedTaskVersions.set(id, taskSnapshot);
        }
        card.hidden = false;
        if (card !== position) list.insertBefore(card, position);
        position = card.nextElementSibling;
      });
    }
    const active = tasks.filter((task) => ["active", "running"].includes(currentStatus(task))).length;
    count.textContent = `${tasks.length} ${tasks.length === 1 ? "TASK" : "TASKS"} · ${active} ACTIVE`;
  }

  async function refresh() {
    if (loading || document.hidden) return;
    loading = true;
    try {
      const result = await api("/api/scheduled-tasks");
      tasks = result.tasks || [];
      const taskSnapshot = snapshot(tasks);
      if (taskSnapshot !== renderedTaskSnapshot) {
        render();
        renderedTaskSnapshot = taskSnapshot;
      }
      if (!notificationTargetHandled) await openNotificationTarget();
      refreshState.textContent = `Updated ${new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
    } catch (error) {
      refreshState.textContent = "Status unavailable";
      toast(error.message, "error");
    } finally {
      loading = false;
    }
  }

  function resetForm() {
    editingId = null;
    form.reset();
    field("timezone").value = "Asia/Jakarta";
    field("date").value = defaultRunDate();
    field("time").value = "07:00";
    field("weekdays").querySelector('option[value="4"]').selected = true;
    frequency.value = "once";
    showScheduleFields();
    formTitle.textContent = "Create scheduled task";
    submitButton.textContent = "Create task";
    resetButton.hidden = true;
  }

  function editTask(task) {
    editingId = task.id;
    field("title").value = task.title;
    field("instruction").value = task.instruction;
    field("schedule_type").value = task.schedule_type;
    field("timezone").value = task.timezone;
    const schedule = task.schedule;
    if (schedule.time) field("time").value = schedule.time;
    if (schedule.date) field("date").value = schedule.date;
    if (schedule.day) field("day").value = schedule.day;
    if (schedule.interval_minutes) field("interval_minutes").value = schedule.interval_minutes;
    if (schedule.weekdays) {
      [...field("weekdays").options].forEach((option) => {
        option.selected = schedule.weekdays.includes(Number(option.value));
      });
    }
    showScheduleFields();
    formTitle.textContent = `Edit: ${task.title}`;
    submitButton.textContent = "Save changes";
    resetButton.hidden = false;
    form.scrollIntoView({ behavior: "smooth", block: "start" });
    field("title").focus();
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!form.reportValidity()) return;
    const kind = field("schedule_type").value;
    if (kind === "once" && !dateInput.value) {
      toast("Choose a run date.");
      openDatePicker();
      return;
    }
    if (kind !== "interval" && !timeInput.value) {
      toast("Choose a local time.");
      openTimePicker();
      return;
    }
    const payload = {
      title: field("title").value.trim(),
      instruction: field("instruction").value.trim(),
      schedule_type: field("schedule_type").value,
      schedule: schedulePayload(),
      timezone: field("timezone").value,
    };
    submitButton.disabled = true;
    try {
      await api(editingId ? `/api/scheduled-tasks/${editingId}` : "/api/scheduled-tasks", {
        method: editingId ? "PATCH" : "POST", body: payload,
      });
      toast(editingId ? "Scheduled task updated." : "Scheduled task created.");
      resetForm();
      await refresh();
    } catch (error) {
      toast(error.message, "error");
    } finally {
      submitButton.disabled = false;
    }
  });

  list.addEventListener("click", async (event) => {
    const control = event.target.closest("[data-action]");
    if (!control) return;
    const card = control.closest("[data-task-id]");
    const task = tasks.find((item) => item.id === Number(card?.dataset.taskId));
    if (!task) return;
    const action = control.dataset.action;
    try {
      if (action === "edit") return editTask(task);
      if (action === "delete" && !window.confirm(`Delete “${task.title}” and its execution history?`)) return;
      if (action === "retry") {
        await api(`/api/scheduled-tasks/${task.id}/runs/${control.dataset.runId}/retry`, { method: "POST" });
      } else if (action === "delete") {
        await api(`/api/scheduled-tasks/${task.id}`, { method: "DELETE" });
      } else {
        await api(`/api/scheduled-tasks/${task.id}/${action}`, { method: "POST" });
      }
      toast(action === "run-now" ? "Task queued to run." : `Task ${action === "cancel" ? "cancellation requested" : `${action}d`}.`);
      await refresh();
    } catch (error) {
      toast(error.message, "error");
    }
  });

  frequency.addEventListener("change", showScheduleFields);
  resetButton.addEventListener("click", resetForm);
  filterButtons.forEach((control) => control.addEventListener("click", () => {
    activeFilter = control.dataset.taskFilter;
    filterButtons.forEach((item) => item.classList.toggle("is-active", item === control));
    render();
  }));
  if (!field("date").value) field("date").value = defaultRunDate();
  if (!field("time").value) field("time").value = "07:00";
  showScheduleFields();
  hydrateInitialCards();
  renderedTaskSnapshot = snapshot(tasks);
  refresh();
  window.setInterval(refresh, 10000);
})();
