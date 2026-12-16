"""Builds a 12-page sample scan with known answers, for testing without the Spark.

    python tests/sample.py          -> data/intake/immobiliere-feidt/sample_scan.pdf + tests/fixtures.json
    python tests/fake_ollama.py     -> a fake model server on port 11499 that answers from fixtures.json
    then set LLM_ENDPOINT=http://localhost:11499 and run.

The pages are plain text drawings (no real invoices); the fake server recognises each page by its image.
"""
import hashlib
import json
import pathlib
import sys

import pymupdf

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.config import INTAKE_DIR, SETTINGS  # noqa: E402

N = None


def page(t, supplier=N, number=N, date=N, total=N, page_of=N, addressee="Immobilière Feidt s.e.n.c.", batch=N, stamp=False):
    return {"page_type": t, "supplier": supplier, "document_number": number, "document_date": date, "total": total,
            "page_of": page_of, "addressee": addressee if t in ("invoice", "credit_note") else None,
            "batch_number": batch, "has_stamp_or_handwriting": stamp}


def bill(supplier, number, date, net, vat, gross, rate=17, subject="", due=None, tenants=(), **extra):
    d = {"supplier": supplier, "document_number": number, "addressee": "Immobilière Feidt s.e.n.c.", "invoice_date": date,
         "due_date": due, "subject": subject, "order_reference": None, "meter": None, "net": net, "vat_rate": rate,
         "vat_amount": vat, "gross": gross, "cash_discount": None, "is_deposit_invoice": False, "is_final_statement": False,
         "credit_note_refers_to": None, "advances_deducted": [], "service_report_numbers": [], "service_period_start": None,
         "service_period_end": None, "tenant_or_unit_mentions": list(tenants)}
    d.update(extra)
    return d


PAGES = [
    page("payment_confirmation", batch="1970757"),
    page("invoice", "Paul Wagner et Fils S.A.", "125105460", "2025-12-15", 723.53, "1/1"),
    page("service_report", "Paul Wagner et Fils S.A."),
    page("invoice", "Paul Wagner et Fils S.A.", "125105460", "2025-12-15", 723.53, "1/1", stamp=True),
    page("invoice", "Enovos Luxembourg S.A.", "382601597", "2026-01-05", N, "1/2"),
    page("invoice", "Enovos Luxembourg S.A.", N, N, 662.29, "2/2"),
    page("invoice", "Acomé S.A.", "A-260111", "2026-01-11", 1000.00, "1/1"),
    page("credit_note", "Enovos Luxembourg S.A.", "510243806", "2026-02-01", 504.05, "1/1"),
    page("invoice", "Foo Bar Sàrl", "FB-77", "2026-02-02", 50.00, "1/1"),
    page("bank_statement"),
    page("invoice", "Acomé S.A.", "A-260200", "2026-02-10", 2340.00, "1/1"),
    page("invoice", "Mateco S.à r.l.", "M-1001", "2026-02-15", 118.00, "1/1"),
]

DOCS = {   # first main page -> (reader A answer, reader B answer)
    1: {"batch_number": "1970757", "execution_date": "2026-01-15", "ordering_account": "LU29 0019 1300 1802 8000",
        "transfers": [{"payee": "Paul Wagner et Fils", "amount": 723.53, "reference": "Facture 125105460"},
                      {"payee": "Enovos Luxembourg", "amount": 662.29, "reference": "382601597"},
                      {"payee": "Mateco", "amount": 450.00, "reference": "M-0999"}]},
    2: bill("Paul Wagner et Fils S.A.", "125105460", "2025-12-15", 618.40, 105.13, 723.53, subject="Dépannage alarme salon de coiffure",
            due="2026-01-14", tenants=["coiffeur"], service_report_numbers=["235044"]),
    5: bill("Enovos Luxembourg S.A.", "382601597", "2026-01-05", 566.06, 96.23, 662.29, subject="Électricité janvier", due="2026-01-20",
            service_period_start="2026-01-01", service_period_end="2026-01-31"),
    7: bill("Acomé S.A.", "A-260111", "2026-01-11", 854.70, 145.30, 1000.00, subject="Réparation porte", due="2026-02-10"),
    8: bill("Enovos Luxembourg S.A.", "510243806", "2026-02-01", 430.81, 73.24, 504.05, subject="Note de crédit", credit_note_refers_to="999999"),
    9: bill("Foo Bar Sàrl", "FB-77", "2026-02-02", 42.74, 7.26, 50.00, subject="Divers"),
    10: {"statement_number": "001/26", "statement_date": "2026-01-08", "account": "LU29 0019 1300 1802 8000",
         "fees": [{"date": "2026-01-08", "amount": 58.50, "description": "Servicing fee"}]},
    11: bill("Acomé S.A.", "A-260200", "2026-02-10", 2000.00, 340.00, 2340.00, subject="Travaux Orchimont"),
    12: bill("Mateco S.à r.l.", "M-1001", "2026-02-15", 100.00, 17.00, 118.00, subject="Location nacelle"),
}
DISAGREE = {7: {"gross": 1600.00}}           # reader B reads the Acomé total differently -> review
APPROVALS = {4: {"approved_amount": 723.53, "approval_text": "Bon à payer 723,53"}}

# what the register should say (for "run test")
REFERENCE = [
    {"Page": "2 (copie 4)", "Fournisseur": "Paul Wagner et Fils S.A.", "N° facture": "125105460", "Montant TTC": 723.53, "Montant HT": 618.40, "Montant TVA": 105.13, "Date facture": "2025-12-15"},
    {"Page": "5–6", "Fournisseur": "Enovos Luxembourg S.A.", "N° facture": "382601597", "Montant TTC": 662.29, "Montant HT": 566.06, "Montant TVA": 96.23, "Date facture": "2026-01-05"},
    {"Page": "7", "Fournisseur": "Acomé S.A.", "N° facture": "A-260111", "Montant TTC": 1000.00, "Montant HT": 854.70, "Montant TVA": 145.30, "Date facture": "2026-01-11"},
    {"Page": "8", "Fournisseur": "Enovos Luxembourg S.A.", "N° facture": "510243806", "Montant TTC": -504.05, "Montant HT": -430.81, "Montant TVA": -73.24, "Date facture": "2026-02-01", "Type de pièce": "Note de crédit"},
    {"Page": "12", "Fournisseur": "Mateco S.à r.l.", "N° facture": "M-1001", "Montant TTC": 118.00, "Montant HT": 100.00, "Montant TVA": 17.00, "Date facture": "2026-02-15"},
    {"Page": "— (facture absente ; virement p. 1)", "Fournisseur": "Mateco S.à r.l.", "N° facture": "M-0999", "Montant TTC": None, "Date facture": None},
]


def build():
    out = INTAKE_DIR / "immobiliere-feidt"
    out.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    for i, p in enumerate(PAGES, 1):
        pg = doc.new_page()
        pg.insert_text((60, 80), f"SAMPLE PAGE {i}: {p['page_type']}", fontsize=20)
        pg.insert_text((60, 120), f"{p['supplier'] or ''}  {p['document_number'] or ''}  {p['total'] or ''}", fontsize=14)
    pdf_path = out / "sample_scan.pdf"
    doc.save(pdf_path)
    dpi = SETTINGS.get("dpi", 200)
    fix = {"pages": {}, "docs": {}, "approvals": {}}
    src = pymupdf.open(pdf_path)
    hashes = {}
    for i, p in enumerate(PAGES, 1):
        h = hashlib.sha256(src[i - 1].get_pixmap(dpi=dpi).tobytes("png")).hexdigest()
        hashes[i] = h
        fix["pages"][h] = {"classify": p, "ocr": f"PAGE-ID {h[:16]}\nSAMPLE PAGE {i}"}
    for first, a in DOCS.items():
        b = dict(a, **DISAGREE.get(first, {}))
        fix["docs"][hashes[first][:16]] = {"a": a, "b": b, "first_page": first}
    for n, ans in APPROVALS.items():
        fix["approvals"][hashes[n]] = ans
    (ROOT / "tests" / "fixtures.json").write_text(json.dumps(fix, ensure_ascii=False, indent=1), encoding="utf-8")
    ref = [dict(Fichier_source=None, **r) for r in REFERENCE]
    for i, r in enumerate(ref, 1):
        r.pop("Fichier_source")
        r["Fichier source"] = "sample_scan.pdf"
        r["ref_line"] = i
        r.setdefault("Type de pièce", "Facture")
    (ROOT / "tests" / "reference_sample.json").write_text(json.dumps(ref, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"sample scan: {pdf_path} ({len(PAGES)} pages)")


if __name__ == "__main__":
    build()
