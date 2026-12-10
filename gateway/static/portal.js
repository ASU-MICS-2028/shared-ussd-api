const $ = (id) => document.getElementById(id);

async function api(path, opts = {}) {
  const res = await fetch(path, {
    ...opts,
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const d = data.detail;
    throw new Error(Array.isArray(d) ? d.map((e) => `${e.loc.at(-1)}: ${e.msg}`).join("; ") : d || res.statusText);
  }
  return data;
}

// Show the real short code everywhere.
api("/api/info").then(({ service_code }) => {
  if (!service_code) return;
  document.querySelectorAll("[data-code]").forEach((el) => (el.textContent = service_code));
  document.querySelectorAll("[data-direct]").forEach((el) => (el.textContent = service_code.replace("#", "*N#")));
});

// ---------- register ----------
$("reg-form").onsubmit = async (e) => {
  e.preventDefault();
  $("reg-error").textContent = "";
  try {
    const a = await api("/api/apps", { method: "POST", body: JSON.stringify(Object.fromEntries(new FormData(e.target))) });
    $("reg-id").textContent = a.id;
    $("reg-secret").textContent = a.secret;
    $("reg-done").hidden = false;
    e.target.hidden = true;
    $("sim-app").value = a.id;
  } catch (err) {
    $("reg-error").textContent = err.message;
  }
};
$("reg-copy").onclick = () => navigator.clipboard.writeText($("reg-secret").textContent);

// ---------- simulator ----------
let session = null;

async function sim(input, isNew) {
  try {
    const data = await api("/simulator/ussd", {
      method: "POST",
      body: JSON.stringify({ session_id: session, phone: $("sim-phone").value, input, new: isNew, app_id: $("sim-app").value.trim() }),
    });
    show(data.message, data.end);
  } catch (err) {
    show(err.message, true);
  }
}

function show(text, ended) {
  $("screen").textContent = text;
  $("screen").classList.toggle("ended", ended);
  $("sim-input").disabled = $("send").disabled = ended;
  $("sim-input").value = "";
  if (!ended) $("sim-input").focus();
}

$("dial").onclick = () => { session = crypto.randomUUID(); sim("", true); };
$("send").onclick = () => sim($("sim-input").value, false);
$("sim-input").onkeydown = (e) => { if (e.key === "Enter" && !$("send").disabled) $("send").click(); };
$("hang").onclick = () => { session = null; show("Session ended.", true); };

// ---------- my app ----------
let mine = null;

$("load-form").onsubmit = async (e) => {
  e.preventDefault();
  $("load-error").textContent = "";
  const f = Object.fromEntries(new FormData(e.target));
  try {
    const a = await api(`/api/apps/${encodeURIComponent(f.id)}`, { headers: { "X-App-Secret": f.secret } });
    mine = f;
    fill(a);
  } catch (err) {
    $("load-error").textContent = err.message;
  }
};

function fill(a) {
  const ed = $("edit-form");
  ed.hidden = false;
  ed.name.value = a.name;
  ed.url.value = a.url;
  ed.format.value = a.format;
  $("edit-status").textContent = a.status === "live" ? `live, menu option ${a.option}` : a.status;
}

$("edit-form").onsubmit = async (e) => {
  e.preventDefault();
  $("edit-error").textContent = "";
  try {
    const a = await api(`/api/apps/${encodeURIComponent(mine.id)}`, {
      method: "PATCH",
      headers: { "X-App-Secret": mine.secret },
      body: JSON.stringify(Object.fromEntries(new FormData(e.target))),
    });
    fill(a);
    $("edit-error").textContent = "Saved.";
  } catch (err) {
    $("edit-error").textContent = err.message;
  }
};

// ---------- tabs (#docs, #register, #simulator, #mine) ----------
function route() {
  const id = ["docs", "register", "simulator", "mine"].includes(location.hash.slice(1)) ? location.hash.slice(1) : "docs";
  document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p.id === id));
  document.querySelectorAll("nav a").forEach((a) => {
    const on = a.getAttribute("href") === `#${id}`;
    a.classList.toggle("active", on);
    if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
}
addEventListener("hashchange", route);
route();
