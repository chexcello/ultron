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
  const list = document.getElementById("research-list");
  const listEmpty = document.getElementById("research-list-empty");
  const count = document.getElementById("research-count");
  let controller = null;
  let currentReportId = null;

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
    title.textContent = saved.title;
    question.value = saved.prompt;
    status.textContent = `Saved report · ${saved.created_at}`;
    showReport(saved.content);
    result.hidden = false;
    deleteButton.hidden = false;
    newButton.hidden = false;
    history.replaceState(null, "", `/research?report=${saved.id}`);
    await refreshReports();
  };

  const showReport = (text) => {
    if (window.UltronMarkdown) window.UltronMarkdown.render(report, text);
    else report.textContent = text;
  };

  // While streaming, move the report's opening "# Heading" into the header so
  // the page shows one title, matching how the finished report is saved.
  const showStreamingReport = (text) => {
    const match = text.match(/^\s*#[ \t]+([^\n]+?)[ \t#]*\n/);
    if (match) {
      const heading = match[1].replace(/[*_`]+/g, "").trim();
      if (heading) {
        title.textContent = heading;
        showReport(text.slice(match[0].length).replace(/^\n+/, ""));
        return;
      }
    }
    if (/^\s*#[ \t]/.test(text) && !text.includes("\n")) return;
    showReport(text);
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
    let received = "";
    currentReportId = null;
    deleteButton.hidden = true;
    newButton.hidden = true;
    history.replaceState(null, "", "/research");

    try {
      await refreshReports();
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

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let completed = false;
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let boundary = buffer.indexOf("\n\n");
        while (boundary !== -1) {
          const raw = buffer.slice(0, boundary);
          buffer = buffer.slice(boundary + 2);
          const eventName = raw.match(/^event:\s*(.+)$/m)?.[1]?.trim();
          const dataText = raw.split("\n").filter((line) => line.startsWith("data:")).map((line) => line.slice(5).trimStart()).join("\n");
          let data = {};
          try { data = JSON.parse(dataText); } catch { /* ignore malformed event */ }
          if (eventName === "status") status.textContent = data.message || "Researching…";
          if (eventName === "token") {
            received += data.token || "";
            showStreamingReport(received);
          }
          if (eventName === "error") throw new Error(data.error || "Research failed.");
          if (eventName === "done") {
            completed = true;
            received = data.content || received;
            currentReportId = data.report_id;
            if (data.title) title.textContent = data.title;
            showReport(received);
            status.textContent = "Report saved in Deep Research.";
            deleteButton.hidden = false;
            history.replaceState(null, "", `/research?report=${data.report_id}`);
            await refreshReports();
          }
          boundary = buffer.indexOf("\n\n");
        }
      }
      if (!completed) throw new Error("Research stopped before the report was complete.");
    } catch (error) {
      status.textContent = error.name === "AbortError" ? "Research stopped." : error.message;
    } finally {
      controller = null;
      submit.disabled = false;
      stop.hidden = true;
    }
  });

  stop.addEventListener("click", () => controller?.abort());

  newButton.addEventListener("click", () => {
    currentReportId = null;
    result.hidden = true;
    question.value = "";
    report.replaceChildren();
    deleteButton.hidden = true;
    newButton.hidden = true;
    history.replaceState(null, "", "/research");
    refreshReports().catch((error) => { listEmpty.textContent = error.message; });
    question.focus();
  });

  deleteButton.addEventListener("click", async () => {
    if (!currentReportId || controller) return;
    try {
      await Ultron.api(`/api/research-reports/${currentReportId}`, { method: "DELETE" });
      currentReportId = null;
      result.hidden = true;
      question.value = "";
      deleteButton.hidden = true;
      newButton.hidden = true;
      history.replaceState(null, "", "/research");
      await refreshReports();
    } catch (error) {
      status.textContent = error.message;
    }
  });

  refreshReports().then(() => {
    const reportId = Number(new URLSearchParams(window.location.search).get("report") || 0);
    if (reportId) return loadReport(reportId);
  }).catch((error) => { listEmpty.textContent = error.message; });
})();
