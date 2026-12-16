"""Stage 2 - Sort.

A scan is a batch of mixed pages. Every page is classified (one model call per page), then the pages are
grouped into documents by rules in code:
- the stamped second scan of an invoice is recognised as a copy and kept with the first as proof of approval,
- annexes (service report, plan, order form ...) are attached to their invoice,
- payment confirmations and bank statements are documents of their own.
The usual order (payment confirmation first, then its invoices) is never used as a rule.
"""
import json
import logging

from . import db, llm
from .config import SETTINGS, norm_number, plain
from .pdfs import page_png

log = logging.getLogger("sort")

PAGE_TYPES = ["invoice", "credit_note", "tax_document", "payment_confirmation", "bank_statement", "offer", "order",
              "service_report", "contract", "reminder", "plan_or_drawing", "other"]
BILLS = {"invoice", "credit_note", "tax_document"}           # can start a register line
OWN_DOCS = {"offer", "contract", "reminder"}                   # always a document of their own
ANNEXES = {"service_report", "plan_or_drawing", "order", "other"}  # attached to the open invoice if there is one

CLASSIFY_PROMPT = """You are looking at ONE scanned page from the bookkeeping of a Luxembourg property company.
Documents are in French or German. Answer with one JSON object only.

- "page_type": one of %s
    invoice = invoice, deposit invoice (acompte), final statement (décompte), pro-forma
    credit_note = credit note (note de crédit, avoir, Gutschrift)
    tax_document = tax notice, municipal fee, membership fee bulletin
    payment_confirmation = bank transfer confirmation (SEPA, MULTILINE batch)
    bank_statement = bank account statement (extrait de compte)
    service_report = work sheet, timesheet, delivery note, intervention report
    other = anything else
- "supplier": the company that ISSUED the document, exactly as printed, or null
- "document_number": the document's own number exactly as printed, or null
- "document_date": the document's date as YYYY-MM-DD, or null
- "total": the final total amount including VAT as a number (e.g. 1392.56), or null if this page does not show it
- "page_of": the page position printed on the page, e.g. "1/2", or null
- "addressee": the company the document is addressed to, exactly as printed, or null
- "batch_number": for a payment confirmation, the batch/order number, or null
- "has_stamp_or_handwriting": true if the page carries a stamp or handwriting

Read only what is printed on this page. Never infer, never calculate, never complete. Unclear = null.""" % json.dumps(PAGE_TYPES)

CLASSIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "page_type": {"type": "string", "enum": PAGE_TYPES},
        "supplier": {"type": ["string", "null"]},
        "document_number": {"type": ["string", "null"]},
        "document_date": {"type": ["string", "null"]},
        "total": {"type": ["number", "null"]},
        "page_of": {"type": ["string", "null"]},
        "addressee": {"type": ["string", "null"]},
        "batch_number": {"type": ["string", "null"]},
        "has_stamp_or_handwriting": {"type": "boolean"},
    },
    "required": ["page_type", "supplier", "document_number", "document_date", "total", "page_of", "addressee",
                 "batch_number", "has_stamp_or_handwriting"],
}


def classify_page(file_row, page_no):
    cfg = SETTINGS["readers"][SETTINGS.get("classifier", "reader_a")]
    text = llm.chat(cfg["model"], CLASSIFY_PROMPT, [page_png(file_row, page_no)], CLASSIFY_SCHEMA,
                    num_ctx=cfg.get("num_ctx"), think=cfg.get("think"), max_tokens=600)
    ans = llm.parse_json(text)
    if ans is None:
        return {"page_type": "other", "unparsed": True, "raw": text[:500]}
    info = {"page_type": ans.get("page_type") if ans.get("page_type") in PAGE_TYPES else "other"}
    for k in ("supplier", "document_number", "document_date", "page_of", "addressee", "batch_number"):
        v = ans.get(k)
        info[k] = v.strip() if isinstance(v, str) and v.strip() and v.strip().lower() != "null" else None
    t = ans.get("total")
    info["total"] = round(float(t), 2) if isinstance(t, (int, float)) and not isinstance(t, bool) else None
    info["stamp"] = bool(ans.get("has_stamp_or_handwriting"))
    return info


# ------------------------------------------------------------------ grouping (code, no model)

def _new_doc(doc_type, page_no, info):
    return {"doc_type": doc_type, "main": [page_no], "copy": [], "annex": [], "run": "main",
            "key": norm_number(info.get("document_number")), "supplier": plain(info.get("supplier")),
            "total": info.get("total"), "batch": norm_number(info.get("batch_number")), "notes": []}


def _contradicts(doc, info):
    """An unnumbered page cannot continue a document when something printed on it says otherwise."""
    if info.get("supplier") and doc["supplier"] and plain(info["supplier"]) != doc["supplier"]:
        return True
    if (info.get("page_of") or "").replace(" ", "").startswith("1/"):
        return True
    if info.get("total") is not None and doc["total"] is not None and abs(info["total"] - doc["total"]) > 0.01:
        return True
    return False


def group_pages(pages):
    """pages: [{page_no, page_type, ...info}] in scan order -> list of document dicts."""
    docs, by_key = [], {}
    open_bill = None      # invoice that annexes attach to
    last = None           # (doc, run) of the previous page
    for p in pages:
        n, t = p["page_no"], p["page_type"]
        key = norm_number(p.get("document_number"))
        prev_doc, prev_run = last if last else (None, None)
        adjacent = prev_doc is not None and (n - 1) in (prev_doc["main"] + prev_doc["copy"] + prev_doc["annex"])

        if t in BILLS or t in OWN_DOCS:
            found = by_key.get((t if t in OWN_DOCS else "bill", key)) if key else None
            if found:
                if prev_doc is found and prev_run == "main":
                    found["main"].append(n)
                    last = (found, "main")
                else:
                    found["copy"].append(n)            # second scan, usually stamped: proof of approval
                    last = (found, "copy")
                if t in BILLS:
                    open_bill = found
                continue
            if not key and prev_doc is not None and adjacent and prev_doc["doc_type"] in BILLS | OWN_DOCS \
                    and (t in BILLS) == (prev_doc["doc_type"] in BILLS) and prev_run in ("main", "copy") \
                    and not _contradicts(prev_doc, p):
                (prev_doc["main"] if prev_run == "main" else prev_doc["copy"]).append(n)
                prev_doc["notes"].append(f"page {n} rattachée sans numéro lisible")
                if prev_doc["total"] is None and p.get("total") is not None:
                    prev_doc["total"] = p["total"]
                continue
            doc = _new_doc(t, n, p)
            if not key:
                doc["notes"].append("numéro de document non lu")
            docs.append(doc)
            if key:
                by_key[(t if t in OWN_DOCS else "bill", key)] = doc
            open_bill = doc if t in BILLS else None
            last = (doc, "main")
            continue

        if t in ("payment_confirmation", "bank_statement"):
            batch = norm_number(p.get("batch_number"))
            if prev_doc is not None and prev_doc["doc_type"] == t and adjacent and (not batch or batch == prev_doc["batch"]):
                prev_doc["main"].append(n)
            else:
                prev_doc = _new_doc(t, n, p)
                docs.append(prev_doc)
            open_bill = None
            last = (prev_doc, "main")
            continue

        # annex-type page: attach to the open invoice, otherwise it is a document of its own
        if open_bill is not None:
            open_bill["annex"].append(n)
            last = (open_bill, "annex")
        elif prev_doc is not None and prev_doc["doc_type"] == t and adjacent and not key:
            prev_doc["main"].append(n)
            last = (prev_doc, "main")
        else:
            doc = _new_doc(t, n, p)
            docs.append(doc)
            last = (doc, "main")
    return docs


def sort_file(company, file_row):
    """Classify every page of a file (cached in the database) and create its documents."""
    have = {r["page_no"]: r for r in db.q("SELECT page_no, page_type, info FROM pages WHERE file_id = ?", file_row["id"])}
    pages = []
    for n in range(1, (file_row["page_count"] or 0) + 1):
        if n not in have:
            info = classify_page(file_row, n)
            db.ex("INSERT INTO pages(file_id, page_no, page_type, info) VALUES (?,?,?,?)",
                  file_row["id"], n, info["page_type"], info)
            log.info("file #%s page %s/%s: %s %s", file_row["id"], n, file_row["page_count"], info["page_type"],
                     info.get("document_number") or "")
            have[n] = {"page_no": n, "page_type": info["page_type"], "info": info}
        pages.append({"page_no": n, **(have[n]["info"] or {}), "page_type": have[n]["page_type"]})
    docs = group_pages(pages)
    db.conn().execute("DELETE FROM documents WHERE file_id = ? AND status = 'sorted'", (file_row["id"],))
    db.conn().commit()
    for d in docs:
        db.ex("INSERT INTO documents(company, file_id, property, doc_type, main_pages, copy_pages, annex_pages, status, "
              "issues, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
              company.id, file_row["id"], company.default_property, d["doc_type"], d["main"], d["copy"], d["annex"],
              "sorted", [{"code": "grouping", "level": "flag", "message": m} for m in d["notes"]], db.now(), db.now())
    db.update("files", file_row["id"], status="sorted")
    log.info("file #%s: %s documents on %s pages", file_row["id"], len(docs), file_row["page_count"])
    return docs
