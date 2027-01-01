/* Evolution control center: tabs, proposal review, details, and experience edits. */

(() => {
  const dialog = document.getElementById("evolution-dialog");
  const dialogBody = document.getElementById("evolution-dialog-body");
  const dialogFoot = document.getElementById("evolution-dialog-foot");
  const dialogTitle = document.getElementById("evolution-dialog-title");
  const dialogMeta = document.getElementById("evolution-dialog-meta");
  const analyzeButton = document.getElementById("evolution-analyze");

  const escapeHtml = (value) => String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");

  const flash = (message, kind = "success") => {
    try { window.sessionStorage.setItem("evolutionFlash", JSON.stringify({ message, kind })); } catch { /* ignore */ }
  };
  const reloadWithMessage = (message, kind = "success") => {
    flash(message, kind);
    window.location.reload();
  };

  try {
    const saved = window.sessionStorage.getItem("evolutionFlash");
    if (saved) {
      window.sessionStorage.removeItem("evolutionFlash");
      const parsed = JSON.parse(saved);
      if (parsed && parsed.message) Ultron.toast(parsed.message, parsed.kind || "success");
    }
  } catch { /* ignore */ }

  const switchTab = (name) => {
    document.querySelectorAll("[data-evo-tab]").forEach((button) => {
      const active = button.dataset.evoTab === name;
      button.classList.toggle("is-active", active);
      button.setAttribute("aria-selected", active ? "true" : "false");
    });
    document.querySelectorAll("[data-evo-pane]").forEach((pane) => {
      const active = pane.dataset.evoPane === name;
      pane.classList.toggle("is-active", active);
      pane.hidden = !active;
    });
  };

  const section = (title, body) => (
    body ? `<section class="evolution-detail-section"><h3>${escapeHtml(title)}</h3>${body}</section>` : ""
  );

  const paragraphs = (text) => `<p class="evolution-detail-text">${escapeHtml(text)}</p>`;

  const renderProposal = (proposal) => {
    const evidence = (proposal.evidence || []).map((item) => (
      `<li><strong>${escapeHtml(item.title || item.kind || "Evidence")}</strong>`
      + `${item.detail ? `<span>${escapeHtml(item.detail)}</span>` : ""}`
      + `${item.created_at ? `<time>${escapeHtml(item.created_at)}</time>` : ""}</li>`
    )).join("");
    const plan = (proposal.plan || []).map((step) => `<li>${escapeHtml(step)}</li>`).join("");
    const actionEntries = Object.entries(proposal.action || {}).map(([key, value]) => (
      `<div><dt>${escapeHtml(key)}</dt><dd>${escapeHtml(typeof value === "object" ? JSON.stringify(value) : value)}</dd></div>`
    )).join("");
    const logs = (proposal.logs || []).map((log) => (
      `<li class="evolution-log-item evolution-log--${escapeHtml(log.level)}">`
      + `<strong>${escapeHtml(log.message)}</strong>`
      + `${log.details ? `<span>${escapeHtml(log.details)}</span>` : ""}`
      + `<time>${escapeHtml(log.created_at)}</time></li>`
    )).join("");
    const outcome = proposal.outcome || {};
    const outcomeText = outcome.summary
      ? paragraphs(`${outcome.status ? outcome.status.toUpperCase() + ": " : ""}${outcome.summary}`)
      : `<p class="evolution-detail-muted">Outcome measurement waits for real evidence. No improvement is claimed before it is checked.</p>`;
    const rollback = proposal.rollback || {};
    const rollbackText = Object.keys(rollback).length
      ? paragraphs(`Rollback is available for this change (${rollback.action || "safe action"}).`)
      : `<p class="evolution-detail-muted">No rollback is available for this proposal.</p>`;

    dialogTitle.textContent = proposal.title;
    dialogMeta.textContent = `${proposal.status_label} · ${String(proposal.category || "").replaceAll("_", " ").toUpperCase()} · RISK ${String(proposal.risk || "").toUpperCase()}`;
    dialogBody.innerHTML = `
      ${section("Problem", paragraphs(proposal.problem))}
      ${section("Why it matters", paragraphs(proposal.why_it_matters))}
      ${section("Proposed change", paragraphs(proposal.proposed_change))}
      ${section("Expected benefit", paragraphs(proposal.expected_benefit))}
      ${section("Reasoning", paragraphs(proposal.reasoning || "Recorded from local evidence."))}
      ${section("Evidence", evidence ? `<ul class="evolution-evidence">${evidence}</ul>` : `<p class="evolution-detail-muted">No evidence recorded.</p>`)}
      ${section("Implementation plan", plan ? `<ol class="evolution-plan">${plan}</ol>` : "")}
      ${section("Safe action", actionEntries ? `<dl class="evolution-action">${actionEntries}</dl>` : paragraphs(proposal.action_type || "No action"))}
      ${section("Result", paragraphs(proposal.result || "Not applied yet."))}
      ${section("Verification", paragraphs(proposal.verification || "Not verified yet."))}
      ${section("Outcome", outcomeText)}
      ${section("Rollback", rollbackText)}
      ${section("Execution logs", logs ? `<ul class="evolution-detail-logs">${logs}</ul>` : `<p class="evolution-detail-muted">No logs yet.</p>`)}
      <p class="evolution-detail-muted">Created ${escapeHtml(proposal.created_at)} · Updated ${escapeHtml(proposal.updated_at)} · Source ${escapeHtml(proposal.source || "rules")}${proposal.model ? ` (${escapeHtml(proposal.model)})` : ""}</p>
    `;

    const buttons = [];
    if (proposal.status === "proposed") {
      buttons.push(`<button class="btn btn--primary" type="button" data-evo-action="approve" data-evo-id="${proposal.id}">Approve and apply</button>`);
      buttons.push(`<button class="btn" type="button" data-evo-action="reject" data-evo-id="${proposal.id}">Reject</button>`);
    }
    if (proposal.status === "completed") {
      buttons.push(`<button class="btn" type="button" data-evo-action="rollback" data-evo-id="${proposal.id}">Roll back</button>`);
    }
    dialogFoot.innerHTML = `
      <span class="modal__spacer"></span>
      ${buttons.join("")}
      <button class="btn" type="button" data-dialog-close>Close</button>
    `;
  };

  const openDetails = async (proposalId) => {
    if (!dialog || !dialogBody || !dialogFoot) return;
    dialogBody.innerHTML = `<p class="evolution-detail-muted">Loading proposal…</p>`;
    dialogFoot.innerHTML = `<span class="modal__spacer"></span><button class="btn" type="button" data-dialog-close>Close</button>`;
    dialogMeta.textContent = "EVOLUTION DETAILS";
    dialogTitle.textContent = "Proposal";
    Ultron.openDialog(dialog);
    try {
      const data = await Ultron.api(`/api/evolution/proposals/${proposalId}`);
      if (data && data.proposal) renderProposal(data.proposal);
    } catch (error) {
      dialogBody.innerHTML = `<p class="evolution-detail-text">${escapeHtml(error.message)}</p>`;
      Ultron.toast(error.message, "error");
    }
  };

  const runProposalAction = async (proposalId, action) => {
    const labels = { approve: "Approve and apply this evolution?", reject: "Reject this proposal?", rollback: "Roll back this evolution and restore the previous state?" };
    if (!window.confirm(labels[action] || "Continue?")) return;
    try {
      const result = await Ultron.api(`/api/evolution/proposals/${proposalId}/${action}`, { method: "POST" });
      const proposal = result && result.proposal;
      let message = "Evolution updated.";
      if (proposal) {
        if (action === "approve" && proposal.status === "completed") message = `Applied and verified: ${proposal.result}`;
        else if (action === "approve" && proposal.status === "failed") message = `Change failed verification: ${proposal.result}`;
        else if (action === "approve" && proposal.status === "approved") message = "Approved. This proposal needs a manual change.";
        else if (action === "reject") message = "Proposal rejected.";
        else if (action === "rollback") message = "Rollback verified.";
      }
      if (dialog && dialog.open) Ultron.closeDialog(dialog);
      reloadWithMessage(message, action === "reject" ? "success" : (proposal && proposal.status === "failed" ? "error" : "success"));
    } catch (error) {
      Ultron.toast(error.message, "error");
    }
  };

  document.addEventListener("click", async (event) => {
    const tab = event.target.closest("[data-evo-tab]");
    if (tab) {
      switchTab(tab.dataset.evoTab);
      return;
    }

    const open = event.target.closest("[data-evo-open]");
    if (open) {
      openDetails(open.dataset.evoOpen);
      return;
    }
    const approve = event.target.closest("[data-evo-approve]");
    if (approve) {
      runProposalAction(approve.dataset.evoApprove, "approve");
      return;
    }
    const reject = event.target.closest("[data-evo-reject]");
    if (reject) {
      runProposalAction(reject.dataset.evoReject, "reject");
      return;
    }
    const rollback = event.target.closest("[data-evo-rollback]");
    if (rollback) {
      runProposalAction(rollback.dataset.evoRollback, "rollback");
      return;
    }
    const dialogAction = event.target.closest("[data-evo-action]");
    if (dialogAction) {
      runProposalAction(dialogAction.dataset.evoId, dialogAction.dataset.evoAction);
      return;
    }

    const card = event.target.closest("[data-experience-id]");
    if (!card) return;
    const id = card.dataset.experienceId;
    try {
      if (event.target.closest("[data-archive]")) {
        const archived = event.target.closest("[data-archive]").textContent.trim() === "Archive";
        await Ultron.api(`/api/experiences/${id}`, { method: "PATCH", body: { archived } });
        reloadWithMessage(archived ? "Experience archived." : "Experience restored.");
      } else if (event.target.closest("[data-edit]")) {
        const button = event.target.closest("[data-edit]");
        const title = window.prompt("Experience title", button.dataset.title);
        if (title === null) return;
        const successful_methods = window.prompt("Confirmed successful method", button.dataset.method);
        if (successful_methods === null) return;
        await Ultron.api(`/api/experiences/${id}`, { method: "PATCH", body: { title, successful_methods } });
        reloadWithMessage("Experience saved.");
      } else if (event.target.closest("[data-delete]")) {
        if (!window.confirm("Permanently delete this experience?")) return;
        await Ultron.api(`/api/experiences/${id}`, { method: "DELETE" });
        reloadWithMessage("Experience deleted.");
      }
    } catch (error) {
      Ultron.toast(error.message, "error");
    }
  });

  if (analyzeButton) {
    analyzeButton.addEventListener("click", async () => {
      const original = analyzeButton.innerHTML;
      analyzeButton.disabled = true;
      analyzeButton.textContent = "Analyzing local evidence…";
      try {
        const result = await Ultron.api("/api/evolution/analyze", { method: "POST" });
        const summary = result && result.summary ? result.summary : "Analysis finished.";
        reloadWithMessage(summary);
      } catch (error) {
        analyzeButton.disabled = false;
        analyzeButton.innerHTML = original;
        Ultron.toast(error.message, "error");
      }
    });
  }
})();
