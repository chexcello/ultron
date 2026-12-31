(() => {
  const list = document.getElementById("skill-list");
  const empty = document.getElementById("skill-empty");
  const dialog = document.getElementById("skill-dialog");
  const form = document.getElementById("skill-form");
  let editing = null;

  const element = (tag, text, className) => {
    const node = document.createElement(tag);
    node.textContent = text;
    if (className) node.className = className;
    return node;
  };

  const run = async (task) => {
    try {
      await task();
      await load();
    } catch (error) {
      Ultron.toast(error.message, "error");
    }
  };

  const open = (skill) => {
    editing = skill?.id ?? null;
    form.reset();
    if (skill) {
      for (const key of ["name", "command", "description", "instructions"]) {
        form.elements.namedItem(key).value = skill[key];
      }
    }
    dialog.showModal();
  };

  const button = (label, onClick, extra = "") => {
    const node = element("button", label, `btn btn--small ${extra}`);
    node.type = "button";
    node.addEventListener("click", onClick);
    return node;
  };

  async function load() {
    const { skills } = await Ultron.api("/api/skills", { cache: "no-store" });
    empty.hidden = skills.length > 0;
    list.replaceChildren(...skills.map((skill) => {
      const card = element("article", "", "panel");
      card.style.padding = "16px";
      const actions = element("div", "");
      actions.style.cssText = "display:flex;gap:8px;flex-wrap:wrap";
      const url = `/api/skills/${skill.id}`;
      actions.append(
        button(skill.enabled ? "Disable" : "Enable", () => run(() => Ultron.api(url, { method: "PATCH", body: { enabled: !skill.enabled } }))),
        button("Edit", () => open(skill)),
        button("Delete", () => {
          if (window.confirm(`Delete the skill “${skill.name}”?`)) run(() => Ultron.api(url, { method: "DELETE" }));
        }, "btn--danger"),
      );
      card.append(
        element("span", `/${skill.command} · ${skill.enabled ? "ENABLED" : "DISABLED"}`, "label label--muted"),
        element("h2", skill.name),
        element("p", skill.description || skill.instructions.slice(0, 160)),
        actions,
      );
      return card;
    }));
  }

  document.getElementById("skill-new").addEventListener("click", () => open(null));
  document.querySelectorAll("[data-skill-close]").forEach((node) => node.addEventListener("click", () => dialog.close()));
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    run(async () => {
      await Ultron.api(editing ? `/api/skills/${editing}` : "/api/skills", {
        method: editing ? "PATCH" : "POST",
        // A blank command is generated from the name on create and kept on edit.
        body: Object.fromEntries([...new FormData(form)].filter(([key, value]) => key !== "command" || value.trim())),
      });
      dialog.close();
    });
  });

  // Pick up changes made through Chat in another window or tab.
  window.addEventListener("focus", () => run(async () => {}));
  window.addEventListener("pageshow", () => run(async () => {}));
})();
