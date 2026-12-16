"""Stage 4 - Checks. Code decides, not a model. A document passes every check or goes to review.

level "review": the document waits for a person.  level "flag": noted on the register line, does not block.
"""
import datetime

from . import db
from .config import WORK_DIR, norm_number, plain
from .read import FAMILIES


def _text_of(doc, fields):
    """Everything readable about a document, for the scope rules (fields + OCR text if there is one)."""
    parts = [str(v) for v in fields.values() if isinstance(v, (str, int, float))]
    for p in doc["main_pages"] + doc["annex_pages"]:
        f = WORK_DIR / "ocr" / str(doc["file_id"]) / f"{p:04d}.txt"
        if f.is_file():
            parts.append(f.read_text(encoding="utf-8"))
    return " " + plain(" ".join(parts)) + " "


def scope(company, doc, fields, supplier_id):
    """Label of the out-of-scope rule that matches, or None."""
    text = _text_of(doc, fields)
    addressee = " " + plain(fields.get("addressee")) + " "
    for rule in company.rules.get("out_of_scope", []):
        if rule.get("supplier") and rule["supplier"] != supplier_id:
            continue
        if rule.get("text_contains") and not any(f" {plain(w)} " in text for w in rule["text_contains"]):
            continue
        if rule.get("addressee_contains") and not any(f" {plain(w)} " in addressee for w in rule["addressee_contains"]):
            continue
        return rule["label"]
    return None


def _date(s):
    try:
        return datetime.date.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def check_document(company, doc, fields, issues):
    """Adds the check results to issues. Returns (status, supplier_id)."""
    fam = next(n for n, f in FAMILIES.items() if doc["doc_type"] in f["types"])
    lists = company.rules.get("closed_lists", {})
    add = lambda code, level, msg, field=None: issues.append({"code": code, "level": level, "message": msg, "field": field})
    reported = {i.get("field") for i in issues if i["level"] == "review"}

    for f in FAMILIES[fam]["required"]:
        empty = fields.get(f) in (None, [])
        if empty and f not in reported:
            add("missing", "review", f"valeur non lue : {f}", f)

    supplier_id = None
    if fam in ("bill", "offer", "report", "simple"):
        s, why = company.match_supplier(fields.get("supplier"))
        if s:
            supplier_id = s["id"]
        elif fields.get("supplier") or fam == "bill":
            add("supplier", "review" if fam == "bill" else "flag", why, "supplier")

    if fam == "bill":
        net, vat, gross, rate = fields.get("net"), fields.get("vat_amount"), fields.get("gross"), fields.get("vat_rate")
        if None not in (net, vat, gross):
            diff = round(net + vat - gross, 2)
            if abs(diff) == 0.01:
                add("rounding", "flag", company.rules.get("notes", {}).get("rounding", "écart d'arrondi 0,01"), "gross")
            elif abs(diff) > 0.01:
                add("arithmetic", "review", f"HT {net} + TVA {vat} ≠ TTC {gross} (écart {diff})", "gross")
        if rate is not None and rate not in lists.get("vat_rates_percent", [17, 14, 8, 3, 0]):
            add("vat_rate", "review", f"taux de TVA {rate} % hors liste", "vat_rate")
        if None not in (net, vat, rate) and abs(net * rate / 100 - vat) > max(0.02, abs(vat) * 0.005):
            add("vat_consistency", "flag", f"TVA {vat} ≠ {rate} % de {net} (plusieurs taux ?)", "vat_amount")

        kind, name = company.match_addressee(fields.get("addressee"))
        if kind == "group":
            add("addressee_group", "flag", f"facture adressée à {name} (groupe), payée par {company.name}", "addressee")
        elif kind == "other":
            add("addressee_other", "review", f"adressée à « {name} » : document d'une autre société ?", "addressee")
        elif kind == "unknown":
            add("addressee_missing", "flag", "destinataire non lu", "addressee")

        inv, due = _date(fields.get("invoice_date")), _date(fields.get("due_date"))
        today = datetime.date.today()
        if inv and (inv > today or inv.year < 2000):
            add("date", "review", f"date de facture invraisemblable : {inv}", "invoice_date")
        if inv and due and due < inv:
            add("date", "review", f"échéance {due} avant la date de facture {inv}", "due_date")

        number = norm_number(fields.get("document_number"))
        if supplier_id and number:
            others = db.q("SELECT id, status, doc_type, fields FROM documents WHERE company = ? AND supplier_id = ? AND id != ? "
                          "AND status NOT IN ('duplicate', 'out_of_scope', 'sorted', 'error')", company.id, supplier_id, doc["id"])
            for o in others:
                if o["doc_type"] in FAMILIES["bill"]["types"] and norm_number((o["fields"] or {}).get("document_number")) == number:
                    add("duplicate", "review", f"même fournisseur et même numéro que le document #{o['id']}", "document_number")
                    break

        label = scope(company, doc, fields, supplier_id)
        if label:
            add("out_of_scope", "flag", f"hors périmètre : {label}")
            return "out_of_scope", supplier_id

    if fam == "payment":
        for i, t in enumerate(fields.get("transfers") or [], 1):
            if t.get("amount") is None:
                add("transfer", "review", f"virement {i} : montant non lu", "transfers")
            if not t.get("reference"):
                add("transfer_ref", "flag", f"virement {i} : référence non lue", "transfers")

    status = "review" if any(i["level"] == "review" for i in issues) else "ok"
    return status, supplier_id
