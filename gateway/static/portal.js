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

function toast(text) {
  const t = $("toast");
  t.textContent = text;
  t.classList.add("show");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => t.classList.remove("show"), 1800);
}

async function copy(text, label) {
  try {
    await navigator.clipboard.writeText(text);
    toast(`${label} copied`);
  } catch {
    toast("Couldn't copy. Select the text and copy it instead");
  }
}

// Real short code everywhere.
api("/api/info").then(({ service_code }) => {
  if (!service_code) return;
  document.querySelectorAll("[data-code]").forEach((el) => (el.textContent = service_code));
  document.querySelectorAll("[data-direct]").forEach((el) => (el.textContent = service_code.replace("#", "*N#")));
});

// ---------- agent prompt ----------
let prompt = "";
fetch("/agent.md").then((r) => r.text()).then((t) => {
  prompt = t;
  $("prompt-text").textContent = t;
});
document.querySelectorAll("[data-copy-prompt]").forEach((b) => {
  b.onclick = () => (prompt ? copy(prompt, "Agent prompt") : toast("Still loading, try again"));
});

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
  if (!ended) $("sim-input").focus({ preventScroll: true });
}

$("dial").onclick = () => { session = crypto.randomUUID(); sim("", true); };
$("send").onclick = () => sim($("sim-input").value, false);
$("sim-input").onkeydown = (e) => { if (e.key === "Enter" && !$("send").disabled) $("send").click(); };
$("hang").onclick = () => { session = null; show("Session ended.", true); };

// ---------- register ----------
$("reg-form").onsubmit = async (e) => {
  e.preventDefault();
  $("reg-error").textContent = "";
  try {
    const a = await api("/api/apps", { method: "POST", body: JSON.stringify(Object.fromEntries(new FormData(e.target))) });
    $("reg-id").textContent = a.id;
    $("reg-option").textContent = a.option;
    $("reg-code").textContent = (document.querySelector("[data-code]").textContent || "*920*260#").replace("#", `*${a.option}#`);
    $("reg-secret").textContent = a.secret;
    $("reg-done").hidden = false;
    e.target.hidden = true;
    $("sim-app").value = a.id;
    document.querySelector(".sim-opts").open = true;
  } catch (err) {
    $("reg-error").textContent = err.message;
  }
};
$("reg-copy").onclick = () => copy($("reg-secret").textContent, "Secret");

// ---------- manage ----------
let mine = null;

$("load-form").onsubmit = async (e) => {
  e.preventDefault();
  $("load-error").textContent = "";
  const f = Object.fromEntries(new FormData(e.target));
  try {
    fill(await api(`/api/apps/${encodeURIComponent(f.id)}`, { headers: { "X-App-Secret": f.secret } }));
    mine = f;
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
  $("edit-status").textContent = a.status === "live" ? `live · option ${a.option}` : a.status;
}

$("edit-form").onsubmit = async (e) => {
  e.preventDefault();
  const msg = $("edit-error");
  msg.textContent = "";
  msg.classList.remove("ok");
  try {
    fill(await api(`/api/apps/${encodeURIComponent(mine.id)}`, {
      method: "PATCH",
      headers: { "X-App-Secret": mine.secret },
      body: JSON.stringify(Object.fromEntries(new FormData(e.target))),
    }));
    msg.textContent = "Saved.";
    msg.classList.add("ok");
  } catch (err) {
    msg.textContent = err.message;
  }
};
