document.querySelectorAll("[data-copy-install]").forEach((button) => {
  button.addEventListener("click", async () => {
    const command = document.getElementById("install-command")?.textContent?.trim();
    const feedback = document.querySelector("[data-copy-feedback]");
    if (!command || !feedback) return;

    try {
      await navigator.clipboard.writeText(command);
    } catch {
      const field = document.createElement("textarea");
      field.value = command;
      field.style.position = "fixed";
      field.style.opacity = "0";
      document.body.appendChild(field);
      field.select();
      const copied = document.execCommand("copy");
      field.remove();
      if (!copied) {
        feedback.textContent = "Copy failed. Select the command to copy it.";
        return;
      }
    }

    feedback.textContent = "Copied to clipboard.";
    button.textContent = "Copied";
    window.setTimeout(() => {
      feedback.textContent = "";
      button.textContent = "Copy";
    }, 1800);
  });
});

const demoButtons = [...document.querySelectorAll("[data-demo-view]")];
const demoPanels = [...document.querySelectorAll("[data-demo-panel]")];

demoButtons.forEach((button) => {
  button.addEventListener("click", () => {
    const view = button.dataset.demoView;
    demoButtons.forEach((item) => {
      const active = item === button;
      item.classList.toggle("mini-active", active);
      item.setAttribute("aria-pressed", String(active));
    });
    demoPanels.forEach((panel) => {
      panel.hidden = panel.dataset.demoPanel !== view;
    });
  });
});
