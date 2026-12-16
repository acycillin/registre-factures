# Registre factures

Every supplier document of a company goes in at one door. The system sorts it, reads it with two
independent AI readers, checks it in code, links it to payments and files it. Out come:

1. an invoice register per company and year (Excel, layout of the 2026 register, link to every PDF)
2. a claims list: money to get back (paid without invoice, credit note not offset, paid twice, ...)
3. service-charge statements per tenant and year
4. a folder tree with one PDF per document: company / property / type / year / month

**The one rule: the system never guesses.** A value that is not certain stays empty and goes to a person.

## Quick start (Windows, no venv)

```bat
run setup                 :: installs pymupdf, pyyaml, openpyxl and creates .env + data\
:: edit .env: LLM_ENDPOINT (tunnel: http://localhost:11435)
run check                 :: model server, models, configuration
run adduser fred admin    :: dashboard account
run serve                 :: dashboard on http://127.0.0.1:8765 + nightly run
```

Drop scans (PDF, photos) and Multiline exports (CSV) into `data\intake\immobiliere-feidt\`,
then press "Lancer un run maintenant" in the dashboard, or `run run`.

On the Spark: pull the three models once.

```bash
ollama pull qwen3.8:27b     # reader A: vision model
ollama pull glm-ocr         # reader B: OCR
ollama pull gpt-oss:20b     # reader B: text extraction
```

## Commands

| Command | What it does |
|---|---|
| `run setup` | install packages, create `.env` and the data folder |
| `run check` | is everything reachable and configured |
| `run serve` | dashboard + automatic run every night (`NIGHTLY_RUN`) |
| `run run [company]` | process the intake folders now |
| `run test` | compare with the closed 2026 register (`reference/reference_2026.json`) |
| `run regenerate` | rebuild register, claims, statements and folder tree from the database |
| `run adduser NAME [admin]` | create or reset a dashboard account |

## How a document goes through

| Stage | Code | What happens | What it never does |
|---|---|---|---|
| 1 Intake | `app/intake.py` | file moved untouched to `Originaux` with date, time, number; same file twice is recognised by checksum | process the same file twice |
| 2 Sort | `app/sort.py` | each page classified; pages grouped into documents; stamped second scan kept as copy; annexes attached | use page order as a rule |
| 3 Read | `app/read.py` | reader A (vision model) and reader B (OCR + text model) read separately; a value counts only when both agree; page of every value kept | complete, correct or fill in a value |
| 4 Check | `app/checks.py` | net + VAT = gross, VAT rate, known supplier, addressee, scope, duplicate, dates; pass all or go to review | create a supplier |
| 5 Rules | `app/rules.py` | register line: category, nature, VAT regime, tenant (only when named), decisions | add to or reinterpret a rule |
| 6 Link | `app/link.py` | invoice ↔ payment, credit note, advance ↔ final statement, offer/order, approval stamp, service report, contract, batch ↔ bank movement; 7 statuses; points to investigate | match on amount alone for recurring suppliers |

Then `app/outputs.py` files the PDFs and writes the workbooks, `app/report.py` writes the morning report
(and mails it if SMTP is set), `app/pipeline.py` runs it all, `app/web/` is the dashboard.

## Two queues

- **Révision**: the system could not read or classify with certainty. A person checks the scan beside
  the fields (both readings shown where they differ) and confirms. A confirmed value is never changed by the system.
- **À investiguer**: read correctly, but something is missing or wrong in reality (paid without invoice,
  credit note not offset, overdue, possible recharge to a tenant). Closed with a written answer.

## Project layout

```
app/                     the program
config/settings.yaml     readers, models, dashboard, data folder
config/companies/<id>/   one folder per company: company, suppliers, tenants, rules, decisions, contracts, leases
reference/               the closed 2026 register, for run test
tests/                   sample scan + fake model server, for testing without the Spark
data/                    everything the system saves (DATA_DIR in .env), never in git:
  intake/<company>/        drop documents here
  companies/<Company>/     Originaux/ and <Property>/Factures, Notes de crédit, Paiements, Offres et commandes,
                           Rapports et bons, Contrats, Autres, Registre/
  system/                  database, page cache, logs, reports
```

## Adding a company

Copy `config/companies/immobiliere-feidt/` to a new folder and fill in its files. No programming.

## Testing without the Spark

```bat
set DATA_DIR=C:\temp\registre-test
python tests\sample.py              :: 12-page sample scan with known answers
python tests\fake_ollama.py         :: fake model server on port 11499
set LLM_ENDPOINT=http://localhost:11499
run run
run serve
```
