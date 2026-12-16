"""Stage 1 - Intake.

One intake folder per company (data/intake/<company id>/). Whoever receives a document drops it there.
On arrival the file is moved, untouched, to the company's Originaux folder with date, time and a number.
The same file dropped twice is recognised by its checksum and processed once.
Bank movements exported from Multiline (CSV) go through the same door.
"""
import csv
import datetime
import hashlib
import logging
import pathlib
import shutil

from . import db
from .config import safe_filename
from .pdfs import IMAGE_TYPES, page_count, to_pdf

log = logging.getLogger("intake")

ACCEPTED = {".pdf", ".csv"} | IMAGE_TYPES


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _next_number(company_id):
    r = db.q1("SELECT COUNT(*) AS n FROM files WHERE company = ?", company_id)
    return (r["n"] if r else 0) + 1


def take_in(company):
    """Move every new file from the company's intake folder to Originaux. Returns the new file rows."""
    intake = company.intake_dir()
    intake.mkdir(parents=True, exist_ok=True)
    new = []
    for path in sorted(p for p in intake.iterdir() if p.is_file()):
        if path.name.startswith(".") or path.suffix.lower() not in ACCEPTED:
            continue
        digest = sha256(path)
        known = db.q1("SELECT id, orig_name FROM files WHERE company = ? AND sha256 = ?", company.id, digest)
        if known:
            dup_dir = intake / "_deja_traite"
            dup_dir.mkdir(exist_ok=True)
            shutil.move(str(path), dup_dir / path.name)
            log.info("already processed (same content as file #%s %s): %s", known["id"], known["orig_name"], path.name)
            continue
        stamp = datetime.datetime.now()
        number = _next_number(company.id)
        day_dir = company.originals_dir() / stamp.strftime("%Y-%m-%d")
        day_dir.mkdir(parents=True, exist_ok=True)
        stored = day_dir / f"{stamp:%H%M%S}_{number:05d} - {safe_filename(path.stem)}{path.suffix.lower()}"
        shutil.move(str(path), stored)
        kind = "bank_export" if path.suffix.lower() == ".csv" else "pdf"
        if path.suffix.lower() in IMAGE_TYPES:
            # the original image stays as it is; a PDF copy next to it is what gets processed
            pdf = stored.with_suffix(".pdf")
            to_pdf(stored, pdf)
            work_path = pdf
        else:
            work_path = stored
        pages = page_count(work_path) if kind == "pdf" else None
        file_id = db.ex(
            "INSERT INTO files(company, sha256, orig_name, stored_path, kind, received_at, page_count, status) "
            "VALUES (?,?,?,?,?,?,?,?)",
            company.id, digest, path.name, str(work_path), kind, db.now(), pages, "new")
        log.info("file #%s in: %s (%s pages)", file_id, path.name, pages)
        if kind == "bank_export":
            import_bank_export(company, file_id, work_path)
        new.append(db.q1("SELECT * FROM files WHERE id = ?", file_id))
    return new


# Multiline export: column names differ between versions, so several spellings are accepted.
_COLS = {
    "date": ["date", "date opération", "date operation", "date valeur", "booking date", "datum"],
    "amount": ["montant", "amount", "betrag"],
    "debit": ["débit", "debit"],
    "credit": ["crédit", "credit"],
    "counterparty": ["contrepartie", "bénéficiaire", "beneficiaire", "counterparty", "nom", "name"],
    "reference": ["référence", "reference", "communication", "libellé", "libelle", "description"],
    "batch": ["lot", "batch", "référence lot", "multiline", "ordre"],
}


def _num(v):
    if v in (None, ""):
        return None
    v = str(v).replace(" ", "").replace(" ", "")
    if "," in v and "." in v:
        v = v.replace(".", "").replace(",", ".") if v.rfind(",") > v.rfind(".") else v.replace(",", "")
    else:
        v = v.replace(",", ".")
    try:
        return round(float(v), 2)
    except ValueError:
        return None


def import_bank_export(company, file_id, path):
    raw = pathlib.Path(path).read_bytes()
    text = None
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            pass
    dialect = csv.Sniffer().sniff(text[:4096], delimiters=";,\t")
    rows = list(csv.DictReader(text.splitlines(), dialect=dialect))
    if not rows:
        db.update("files", file_id, status="error", error="export vide")
        return 0
    header = {h.strip().lower(): h for h in rows[0].keys() if h}
    pick = {k: next((header[c] for c in cands if c in header), None) for k, cands in _COLS.items()}
    n = 0
    for r in rows:
        amount = _num(r.get(pick["amount"])) if pick["amount"] else None
        if amount is None and (pick["debit"] or pick["credit"]):
            debit, credit = _num(r.get(pick["debit"])), _num(r.get(pick["credit"]))
            amount = -abs(debit) if debit else credit
        if amount is None:
            continue
        db.ex("INSERT INTO bank_movements(company, file_id, date, amount, counterparty, reference, batch) VALUES (?,?,?,?,?,?,?)",
              company.id, file_id, (r.get(pick["date"]) or "").strip() if pick["date"] else None, amount,
              (r.get(pick["counterparty"]) or "").strip() if pick["counterparty"] else None,
              (r.get(pick["reference"]) or "").strip() if pick["reference"] else None,
              (r.get(pick["batch"]) or "").strip() if pick["batch"] else None)
        n += 1
    db.update("files", file_id, status="sorted")
    log.info("bank export #%s: %s movements", file_id, n)
    return n
