"""Stage 3 - Read.

Two readers that know nothing of each other read each document:
  reader A: a vision model looks at the page images and answers in JSON
  reader B: an OCR model turns the pages into text, a separate text model extracts the same fields
A value counts only when both return the same. Otherwise it stays empty and, if the field is required,
the document goes to review with both readings shown.
The readers never complete, correct or fill in a value. For every value the page it came from is kept.
"""
import json
import logging

from . import db, llm
from .config import SETTINGS, WORK_DIR, name_key, norm_number
from .pdfs import page_png, page_text

log = logging.getLogger("read")

N = lambda t: {"type": [t, "null"]}
STR, NUM, BOOL = N("string"), N("number"), N("boolean")
STRLIST = {"type": "array", "items": {"type": "string"}}

FAMILIES = {
    "bill": {
        "types": {"invoice", "credit_note", "tax_document"},
        "fields": {
            "supplier": STR, "document_number": STR, "addressee": STR, "invoice_date": STR, "due_date": STR,
            "subject": STR, "order_reference": STR, "meter": STR, "net": NUM, "vat_rate": NUM, "vat_amount": NUM,
            "gross": NUM, "cash_discount": NUM, "is_deposit_invoice": BOOL, "is_final_statement": BOOL,
            "credit_note_refers_to": STR, "advances_deducted": STRLIST, "service_report_numbers": STRLIST,
            "service_period_start": STR, "service_period_end": STR, "tenant_or_unit_mentions": STRLIST,
        },
        "explain": """- supplier: company that issued the document, as printed
- document_number: the invoice / credit note number
- addressee: the company the document is addressed to
- invoice_date, due_date: YYYY-MM-DD (due_date only if printed)
- subject: what is invoiced, in a few words, in the document's language
- order_reference: the customer's order / offer reference printed on the invoice
- meter: meter or installation number (energy, water)
- net: total excluding VAT; vat_rate: VAT percentage (one number; null if several rates); vat_amount: VAT total;
  gross: total including VAT; cash_discount: discount amount (escompte) if printed
- is_deposit_invoice: true for an advance / deposit invoice (acompte, Abschlag)
- is_final_statement: true for a final statement that deducts earlier advances (décompte final)
- credit_note_refers_to: for a credit note, the invoice number it cancels or corrects
- advances_deducted: numbers of earlier advance invoices deducted on this document
- service_report_numbers: numbers of service / intervention reports mentioned
- service_period_start / end: period the service covers, YYYY-MM-DD
- tenant_or_unit_mentions: names of tenants, shops or units (e.g. "magasin 5", "restaurant") printed on the pages""",
        "required": ["supplier", "document_number", "invoice_date", "net", "vat_rate", "vat_amount", "gross"],
    },
    "payment": {
        "types": {"payment_confirmation"},
        "fields": {
            "batch_number": STR, "execution_date": STR, "ordering_account": STR,
            "transfers": {"type": "array", "items": {"type": "object", "properties": {
                "payee": STR, "amount": NUM, "reference": STR}, "required": ["payee", "amount", "reference"]}},
        },
        "explain": """- batch_number: the MULTILINE batch / order number
- execution_date: date of execution YYYY-MM-DD
- ordering_account: IBAN debited
- transfers: one entry per transfer line: payee name, amount, reference / communication exactly as printed""",
        "required": ["execution_date", "transfers"],
    },
    "statement": {
        "types": {"bank_statement"},
        "fields": {
            "statement_number": STR, "statement_date": STR, "account": STR,
            "fees": {"type": "array", "items": {"type": "object", "properties": {
                "date": STR, "amount": NUM, "description": STR}, "required": ["date", "amount", "description"]}},
        },
        "explain": """- statement_number, statement_date (YYYY-MM-DD), account (IBAN)
- fees: every bank fee / charge line (frais, commission, servicing fee): date, amount (positive), description""",
        "required": ["statement_date"],
    },
    "offer": {
        "types": {"offer", "order"},
        "fields": {"supplier": STR, "document_number": STR, "document_date": STR, "subject": STR, "net": NUM, "gross": NUM},
        "explain": "- supplier, document_number (offer / order number), document_date YYYY-MM-DD, subject, net and gross totals",
        "required": ["supplier"],
    },
    "report": {
        "types": {"service_report"},
        "fields": {"supplier": STR, "report_number": STR, "document_date": STR, "place_or_unit": STR,
                   "nature_of_work": STR, "tenant_or_unit_mentions": STRLIST},
        "explain": "- supplier, report_number, document_date YYYY-MM-DD, place_or_unit, nature_of_work, tenant_or_unit_mentions",
        "required": ["supplier"],
    },
    "simple": {
        "types": {"contract", "reminder", "plan_or_drawing", "other"},
        "fields": {"supplier": STR, "document_number": STR, "document_date": STR, "subject": STR, "gross": NUM},
        "explain": "- supplier (issuer), document_number, document_date YYYY-MM-DD, subject, gross amount if any",
        "required": [],
    },
}

DESCRIPTIVE = {"subject", "nature_of_work", "place_or_unit", "ordering_account", "account"}  # free text: not compared word for word


def family(doc_type):
    return next(name for name, f in FAMILIES.items() if doc_type in f["types"])


def schema(fam):
    f = FAMILIES[fam]["fields"]
    props = dict(f)
    props["field_pages"] = {"type": "object", "properties": {k: {"type": ["integer", "null"]} for k in f}}
    return {"type": "object", "properties": props, "required": list(f)}


def prompt(fam, pages, source, annex=()):
    annex_note = (f" Pages {list(annex)} are annexes (service reports, order forms ...): use them only for "
                  "tenant_or_unit_mentions and service_report_numbers.") if annex else ""
    return f"""You are reading one document from the bookkeeping of a Luxembourg property company (French or German).
{source} These are pages {list(pages) + list(annex)} of the scan, in this order.{annex_note}
Answer with one JSON object only.

Fields:
{FAMILIES[fam]['explain']}
- field_pages: for each field you filled, the page number (from {pages}) where you read it

Rules:
- Read only what is printed. Never infer, never calculate, never complete, never correct.
- A value that is missing, cut off or not clearly legible is null. A list with nothing in it is [].
- Amounts as numbers with a dot (1392.56). Dates as YYYY-MM-DD."""


def _pages_to_read(doc):
    """(document pages, annex pages) sent to the readers. Annexes only for bills: they may name the tenant."""
    pages = doc["main_pages"]
    limit = SETTINGS.get("max_pages_per_read", 8)
    main = pages if len(pages) <= limit else pages[: limit // 2] + pages[-(limit // 2):]
    annex = doc["annex_pages"][:3] if doc["doc_type"] in FAMILIES["bill"]["types"] else []
    return main, annex


def reader_a(doc, file_row, fam):
    cfg = SETTINGS["readers"]["reader_a"]
    pages, annex = _pages_to_read(doc)
    images = [page_png(file_row, p) for p in pages + annex]
    text = llm.chat(cfg["model"], prompt(fam, pages, "You see the page images.", annex), images, schema(fam),
                    num_ctx=cfg.get("num_ctx"), think=cfg.get("think"))
    return llm.parse_json(text), text


def ocr_page(file_row, page_no):
    """OCR text of one page (cached). PDFs with a text layer (email invoices) use it directly."""
    cfg = SETTINGS["readers"]["reader_b"]
    cache = WORK_DIR / "ocr" / str(file_row["id"]) / f"{page_no:04d}.txt"
    if cache.is_file():
        return cache.read_text(encoding="utf-8")
    text = page_text(file_row, page_no)
    if len(text) < 40:
        text = llm.chat(cfg["ocr_model"], cfg.get("ocr_prompt", "Text Recognition:"), [page_png(file_row, page_no)],
                        num_ctx=cfg.get("num_ctx"))
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(text, encoding="utf-8")
    return text


def reader_b(doc, file_row, fam):
    cfg = SETTINGS["readers"]["reader_b"]
    pages, annex = _pages_to_read(doc)
    blocks = "\n\n".join(f"=== page {p} ===\n{ocr_page(file_row, p)}" for p in pages + annex)
    text = llm.chat(cfg["extract_model"], prompt(fam, pages, "You get the OCR text of the pages.", annex) + "\n\n" + blocks,
                    schema=schema(fam), num_ctx=cfg.get("num_ctx"), think=cfg.get("think"))
    return llm.parse_json(text), text


READERS = {"reader_a": reader_a, "reader_b": reader_b}

APPROVAL_PROMPT = """This is the second scan of an invoice, carrying approval or payment stamps and handwriting.
Answer with one JSON object: "approved_amount" (an amount written or stamped as approved / bon à payer, else null),
"approval_text" (the stamp or handwritten text, as written, else null). Never infer. Unclear = null."""
APPROVAL_SCHEMA = {"type": "object", "properties": {"approved_amount": NUM, "approval_text": STR},
                   "required": ["approved_amount", "approval_text"]}


def read_approval(doc, file_row):
    if not doc["copy_pages"]:
        return None
    cfg = SETTINGS["readers"]["reader_a"]
    text = llm.chat(cfg["model"], APPROVAL_PROMPT, [page_png(file_row, doc["copy_pages"][0])], APPROVAL_SCHEMA,
                    num_ctx=cfg.get("num_ctx"), think=cfg.get("think"), max_tokens=300)
    return llm.parse_json(text)


# ------------------------------------------------------------------ cleaning and agreement

def _clean(value, spec):
    t = spec.get("type")
    if t == "array":
        if not isinstance(value, list):
            return []
        if spec["items"].get("type") == "object":
            return [{k: _clean(v.get(k), s) for k, s in spec["items"]["properties"].items()} for v in value if isinstance(v, dict)]
        return [str(v).strip() for v in value if isinstance(v, (str, int, float)) and str(v).strip()]
    kinds = t if isinstance(t, list) else [t]
    if value is None or (isinstance(value, str) and value.strip().lower() in ("", "null", "none", "n/a")):
        return None
    if "number" in kinds:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None          # a number given as text is not converted: unclear = empty
        return round(float(value), 2)
    if "boolean" in kinds:
        return value if isinstance(value, bool) else None
    if "string" in kinds:
        v = str(value).strip()
        return v or None
    return value


def clean_reading(raw, fam):
    if not isinstance(raw, dict):
        return None
    fields = FAMILIES[fam]["fields"]
    out = {k: _clean(raw.get(k), spec) for k, spec in fields.items()}
    for k in ("invoice_date", "due_date", "document_date", "execution_date", "statement_date",
              "service_period_start", "service_period_end"):
        if out.get(k) and not _is_iso(out[k]):
            out[k] = None
    pages = raw.get("field_pages") if isinstance(raw.get("field_pages"), dict) else {}
    out["_pages"] = {k: v for k, v in pages.items() if isinstance(v, int)}
    return out


def _is_iso(s):
    import datetime
    try:
        datetime.date.fromisoformat(s)
        return True
    except (TypeError, ValueError):
        return False


def _same(field, a, b, company):
    if a is None or b is None:
        return a is None and b is None
    if field == "supplier":
        sa, _ = company.match_supplier(a)
        sb, _ = company.match_supplier(b)
        return (sa is not None and sb is not None and sa["id"] == sb["id"]) or name_key(a) == name_key(b)
    if field == "addressee":
        return company.match_addressee(a) == company.match_addressee(b) or name_key(a) == name_key(b)
    if field in ("document_number", "order_reference", "credit_note_refers_to", "batch_number", "report_number",
                 "statement_number", "meter"):
        return norm_number(a) == norm_number(b)
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) < 0.005
    if isinstance(a, list) and isinstance(b, list):
        if a and isinstance(a[0], dict) or b and isinstance(b[0], dict):
            return False   # handled separately
        return sorted(norm_number(x) for x in a) == sorted(norm_number(x) for x in b)
    return a == b


def _agree_lines(la, lb, key_fields, money="amount"):
    """Transfer / fee lines: a line counts when both readers have it with the same amount and key."""
    def key(line):
        return (round(line.get(money) or 0, 2),) + tuple(norm_number(line.get(k)) for k in key_fields)
    remaining = list(lb)
    agreed, unmatched = [], []
    for line in la:
        k = key(line)
        hit = next((x for x in remaining if key(x) == k), None)
        if hit is not None and line.get(money) is not None:
            agreed.append(line)
            remaining.remove(hit)
        else:
            unmatched.append(line)
    return agreed, unmatched + remaining


def agree(readings, fam, company):
    """readings: {reader: cleaned dict}. Returns (fields, field_pages, issues)."""
    names = [n for n, r in readings.items() if r is not None]
    spec = FAMILIES[fam]
    issues = []
    if not names:
        return {}, {}, [{"code": "unreadable", "level": "review", "message": "aucun lecteur n'a rendu de réponse lisible"}]
    a = readings[names[0]]
    pages = dict(a.get("_pages", {}))
    if len(names) == 1:
        if len(SETTINGS["active_readers"]) > 1:
            issues.append({"code": "one_reader", "level": "review", "message": f"un seul lecteur a répondu ({names[0]})"})
        else:
            issues.append({"code": "single_reader_mode", "level": "flag", "message": "mode un seul lecteur (READERS)"})
        return {k: v for k, v in a.items() if k != "_pages"}, pages, issues
    b = readings[names[1]]
    fields = {}
    for k, s in spec["fields"].items():
        va, vb = a.get(k), b.get(k)
        if s.get("type") == "array" and s["items"].get("type") == "object":
            keys = ("reference",) if k == "transfers" else ("date",)
            agreed, unmatched = _agree_lines(va or [], vb or [], keys)
            fields[k] = agreed
            if unmatched:
                issues.append({"code": "lines_differ", "level": "review", "field": k,
                               "message": f"{len(unmatched)} ligne(s) lue(s) différemment par les deux lecteurs"})
            continue
        if k in DESCRIPTIVE:
            fields[k] = va if va and vb else None
            continue
        if k == "tenant_or_unit_mentions":
            ta, tb = set(company.match_tenants(va or [])), set(company.match_tenants(vb or []))
            fields[k] = sorted(ta & tb)
            if ta ^ tb:
                issues.append({"code": "tenant_mention_differs", "level": "flag", "field": k,
                               "message": "locataire mentionné par un seul lecteur : " + ", ".join(sorted(ta ^ tb))})
            continue
        if _same(k, va, vb, company):
            fields[k] = va
        else:
            fields[k] = None if not isinstance(va, list) else []
            level = "review" if k in spec["required"] else "flag"
            issues.append({"code": "readers_differ", "level": level, "field": k,
                           "message": f"{k} : lecteur A « {va} », lecteur B « {vb} »"})
    return fields, pages, issues


def read_document(company, doc):
    file_row = db.q1("SELECT * FROM files WHERE id = ?", doc["file_id"])
    fam = family(doc["doc_type"])
    readings, raws = {}, {}
    for name in SETTINGS["active_readers"]:
        try:
            raw, text = READERS[name](doc, file_row, fam)
            readings[name] = clean_reading(raw, fam)
            raws[name] = readings[name] if readings[name] is not None else {"_unparsed": text[:500]}
        except llm.ModelError:
            raise
    fields, pages, issues = agree(readings, fam, company)
    if fam == "bill" and doc["copy_pages"]:
        approval = read_approval(doc, file_row)
        if approval:
            fields["approval"] = {"approved_amount": _clean(approval.get("approved_amount"), NUM),
                                  "text": _clean(approval.get("approval_text"), STR), "page": doc["copy_pages"][0]}
    allowed = set(doc["main_pages"]) | set(doc["annex_pages"])
    pages = {k: v for k, v in pages.items() if v in allowed}
    return {"family": fam, "fields": fields, "readings": raws, "field_pages": pages, "issues": issues}
