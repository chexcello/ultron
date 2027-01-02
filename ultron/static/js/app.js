/* ============================================================
   ultron — shared application behavior
   ============================================================ */

const Ultron = (() => {
  async function api(url, options = {}) {
    const { method = "GET", body = null, headers: customHeaders, ...rest } = options;
    const headers = new Headers(customHeaders || {});
    let payload = body;

    if (body !== null && body !== undefined && !(body instanceof FormData)) {
      headers.set("Content-Type", "application/json");
      payload = JSON.stringify(body);
    }

    const response = await fetch(url, { method, headers, body: payload, ...rest });
    const text = await response.text();
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        data = text;
      }
    }

    if (!response.ok) {
      const message =
        (data && typeof data === "object" && data.error) ||
        (typeof data === "string" && data) ||
        `Request failed (${response.status}).`;
      const error = new Error(message);
      error.status = response.status;
      error.data = data;
      throw error;
    }

    return data;
  }

  function toast(message, kind = "success") {
    const host = document.getElementById("toasts");
    if (!host) return;

    const toastEl = document.createElement("div");
    toastEl.className = `toast toast--${kind}`;

    const glyph = document.createElement("span");
    glyph.className = "toast__icon";
    glyph.textContent = kind === "error" ? "!" : "✓";

    const text = document.createElement("span");
    text.className = "toast__text";
    text.textContent = message;

    toastEl.append(glyph, text);
    host.appendChild(toastEl);

    const remove = () => {
      toastEl.classList.add("is-hiding");
      window.setTimeout(() => toastEl.remove(), 200);
    };
    window.setTimeout(remove, kind === "error" ? 6000 : 3800);
    toastEl.addEventListener("click", remove);
  }

  function openDialog(dialog) {
    if (!dialog || typeof dialog.showModal !== "function") return;
    if (!dialog.open) dialog.showModal();
  }

  function closeDialog(dialog) {
    if (dialog && dialog.open) dialog.close();
  }

  function setSidebar(open) {
    const sidebar = document.getElementById("sidebar");
    const scrim = document.getElementById("sidebar-scrim");
    const toggle = document.getElementById("sidebar-toggle");
    if (!sidebar || !scrim || !toggle) return;

    sidebar.classList.toggle("is-open", open);
    scrim.hidden = !open;
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
    document.body.classList.toggle("nav-open", open);
  }

  function initSidebar() {
    const toggle = document.getElementById("sidebar-toggle");
    const scrim = document.getElementById("sidebar-scrim");
    const sidebar = document.getElementById("sidebar");

    if (toggle) {
      toggle.addEventListener("click", () => {
        setSidebar(!sidebar.classList.contains("is-open"));
      });
    }
    if (scrim) {
      scrim.addEventListener("click", () => setSidebar(false));
    }
    if (sidebar) {
      sidebar.querySelectorAll("a").forEach((link) => {
        link.addEventListener("click", () => setSidebar(false));
      });
    }

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && sidebar.classList.contains("is-open")) {
        setSidebar(false);
        toggle?.focus();
      }
    });

    window.addEventListener("resize", () => {
      if (window.innerWidth > 1024) setSidebar(false);
    });
  }

  function initDialogBehavior() {
    document.querySelectorAll("dialog").forEach((dialog) => {
      dialog.addEventListener("click", (event) => {
        if (event.target === dialog) dialog.close();
      });
    });

    document.addEventListener("click", (event) => {
      const opener = event.target.closest("[data-dialog-open]");
      if (opener) {
        openDialog(document.getElementById(opener.dataset.dialogOpen));
      }

      const closer = event.target.closest("[data-dialog-close]");
      if (closer) {
        closeDialog(closer.closest("dialog"));
      }
    });
  }

  function initFlash() {
    document.querySelectorAll(".flash").forEach((flash) => {
      const dismiss = () => {
        flash.classList.add("is-hiding");
        window.setTimeout(() => flash.remove(), 200);
      };

      flash.querySelector(".flash__close")?.addEventListener("click", dismiss);
      window.setTimeout(dismiss, 6500);
    });
  }

  function initEngineStatus() {
    const dot = document.getElementById("engine-dot");
    const state = document.getElementById("engine-state");
    if (!dot || !state) return;

    const render = (data) => {
      dot.classList.remove("status-dot--idle", "status-dot--online", "status-dot--offline");
      if (data.available) {
        dot.classList.add("status-dot--online");
        state.textContent = `Ollama online · ${data.models.length} model${data.models.length === 1 ? "" : "s"}`;
        state.classList.add("is-online");
        state.classList.remove("is-offline");
        state.title = data.models.length ? data.models.join(", ") : "No models installed yet.";
      } else {
        dot.classList.add("status-dot--offline");
        state.textContent = "Ollama offline";
        state.classList.add("is-offline");
        state.classList.remove("is-online");
        state.title = data.error || "Start Ollama with: ollama serve";
      }
    };

    fetch("/api/ollama/status", { headers: { Accept: "application/json" } })
      .then((response) => {
        if (!response.ok) throw new Error();
        return response.json();
      })
      .then(render)
      .catch(() => {
        dot.classList.remove("status-dot--idle", "status-dot--online");
        dot.classList.add("status-dot--offline");
        state.textContent = "Status unavailable";
        state.classList.add("is-offline");
      });
  }

  function initNotifications() {
    const center = document.getElementById("notification-center");
    const toggle = document.getElementById("notification-toggle");
    const panel = document.getElementById("notification-panel");
    const count = document.getElementById("notification-count");
    const list = document.getElementById("notification-list");
    const readAll = document.getElementById("notification-read-all");
    const desktop = document.getElementById("notification-desktop");
    if (!center || !toggle || !panel || !list) return;

    const notificationTarget = new URLSearchParams(window.location.search).get("notification");
    let notificationTargetHandled = false;
    let loading = false;
    let refreshTimer = null;
    let markdownLoadPromise = null;
    let notified = new Set();
    try {
      const saved = JSON.parse(localStorage.getItem("ultron-notified-notifications") || "[]");
      if (Array.isArray(saved)) notified = new Set(saved.filter((item) => typeof item === "string"));
    } catch {
      localStorage.removeItem("ultron-notified-notifications");
    }
    const ensureMarkdown = () => {
      if (window.UltronMarkdown) return Promise.resolve();
      if (markdownLoadPromise) return markdownLoadPromise;
      markdownLoadPromise = new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = "/static/js/markdown.js?v=4";
        script.onload = resolve;
        script.onerror = () => reject(new Error("Markdown rendering could not be loaded."));
        document.head.appendChild(script);
      }).catch((error) => {
        markdownLoadPromise = null;
        throw error;
      });
      return markdownLoadPromise;
    };
    const updateCount = (unread) => {
      count.textContent = unread > 99 ? "99+" : String(unread);
      count.hidden = unread < 1;
      toggle.setAttribute("aria-label", unread ? `Notifications, ${unread} unread` : "Notifications");
    };

    const render = (notifications) => {
      list.replaceChildren();
      if (!notifications.length) {
        const empty = document.createElement("p");
        empty.className = "notification-empty";
        empty.textContent = "No reminders yet.";
        list.appendChild(empty);
        return;
      }
      notifications.forEach((item) => {
        const card = document.createElement("article");
        card.className = `notification-item${item.read_at ? "" : " is-unread"}`;
        card.dataset.notificationId = String(item.id);
        const heading = document.createElement("div");
        heading.className = "notification-item__head";
        const title = document.createElement("strong");
        title.textContent = item.task_title || item.title;
        const status = document.createElement("span");
        status.className = "notification-item__status";
        status.textContent = item.source_type === "task"
          ? item.title.replace(/^Scheduled task\s*/i, "")
          : "Reminder";
        heading.append(title, status);
        const message = document.createElement("div");
        message.className = "notification-item__summary";
        const summary = item.summary || item.message || "";
        if (window.UltronMarkdown) {
          window.UltronMarkdown.render(message, summary, { images: false });
        } else {
          message.textContent = summary;
        }
        const meta = document.createElement("small");
        meta.textContent = `${item.source_type} · ${item.due_at}`;
        card.append(heading, message, meta);
        list.appendChild(card);
      });
    };

    const refresh = async (notify = true) => {
      if (loading) return;
      loading = true;
      try {
        const targetQuery = /^\d+$/.test(notificationTarget || "")
          ? `?notification=${encodeURIComponent(notificationTarget)}`
          : "";
        const result = await api(`/api/notifications${targetQuery}`);
        const notifications = result.notifications || [];
        if (notifications.length && !window.UltronMarkdown) {
          try {
            await ensureMarkdown();
          } catch (error) {
            console.error(error);
          }
        }
        render(notifications);
        updateCount(result.unread || 0);
        if (notificationTarget && !notificationTargetHandled) {
          panel.hidden = false;
          toggle.setAttribute("aria-expanded", "true");
          const targetCard = [...list.querySelectorAll(".notification-item")]
            .find((card) => card.dataset.notificationId === notificationTarget);
          if (targetCard) {
            targetCard.classList.add("is-targeted");
            targetCard.scrollIntoView({ block: "nearest" });
          }
          notificationTargetHandled = true;
        }
        if (notify) {
          (result.new || []).forEach((item) => {
            const notificationKey = `${item.source_type}:${item.id}`;
            if (notified.has(notificationKey)) return;
            notified.add(notificationKey);
            localStorage.setItem(
              "ultron-notified-notifications",
              JSON.stringify([...notified].slice(-100)),
            );
            toast(`${item.title}: ${item.message}`, "success");
            if (window.Notification && Notification.permission === "granted" && localStorage.getItem("ultron-desktop-notifications") === "1") {
              const logo = document.querySelector('link[rel="icon"]')?.href || "/static/img/favicon.svg";
              const desktopNotification = new Notification(item.task_title || item.title, {
                body: item.message,
                tag: `ultron-${notificationKey}`,
                icon: logo,
                badge: logo,
              });
              desktopNotification.onclick = async () => {
                window.focus();
                desktopNotification.close();
                try {
                  await api(item.read_url || `/api/notifications/${item.id}/read`, { method: "POST" });
                } finally {
                  window.location.assign(item.href);
                }
              };
            }
          });
        }
      } catch {
        /* Reminders stay local; retry on the next poll if this request fails. */
      } finally {
        loading = false;
      }
    };

    toggle.addEventListener("click", () => {
      const opening = panel.hidden;
      panel.hidden = !opening;
      toggle.setAttribute("aria-expanded", String(opening));
      if (opening) refresh(false);
    });
    document.addEventListener("click", (event) => {
      if (!center.contains(event.target)) {
        panel.hidden = true;
        toggle.setAttribute("aria-expanded", "false");
      }
    });
    readAll.addEventListener("click", async () => {
      try {
        await api("/api/notifications/read-all", { method: "POST" });
        await refresh(false);
      } catch (error) {
        toast(error.message, "error");
      }
    });
    if (!window.Notification) {
      desktop.hidden = true;
    } else {
      desktop.addEventListener("click", async () => {
        if (Notification.permission === "granted") {
          localStorage.setItem("ultron-desktop-notifications", "1");
          toast("Desktop notifications enabled.");
          return;
        }
        const permission = await Notification.requestPermission();
        if (permission === "granted") {
          localStorage.setItem("ultron-desktop-notifications", "1");
          toast("Desktop notifications enabled.");
        } else {
          toast("Desktop notification permission was not granted.", "error");
        }
      });
      if (Notification.permission === "granted" && localStorage.getItem("ultron-desktop-notifications") === "1") {
        desktop.textContent = "Desktop notifications enabled";
      }
    }
    const scheduleRefresh = () => {
      window.clearTimeout(refreshTimer);
      refreshTimer = window.setTimeout(() => {
        refresh(!notificationTarget);
        scheduleRefresh();
      }, document.hidden ? 30000 : 5000);
    };
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) refresh();
      scheduleRefresh();
    });
    window.addEventListener("focus", () => refresh());
    refresh();
    scheduleRefresh();
  }

  document.addEventListener("DOMContentLoaded", () => {
    initSidebar();
    initDialogBehavior();
    initFlash();
    initEngineStatus();
    initNotifications();
  });

  return { api, toast, openDialog, closeDialog, setSidebar };
})();

window.Ultron = Ultron;
