// The page at the one address. It lists the people this machine runs AppliedIn
// for and adds new ones; everything about a person lives on their own board.
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => (
  { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function note(text, bad) {
  $("note").textContent = text || "";
  $("note").classList.toggle("bad", !!bad);
}

async function load() {
  let d;
  try { d = await (await fetch("/api/users")).json(); }
  catch { note("Could not reach AppliedIn. Is it still running?", true); return; }
  const people = d.users || [];
  $("people").innerHTML = people.map((u) => `<li>
    <a class="person" href="${esc(u.url)}">
      <span class="avatar" aria-hidden="true">${esc((u.name[0] || "?").toUpperCase())}</span>
      <span class="who"><b>${esc(u.name)}</b>
        ${u.has_resume ? `<small>${u.running ? "Running" : "Starts when you open it"}</small>`
                       : `<small class="todo">Needs a résumé to get going</small>`}</span>
      <span class="go" aria-hidden="true">→</span>
    </a></li>`).join("");
  const none = !people.length;
  $("home-title").textContent = none ? "Welcome to AppliedIn" : "Who is applying?";
  $("home-sub").textContent = none
    ? "Start by adding yourself. You will be asked for your résumé and what you are looking for next."
    : "Each person has their own board, résumé, preferences and saved answers.";
  $("add-label").textContent = none ? "Your name" : "Add a person";
  $("add-name").placeholder = none ? "For example alex" : "Their name, for example alex";
  $("add-go").textContent = none ? "Get started" : "Add";
  $("claim").hidden = !d.unclaimed;
  if (none && !d.unclaimed) $("add-name").focus();
}

async function add(name, claim, button) {
  if (!name.trim()) { note("Enter a name first.", true); return; }
  button.disabled = true;
  note("Setting up…");
  let d;
  try {
    d = await (await fetch("/api/users", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, claim }),
    })).json();
  } catch { d = { ok: false, error: "Could not reach AppliedIn." }; }
  button.disabled = false;
  if (!d.ok) { note(d.error || "That did not work.", true); return; }
  location.href = d.url;       // their board starts itself, then asks the rest
}

$("add-form").addEventListener("submit", (e) => {
  e.preventDefault();
  add($("add-name").value, false, $("add-go"));
});
$("claim-form").addEventListener("submit", (e) => {
  e.preventDefault();
  add($("claim-name").value, true, e.submitter);
});

// Light or dark, shared with every board: the choice is saved under one key.
function paintTheme() {
  $("theme-label").textContent = document.documentElement.dataset.theme === "light" ? "Dark" : "Light";
}
$("theme").addEventListener("click", () => {
  const root = document.documentElement;
  root.dataset.theme = root.dataset.theme === "light" ? "dark" : "light";
  try { localStorage.setItem("appliedin.theme", root.dataset.theme); } catch { /* private window */ }
  paintTheme();
});
paintTheme();
load();
