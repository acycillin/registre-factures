# HANDOFF — Registre factures

Everything an agent (or a person) needs to continue this project without the original chat.
Written 16 December 2026. Repository: `github.com/acycillin/registre-factures` (private).

---

## 1. Who and what

- **Owner of the code: Fred.** He decides how it is built: language, structure, libraries, tools.
- **Fränz (Fred's brother)** owns the business side and brings the ideas and the rules. He is not a programmer.
  He produced earlier packages ("Spark - registre factures" v5 and v6) with another AI. **None of that code is
  used here**; the project was rebuilt from scratch. Only his *data* and *business rules* were kept
  (2026 answer key, supplier list, rules — rewritten in our own format).
- **The business:** Immobilière Feidt s.e.n.c. (VAT LU10349072) owns **Scilla\*s Shopping Square**,
  2-4 rue des Scillas, L-2529 Howald, Luxembourg. Pilot company. Later: Alphemi and other group companies.
- **The problem:** the accountant scans paper in batches. One PDF = 12 to 104 mixed pages (invoices, a second
  *stamped* scan of most invoices, payment confirmations, work reports, bank statements, plans).
  Today a person types everything into an Excel invoice register by hand.

## 2. What the system does (the vision)

Every supplier document of a company goes in at one door. The system sorts it, reads it, checks it, links it
and files it. Out come four things:

1. **Invoice register**: Excel per company and year, French, layout of the 2026 register, link to every PDF.
2. **Claims list**: money to get back — paid without invoice, credit note not offset, paid twice, paid above
   approved amount, invoiced more than offered, invoiced after contract end, advance not deducted,
   price ≠ contract. (In 2026, €271,870.67 had been paid without an invoice on file.)
3. **Service-charge statements** per tenant and year (needs lease data that is on no invoice).
4. **Folder tree**: Company / Property / Type / Year / Month, one PDF per document named
   `YYYY.MM.DD - Supplier - Type Number.pdf` (annexes + stamped copy inside the same PDF).

**The one rule: never guess.** A value that cannot be read with certainty stays empty and goes to a person.
An empty value is acceptable; a wrong value in the register is not.

Daily rhythm (design): documents dropped during the day → automatic run at night → morning report every day
(also when nothing came in: "silence never means success") → review queue cleared in the morning →
claims looked at weekly.

### Fred's own additions / differences from Fränz's design
- Fred wants to later **ask an AI questions about the register** (chat over the database). Fränz's design
  explicitly excludes chat. Not built yet. If built: the AI should query the structured database, not re-read PDFs.
- Fred considers running the app on a **separate server**, with the DGX Spark only providing model compute
  (for isolation from his other Spark projects Gymbot and SIRUS). Fränz's design runs code + DB on the Spark.
  Currently: **everything runs on Fred's Windows laptop**, models on the Spark.
- **No NAS yet** (Fränz's design has a Synology NAS for files). Everything is saved under `data/`.

## 3. Infrastructure (current)

```
Fred's laptop (Windows, VS Code, PowerShell)        DGX Spark "spark-6d17" (Ollama)
  project: C:\Users\fred\Desktop\registre_factures     models: qwen3.8:27b, glm-ocr, gpt-oss:20b
  data\  (everything saved)                           Ollama listens on the Spark's localhost:11434 only
        │
        └── localhost:11435 ══ SSH tunnel over WireGuard VPN ══► Spark localhost:11434
            (laptop 10.8.0.2 → Spark 10.8.0.1, user fred)
```

- The tunnel is started with `local\tunnel.local.bat` (plink/PuTTY, contains the SSH password,
  **git-ignored via `local/`**). It must stay open while running the app.
- Port **11435** on purpose: 11434 was once used by an Ollama on the laptop; pointing to the wrong port would
  silently talk to the wrong Ollama.
- Ollama on the Spark is intentionally **not** exposed to the network (no password on Ollama).
- Other Spark projects (Gymbot, SIRUS/Hermes) run *on* the Spark and use `localhost:11434` — that is why they
  never needed a tunnel.

## 4. Working preferences (important)

- **Windows + PowerShell**: commands are `.\run.bat <command>`.
- **No venv.** Packages go into the normal Python install (`run setup` uses `pip install`, falls back to `--user`).
- When changing a file, **give the entire updated file**, not partial edits. No zips for small changes.
- After every change, **give the git commands** to commit and push.
- Keep the structure clean; all saved data in `data/` (or `DATA_DIR` from `.env`).
- Fred works for himself on this; don't defer decisions to Fränz unless Fred asks. Fränz provides ideas/rules.
- Be direct and concise. Test things before claiming they work.

## 5. Project layout

```
app/
  __main__.py      CLI: setup, check, serve, run, test, regenerate, adduser
  config.py        .env + config/settings.yaml, paths under DATA_DIR, Company class (supplier/tenant/addressee matching)
  db.py            SQLite schema (data/system/registre.sqlite) and helpers
  llm.py           model client: Ollama native /api/chat (format=JSON schema, think, num_ctx) or OpenAI-compatible
  pdfs.py          page images (cached), text layer, extract pages into one PDF, images -> PDF
  intake.py        stage 1
  sort.py          stage 2
  read.py          stage 3
  checks.py        stage 4
  rules.py         stage 5 (+ register columns)
  link.py          stage 6 (+ investigation points, claims kinds)
  outputs.py       folder tree filing, register/claims/statements workbooks, register cache
  pipeline.py      the run: all stages, lock, log, summary
  report.py        morning report (file + optional SMTP mail)
  review.py        human actions: confirm, set status, assign, close investigations, users/passwords
  evaluate.py      test against the closed 2026 register
  web/server.py    dashboard (stdlib http.server) + JSON API + nightly scheduler
  web/static/      index.html, app.js, style.css (vanilla JS single page, French UI)
config/
  settings.yaml                     readers/models, dpi, llm backend, dashboard, reference file
  companies/immobiliere-feidt/      company.yaml, suppliers.yaml (40), tenants.yaml (9), rules.yaml,
                                    decisions.yaml, contracts.yaml, leases.yaml (last three empty templates)
reference/reference_2026.json       the closed 2026 register (answer key), 253 lines
tests/sample.py, tests/fake_ollama.py   12-page sample scan + fake model server (no Spark needed)
run.bat / run.sh                    starters (call python -m app)
data/  (git-ignored)                intake/<company>/, companies/<Company>/..., system/ (db, work cache, logs, reports)
local/ (git-ignored)                machine-only files (tunnel.local.bat)
```

Dependencies: `pymupdf`, `pyyaml`, `openpyxl` (everything else is the standard library).

## 6. How a document goes through (what the code does)

**1 Intake (`intake.py`)** — files in `data/intake/<company id>/` (PDF, images, Multiline CSV exports) are moved
untouched to `data/companies/<Company>/Originaux/YYYY-MM-DD/HHMMSS_NNNNN - name.pdf`. SHA-256 checksum: the same
file again goes to `_deja_traite/` and is not processed. Images get a PDF copy. CSV → `bank_movements` table
(column names auto-detected).

**2 Sort (`sort.py`)** — one classifier call per page (reader A model) → page type (12 types incl. tax_document)
+ header hints (supplier, number, date, total, page_of, addressee, batch, stamp). Grouping is **code, not AI**:
- invoice/credit note/tax doc page with a new number → new document; same number right after its original
  → more original pages; same number later → **copy** (stamped second scan, proof of approval);
- unnumbered bill page right after the current document → attached unless contradicted (other supplier,
  "1/…", different total), with a note;
- payment confirmations / bank statements → own documents (consecutive pages grouped by batch);
- offers, contracts, reminders → own documents; service reports, plans, orders, other → **annexes** of the
  open invoice, otherwise own documents. Page order is never used as a rule.

**3 Read (`read.py`)** — two independent readers per document:
- **reader A** `vision_json`: `qwen3.8:27b` sees the page images (main pages, max 8 = first 4 + last 4,
  plus up to 3 annex pages for tenant mentions) and returns JSON;
- **reader B** `ocr_then_extract`: `glm-ocr` turns each page into text (prompt "Text Recognition:"; if the PDF
  has a text layer it is used instead), then `gpt-oss:20b` extracts the same JSON from the text.
Field families: bill (supplier, number, addressee, dates, subject, order ref, meter, net, VAT rate, VAT, gross,
discount, deposit/final flags, credit-note target, advances deducted, report numbers, service period, tenant
mentions), payment (batch, date, account, transfer lines), statement (fees), offer/order, report, simple.
**A value counts only when both agree** (numbers ±0.005, numbers/refs normalised, supplier via supplier list,
lines matched by amount+reference). Free text (subject…) is taken from A when both have one. Tenants = those
matched by both. Disagreement on a required field → review, showing both readings. Each value keeps its page.
For bills with a copy, reader A also reads the approved amount from the stamp. `READERS=reader_a` in `.env`
= single-reader test mode (flagged).

**4 Check (`checks.py`)** — code decides: required fields present; supplier on the list (never created);
net + VAT = gross (0.01 printed rounding = flag, more = review); VAT rate in {17,14,8,3,0}; VAT vs rate
consistency (flag); addressee = company (group company → neutral flag; other → review); dates plausible,
due ≥ invoice date; duplicate (same supplier + number) → review; out-of-scope rules → `out_of_scope`.

**5 Rules (`rules.py`)** — register line (31 French columns of the 2026 register + "Lien PDF" + "Document"):
type (Facture / Acompte / Note de crédit / Autre / Frais bancaire), category = supplier default + flag when the
subject contains exception words, nature (Opex/CapEx/…), VAT regime (foreign supplier → Autoliquidation,
bank → Exonéré), **credit notes negative**, owner pays the net by default, tenant filled only when named on the
document (and then flagged "refacturation possible, à confirmer" — a named tenant is *not* a recharge decision).
`decisions.yaml` (Fränz's one-off decisions, by supplier + number) overrides the line last.

**6 Link (`link.py`)** — payment lines from accepted payment confirmations; invoice ↔ payment by invoice number
inside the payment reference (one transfer for several invoices only if the total matches); then amount-only
matching for non-recurring suppliers (status "À rapprocher", needs confirmation). Credit note ↔ invoice by
reference. Deposit ↔ final statement by advance numbers. Statuses: Complet, À vérifier, Non payée (à payer),
À rapprocher, Solde à rapprocher, Paiement non retrouvé, Acompte en attente. Points to investigate (table
`investigations`, upserted by stable key, a person's status/answer is kept): payment without invoice,
invoices to request per supplier, credit not offset, overdue, possible recharge, supplier open points (G4S
2026), late prior-year payment, double payment (same number / period / service report / overpaid), paid above
approved, invoiced more than offer/order, after contract end, price ≠ contract, batch without bank movement /
debited twice (only when a Multiline export exists). Payments without invoice also become register lines
"À vérifier". Bank statement fees become "Frais bancaire" lines.

**Outputs (`outputs.py`)** — accepted/confirmed documents are filed into the tree; register cached in
`data/system/work/register_<company>.json`; workbooks in `<Property>/Registre/`: `Registre factures <year>`
(sheets Factures, À investiguer, Paiements sans pièce, Paramètres, Stats with zero-controls),
`Réclamations`, and `Décomptes de charges/<year>/` per tenant in `leases.yaml` (direct recharges 100 %, common
costs × share, minus advances, optional cap; service period from the reading, else invoice year with a note).

**Review (`review.py`)** — confirm (values typed by the person; supplier must be on the list; bills must add up;
fields locked; audit trail), duplicate / out of scope, assign, close investigation (answer required for
Résolu / Sans suite). After any action the register is regenerated (no model call).

## 7. Dashboard

`.\run.bat serve` → http://127.0.0.1:8765 (French UI). Login (users in DB, PBKDF2; first admin can be created
from the page only from localhost, or `run adduser NAME admin`). Pages: Aperçu (counts, run now, last report,
readers), Révision, document view (scan images beside the fields, both readings where they differ, issues,
register line, history), À investiguer, Documents (search/filter), Registre (year, Excel download),
Réclamations, Runs (logs), Test 2026. Nightly run at `NIGHTLY_RUN` (default 02:00) while the server runs.

## 8. Commands

| Command | |
|---|---|
| `.\run.bat setup` | pip install, create `.env` from `.env.example`, create `data\` |
| `.\run.bat check` | model server + the three models + config + users |
| `.\run.bat serve` | dashboard + nightly run |
| `.\run.bat run [company]` | process intake now |
| `.\run.bat test` | compare with `reference/reference_2026.json` |
| `.\run.bat regenerate` | rebuild outputs from the DB |
| `.\run.bat adduser NAME [admin]` | dashboard account |

`.env` (git-ignored): `DATA_DIR`, `LLM_BACKEND=ollama`, `LLM_ENDPOINT=http://localhost:11435`,
`READER_A_MODEL`, `READER_B_OCR_MODEL`, `READER_B_EXTRACT_MODEL`, `READERS`, `DASHBOARD_HOST/PORT`,
`NIGHTLY_RUN`, optional `SMTP_*`, `MAIL_TO`, `MAIL_TO_ON_FAILURE`.

## 9. The test data (2026)

- 14 scan PDFs `doc07378020260909173815.pdf` … `doc07379320260909190607.pdf`, 873 pages, French/German.
  **Not in git.** File 1 (`doc07378020260909173815.pdf`, 76 pages, 17 documents) is the tuning file.
- `reference_2026.json`: 253 register lines (214 Facture, 20 Frais bancaire, 15 Acompte, 3 Note de crédit
  (negative), 1 Autre). **193 lines have a scanned document** and are what the test expects. Page field grammar:
  `2 (copie 4)`, `5–6 (copie 9–10)`, `63 + 62 (…)` (page 2 scanned first), `— (facture absente ; virement p. 36)`
  = no invoice scanned. File `doc07379120260909185456.pdf` has no register line (out of scope content).
- The register itself was made by AI from the same scans: a "wrong value" may be a register error.
- **Test target:** zero wrong values accepted without review (`wrong_accepted` = 0), plus a measured share in
  review. Per field: correct / wrong_accepted / wrong_in_review / empty. Compared: number, gross, net, VAT,
  date, supplier. Results in `data/system/reports/test_*.json|csv` and the dashboard.

## 10. Status (16 Dec 2026)

- Built and tested **end to end with the fake model server** (`tests/`): grouping, copy/annex detection,
  two-reader disagreement → review, unknown supplier → review, arithmetic → review, out of scope, payment
  matching, payment without invoice, credit note not offset, bank fee lines, duplicate file, Multiline CSV,
  filing, workbooks, dashboard (all pages, in headless Chrome), review actions, test.
- `run check` against the real Spark: **ALL OK** (all three models present, tunnel works).
- Dashboard login bug (key handler blocked typing) fixed.
- **Not yet done: the first real run on the real scans.** Next step: put file 1 in
  `data\intake\immobiliere-feidt\`, "Lancer un run maintenant", then Test 2026. Expect prompt tuning.

## 11. Known weak spots / next work

1. Prompts are untested on real scans; page classification and the two readers will need tuning on file 1.
   Rule: never put supplier names, numbers or amounts of the 14 test scans into prompts or code.
2. Speed unknown: 1 classifier call per page + 2–3 calls per document (+ OCR per page). Sequential.
   Possible: parallel requests (`OLLAMA_NUM_PARALLEL` on the Spark) — not implemented in the pipeline yet.
3. Reader B: GLM-OCR output is plain text; extraction quality depends on gpt-oss:20b. Free-text fields are
   not compared word for word.
4. Grouping: page 2 scanned before page 1 can split a document; a number read differently on the copy makes
   an extra document. The stamp flag is collected but not used for grouping.
5. Amount-only payment matching for non-recurring suppliers gives "À rapprocher" (needs confirmation).
6. Charge statements need `leases.yaml` filled (lease key, rechargeable categories, advances) — empty now.
7. `contracts.yaml` empty → no contract checks yet. `decisions.yaml` empty.
8. Review form: transfer/fee lines are edited as JSON text.
9. No chat-over-the-register yet (Fred wants it).
10. Data lives on the laptop for now; NAS / separate server later. Backups not implemented (design: nightly
    DB dump + off-site copy).
11. Report e-mail only if SMTP is configured.

## 12. Testing without the Spark

```powershell
$env:DATA_DIR="C:\temp\registre-test"
python tests\sample.py            # sample scan into the test intake + fixtures
python tests\fake_ollama.py       # fake Ollama on port 11499 (keep running)
$env:LLM_ENDPOINT="http://localhost:11499"
.\run.bat run
.\run.bat serve
```

## 13. Git hygiene

`.gitignore` covers `data/`, `.env`, `local/`, `__pycache__/`, `.venv/`, generated test fixtures.
Before every commit: `git status` must show no `data/`, `.env`, `local/`. The repo was recreated once because
`local/` had been committed before the ignore rule existed.