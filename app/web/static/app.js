"use strict";
const $ = (s, el = document) => el.querySelector(s);
const app = $("#app");
let state = { company: null, me: null, overview: null };

const esc = (v) => (v === null || v === undefined ? "" : String(v)).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (v) => (v === null || v === undefined || v === "" ? "" : Number(v).toLocaleString("fr-LU", { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
const STATUS = { sorted: "trié", ok: "accepté", review: "en révision", confirmed: "confirmé", out_of_scope: "hors périmètre", duplicate: "doublon", error: "erreur" };
const TYPES = { invoice: "Facture", credit_note: "Note de crédit", tax_document: "Avis / taxe", payment_confirmation: "Paiement", bank_statement: "Extrait", offer: "Offre", order: "Commande", service_report: "Rapport", contract: "Contrat", reminder: "Rappel", plan_or_drawing: "Plan", other: "Autre" };
const LABELS = { supplier: "Fournisseur", document_number: "N° document", addressee: "Destinataire", invoice_date: "Date facture", due_date: "Échéance", subject: "Objet", order_reference: "Réf. commande", meter: "Compteur / installation", net: "Montant HT", vat_rate: "Taux TVA %", vat_amount: "Montant TVA", gross: "Montant TTC", cash_discount: "Escompte", is_deposit_invoice: "Facture d'acompte", is_final_statement: "Décompte final", credit_note_refers_to: "Annule la facture", advances_deducted: "Acomptes déduits", service_report_numbers: "N° rapports", service_period_start: "Période du", service_period_end: "Période au", tenant_or_unit_mentions: "Locataires / unités nommés", batch_number: "N° lot", execution_date: "Date d'exécution", ordering_account: "Compte débité", transfers: "Virements", statement_number: "N° extrait", statement_date: "Date extrait", account: "Compte", fees: "Frais", document_date: "Date", report_number: "N° rapport", place_or_unit: "Lieu / unité", nature_of_work: "Nature des travaux" };

function toast(msg, err) { const t = $("#toast"); t.textContent = msg; t.className = err ? "err" : ""; t.hidden = false; clearTimeout(t._h); t._h = setTimeout(() => (t.hidden = true), err ? 7000 : 3000); }

async function api(path, opts = {}) {
  const sep = path.includes("?") ? "&" : "?";
  const url = path.startsWith("/api/") && state.company && !path.includes("company=") ? path + sep + "company=" + encodeURIComponent(state.company) : path;
  const r = await fetch(url, { headers: { "Content-Type": "application/json" }, ...opts, body: opts.body ? JSON.stringify(opts.body) : undefined });
  if (r.status === 401) { showLogin(); throw new Error("login"); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || r.statusText);
  return data;
}

function pill(s, label) { return `<span class="pill ${esc(s)}">${esc(label || STATUS[s] || s)}</span>`; }

// ------------------------------------------------------------ login
async function showLogin() {
  $("#top").hidden = true;
  const me = await fetch("/api/me").then((r) => r.json());
  if (me.first_user_setup) {
    app.innerHTML = `<div class="login panel"><h1>Premier compte</h1><p class="muted">Aucun compte n'existe encore. Créez le compte administrateur.</p>
      <input id="n" placeholder="Nom"><input id="p" type="password" placeholder="Mot de passe (8 caractères min.)"><button id="go">Créer</button></div>`;
    $("#go").onclick = async () => { try { await api("/api/setup", { method: "POST", body: { name: $("#n").value, password: $("#p").value } }); toast("Compte créé"); showLogin(); } catch (e) { toast(e.message, 1); } };
    return;
  }
  app.innerHTML = `<div class="login panel"><h1>Registre factures</h1>${me.no_users ? '<p class="muted">Aucun compte : lancez <code>run.bat adduser NOM admin</code> sur la machine du serveur.</p>' : ""}
    <input id="n" placeholder="Nom" autocomplete="username"><input id="p" type="password" placeholder="Mot de passe" autocomplete="current-password"><button id="go">Se connecter</button></div>`;
  const go = async () => { try { await api("/api/login", { method: "POST", body: { name: $("#n").value, password: $("#p").value } }); start(); } catch (e) { toast(e.message, 1); } };
  $("#go").onclick = go;
  $("#p").addEventListener("keydown", (e) => { if (e.key === "Enter") go(); });
  $("#n").focus();
}

async function start() {
  const me = await fetch("/api/me").then((r) => r.json());
  if (!me.user) return showLogin();
  state.me = me.user;
  $("#me").textContent = me.user.name;
  $("#top").hidden = false;
  const ov = await api("/api/overview");
  state.company = state.company || ov.company;
  $("#company").innerHTML = ov.companies.map((c) => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join("");
  $("#company").value = state.company;
  route();
}

$("#company").onchange = (e) => { state.company = e.target.value; route(); };
$("#logout").onclick = async () => { await api("/api/logout", { method: "POST" }).catch(() => {}); showLogin(); };
window.onhashchange = route;

async function route() {
  const h = location.hash || "#/apercu";
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("active", h.startsWith(a.getAttribute("href"))));
  const [, page, arg] = h.split("?")[0].split("/");
  try {
    const views = { apercu: overview, revision: reviewList, document: docView, investiguer: investigate, documents: documents, registre: register, reclamations: claims, runs: runs, test: testView };
    await (views[page] || overview)(arg);
    refreshBadge();
  } catch (e) { if (e.message !== "login") app.innerHTML = `<div class="panel">Erreur : ${esc(e.message)}</div>`; }
}

async function refreshBadge() { try { const ov = await api("/api/overview"); $("#badge-review").textContent = ov.counts.review || ""; } catch (e) { /* ignore */ } }

// ------------------------------------------------------------ overview
async function overview() {
  const ov = await api("/api/overview");
  const c = ov.counts, rs = ov.run_state;
  const lr = ov.last_run;
  app.innerHTML = `<h1>Aperçu</h1>
  <div class="cards">
    <div class="card ${c.review ? "warn" : "ok"}"><div class="n">${c.review || 0}</div><div class="l">en attente de révision</div></div>
    <div class="card ok"><div class="n">${(c.ok || 0) + (c.confirmed || 0)}</div><div class="l">documents acceptés</div></div>
    <div class="card ${ov.open_points ? "warn" : ""}"><div class="n">${ov.open_points}</div><div class="l">points à investiguer ouverts</div></div>
    <div class="card ${ov.open_claims ? "bad" : ""}"><div class="n">${money(ov.claims_amount)} €</div><div class="l">${ov.open_claims} réclamation(s) ouverte(s)</div></div>
    <div class="card"><div class="n">${ov.files}</div><div class="l">fichiers reçus</div></div>
    <div class="card ${ov.intake_waiting.length ? "warn" : ""}"><div class="n">${ov.intake_waiting.length}</div><div class="l">fichier(s) dans l'intake</div></div>
  </div>
  <div class="panel">
    <div class="toolbar"><button id="run" ${rs.running ? "disabled" : ""}>${rs.running ? "Run en cours…" : "Lancer un run maintenant"}</button>
    <span class="muted">Dossier d'intake : <code>${esc(ov.intake_dir)}</code>${ov.nightly_run ? ` · run automatique chaque nuit à ${esc(ov.nightly_run)}` : ""}</span></div>
    ${rs.error ? `<p class="issues review">Dernière erreur : ${esc(rs.error)}</p>` : ""}
    ${lr ? `<p>Dernier run #${lr.id} : ${pill(lr.status, lr.status)} ${esc(lr.started_at)} → ${esc(lr.finished_at || "…")}</p>` : "<p class='muted'>Aucun run encore.</p>"}
    ${ov.last_report ? `<h2>Dernier rapport</h2><pre>${esc(ov.last_report)}</pre>` : ""}
    <h2>Lecteurs</h2><p class="muted">${Object.entries(ov.readers).map(([n, r]) => `${esc(n)} : ${esc(r.model || r.ocr_model + " + " + r.extract_model)}`).join(" · ")}</p>
  </div>`;
  $("#run").onclick = async () => { try { await api("/api/run", { method: "POST" }); toast("Run lancé"); setTimeout(overview, 1500); } catch (e) { toast(e.message, 1); } };
  if (rs.running) setTimeout(() => location.hash.startsWith("#/apercu") || location.hash === "" ? overview() : null, 4000);
}

// ------------------------------------------------------------ document lists
function docTable(rows, empty) {
  if (!rows.length) return `<div class="panel muted">${empty}</div>`;
  return `<div class="tablewrap"><table><thead><tr><th>#</th><th>Type</th><th>Statut</th><th>Fournisseur</th><th>N°</th><th>Date</th><th class="num">TTC</th><th>Pages</th><th>À revoir</th><th>Assigné</th></tr></thead><tbody>
  ${rows.map((d) => `<tr class="click" data-id="${d.id}"><td>${d.id}</td><td>${esc(TYPES[d.type] || d.type)}</td><td>${pill(d.status)}</td><td>${esc(d.supplier)}</td><td>${esc(d.number)}</td><td>${esc(d.date)}</td><td class="num">${money(d.gross)}</td><td>${esc((d.pages || []).join(", "))}</td>
  <td>${d.issues.map((i) => esc(i.message)).join("<br>")}</td><td>${esc(d.assigned_to)}</td></tr>`).join("")}</tbody></table></div>`;
}
function bindRows() { document.querySelectorAll("tr.click[data-id]").forEach((tr) => (tr.onclick = () => (location.hash = "#/document/" + tr.dataset.id))); }

async function reviewList() {
  const rows = await api("/api/documents?status=review");
  app.innerHTML = `<h1>Révision</h1><p class="muted">Le système n'a pas pu lire ou classer ces documents avec certitude. Vérifiez sur le scan, corrigez, confirmez.</p>${docTable(rows, "Rien à réviser.")}`;
  bindRows();
}

async function documents() {
  const p = new URLSearchParams(location.hash.split("?")[1] || "");
  const rows = await api(`/api/documents?status=${p.get("status") || ""}&type=${p.get("type") || ""}&q=${encodeURIComponent(p.get("q") || "")}`);
  app.innerHTML = `<h1>Documents</h1><div class="toolbar">
    <input id="q" placeholder="Rechercher (fournisseur, numéro…)" value="${esc(p.get("q") || "")}">
    <select id="st"><option value="">tous statuts</option>${Object.entries(STATUS).map(([k, v]) => `<option value="${k}" ${p.get("status") === k ? "selected" : ""}>${v}</option>`).join("")}</select>
    <select id="ty"><option value="">tous types</option>${Object.entries(TYPES).map(([k, v]) => `<option value="${k}" ${p.get("type") === k ? "selected" : ""}>${v}</option>`).join("")}</select>
    <button id="f" class="secondary">Filtrer</button><span class="muted">${rows.length} document(s)</span></div>${docTable(rows, "Aucun document.")}`;
  $("#f").onclick = () => (location.hash = `#/documents?status=${$("#st").value}&type=${$("#ty").value}&q=${encodeURIComponent($("#q").value)}`);
  $("#q").addEventListener("keydown", (e) => { if (e.key === "Enter") $("#f").click(); });
  bindRows();
}

// ------------------------------------------------------------ one document: scan beside the fields
async function docView(id) {
  const d = await api("/api/document/" + id);
  const readers = Object.keys(d.readings || {});
  const ra = d.readings[readers[0]] || {}, rb = d.readings[readers[1]] || {};
  const diffFields = new Set((d.issues || []).filter((i) => i.field).map((i) => i.field));
  const fmt = (v) => (Array.isArray(v) ? (v.length && typeof v[0] === "object" ? JSON.stringify(v) : v.join("; ")) : v ?? "");
  const rows = Object.entries(d.field_spec).map(([k, t]) => {
    const v = d.fields[k];
    const complex = t === "array" && Array.isArray(v) && (v.length ? typeof v[0] === "object" : k === "transfers" || k === "fees");
    const input = complex ? `<textarea name="${k}" data-json="1" rows="4">${esc(JSON.stringify(v ?? [], null, 1))}</textarea>`
      : t === "boolean" ? `<select name="${k}"><option value="">—</option><option value="true" ${v === true ? "selected" : ""}>oui</option><option value="false" ${v === false ? "selected" : ""}>non</option></select>`
      : k === "supplier" ? `<input name="${k}" list="suppliers" value="${esc(v)}">`
      : `<input name="${k}" value="${esc(fmt(v))}" ${t === "number" ? 'inputmode="decimal"' : ""}>`;
    const showReadings = diffFields.has(k) && readers.length > 1;
    const page = d.field_pages && d.field_pages[k] ? ` <span class="muted">p. ${d.field_pages[k]}</span>` : "";
    return `<div class="row ${d.required.includes(k) ? "req" : ""} ${showReadings ? "diff" : ""}"><label>${esc(LABELS[k] || k)}${page}</label><div>${input}
      ${showReadings ? `<div class="readings">A : ${esc(fmt(ra[k]))} · B : ${esc(fmt(rb[k]))}</div>` : ""}</div></div>`;
  }).join("");
  const pages = [...d.main_pages.map((p) => [p, "document"]), ...d.annex_pages.map((p) => [p, "annexe"]), ...d.copy_pages.map((p) => [p, "copie tamponnée"])];
  const reg = d.register && Object.keys(d.register).length ? d.register : null;
  const locked = d.status === "confirmed";
  app.innerHTML = `<h1>${esc(TYPES[d.doc_type] || d.doc_type)} #${d.id} ${pill(d.status)}</h1>
  <p class="muted">Fichier « ${esc(d.file.orig_name)} » reçu le ${esc(d.file.received_at)} · pages ${esc(d.main_pages.join(", "))}
  ${d.confirmed_by ? ` · ${d.status === "confirmed" ? "confirmé" : "dernière décision"} par ${esc(d.confirmed_by)} le ${esc(d.confirmed_at)}` : ""} · <a href="/api/pdf/${d.id}" target="_blank">ouvrir le PDF</a></p>
  <div class="split">
    <div class="pages">${pages.map(([p, k]) => `<figure><img loading="lazy" src="/api/page/${d.file_id}/${p}.png?dpi=110" alt="page ${p}"><figcaption>page ${p} — ${k}</figcaption></figure>`).join("")}</div>
    <div>
      ${(d.issues || []).length ? `<div class="panel"><h2>Ce que le système a relevé</h2><ul class="issues">${d.issues.map((i) => `<li class="${i.level}">${esc(i.message)}${i.resolved_by ? ` <span class="muted">(vu par ${esc(i.resolved_by)})</span>` : ""}</li>`).join("")}</ul></div>` : ""}
      <div class="panel form"><h2>Valeurs ${locked ? "(confirmées)" : ""}</h2><form id="f">${rows}</form>
      <datalist id="suppliers">${d.suppliers.map((s) => `<option value="${esc(s)}">`).join("")}</datalist>
      <div class="actions">
        <button id="confirm">${locked ? "Corriger et confirmer à nouveau" : "Confirmer ces valeurs"}</button>
        <button class="secondary" id="dup">Doublon</button>
        <button class="secondary" id="oos">Hors périmètre</button>
        <select id="assign"><option value="">assigner à…</option>${d.users.map((u) => `<option ${d.assigned_to === u ? "selected" : ""}>${esc(u)}</option>`).join("")}</select>
      </div></div>
      ${reg ? `<div class="panel"><h2>Ligne du registre</h2><table>${["Type de pièce", "Catégorie", "Nature (modèle)", "Régime TVA", "Statut rapprochement", "Montant payé", "Date paiement", "Réf. paiement SEPA", "Locataire concerné", "Anomalie / point d'attention", "Remarques"].map((k) => `<tr><th>${esc(k)}</th><td>${esc(reg[k])}</td></tr>`).join("")}</table></div>` : ""}
      ${d.history.length ? `<div class="panel"><h2>Historique</h2>${d.history.map((h) => `<div class="muted">${esc(h.at)} · ${esc(h.user)} · ${esc(h.action)} ${esc(JSON.stringify(h.details))}</div>`).join("")}</div>` : ""}
    </div></div>`;
  $("#confirm").onclick = async () => {
    const values = {};
    for (const el of $("#f").elements) {
      if (!el.name) continue;
      if (el.dataset.json) { try { values[el.name] = JSON.parse(el.value || "[]"); } catch (e) { return toast(`${LABELS[el.name] || el.name} : JSON invalide`, 1); } }
      else values[el.name] = el.value;
    }
    try { const r = await api(`/api/document/${d.id}/confirm`, { method: "POST", body: { values } }); toast(`Confirmé (${STATUS[r.status] || r.status})`); nextReview(d.id); } catch (e) { toast(e.message, 1); }
  };
  const setStatus = async (status) => { const note = prompt("Note (facultatif)") ?? ""; try { await api(`/api/document/${d.id}/status`, { method: "POST", body: { status, note } }); toast("Enregistré"); nextReview(d.id); } catch (e) { toast(e.message, 1); } };
  $("#dup").onclick = () => setStatus("duplicate");
  $("#oos").onclick = () => setStatus("out_of_scope");
  $("#assign").onchange = async (e) => { await api(`/api/document/${d.id}/assign`, { method: "POST", body: { to: e.target.value } }); toast("Assigné"); };
}
async function nextReview(done) { const rows = await api("/api/documents?status=review"); const n = rows.find((r) => r.id !== done); location.hash = n ? "#/document/" + n.id : "#/revision"; }

// ------------------------------------------------------------ investigate, claims
async function investigate() {
  const all = (location.hash.split("?")[1] || "").includes("all=1");
  const rows = await api("/api/investigations" + (all ? "?all=1" : ""));
  app.innerHTML = `<h1>À investiguer</h1><p class="muted">Lu avec certitude, mais quelque chose manque ou ne va pas dans la réalité. Un point se ferme avec une réponse écrite.</p>
  <div class="toolbar"><a href="#/investiguer${all ? "" : "?all=1"}">${all ? "seulement les points actifs" : "voir aussi les points disparus"}</a></div>
  ${invTable(rows)}`;
  bindInv();
}
function invTable(rows) {
  if (!rows.length) return `<div class="panel muted">Aucun point.</div>`;
  return `<div class="tablewrap"><table><thead><tr><th>Type</th><th>Point</th><th>Détails</th><th class="num">Montant</th><th>Statut</th><th>Réponse</th><th></th><th>Doc</th></tr></thead><tbody>
  ${rows.map((r) => `<tr data-inv="${r.id}"><td>${esc(r.kind_label)}${r.active ? "" : " <span class='muted'>(plus trouvé)</span>"}</td><td>${esc(r.title)}</td><td>${esc(r.details)}</td><td class="num">${money(r.amount)}</td>
  <td><select>${["Ouvert", "En cours", "Résolu", "Sans suite"].map((s) => `<option ${r.status === s ? "selected" : ""}>${s}</option>`).join("")}</select></td>
  <td><input value="${esc(r.answer)}" placeholder="réponse"></td><td><button class="secondary">Enregistrer</button></td>
  <td>${r.document_id ? `<a href="#/document/${r.document_id}">#${r.document_id}</a>` : ""}</td></tr>`).join("")}</tbody></table></div>`;
}
function bindInv() {
  document.querySelectorAll("tr[data-inv]").forEach((tr) => ($("button", tr).onclick = async () => {
    try { await api("/api/investigation/" + tr.dataset.inv, { method: "POST", body: { status: $("select", tr).value, answer: $("input", tr).value } }); toast("Enregistré"); } catch (e) { toast(e.message, 1); }
  }));
}
async function claims() {
  const rows = await api("/api/claims");
  const total = rows.filter((r) => ["Ouvert", "En cours"].includes(r.status)).reduce((s, r) => s + (r.amount || 0), 0);
  app.innerHTML = `<h1>Réclamations</h1><div class="toolbar"><span>Ouvert : <b>${money(total)} €</b></span>
  <a href="/api/claims/download?company=${encodeURIComponent(state.company)}"><button class="secondary">Télécharger Excel</button></a></div>${invTable(rows)}`;
  bindInv();
}

// ------------------------------------------------------------ register
async function register() {
  const year = (location.hash.split("?year=")[1] || "");
  const r = await api("/api/register" + (year ? "?year=" + year : ""));
  const cols = ["Date facture", "Fournisseur", "N° facture", "Type de pièce", "Catégorie", "Montant HT", "Montant TVA", "Montant TTC", "Montant payé", "Date paiement", "Statut rapprochement", "Locataire concerné", "Anomalie / point d'attention"];
  const num = new Set(["Montant HT", "Montant TVA", "Montant TTC", "Montant payé"]);
  app.innerHTML = `<h1>Registre ${r.year}</h1><div class="toolbar">
    <select id="y">${r.years.map((y) => `<option ${y === r.year ? "selected" : ""}>${y}</option>`).join("")}</select>
    <a href="/api/register/download?year=${r.year}&company=${encodeURIComponent(state.company)}"><button class="secondary">Télécharger Excel</button></a>
    <span class="muted">${r.lines.length} lignes · généré ${esc(r.generated_at)} · TTC ${money(r.lines.reduce((s, l) => s + (l["Montant TTC"] || 0), 0))} €</span></div>
    <div class="tablewrap"><table><thead><tr>${cols.map((c) => `<th class="${num.has(c) ? "num" : ""}">${esc(c)}</th>`).join("")}<th>PDF</th></tr></thead><tbody>
    ${r.lines.sort((a, b) => String(a["Date facture"] || a["Date paiement"]).localeCompare(String(b["Date facture"] || b["Date paiement"]))).map((l) => `<tr class="click" data-id="${l.Document || ""}">${cols.map((c) => `<td class="${num.has(c) ? "num" : ""}">${c === "Statut rapprochement" ? pill(l[c], l[c]) : num.has(c) ? money(l[c]) : esc(l[c])}</td>`).join("")}
    <td>${l.Document ? `<a href="/api/pdf/${l.Document}" target="_blank" onclick="event.stopPropagation()">PDF</a>` : ""}</td></tr>`).join("")}</tbody></table></div>`;
  $("#y") && ($("#y").onchange = (e) => (location.hash = "#/registre?year=" + e.target.value));
  bindRows();
}

// ------------------------------------------------------------ runs, test
async function runs() {
  const rows = await api("/api/runs");
  app.innerHTML = `<h1>Runs</h1><div class="tablewrap"><table><thead><tr><th>#</th><th>Début</th><th>Fin</th><th>Statut</th><th>Déclencheur</th><th>Échecs</th><th></th></tr></thead><tbody>
  ${rows.map((r) => `<tr><td>${r.id}</td><td>${esc(r.started_at)}</td><td>${esc(r.finished_at)}</td><td>${pill(r.status, r.status)}</td><td>${esc(r.summary && r.summary.trigger)}</td>
  <td>${esc(((r.summary && r.summary.failures) || []).join(" | "))}</td><td><button class="secondary" data-log="${r.id}">journal</button></td></tr>`).join("")}</tbody></table></div><pre id="log" hidden></pre>`;
  document.querySelectorAll("[data-log]").forEach((b) => (b.onclick = async () => { const l = await api(`/api/runs/${b.dataset.log}/log`); const p = $("#log"); p.hidden = false; p.textContent = l.log || "(vide)"; p.scrollIntoView(); }));
}

async function testView() {
  const r = await api("/api/test");
  app.innerHTML = `<h1>Test contre le registre 2026</h1><p class="muted">Objectif : zéro valeur fausse acceptée sans révision, plus une part mesurée de documents en révision.</p>
  <div class="toolbar"><button id="t">Lancer le test</button></div>
  ${r ? `<div class="cards">
    <div class="card ${r.verdict === "OK" ? "ok" : "bad"}"><div class="n">${esc(r.verdict)}</div><div class="l">verdict (${esc(r.at)})</div></div>
    <div class="card ${r.wrong_accepted ? "bad" : "ok"}"><div class="n">${r.wrong_accepted}</div><div class="l">valeurs fausses acceptées</div></div>
    <div class="card ${r.missing ? "bad" : "ok"}"><div class="n">${r.missing}</div><div class="l">documents non trouvés</div></div>
    <div class="card"><div class="n">${r.review_share === null ? "—" : Math.round(r.review_share * 100) + " %"}</div><div class="l">part en révision</div></div>
    <div class="card"><div class="n">${r.extra}</div><div class="l">documents en plus</div></div>
    <div class="card"><div class="n">${r.fields_correct}</div><div class="l">valeurs correctes</div></div></div>
    <div class="panel"><div class="tablewrap"><table><thead><tr><th>Fichier</th><th>Attendus</th><th>Trouvés</th><th>Manquants</th><th>Faux acceptés</th><th>Faux en révision</th><th>Vides</th><th>En plus</th><th>En révision</th></tr></thead><tbody>
    ${r.files.map((f) => `<tr><td>${esc(f.file)}</td><td>${f.expected ?? ""}</td><td>${f.found ?? esc(f.status || "")}</td><td>${f.missing ?? ""}</td><td>${f.wrong_accepted ?? ""}</td><td>${f.wrong_in_review ?? ""}</td><td>${f.empty ?? ""}</td><td>${f.extra ?? ""}</td><td>${f.review ?? ""}</td></tr>`).join("")}
    </tbody></table></div><p class="muted">Détail ligne par ligne : ${esc(r.csv || "dossier data/system/reports")}</p></div>` : "<p class='muted'>Pas encore de test.</p>"}`;
  $("#t").onclick = async () => { $("#t").disabled = true; try { await api("/api/test", { method: "POST", body: { company: state.company } }); testView(); } catch (e) { toast(e.message, 1); $("#t").disabled = false; } };
}

start();