/* Dedicated deep research page. */

(() => {
  const app = document.getElementById("research-app");
  if (!app) return;

  const form = document.getElementById("research-form");
  const question = document.getElementById("research-question");
  const submit = document.getElementById("research-submit");
  const result = document.getElementById("research-result");
  const title = document.getElementById("research-title");
  const status = document.getElementById("research-status");
  const report = document.getElementById("research-report");
  const stop = document.getElementById("research-stop");
  const newButton = document.getElementById("research-new");
  const deleteButton = document.getElementById("research-delete");
  const exportMarkdown = document.getElementById("research-export-md");
  const exportDocx = document.getElementById("research-export-docx");
  const printButton = document.getElementById("research-print");
  const editButton = document.getElementById("research-edit");
  const openWebsite = document.getElementById("research-open-website");
  const exportHtml = document.getElementById("research-export-html");
  const editWebsite = document.getElementById("research-edit-website");
  const buildWebsite = document.getElementById("research-build-website");
  const openTabButton = document.getElementById("research-open-tab");
  const siteEditor = document.getElementById("research-site-editor");
  const siteSource = document.getElementById("research-site-source");
  const siteSave = document.getElementById("research-site-save");
  const toc = document.getElementById("research-toc");
  const list = document.getElementById("research-list");
  const listEmpty = document.getElementById("research-list-empty");
  const count = document.getElementById("research-count");
  const moreMenu = document.getElementById("research-more");
  let controller = null;
  let currentReportId = null;
  let reportContent = "";
  let currentWebsiteHtml = "";
  let websiteAvailable = false;
  let renderTimer = null;
  let pendingReport = "";
  let renderedStream = false;

  const refreshReports = async () => {
    const result = await Ultron.api("/api/research-reports");
    list.replaceChildren();
    count.textContent = String(result.reports.length);
    listEmpty.hidden = result.reports.length > 0;
    result.reports.forEach((item) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = `research-library__item${item.id === currentReportId ? " is-active" : ""}`;
      button.dataset.reportId = item.id;
      const name = document.createElement("strong");
      name.textContent = item.title;
      button.title = item.title;
      const date = document.createElement("time");
      date.textContent = item.created_at;
      button.append(name, date);
      button.addEventListener("click", () => loadReport(item.id));
      list.appendChild(button);
    });
  };

  const loadReport = async (id) => {
    const data = await Ultron.api(`/api/research-reports/${id}`);
    const saved = data.report;
    currentReportId = saved.id;
    currentWebsiteHtml = "";
    websiteAvailable = Boolean(saved.website_ready);
    title.textContent = saved.title;
    question.value = saved.prompt;
    status.textContent = `Saved report · ${saved.created_at}`;
    showReport(saved.content);
    result.hidden = false;
    deleteButton.hidden = false;
    newButton.hidden = false;
    showSavedReportActions(saved.id, websiteAvailable);
    const onReportPage = window.location.pathname.startsWith('/research/view/');
    if (!onReportPage) history.replaceState(null, "", `/research?report=${saved.id}`);
    await refreshReports();
  };

  const showPreview = app.dataset.preview !== "0";
  const showReport = (text) => {
    reportContent = text;
    if (!showPreview) return;
    if (window.UltronMarkdown) window.UltronMarkdown.render(report, text, { citations: true });
    else report.textContent = text;
    makeReferencesExpandable();
    updateContents();
  };

  const makeReferencesExpandable = () => {
    const heading = [...report.querySelectorAll("h2")].find((item) =>
      /^(sources|references|bibliography)$/i.test(item.textContent.trim())
    );
    if (!heading) return;
    const details = document.createElement("details");
    details.className = "research-references";
    const summary = document.createElement("summary");
    summary.textContent = heading.textContent;
    const content = document.createElement("div");
    content.className = "research-references__content";
    details.append(summary, content);
    let node = heading.nextElementSibling;
    heading.remove();
    while (node && !/^H[12]$/.test(node.tagName)) {
      const next = node.nextElementSibling;
      content.appendChild(node);
      node = next;
    }
    report.insertBefore(details, node);
  };

  const updateContents = () => {
    const headings = [...report.querySelectorAll("h2, h3")];
    report.querySelectorAll("li").forEach((item) => {
      const source = item.querySelector("a")?.textContent.trim().match(/^S(\d+)$/);
      if (source) item.id = `source-s${source[1]}`;
    });
    toc.replaceChildren();
    toc.hidden = headings.length === 0;
    if (!headings.length) return;

    const label = document.createElement("span");
    label.className = "research-toc__title";
    label.textContent = "ON THIS PAGE";
    toc.appendChild(label);
    const links = document.createElement("div");
    links.className = "research-toc__links";
    const usedIds = new Set();
    headings.forEach((heading, index) => {
      const base = heading.textContent.toLowerCase()
        .normalize("NFKD").replace(/[\u0300-\u036f]/g, "")
        .replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || `section-${index + 1}`;
      let id = base;
      let suffix = 2;
      while (usedIds.has(id)) id = `${base}-${suffix++}`;
      usedIds.add(id);
      heading.id = id;
      const link = document.createElement("a");
      link.className = `research-toc__link${heading.tagName === "H3" ? " research-toc__link--nested" : ""}`;
      link.href = `#${id}`;
      link.textContent = heading.textContent;
      links.appendChild(link);
    });
    toc.appendChild(links);
  };

  const setHidden = (el, hidden) => { if (el) el.hidden = hidden; };
  const showSavedReportActions = (id, websiteReady) => {
    const exportUrl = (format) => `/api/research-reports/${id}/export?format=${format}`;
    exportMarkdown.href = exportUrl("markdown");
    exportMarkdown.download = "";
    exportDocx.href = exportUrl("docx");
    exportDocx.download = "";
    exportHtml.href = exportUrl("html");
    openWebsite.href = `/research/website/${id}`;

    // Primary actions
    setHidden(openWebsite, !websiteReady);
    setHidden(buildWebsite, false);
    buildWebsite.textContent = websiteReady ? "Rebuild website" : "Build website";

    // Secondary actions in "More"
    const onReportPage = window.location.pathname.startsWith('/research/view/');
    setHidden(exportMarkdown, false);
    setHidden(exportDocx, false);
    setHidden(printButton, false);
    setHidden(editButton, false);
    setHidden(openTabButton, onReportPage);
    setHidden(exportHtml, !websiteReady);
    setHidden(editWebsite, !websiteReady);
    setHidden(newButton, false);
    setHidden(deleteButton, false);
    if (moreMenu) moreMenu.hidden = false;
  };

  const readEventStream = async (response, onEvent) => {
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    const dispatch = async (raw) => {
      const eventName = raw.match(/^event:\s*(.+)$/m)?.[1]?.trim();
      const dataText = raw.split("\n").filter((line) => line.startsWith("data:"))
        .map((line) => line.slice(5).trimStart()).join("\n");
      if (!eventName || !dataText) return;
      let data;
      try {
        data = JSON.parse(dataText);
      } catch (error) {
        if (error instanceof SyntaxError) return;
        throw error;
      }
      await onEvent(eventName, data);
    };
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let boundary = buffer.indexOf("\n\n");
      while (boundary !== -1) {
        await dispatch(buffer.slice(0, boundary));
        buffer = buffer.slice(boundary + 2);
        boundary = buffer.indexOf("\n\n");
      }
    }
    buffer += decoder.decode();
    if (buffer.trim()) await dispatch(buffer);
  };

  // While streaming, move the report's opening "# Heading" into the header so
  // the page shows one title, matching how the finished report is saved.
  const showStreamingReport = (text) => {
    const match = text.match(/^\s*#[ \t]+([^\n]+?)[ \t#]*\n/);
    if (match) {
      const heading = match[1].replace(/[*_`]+/g, "").trim();
      if (heading) {
        title.textContent = heading;
        if (showPreview) showReport(text.slice(match[0].length).replace(/^\n+/, ""));
        return;
      }
    }
    if (/^\s*#[ \t]/.test(text) && !text.includes("\n")) return;
    if (showPreview) showReport(text);
  };

  const flushStreamingReport = () => {
    if (renderTimer) window.clearTimeout(renderTimer);
    renderTimer = null;
    if (pendingReport) {
      showStreamingReport(pendingReport);
      pendingReport = "";
      renderedStream = true;
    }
  };

  const queueStreamingReport = (text) => {
    pendingReport = text;
    if (renderTimer) return;
    const delay = renderedStream ? 180 : 0;
    renderTimer = window.setTimeout(flushStreamingReport, delay);
  };

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (controller) return;
    const prompt = question.value.trim();
    if (!prompt) return;

    controller = new AbortController();
    submit.disabled = true;
    stop.hidden = false;
    result.hidden = false;
    title.textContent = "Researching…";
    status.textContent = "Starting research…";
    report.replaceChildren();
    toc.replaceChildren();
    toc.hidden = true;
    renderedStream = false;
    pendingReport = "";
    [exportMarkdown, exportDocx, exportHtml, printButton, editButton, openWebsite, editWebsite, buildWebsite, openTabButton, newButton, deleteButton]
      .forEach((button) => { if (button) button.hidden = true; });
    buildWebsite.disabled = false;
    let received = "";
    currentReportId = null;
    deleteButton.hidden = true;
    newButton.hidden = true;
    history.replaceState(null, "", "/research");

    try {
      const response = await fetch("/api/research", {
        method: "POST",
        signal: controller.signal,
        headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
        body: JSON.stringify({ prompt, model: app.dataset.model }),
      });
      if (!response.ok) {
        let message = `Research request failed (${response.status}).`;
        try { message = (await response.json()).error || message; } catch { /* retain fallback */ }
        throw new Error(message);
      }
      if (!response.body) throw new Error("Streaming is not supported by this browser.");

      let completed = false;
      await readEventStream(response, async (eventName, data) => {
        if (eventName === "status") status.textContent = data.message || "Researching…";
        if (eventName === "website_progress") {
          status.textContent = `Building the standalone website… ${Number(data.characters || 0).toLocaleString()} characters generated`;
        }
        if (eventName === "website_error") status.textContent = `Website build failed: ${data.error || "Try building it again."}`;
        if (eventName === "token") {
          received += data.token || "";
          queueStreamingReport(received);
        }
        if (eventName === "error") throw new Error(data.error || "Research failed.");
        if (eventName === "done") {
          completed = true;
          received = data.content || received;
          currentReportId = data.report_id;
          currentWebsiteHtml = "";
          websiteAvailable = Boolean(data.website_ready);
          flushStreamingReport();
          if (data.title) title.textContent = data.title;
          showReport(received);
          status.textContent = data.website_ready
            ? "Research report and website saved."
            : `Research report saved. Website unavailable: ${data.website_error || "Build it again when ready."}`;
          deleteButton.hidden = false;
          showSavedReportActions(data.report_id, Boolean(data.website_ready));
          history.replaceState(null, "", `/research?report=${data.report_id}`);
        }
        if (eventName === "report_saved") {
          currentReportId = data.report_id;
          websiteAvailable = false;
          currentWebsiteHtml = "";
          deleteButton.hidden = false;
          newButton.hidden = false;
          showSavedReportActions(data.report_id, false);
          history.replaceState(null, "", `/research?report=${data.report_id}`);
          refreshReports().catch((error) => {
            status.textContent = `Report saved, but the report list could not be refreshed: ${error.message}`;
          });
        }
      });
      if (!completed) throw new Error("Research stopped before the report was complete.");
    } catch (error) {
      status.textContent = error.name === "AbortError"
        ? (currentReportId ? "Website build stopped. The saved research report is still available." : "Research stopped.")
        : error.message;
    } finally {
      controller = null;
      submit.disabled = false;
      stop.hidden = true;
    }
  });

  stop.addEventListener("click", () => controller?.abort());
  printButton.addEventListener("click", () => window.print());
  if (openTabButton) {
    openTabButton.addEventListener("click", () => {
      if (!currentReportId) return;
      window.open(`/research/view/${currentReportId}`, "_blank", "noopener,noreferrer");
    });
  }
  // Close the "More" menu after choosing an action.
  if (moreMenu) {
    moreMenu.addEventListener('click', (event) => {
      const action = event.target.closest('a,button');
      if (action && !action.classList.contains('research-more__summary')) {
        moreMenu.removeAttribute('open');
      }
    });
  }
  openWebsite.addEventListener("click", (event) => {
    if (!currentReportId || !websiteAvailable) event.preventDefault();
  });
  editWebsite.addEventListener("click", async () => {
    if (!currentReportId || !websiteAvailable) return;
    try {
      if (!currentWebsiteHtml) {
        const saved = await Ultron.api(`/api/research-reports/${currentReportId}/website`);
        currentWebsiteHtml = saved.website_html || "";
      }
      if (!currentWebsiteHtml) throw new Error("The saved website could not be loaded.");
      siteSource.value = currentWebsiteHtml;
      siteEditor.showModal();
    } catch (error) {
      status.textContent = error.message;
    }
  });
  siteSave.addEventListener("click", async () => {
    if (!currentReportId || controller) return;
    siteSave.disabled = true;
    try {
      await Ultron.api(`/api/research-reports/${currentReportId}`, {
        method: "PATCH",
        body: { website_html: siteSource.value },
      });
      currentWebsiteHtml = siteSource.value.trim();
      siteEditor.close();
      status.textContent = "Website changes saved and verified.";
      showSavedReportActions(currentReportId, true);
    } catch (error) {
      status.textContent = error.message;
    } finally {
      siteSave.disabled = false;
    }
  });
  buildWebsite.addEventListener("click", async () => {
    if (!currentReportId || controller) return;
    controller = new AbortController();
    buildWebsite.disabled = true;
    stop.hidden = false;
    status.textContent = "Building the standalone website…";
    try {
      const response = await fetch(`/api/research-reports/${currentReportId}/website`, {
        method: "POST",
        signal: controller.signal,
        headers: { Accept: "text/event-stream" },
      });
      if (!response.ok) throw new Error(`Website build failed (${response.status}).`);
      let completed = false;
      await readEventStream(response, async (eventName, data) => {
        if (eventName === "status") status.textContent = data.message || "Building website…";
        if (eventName === "website_progress") {
          status.textContent = `Building the standalone website… ${Number(data.characters || 0).toLocaleString()} characters generated`;
        }
        if (eventName === "error") throw new Error(data.error || "The website could not be built.");
        if (eventName === "done") {
          completed = true;
          const saved = await Ultron.api(`/api/research-reports/${currentReportId}/website`);
          currentWebsiteHtml = saved.website_html || "";
          if (!currentWebsiteHtml) throw new Error("The website save could not be verified.");
          websiteAvailable = true;
          status.textContent = "Website saved and ready to open.";
          showSavedReportActions(currentReportId, true);
          await refreshReports();
        }
      });
      if (!completed) throw new Error("Website build stopped before completion.");
    } catch (error) {
      status.textContent = error.name === "AbortError" ? "Website build stopped." : error.message;
    } finally {
      controller = null;
      buildWebsite.disabled = false;
      stop.hidden = true;
    }
  });
  window.addEventListener("beforeprint", () => {
    report.querySelectorAll("details").forEach((details) => { details.open = true; });
  });
  report.addEventListener("click", (event) => {
    const citation = event.target.closest(".research-citation");
    if (citation) citation.closest("details")?.setAttribute("open", "");
  });

  editButton.addEventListener("click", async () => {
    if (!currentReportId || controller) return;
    editButton.disabled = true;
    try {
      const response = await Ultron.api("/api/documents", {
        method: "POST",
        body: { title: title.textContent, content: reportContent, format: "markdown" },
      });
      const documentId = response.document?.id;
      if (!documentId) throw new Error("The document workspace did not confirm the new copy.");
      window.location.assign(`/documents?doc=${documentId}`);
    } catch (error) {
      status.textContent = error.message;
      editButton.disabled = false;
    }
  });

  newButton.addEventListener("click", () => {
    currentReportId = null;
    currentWebsiteHtml = "";
    websiteAvailable = false;
    result.hidden = true;
    question.value = "";
    report.replaceChildren();
    toc.replaceChildren();
    toc.hidden = true;
    status.textContent = "Preparing research…";
    [exportMarkdown, exportDocx, exportHtml, printButton, editButton, openWebsite, editWebsite, buildWebsite, openTabButton, newButton, deleteButton]
      .forEach((button) => { if (button) button.hidden = true; });
    history.replaceState(null, "", "/research");
    refreshReports().catch((error) => { listEmpty.textContent = error.message; });
    question.focus();
  });

  deleteButton.addEventListener("click", async () => {
    if (!currentReportId || controller) return;
    if (!window.confirm("Delete this research report and its saved website?")) return;
    try {
      await Ultron.api(`/api/research-reports/${currentReportId}`, { method: "DELETE" });
      currentReportId = null;
      currentWebsiteHtml = "";
      websiteAvailable = false;
      result.hidden = true;
      question.value = "";
      report.replaceChildren();
      toc.replaceChildren();
      toc.hidden = true;
      [exportMarkdown, exportDocx, exportHtml, printButton, editButton, openWebsite, editWebsite, buildWebsite, openTabButton, newButton, deleteButton]
        .forEach((button) => { if (button) button.hidden = true; });
      history.replaceState(null, "", "/research");
      await refreshReports();
    } catch (error) {
      status.textContent = error.message;
    }
  });

  window.UltronResearchView = { loadReport, refreshReports };
  refreshReports().then(() => {
    const reportId = Number(new URLSearchParams(window.location.search).get("report") || (app.dataset.reportId || 0));
    if (reportId) return loadReport(Number(reportId));
  }).catch((error) => { listEmpty.textContent = error.message; });
})();
