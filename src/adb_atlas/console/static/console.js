// Temporary run console. All server text is untrusted (AI-written labels,
// screen texts): it is only ever set with textContent, never parsed as HTML.
"use strict";
(function () {
  const $ = (id) => document.getElementById(id);
  const meta = (name) => document.querySelector(`meta[name="${name}"]`).content;
  const TOKEN = meta("csrf-token");
  const WEB = meta("atlas-web").replace(/\/+$/, "");
  let shownNeed = null; // "name|kind" of the need form on screen
  const revealed = new Map(); // generated secret name -> value shown on demand
  let revealedRun = null; // run whose revealed values are kept

  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = String(text);
    if (cls) node.className = cls;
    return node;
  }

  async function post(path, body) {
    const r = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": TOKEN },
      body: JSON.stringify(body || {}),
      credentials: "same-origin",
    });
    let data = {};
    try { data = await r.json(); } catch (e) { /* empty body */ }
    if (!r.ok) {
      const detail = typeof data.detail === "string" ? data.detail : r.statusText;
      throw new Error(`${r.status} ${detail}`);
    }
    return data;
  }

  // ---- start form -----------------------------------------------------------
  function addVarRow() {
    const row = $("var-row").content.firstElementChild.cloneNode(true);
    const value = row.querySelector(".var-value");
    row.querySelector(".var-secret").addEventListener("change", (e) => {
      value.type = e.target.checked ? "password" : "text";
    });
    row.querySelector(".var-remove").addEventListener("click", () => row.remove());
    $("var-rows").appendChild(row);
  }
  $("add-var").addEventListener("click", addVarRow);

  $("start-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("start-error").textContent = "";
    const variables = [];
    for (const row of document.querySelectorAll(".var-row")) {
      const name = row.querySelector(".var-name").value.trim();
      if (!name) continue;
      variables.push({
        name,
        value: row.querySelector(".var-value").value,
        secret: row.querySelector(".var-secret").checked,
      });
    }
    const entity = $("entity").value.split(",").map((s) => s.trim()).filter(Boolean);
    const maxSteps = $("max-steps").value.trim();
    try {
      await post("/api/start", {
        goal: $("goal").value,
        app: $("app").value.trim() || null,
        entity_vars: entity,
        variables,
        generate: $("generate").value,
        max_steps: maxSteps ? Number(maxSteps) : null,
      });
      // secret values are not kept in the page once sent
      for (const box of document.querySelectorAll(".var-secret:checked")) {
        box.closest(".var-row").querySelector(".var-value").value = "";
      }
      refresh();
    } catch (err) {
      $("start-error").textContent = err.message;
    }
  });

  async function stop() {
    try { await post("/api/stop"); } catch (err) { $("start-error").textContent = err.message; }
    refresh();
  }
  $("stop").addEventListener("click", stop);
  $("abort").addEventListener("click", stop);

  // ---- need form ------------------------------------------------------------
  function renderNeed(need) {
    const key = need ? `${need.name}|${need.kind}` : null;
    if (key === shownNeed) return; // keep what the user is typing
    shownNeed = key;
    $("need").hidden = !need;
    $("need-error").textContent = "";
    const box = $("need-input");
    box.replaceChildren();
    if (!need) return;
    $("need-name").textContent = need.name;
    $("need-kind").textContent = `(${need.kind}${need.secret ? ", secrète" : ""})`;
    $("need-desc").textContent = need.description || "";
    $("need-secret").checked = !!need.secret;
    $("need-secret").disabled = !!need.secret;
    let input;
    if (need.options && need.options.length) {
      input = el("select");
      for (const option of need.options) {
        const o = el("option", option);
        o.value = option;
        input.appendChild(o);
      }
    } else {
      input = el("input");
      input.type = need.secret ? "password" : "text";
      if (need.kind === "file") input.placeholder = "/chemin/vers/le/fichier";
    }
    input.id = "need-value";
    input.setAttribute("aria-label", need.name);
    box.appendChild(input);
    input.focus();
  }

  $("need-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = $("need-value");
    try {
      await post("/api/provide", {
        name: $("need-name").textContent,
        value: input.value,
        secret: $("need-secret").checked,
      });
      input.value = "";
      refresh();
    } catch (err) {
      $("need-error").textContent = err.message;
    }
  });

  // ---- generated variables ---------------------------------------------------
  // text values come with the state; a secret (password, code) only on demand
  async function reveal(name) {
    try {
      const data = await post("/api/reveal", { name });
      revealed.set(name, data.value);
    } catch (err) {
      revealed.set(name, `(${err.message})`);
    }
    refresh();
  }

  function renderGenerated(runId, generated) {
    if (runId !== revealedRun) { revealed.clear(); revealedRun = runId; }
    const items = generated.map((g) => {
      const li = el("li");
      if (!g.secret) {
        li.textContent = `${g.name} = ${g.value ?? ""}`;
      } else if (revealed.has(g.name)) {
        li.append(el("span", `${g.name} = ${revealed.get(g.name)}`), " ");
        const hide = el("button", "masquer");
        hide.type = "button";
        hide.addEventListener("click", () => { revealed.delete(g.name); refresh(); });
        li.append(hide);
      } else {
        li.append(el("span", `${g.name} = ***`), " ");
        const show = el("button", "afficher");
        show.type = "button";
        show.addEventListener("click", () => reveal(g.name));
        li.append(show);
      }
      return li;
    });
    $("generated").replaceChildren(...items);
  }

  // ---- live view ------------------------------------------------------------
  function renderTimeline(steps, calls) {
    const items = [];
    for (const s of steps) items.push({ at: s.idx, order: 1, s });
    for (const c of calls) items.push({ at: c.step_idx ?? Infinity, order: 0, c });
    items.sort((a, b) => a.at - b.at || a.order - b.order);
    const rows = items.map((it) => {
      const tr = el("tr");
      if (it.s) {
        const s = it.s;
        tr.append(el("td", s.idx), el("td", s.source, `src-${s.source}`),
          el("td", s.action),
          el("td", s.error ? `échec : ${s.error}` : s.executed ? "exécutée" : "…",
            s.error ? "error" : ""));
      } else {
        const c = it.c;
        const detail = [c.screen_name, c.actions.join(" "), c.goal_reached ? "but atteint" : ""]
          .filter(Boolean).join(" · ");
        tr.className = "ai";
        tr.append(el("td", "IA"), el("td", c.model || "?"), el("td", detail),
          el("td", c.error ? `${c.outcome} : ${c.error}` : `${c.outcome} · ${c.latency_ms ?? "?"} ms`,
            c.error ? "error" : ""));
      }
      return tr;
    });
    $("timeline").replaceChildren(...rows);
  }

  function render(state) {
    const status = $("status");
    status.textContent = state.run_id
      ? `${state.status}${state.need ? " · en attente d'une variable" : ""}`
      : "aucun run";
    status.className = `badge st-${state.status || "none"}`;
    $("start").disabled = state.busy;
    $("stop").disabled = !state.busy;
    const link = $("web-link");
    if (WEB && state.run_id) {
      link.href = `${WEB}/runs/${encodeURIComponent(state.run_id)}`;
      link.hidden = false;
    } else {
      link.hidden = true;
    }
    renderNeed(state.need);
    const vars = Object.entries(state.variables || {}).map(([k, v]) =>
      el("li", `${k} = ${typeof v === "string" ? v : JSON.stringify(v)}`));
    $("variables").replaceChildren(...vars);
    renderGenerated(state.run_id, state.generated || []);
    renderTimeline(state.steps || [], state.ai_calls || []);
    $("log").textContent = (state.log || [])
      .map((l) => (l.err ? `! ${l.text}` : l.text)).join("\n");
  }

  async function refresh() {
    try {
      const r = await fetch("/api/state", { credentials: "same-origin" });
      if (r.ok) render(await r.json());
    } catch (e) { /* server stopped: keep the last view */ }
  }

  addVarRow();
  refresh();
  setInterval(refresh, 1000);
})();
