"""Stage 5 - Rules. A read and checked document becomes a register line, by the company's rules.yaml.

The system never adds to a rule or reinterprets one: an ambiguous case is flagged, never guessed.
Single decisions (decisions.yaml) are applied last, at every run.
The register stays in French, with the columns of the 2026 register.
"""
from .config import norm_number, plain

COLUMNS = ["Fichier source", "Page", "Fournisseur", "N° facture", "Type de pièce", "Destinataire facture",
           "Date facture", "Date échéance", "Objet", "Catégorie", "Installation/compteur", "Réf. commande",
           "Montant HT", "Taux TVA", "Montant TVA", "Montant TTC", "Escompte", "Montant payé", "Date paiement",
           "Réf. paiement SEPA", "Payeur", "Statut rapprochement", "À rapprocher avec", "Régime TVA",
           "Montant à charge propriétaire", "Montant refacturé locataire", "Locataire concerné", "Clé de répartition",
           "Anomalie / point d'attention", "Remarques", "Nature (modèle)", "Lien PDF", "Document"]


def _ranges(pages):
    """[5, 6, 9] -> '5–6, 9' (keeps scan order)."""
    out, run = [], []
    for p in pages:
        if run and p == run[-1] + 1:
            run.append(p)
        else:
            if run:
                out.append(f"{run[0]}–{run[-1]}" if len(run) > 1 else str(run[0]))
            run = [p]
    if run:
        out.append(f"{run[0]}–{run[-1]}" if len(run) > 1 else str(run[0]))
    return ", ".join(out)


def page_label(doc):
    extra = []
    if doc["copy_pages"]:
        extra.append("copie " + _ranges(doc["copy_pages"]))
    if doc["annex_pages"]:
        extra.append("annexes " + _ranges(doc["annex_pages"]))
    return _ranges(doc["main_pages"]) + (f" ({' ; '.join(extra)})" if extra else "")


def doc_type_label(doc, fields):
    if doc["doc_type"] == "credit_note":
        return "Note de crédit"
    if doc["doc_type"] == "tax_document":
        return "Autre"
    if fields.get("is_deposit_invoice"):
        return "Acompte"
    return "Facture"


def category(company, supplier, fields, anomalies):
    lists = company.rules.get("closed_lists", {}).get("category", [])
    cat = supplier.get("category") if supplier else None
    if cat not in lists:
        anomalies.append("catégorie non déterminée — à décider")
        return None
    subject = " " + plain(fields.get("subject")) + " "
    for ex in company.rules.get("category_exceptions", []):
        if supplier and ex.get("supplier") == supplier["id"]:
            hits = [w for w in ex.get("words", []) if f" {plain(w)} " in subject]
            if hits:
                anomalies.append(f"catégorie à confirmer : « {', '.join(hits)} » peut indiquer {ex['may_be']}")
    return cat


def nature(company, supplier, cat):
    if supplier and supplier.get("bank"):
        return "Frais bancaires"
    if supplier and supplier.get("nature"):
        return supplier["nature"]
    return company.rules.get("nature_by_category", {}).get(cat)


def vat_regime(supplier, fields, anomalies):
    if supplier and supplier.get("vat_regime"):
        return supplier["vat_regime"]
    if supplier and supplier.get("country", "LU") != "LU":
        return "Autoliquidation"
    if fields.get("vat_rate") is None and (fields.get("vat_amount") or 0) > 0:
        anomalies.append("plusieurs taux de TVA sur la facture")
        return "Mixte"
    return "Normal"


def build_line(company, doc, file_row, issues):
    """Register line (dict of French columns) for a bill document. Linking fills the payment columns later."""
    f = doc["fields"]
    supplier = company.supplier_by_id.get(doc["supplier_id"])
    anomalies = [i["message"] for i in issues if i["level"] == "flag" and i["code"] not in ("grouping",)]
    sign = -1 if doc["doc_type"] == "credit_note" else 1
    signed = lambda v: round(sign * abs(v), 2) if isinstance(v, (int, float)) else None
    _, addressee = company.match_addressee(f.get("addressee"))
    cat = category(company, supplier, f, anomalies)
    line = {c: None for c in COLUMNS}
    line.update({
        "Fichier source": file_row["orig_name"],
        "Page": page_label(doc),
        "Fournisseur": supplier["name"] if supplier else f.get("supplier"),
        "N° facture": f.get("document_number"),
        "Type de pièce": doc_type_label(doc, f),
        "Destinataire facture": addressee,
        "Date facture": f.get("invoice_date"),
        "Date échéance": f.get("due_date"),
        "Objet": f.get("subject"),
        "Catégorie": cat,
        "Installation/compteur": f.get("meter"),
        "Réf. commande": f.get("order_reference"),
        "Montant HT": signed(f.get("net")),
        "Taux TVA": f.get("vat_rate"),
        "Montant TVA": signed(f.get("vat_amount")),
        "Montant TTC": signed(f.get("gross")),
        "Escompte": f.get("cash_discount") or 0,
        "Payeur": company.name,
        "Régime TVA": vat_regime(supplier, f, anomalies),
        "Montant à charge propriétaire": signed(f.get("net")),
        "Montant refacturé locataire": 0,
        "Nature (modèle)": nature(company, supplier, cat),
        "Lien PDF": doc.get("archive_path"),
        "Document": doc["id"],
    })
    tenants = f.get("tenant_or_unit_mentions") or []
    note = company.rules.get("tenant", {}).get("named_without_decision_note", "refacturation possible, à confirmer")
    if len(tenants) == 1:
        line["Locataire concerné"] = tenants[0]
        anomalies.append(f"{tenants[0]} nommé sur le document — {note}")
    elif len(tenants) > 1:
        anomalies.append("plusieurs locataires nommés (" + ", ".join(tenants) + ") — répartition à décider")
    line["Anomalie / point d'attention"] = " ; ".join(dict.fromkeys(anomalies)) or None
    return line, tenants


def bank_fee_lines(company, doc, file_row):
    """A bank statement gives one register line per fee (type 'Frais bancaire')."""
    bank = next((s for s in company.suppliers if s.get("bank")), None)
    f = doc["fields"]
    lines = []
    for i, fee in enumerate(f.get("fees") or [], 1):
        if fee.get("amount") is None:
            continue
        amount = round(abs(fee["amount"]), 2)
        line = {c: None for c in COLUMNS}
        line.update({
            "Fichier source": file_row["orig_name"], "Page": page_label(doc),
            "Fournisseur": bank["name"] if bank else None,
            "N° facture": f"Extrait {f.get('statement_number') or '?'} – {fee.get('date') or f.get('statement_date')}",
            "Type de pièce": "Frais bancaire", "Destinataire facture": company.name,
            "Date facture": fee.get("date") or f.get("statement_date"), "Objet": fee.get("description"),
            "Catégorie": (bank or {}).get("category", "Divers"), "Montant HT": amount, "Taux TVA": None,
            "Montant TVA": None, "Montant TTC": amount, "Escompte": 0, "Montant payé": amount,
            "Date paiement": fee.get("date") or f.get("statement_date"), "Payeur": company.name,
            "Statut rapprochement": "Complet", "Régime TVA": "Exonéré", "Montant à charge propriétaire": amount,
            "Montant refacturé locataire": 0, "Nature (modèle)": "Frais bancaires", "Lien PDF": doc.get("archive_path"),
            "Document": doc["id"],
        })
        lines.append(line)
    return lines


def apply_decisions(company, line, supplier_id):
    """Fränz's single decisions (decisions.yaml) override the line. Returns True when one applied."""
    applied = False
    for d in company.decisions or []:
        if d.get("supplier") == supplier_id and norm_number(d.get("number")) == norm_number(line.get("N° facture")):
            for col, value in (d.get("set") or {}).items():
                if col in line:
                    line[col] = value
            note = f"Décision {d.get('decided_by', '')} {d.get('date', '')} : {d.get('note', '')}".strip()
            line["Remarques"] = "; ".join(x for x in (line.get("Remarques"), note) if x)
            applied = True
    return applied
