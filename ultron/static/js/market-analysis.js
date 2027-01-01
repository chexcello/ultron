/* Market Analysis workstation. */

(() => {
  const app = document.getElementById("market-analysis-app");
  if (!app) return;

  const $ = (id) => document.getElementById(id);
  const maxCharts = Number(app.dataset.maxCharts) || 5;
  const filesInput = $("market-files");
  const drop = $("market-drop");
  const chartList = $("market-chart-list");
  const chartCount = $("market-chart-count");
  const analyzeButton = $("market-analyze");
  const cancelButton = $("market-cancel");
  const status = $("market-status");
  const progress = $("market-progress");
  const historyList = $("market-history-list");
  const results = $("market-results");
  const annotationToggle = $("market-annotations");
  const state = { charts: [], busy: false, controller: null };
  const supported = new Set(["image/png", "image/jpeg", "image/webp"]);

  const setStatus = (text, tone = "") => {
    status.textContent = text;
    status.className = `market-status${tone ? ` is-${tone}` : ""}`;
  };

  const formatBytes = (size) => size >= 1024 * 1024
    ? `${(size / (1024 * 1024)).toFixed(1)} MB`
    : `${Math.max(1, Math.round(size / 1024))} KB`;

  const openImage = (file) => new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const image = new Image();
    image.onload = () => resolve({ image, url });
    image.onerror = () => {
      URL.revokeObjectURL(url);
      reject(new Error(`${file.name}: this image could not be opened.`));
    };
    image.src = url;
  });

  const prepareImage = async (file) => {
    if (file.type && !supported.has(file.type)) {
      throw new Error(`${file.name}: use PNG, JPG, or WebP.`);
    }
    const { image, url } = await openImage(file);
    const longest = Math.max(image.naturalWidth, image.naturalHeight);
    if (longest <= 3072 && file.size <= 7 * 1024 * 1024) {
      return {
        file,
        originalFile: file,
        previewUrl: url,
        width: image.naturalWidth,
        height: image.naturalHeight,
      };
    }
    const scale = Math.min(1, 3072 / longest);
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
    canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
    const context = canvas.getContext("2d");
    if (!context) {
      URL.revokeObjectURL(url);
      throw new Error(`${file.name}: unable to prepare this image.`);
    }
    context.fillStyle = "#fff";
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.92));
    if (!blob) {
      URL.revokeObjectURL(url);
      throw new Error(`${file.name}: unable to resize this image.`);
    }
    const resized = new File([blob], file.name.replace(/\.[^.]+$/, "") + ".jpg", { type: "image/jpeg" });
    return {
      file: resized,
      originalFile: file,
      originalName: file.name,
      previewUrl: url,
      width: image.naturalWidth,
      height: image.naturalHeight,
      resized: true,
    };
  };

  const updateControls = () => {
    chartCount.textContent = `${state.charts.length} / ${maxCharts}`;
    analyzeButton.disabled = state.busy || !state.charts.length
      || app.dataset.modelsReady !== "true"
      || app.dataset.ollamaAvailable !== "true";
    analyzeButton.hidden = state.busy;
    cancelButton.hidden = !state.busy;
    filesInput.disabled = state.busy || state.charts.length >= maxCharts;
    $("market-type").disabled = state.busy;
    $("market-symbol").disabled = state.busy;
    chartList.querySelectorAll("input,button").forEach((input) => { input.disabled = state.busy; });
  };

  const createLabel = (text, className) => {
    const label = document.createElement("label");
    label.className = className;
    const span = document.createElement("span");
    span.textContent = text;
    label.append(span);
    return label;
  };

  const renderCharts = () => {
    chartList.replaceChildren();
    state.charts.forEach((chart, index) => {
      const card = document.createElement("article");
      card.className = "market-chart-card";
      const header = document.createElement("div");
      header.className = "market-chart-card__head";
      const name = document.createElement("strong");
      name.className = "market-chart-card__name";
      name.textContent = chart.originalName || chart.file.name;
      const size = document.createElement("span");
      size.className = "market-chart-card__size";
      size.textContent = `${chart.width}×${chart.height} · ${formatBytes(chart.file.size)}`;
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "market-chart-card__remove";
      remove.setAttribute("aria-label", `Remove ${chart.originalName || chart.file.name}`);
      remove.textContent = "×";
      remove.addEventListener("click", () => {
        URL.revokeObjectURL(chart.previewUrl);
        state.charts.splice(index, 1);
        renderCharts();
      });
      header.append(name, size, remove);

      const image = document.createElement("img");
      image.className = "market-chart-card__preview";
      image.src = chart.previewUrl;
      image.alt = `Preview of ${chart.originalName || chart.file.name}`;

      const settings = document.createElement("details");
      settings.className = "market-chart-options";
      settings.open = Boolean(chart.optionsOpen);
      settings.addEventListener("toggle", () => { chart.optionsOpen = settings.open; });
      appendText(settings, "summary", "Optional chart details");
      const controls = document.createElement("div");
      controls.className = "market-chart-card__settings";
      const timeframe = createLabel("Timeframe", "market-field");
      const timeframeInput = document.createElement("input");
      timeframeInput.className = "market-chart-card__timeframe";
      timeframeInput.type = "text";
      timeframeInput.maxLength = 20;
      timeframeInput.placeholder = "Auto detect, e.g. 4h";
      timeframeInput.value = chart.timeframe || "";
      timeframeInput.dataset.timeframe = String(index);
      timeframe.append(timeframeInput);

      const csvLabel = document.createElement("label");
      csvLabel.className = "market-chart-card__csv";
      const csvInput = document.createElement("input");
      csvInput.type = "file";
      csvInput.accept = ".csv,text/csv";
      csvInput.setAttribute("aria-label", `Attach OHLCV CSV for ${chart.originalName || chart.file.name}`);
      csvInput.addEventListener("change", () => {
        const selected = csvInput.files && csvInput.files[0];
        if (selected && !selected.name.toLowerCase().endsWith(".csv")) {
          setStatus("OHLCV data must be a .csv file.", "error");
          csvInput.value = "";
          chart.csv = null;
        } else {
          chart.csv = selected || null;
          setStatus(chart.csv ? `OHLCV CSV attached to ${chart.originalName || chart.file.name}.` : "Ready to analyze.", "");
        }
        renderCharts();
      });
      const csvText = document.createElement("span");
      csvText.textContent = "OHLCV CSV";
      csvLabel.append(csvText, csvInput);
      controls.append(timeframe, csvLabel);
      if (chart.csv) {
        const csvName = document.createElement("span");
        csvName.className = "market-chart-card__csv-name";
        csvName.textContent = `Data: ${chart.csv.name}`;
        controls.append(csvName);
      }
      settings.append(controls);
      card.append(header, image, settings);
      chartList.append(card);
    });
    chartList.querySelectorAll("[data-timeframe]").forEach((input) => {
      input.addEventListener("input", () => {
        const chart = state.charts[Number(input.dataset.timeframe)];
        if (chart) chart.timeframe = input.value.trim();
      });
    });
    drop.hidden = state.charts.length >= maxCharts;
    updateControls();
  };

  const addFiles = async (files) => {
    let candidates = Array.from(files || []);
    if (!candidates.length) return;
    const available = maxCharts - state.charts.length;
    const skipped = Math.max(0, candidates.length - available);
    if (candidates.length > available) {
      candidates = candidates.slice(0, available);
    }
    if (!candidates.length) {
      setStatus(`You can add up to ${maxCharts} charts. No slots remain.`, "error");
      filesInput.value = "";
      return;
    }
    const prepared = [];
    try {
      for (const file of candidates) prepared.push(await prepareImage(file));
      state.charts.push(...prepared);
      setStatus(
        skipped
          ? `Added ${prepared.length} chart${prepared.length === 1 ? "" : "s"}; ${skipped} not added because the ${maxCharts}-chart limit was reached.`
          : `${state.charts.length} chart${state.charts.length === 1 ? "" : "s"} ready. Confirm the timeframe or leave it for recognition.`,
        skipped ? "error" : "",
      );
      renderCharts();
    } catch (error) {
      prepared.forEach((chart) => URL.revokeObjectURL(chart.previewUrl));
      setStatus(error.message || "Could not load that chart.", "error");
    } finally {
      filesInput.value = "";
    }
  };

  filesInput.addEventListener("change", () => addFiles(filesInput.files));
  ["dragenter", "dragover"].forEach((name) => {
    drop.addEventListener(name, (event) => {
      if (!event.dataTransfer || !Array.from(event.dataTransfer.types || []).includes("Files")) return;
      event.preventDefault();
      drop.classList.add("is-drag");
    });
  });
  ["dragleave", "drop"].forEach((name) => {
    drop.addEventListener(name, (event) => {
      event.preventDefault();
      drop.classList.remove("is-drag");
    });
  });
  drop.addEventListener("drop", (event) => addFiles(event.dataTransfer && event.dataTransfer.files));

  const parseEvent = (frame) => {
    let name = "message";
    const data = [];
    frame.split(/\r?\n/).forEach((line) => {
      if (line.startsWith("event:")) name = line.slice(6).trim();
      else if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
    });
    if (!data.length) return null;
    try { return { name, data: JSON.parse(data.join("\n")) }; } catch { return null; }
  };

  const addProgress = (text) => {
    const item = document.createElement("li");
    item.textContent = text;
    progress.append(item);
    progress.hidden = false;
    while (progress.children.length > 12) progress.firstElementChild.remove();
  };

  const appendText = (parent, tag, text, className = "") => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    node.textContent = text || "";
    parent.append(node);
    return node;
  };

  const addList = (parent, title, values) => {
    const section = document.createElement("div");
    appendText(section, "h4", title);
    if (!Array.isArray(values) || !values.length) {
      appendText(section, "p", "No reliable evidence provided.");
    } else {
      const list = document.createElement("ul");
      values.forEach((value) => appendText(list, "li", value));
      section.append(list);
    }
    parent.append(section);
  };

  const addListIfPresent = (parent, title, values) => {
    if (Array.isArray(values) && values.some((value) => typeof value === "string" && value.trim())) {
      addList(parent, title, values.slice(0, 3));
    }
  };

  const addResultCard = (parent, title, build) => {
    const card = document.createElement("section");
    card.className = "market-result-card";
    appendText(card, "div", title, "market-result-card__head");
    const body = document.createElement("div");
    body.className = "market-result-card__body";
    build(body);
    card.append(body);
    parent.append(card);
  };

  const addSvgMarker = (svg, annotation) => {
    const namespace = "http://www.w3.org/2000/svg";
    const isPoint = annotation.type === "swing_high" || annotation.type === "swing_low";
    const shape = document.createElementNS(namespace, isPoint ? "circle" : "line");
    shape.classList.add("market-annotation", `market-annotation--${annotation.type}`);
    const point = (value) => Math.round(value * 1000);
    if (isPoint) {
      shape.setAttribute("cx", point(annotation.x1));
      shape.setAttribute("cy", point(annotation.y1));
      shape.setAttribute("r", "5");
    } else {
      shape.setAttribute("x1", point(annotation.x1));
      shape.setAttribute("y1", point(annotation.y1));
      shape.setAttribute("x2", point(annotation.x2));
      shape.setAttribute("y2", point(annotation.y2));
    }
    const title = document.createElementNS(namespace, "title");
    title.textContent = annotation.evidence || annotation.type;
    shape.append(title);
    svg.append(shape);
  };

  const renderScenarios = (grid, assessment) => {
    [["Bullish scenario", assessment.bullish_scenario], ["Bearish scenario", assessment.bearish_scenario]]
      .forEach(([title, scenario]) => addResultCard(grid, title, (body) => {
        scenario = scenario || {};
        addListIfPresent(body, "Evidence", scenario.evidence);
        addListIfPresent(body, "Strengthens if", scenario.strengthens_if);
        addListIfPresent(body, "Invalidated if", scenario.invalidated_if);
        if (!body.children.length) appendText(body, "p", "No reliable evidence provided.");
      }));
  };

  const renderResults = (payload) => {
    const result = payload.result || payload;
    results.hidden = false;
    const titleSymbol = result.symbol || (result.charts || []).map((chart) => chart.symbol && chart.symbol.value).find(Boolean) || "Unidentified instrument";
    const timeframes = (result.charts || []).map((chart) => chart.timeframe && chart.timeframe.value).filter(Boolean);
    $("market-result-title").textContent = titleSymbol;
    $("market-result-meta").textContent = [
      result.market_type || "Market",
      timeframes.length ? [...new Set(timeframes)].join(" · ") : "Timeframe not confirmed",
      payload.created_at || "",
    ].filter(Boolean).join(" · ");
    const statusPill = $("market-result-status");
    statusPill.textContent = result.status || payload.status || "partial";
    statusPill.className = `market-status-pill is-${statusPill.textContent === "complete" ? "complete" : "partial"}`;

    const errors = $("market-errors");
    errors.replaceChildren();
    const messages = Array.isArray(result.errors) ? result.errors : [];
    if (messages.length) {
      appendText(errors, "strong", "Incomplete analysis");
      const list = document.createElement("ul");
      messages.forEach((message) => appendText(list, "li", message));
      errors.append(list);
      errors.hidden = false;
    } else {
      errors.hidden = true;
    }

    const assessment = result.assessment;
    const metrics = $("market-assessment");
    metrics.replaceChildren();
    if (!assessment) {
      const notice = document.createElement("div");
      notice.className = "market-overall is-uncertain";
      appendText(notice, "strong", "Assessment unavailable");
      appendText(notice, "p", "No overall bias was generated because the reasoning response could not be validated. Per-chart recognition and OCR findings are shown below.");
      metrics.append(notice);
    } else if (result.combined_assessment_withheld) {
      const notice = document.createElement("div");
      notice.className = "market-overall is-uncertain";
      appendText(notice, "strong", "Charts not matched");
      appendText(notice, "p", "These screenshots could not be matched to the same instrument with distinct, confident timeframes. The chart cards below show independent reads only.");
      metrics.append(notice);
    } else {
      const overall = assessment.overall_assessment || {};
      const summary = document.createElement("div");
      summary.className = "market-overall";
      const label = document.createElement("div");
      label.className = "market-overall__label";
      appendText(label, "strong", overall.classification || "Not assessed");
      appendText(label, "span", `${overall.confidence || "Unrated"} confidence`);
      summary.append(label);
      appendText(summary, "p", overall.summary || "There is not enough reliable evidence for a summary.");
      metrics.append(summary);

      const scenarios = document.createElement("div");
      scenarios.className = "market-result-grid market-scenario-grid";
      renderScenarios(scenarios, assessment);

      const details = document.createElement("details");
      details.className = "market-analysis-details";
      appendText(details, "summary", "Evidence and technical details");
      const detailGrid = document.createElement("div");
      detailGrid.className = "market-result-grid";
      addResultCard(detailGrid, "Technical details", (body) => {
        const items = assessment.technical_analysis || {};
        const hasTechnical = [
          items.support_zones, items.resistance_zones, items.price_action, items.patterns,
          items.indicators, items.volume_observations,
        ].some((values) => Array.isArray(values) && values.length);
        if (hasTechnical) {
          addListIfPresent(body, "Support", items.support_zones);
          addListIfPresent(body, "Resistance", items.resistance_zones);
          addListIfPresent(body, "Price action", items.price_action);
          addListIfPresent(body, "Patterns", items.patterns);
          addListIfPresent(body, "Visible indicators (not calculated)", items.indicators);
          addListIfPresent(body, "Volume", items.volume_observations);
        } else {
          appendText(body, "p", "See each chart’s details for visual observations and any calculated indicators.");
        }
      });
      if ((result.charts || []).length > 1) {
        addResultCard(detailGrid, "Timeframe comparison", (body) => {
          const multi = assessment.multi_timeframe || {};
          appendText(body, "p", multi.alignment || "Timeframe alignment was not established.");
          if (multi.higher_timeframe) appendText(body, "p", `Higher: ${multi.higher_timeframe}`);
          if (multi.lower_timeframe) appendText(body, "p", `Lower: ${multi.lower_timeframe}`);
          addListIfPresent(body, "Conflicts", multi.conflicts);
          if (result.timeframes_comparable === false) {
            appendText(body, "p", "The charts could not be confidently matched.", "is-uncertain");
          }
        });
      }
      addResultCard(detailGrid, "Evidence and uncertainty", (body) => {
        addListIfPresent(body, "Supporting", overall.supporting_evidence);
        addListIfPresent(body, "Contradicting", overall.contradicting_evidence);
        addListIfPresent(body, "Uncertain", assessment.uncertainties);
        if (!body.children.length) appendText(body, "p", "No additional evidence notes.");
      });
      details.append(detailGrid);
      metrics.after(scenarios, details);
    }

    const chartResults = $("market-chart-results");
    chartResults.replaceChildren();
    const byIndex = new Map((assessment && assessment.chart_assessments || []).map((item) => [item.chart_index, item]));
    (result.charts || []).forEach((chart, index) => {
      const card = document.createElement("article");
      card.className = "market-chart-result";
      const header = document.createElement("div");
      header.className = "market-chart-result__head";
      appendText(header, "strong", chart.filename || `Chart ${index + 1}`);
      const identity = [
        chart.symbol?.value
          ? `${chart.symbol.value} (${chart.symbol.confidence || "low"} confidence)`
          : "",
        chart.timeframe?.value
          ? `${chart.timeframe.value} (${chart.timeframe.confidence || "low"} confidence)`
          : "",
      ].filter(Boolean);
      appendText(header, "span", identity.join(" · ") || "Unidentified");
      const imageWrap = document.createElement("div");
      imageWrap.className = "market-chart-image";
      const image = document.createElement("img");
      image.src = chart.image_url || (payload.charts && payload.charts[index] && payload.charts[index].image_url) || "";
      image.alt = `Saved chart: ${chart.filename || `chart ${index + 1}`}`;
      imageWrap.append(image);
      const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.setAttribute("viewBox", "0 0 1000 1000");
      svg.setAttribute("preserveAspectRatio", "none");
      (chart.annotations || []).forEach((item) => addSvgMarker(svg, item));
      svg.hidden = !annotationToggle.checked || !chart.annotations?.length;
      imageWrap.append(svg);

      const content = document.createElement("div");
      content.className = "market-chart-result__content";
      const visual = chart.visual || {};
      const findings = byIndex.get(index);
      const brief = document.createElement("p");
      brief.className = "market-chart-result__summary";
      const trend = findings?.trend || visual.trend?.value || "Trend unclear";
      const structure = findings?.market_structure || visual.market_structure?.value || "structure unclear";
      const momentum = findings?.momentum || visual.momentum?.value || "momentum unclear";
      brief.textContent = `${trend} · ${structure} · ${momentum}`;
      const chartDetails = document.createElement("details");
      chartDetails.className = "market-chart-details";
      appendText(chartDetails, "summary", "Chart details");
      appendText(content, "h4", "First-pass visual read (image-based estimates)");
      appendText(content, "p", [
        `Trend: ${visual.trend?.value || "Not identified"}`,
        `Structure: ${visual.market_structure?.value || "Not identified"}`,
        `Momentum: ${visual.momentum?.value || "Not identified"}`,
      ].join(" · "));
      addListIfPresent(content, "Visual price action", visual.price_action);
      addListIfPresent(content, "Visual patterns", visual.patterns);
      addListIfPresent(content, "Visible indicators (visual identification only)", visual.indicators_visible);
      if (visual.volume_observation) {
        appendText(content, "p", `Visual volume observation: ${visual.volume_observation}`);
      }
      if (findings) {
        addListIfPresent(content, "Reasoning observations", findings.observations || findings.price_action);
      }
      appendText(content, "p", `Chart quality: ${visual.chart_quality || "not assessed"}`);
      if (chart.identification_conflicts?.length) addListIfPresent(content, "Identification conflicts", chart.identification_conflicts);
      if (chart.ohlcv?.calculated) {
        const calculations = document.createElement("details");
        appendText(calculations, "summary", `Calculated indicators · ${chart.ohlcv.bars} OHLCV bars`);
        const formatZones = (zones) => (zones || []).map((zone) =>
          `${Number(zone.price.toPrecision(8))} (${zone.touches} swing point${zone.touches === 1 ? "" : "s"})`);
        addListIfPresent(calculations, "Support", formatZones(chart.ohlcv.support_zones));
        addListIfPresent(calculations, "Resistance", formatZones(chart.ohlcv.resistance_zones));
        const table = document.createElement("table");
        table.className = "market-data-table";
        const body = document.createElement("tbody");
        Object.entries(chart.ohlcv.indicators || {}).forEach(([name, value]) => {
          if (value && typeof value === "object") {
            Object.entries(value).forEach(([detail, number]) => {
              const row = document.createElement("tr");
              appendText(row, "th", `${name} ${detail}`);
              appendText(row, "td", Number.isFinite(number) ? String(Number(number.toPrecision(8))) : "Not available");
              body.append(row);
            });
          } else {
            const row = document.createElement("tr");
            appendText(row, "th", name.toUpperCase());
            appendText(row, "td", Number.isFinite(value) ? String(Number(value.toPrecision(8))) : "Insufficient bars");
            body.append(row);
          }
        });
        table.append(body);
        calculations.append(table);
        appendText(calculations, "p", `Swing structure: ${chart.ohlcv.market_structure}`);
        const swingText = (points) => (points || []).map((point) =>
          `${Number(point.price.toPrecision(8))} at bar ${point.index + 1}`);
        addListIfPresent(calculations, "Swing highs", swingText(chart.ohlcv.swing_highs));
        addListIfPresent(calculations, "Swing lows", swingText(chart.ohlcv.swing_lows));
        content.append(calculations);
      } else {
        appendText(content, "p", chart.ohlcv?.message || "Screenshot-only: no numerical indicators were calculated.");
      }
      const ocrDetails = document.createElement("details");
      appendText(ocrDetails, "summary", "Recognized chart text");
      addListIfPresent(ocrDetails, "Price labels", chart.ocr?.price_labels);
      addListIfPresent(ocrDetails, "Indicator labels", chart.ocr?.indicator_labels);
      addListIfPresent(ocrDetails, "Annotations", chart.ocr?.annotations);
      if (chart.ocr?.transcription) {
        appendText(ocrDetails, "pre", chart.ocr.transcription);
      }
      if (ocrDetails.children.length > 1) content.append(ocrDetails);
      addListIfPresent(content, "Uncertainties", visual.uncertainties);
      chartDetails.append(content);
      card.append(header, imageWrap, brief, chartDetails);
      chartResults.append(card);
    });
    results.scrollIntoView({ behavior: "smooth", block: "start" });
  };

  const loadHistory = async () => {
    historyList.replaceChildren();
    try {
      const response = await fetch("/api/market-analysis/history");
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "Could not load analysis history.");
      if (!data.items.length) {
        appendText(historyList, "p", "Saved analyses will appear here.", "market-history__empty");
        return;
      }
      data.items.forEach((item) => {
        const row = document.createElement("div");
        row.className = "market-history-item";
        const open = document.createElement("button");
        open.type = "button";
        open.className = "market-history-item__open";
        appendText(open, "strong", item.symbol || "Unidentified instrument");
        appendText(open, "span", [item.market_type, item.timeframe, item.created_at].filter(Boolean).join(" · "));
        open.addEventListener("click", () => openHistory(item.id));
        const stateLabel = document.createElement("span");
        stateLabel.className = "market-history-item__status";
        stateLabel.textContent = item.status;
        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "btn btn--small market-history-item__delete";
        remove.textContent = "Delete";
        remove.addEventListener("click", () => deleteHistory(item.id, row));
        row.append(open, stateLabel, remove);
        historyList.append(row);
      });
    } catch (error) {
      appendText(historyList, "p", error.message || "Could not load analysis history.", "market-history__empty");
    }
  };

  const openHistory = async (id) => {
    setStatus("Opening saved analysis…");
    try {
      const response = await fetch(`/api/market-analysis/history/${id}`);
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "Could not open this analysis.");
      data.result.charts = data.result.charts || [];
      data.charts.forEach((chart, index) => {
        if (data.result.charts[index]) data.result.charts[index].image_url = chart.image_url;
      });
      renderResults(data);
      setStatus("Saved analysis opened.", "success");
    } catch (error) {
      setStatus(error.message || "Could not open this analysis.", "error");
    }
  };

  const deleteHistory = async (id, row) => {
    if (!window.confirm("Delete this saved analysis and its uploaded chart images?")) return;
    try {
      const response = await fetch(`/api/market-analysis/history/${id}`, { method: "DELETE" });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "Could not delete this analysis.");
      row.remove();
      if (data.cleanup_warning) setStatus(`Analysis deleted; image cleanup warning: ${data.cleanup_warning}`, "error");
      else setStatus("Analysis deleted.", "success");
      if (!historyList.children.length) appendText(historyList, "p", "Saved analyses will appear here.", "market-history__empty");
    } catch (error) {
      setStatus(error.message || "Could not delete this analysis.", "error");
    }
  };

  const analyze = async () => {
    if (state.busy || !state.charts.length) return;
    const imageBytes = state.charts.reduce(
      (total, chart) => total + chart.originalFile.size
        + (chart.file === chart.originalFile ? 0 : chart.file.size),
      0,
    );
    const csvBytes = state.charts.reduce((total, chart) => total + (chart.csv?.size || 0), 0);
    if (imageBytes > 11 * 1024 * 1024 || csvBytes > 3 * 1024 * 1024) {
      setStatus("For one analysis, chart images (including resized copies) must total at most 11 MB and OHLCV CSV files at most 3 MB. Remove files to continue.", "error");
      return;
    }
    const body = new FormData();
    const metadata = [];
    state.charts.forEach((chart, index) => {
      body.append("charts", chart.originalFile, chart.originalFile.name);
      if (chart.file !== chart.originalFile) {
        body.append(`analysis_chart_${index}`, chart.file, chart.file.name);
      }
      if (chart.csv) body.append(`ohlcv_${index}`, chart.csv, chart.csv.name);
      metadata.push({ timeframe: chart.timeframe || "" });
    });
    body.append("chart_metadata", JSON.stringify(metadata));
    body.append("market_type", $("market-type").value);
    body.append("symbol", $("market-symbol").value.trim());
    state.busy = true;
    state.controller = new AbortController();
    progress.replaceChildren();
    progress.hidden = true;
    results.hidden = true;
    setStatus("Starting local analysis…");
    updateControls();
    addProgress("Uploading screenshots for local OCR and chart recognition.");
    let completed = null;
    try {
      const response = await fetch("/api/market-analysis/analyze", {
        method: "POST",
        body,
        headers: { Accept: "text/event-stream" },
        signal: state.controller.signal,
      });
      if (!response.ok) {
        const errorData = await response.json().catch(() => ({}));
        throw new Error(errorData.error || `Analysis request failed (${response.status}).`);
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        buffer = buffer.replace(/\r\n/g, "\n");
        let boundary = buffer.indexOf("\n\n");
        while (boundary !== -1) {
          const event = parseEvent(buffer.slice(0, boundary));
          buffer = buffer.slice(boundary + 2);
          if (event?.name === "progress") {
            setStatus(event.data.text || "Analyzing…");
            addProgress(event.data.text || "Analysis step");
          } else if (event?.name === "chart") {
            const firstPass = [
              event.data.trend,
              event.data.market_structure,
              event.data.momentum,
              ...(event.data.price_action || []),
            ].filter(Boolean);
            addProgress(
              `Chart ${event.data.chart_index + 1}: ${event.data.symbol || "symbol uncertain"} · ${event.data.timeframe || "timeframe uncertain"}`
              + (firstPass.length ? ` · ${firstPass.join("; ")}` : ""),
            );
          } else if (event?.name === "error") {
            throw new Error(event.data.error || "Analysis failed.");
          } else if (event?.name === "done") {
            completed = event.data;
          }
          boundary = buffer.indexOf("\n\n");
        }
      }
      buffer += decoder.decode();
      if (buffer.trim()) {
        const event = parseEvent(buffer);
        if (event?.name === "done") completed = event.data;
        else if (event?.name === "error") throw new Error(event.data.error || "Analysis failed.");
      }
      if (!completed) throw new Error("The analysis ended before results were saved.");
      renderResults(completed);
      setStatus(completed.status === "complete" ? "Analysis saved to local history." : "Partial analysis saved; review the reported limitations.", completed.status === "complete" ? "success" : "error");
      await loadHistory();
    } catch (error) {
      setStatus(error.name === "AbortError" ? "Analysis stopped." : (error.message || "Analysis failed."), "error");
    } finally {
      state.controller = null;
      state.busy = false;
      updateControls();
    }
  };

  analyzeButton.addEventListener("click", analyze);
  cancelButton.addEventListener("click", () => state.controller?.abort());
  $("market-history-refresh").addEventListener("click", loadHistory);
  annotationToggle.addEventListener("change", () => {
    document.querySelectorAll(".market-chart-image svg").forEach((svg) => {
      svg.hidden = !annotationToggle.checked;
    });
  });

  updateControls();
  loadHistory();
})();
