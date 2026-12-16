"""Stage 6 - Link, and the "To investigate" queue.

Invoice <-> payment (reference and amount), payment batch <-> bank movement, credit note <-> invoice,
advance <-> final statement, invoice <-> offer/order, approval stamp, service report, contract.
Each register line gets one of the seven statuses. What is read correctly but wrong in reality
(paid without invoice, credit note not offset, overdue ...) becomes a point to investigate.
Never matched on the amount alone for recurring suppliers.
"""
import collections
import datetime
import logging

from . import db, rules
from .config import norm_number
from .read import FAMILIES

log = logging.getLogger("link")

CLAIM_KINDS = {
    "payment_without_invoice": "Payé sans facture",
    "credit_not_offset": "Note de crédit non compensée",
    "double_payment": "Payé deux fois / même numéro ou période",
    "paid_above_approved": "Payé au-dessus du montant approuvé",
    "invoiced_more_than_offered": "Facturé plus que l'offre / la commande",
    "invoiced_after_contract": "Facturé après la fin du contrat",
    "advance_not_deducted": "Acompte non déduit",
    "price_differs_contract": "Prix différent du contrat",
}
OTHER_KINDS = {
    "invoices_to_request": "Factures à réclamer",
    "overdue": "Facture échue non payée",
    "possible_recharge": "Refacturation possible à un locataire",
    "supplier_open_point": "Point ouvert fournisseur",
    "batch_without_movement": "Lot de paiement sans mouvement bancaire",
    "batch_twice": "Lot de paiement débité deux fois",
    "late_prior_year": "Facture d'une année antérieure payée en retard",
}
BILL_TYPES = FAMILIES["bill"]["types"]


def _d(s):
    if isinstance(s, datetime.date):
        return s
    if not s:
        return None
    s = str(s).strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d.%m.%Y", "%d-%m-%Y", "%d/%m/%y", "%d.%m.%y"):
        try:
            return datetime.datetime.strptime(s[:10], fmt).date()
        except ValueError:
            pass
    return None


def rebuild_payments(company):
    """Payment lines from every accepted payment confirmation (agreed lines only)."""
    db.conn().execute("DELETE FROM payments WHERE company = ?", (company.id,))
    db.conn().commit()
    for doc in db.q("SELECT * FROM documents WHERE company = ? AND doc_type = 'payment_confirmation' "
                    "AND status IN ('ok', 'confirmed')", company.id):
        f = doc["fields"]
        for i, t in enumerate(f.get("transfers") or [], 1):
            s, _ = company.match_supplier(t.get("payee"))
            db.ex("INSERT INTO payments(company, document_id, line_no, batch, date, payee, supplier_id, amount, reference) "
                  "VALUES (?,?,?,?,?,?,?,?,?)", company.id, doc["id"], i, f.get("batch_number"), f.get("execution_date"),
                  t.get("payee"), s["id"] if s else None, t.get("amount"), t.get("reference"))


def link_company(company, today=None):
    """Recomputes every register line and the investigation points of one company."""
    today = today or datetime.date.today()
    rebuild_payments(company)
    payments = db.q("SELECT * FROM payments WHERE company = ? ORDER BY id", company.id)
    docs = db.q("SELECT * FROM documents WHERE company = ? AND status IN ('ok', 'confirmed')", company.id)
    files = {f["id"]: f for f in db.q("SELECT * FROM files WHERE company = ?", company.id)}
    bills = [d for d in docs if d["doc_type"] in BILL_TYPES]
    points = {}   # key -> investigation

    def point(kind, key, title, details=None, amount=None, document_id=None, payment_id=None):
        points[f"{kind}:{key}"] = dict(kind=kind, title=title, details=details, amount=amount,
                                       document_id=document_id, payment_id=payment_id)

    # ---- 1. register lines from the rules
    lines = {}
    tenants_named = {}
    for d in bills:
        line, tenants = rules.build_line(company, d, files[d["file_id"]], d["issues"] or [])
        lines[d["id"]] = line
        tenants_named[d["id"]] = tenants

    def due(d):
        f = d["fields"]
        g = f.get("gross") or 0
        return round((-1 if d["doc_type"] == "credit_note" else 1) * (abs(g) - (f.get("cash_discount") or 0)), 2)

    # ---- 2. credit notes reduce what is owed on the invoice they refer to
    by_number = collections.defaultdict(list)
    for d in bills:
        by_number[(d["supplier_id"], norm_number(d["fields"].get("document_number")))].append(d)
    credits_on = collections.defaultdict(list)
    credit_target = {}
    for d in bills:
        if d["doc_type"] == "credit_note":
            target = by_number.get((d["supplier_id"], norm_number(d["fields"].get("credit_note_refers_to"))))
            target = [t for t in (target or []) if t["doc_type"] != "credit_note"]
            if target:
                credits_on[target[0]["id"]].append(d)
                credit_target[d["id"]] = target[0]

    # ---- 3. payments <-> invoices: by reference (number in the payment reference), then amount for non-recurring
    paid = collections.defaultdict(list)       # doc id -> [(payment, amount allocated, kind)]
    used = set()
    for p in payments:
        ref = norm_number(p["reference"])
        if not ref or p["amount"] is None:
            continue
        hits = [d for d in bills if d["doc_type"] != "credit_note"
                and len(norm_number(d["fields"].get("document_number"))) >= 4
                and norm_number(d["fields"].get("document_number")) in ref
                and not (p["supplier_id"] and d["supplier_id"] and p["supplier_id"] != d["supplier_id"])]
        if not hits:
            continue
        owed = {d["id"]: due(d) + sum(due(c) for c in credits_on[d["id"]]) for d in hits}
        if len(hits) == 1:
            paid[hits[0]["id"]].append((p, p["amount"], "reference"))
        elif abs(sum(owed.values()) - p["amount"]) < 0.01:
            for d in hits:
                paid[d["id"]].append((p, owed[d["id"]], "reference"))
        else:
            continue   # one transfer for several invoices with a different total: left for a person
        used.add(p["id"])
        db.update("payments", p["id"], matched=[d["id"] for d in hits], match_kind="reference")
    for p in payments:
        if p["id"] in used or p["amount"] is None or not p["supplier_id"]:
            continue
        supplier = company.supplier_by_id.get(p["supplier_id"], {})
        if supplier.get("recurring"):
            continue
        cands = [d for d in bills if d["supplier_id"] == p["supplier_id"] and d["doc_type"] != "credit_note"
                 and not paid.get(d["id"]) and abs(due(d) + sum(due(c) for c in credits_on[d["id"]]) - p["amount"]) < 0.01]
        if len(cands) == 1:
            paid[cands[0]["id"]].append((p, p["amount"], "amount"))
            used.add(p["id"])
            db.update("payments", p["id"], matched=[cands[0]["id"]], match_kind="amount")

    # ---- 4. advances and final statements
    finals = [d for d in bills if d["fields"].get("is_final_statement")]
    deducted = {(f["supplier_id"], norm_number(n)) for f in finals for n in (f["fields"].get("advances_deducted") or [])}

    # ---- 5. status per line
    late_days = company.rules.get("late_prior_year_days", 30)
    for d in bills:
        line, f = lines[d["id"]], d["fields"]
        number = norm_number(f.get("document_number"))
        owed = due(d) + sum(due(c) for c in credits_on[d["id"]])
        pays = paid.get(d["id"], [])
        total = round(sum(a for _, a, _ in pays), 2)
        if pays:
            line["Montant payé"] = total
            line["Date paiement"] = max((p["date"] or "") for p, _, _ in pays) or None
            line["Réf. paiement SEPA"] = " + ".join(str(p["reference"]) for p, _, _ in pays)
            batches = sorted({p["batch"] for p, _, _ in pays if p["batch"]})
            if batches:
                line["Remarques"] = "; ".join(x for x in (line["Remarques"], "Lot " + ", ".join(batches)) if x)
        if d["doc_type"] == "credit_note":
            target = credit_target.get(d["id"])
            if target and paid.get(target["id"]):
                status = "Complet"
                line["Montant payé"] = line["Montant TTC"]
                line["À rapprocher avec"] = f"compensée sur {target['fields'].get('document_number')}"
            else:
                status = "À rapprocher"
                line["À rapprocher avec"] = company.rules.get("notes", {}).get("credit_note_open", "avoir à compenser")
                point("credit_not_offset", d["id"], f"Note de crédit {f.get('document_number')} non compensée",
                      f"{line['Fournisseur']} — {abs(f.get('gross') or 0):.2f} €", abs(f.get("gross") or 0), d["id"])
        elif not pays:
            if owed == 0 and credits_on[d["id"]]:
                status = "Complet"
                line["Montant payé"] = line["Montant TTC"]
            else:
                status = "Non payée (à payer)"
                due_date = _d(f.get("due_date"))
                if due_date and due_date < today:
                    days = (today - due_date).days
                    point("overdue", d["id"], f"Facture {f.get('document_number')} échue depuis {days} jours",
                          f"{line['Fournisseur']} — échéance {due_date}", owed, d["id"])
        elif abs(total - owed) < 0.01:
            status = "Complet"
        elif total < owed:
            status = "Solde à rapprocher"
            line["À rapprocher avec"] = f"reste {owed - total:.2f}"
        else:
            status = "À rapprocher"
            point("double_payment", f"over:{d['id']}", f"Facture {f.get('document_number')} payée {total:.2f} pour {owed:.2f}",
                  line["Fournisseur"], round(total - owed, 2), d["id"])
        if any(k == "amount" for _, _, k in pays) and status == "Complet":
            status = "À rapprocher"
            line["À rapprocher avec"] = "virement " + " + ".join(str(p["reference"]) for p, _, _ in pays) + " (montant seul, à confirmer)"
        if f.get("is_deposit_invoice") and d["doc_type"] != "credit_note":
            if (d["supplier_id"], number) in deducted:
                line["Remarques"] = "; ".join(x for x in (line["Remarques"], "acompte déduit au décompte final") if x)
            elif status == "Complet":
                status = "Acompte en attente"
                later_final = [x for x in finals if x["supplier_id"] == d["supplier_id"]
                               and (_d(x["fields"].get("invoice_date")) or today) >= (_d(f.get("invoice_date")) or today)]
                if later_final:
                    point("advance_not_deducted", d["id"], f"Acompte {f.get('document_number')} non déduit au décompte final",
                          f"{line['Fournisseur']} — décompte {later_final[0]['fields'].get('document_number')}",
                          abs(f.get("gross") or 0), d["id"])
        inv, due_date = _d(f.get("invoice_date")), _d(f.get("due_date"))
        pay_date = _d(line.get("Date paiement"))
        if inv and pay_date and due_date and inv.year < pay_date.year and (pay_date - due_date).days > late_days:
            status = "À rapprocher"
            point("late_prior_year", d["id"], f"Facture {inv.year} payée {(pay_date - due_date).days} j après échéance",
                  f"{line['Fournisseur']} {f.get('document_number')} : contrôler un double paiement (numéro et période)",
                  owed, d["id"])
        line["Statut rapprochement"] = status

        # approval stamp on the second scan
        appr = (f.get("approval") or {}).get("approved_amount")
        if appr is not None and total > appr + 0.01:
            point("paid_above_approved", d["id"], f"Facture {f.get('document_number')} payée {total:.2f}, approuvée {appr:.2f}",
                  line["Fournisseur"], round(total - appr, 2), d["id"])

        # tenant named on the document but no decision
        if tenants_named[d["id"]]:
            point("possible_recharge", d["id"], f"Refacturation possible : {', '.join(tenants_named[d['id']])}",
                  f"{line['Fournisseur']} {f.get('document_number')} — {line['Objet'] or ''}", abs(f.get("net") or 0), d["id"])

        # supplier open points (rules.yaml)
        for op in company.rules.get("supplier_open_points", []):
            start = _d(op.get("from"))
            if op.get("supplier") == d["supplier_id"] and inv and (not start or inv >= start):
                point("supplier_open_point", d["id"], f"{line['Fournisseur']} {f.get('document_number')}", op.get("note"),
                      abs(f.get("gross") or 0), d["id"])

        if rules.apply_decisions(company, line, d["supplier_id"]):
            points.pop(f"possible_recharge:{d['id']}", None)

    # ---- 6. double payment: same number twice, same service period twice
    for (sid, num), ds in by_number.items():
        ds = [d for d in ds if d["doc_type"] != "credit_note"]
        if num and len(ds) > 1:
            point("double_payment", f"number:{sid}:{num}", f"Même numéro {num} deux fois ({company.supplier_by_id.get(sid, {}).get('name', sid)})",
                  "documents " + ", ".join(f"#{d['id']}" for d in ds), None, ds[1]["id"])
    periods = collections.defaultdict(list)
    for d in bills:
        f = d["fields"]
        if d["doc_type"] != "credit_note" and f.get("service_period_start") and f.get("service_period_end"):
            periods[(d["supplier_id"], f["service_period_start"], f["service_period_end"], f.get("meter"))].append(d)
    for (sid, a, b, meter), ds in periods.items():
        if len(ds) > 1:
            point("double_payment", f"period:{sid}:{a}:{b}:{meter}", f"Même période {a} – {b} facturée {len(ds)} fois",
                  f"{company.supplier_by_id.get(sid, {}).get('name', sid)} — documents " + ", ".join(f"#{d['id']}" for d in ds),
                  None, ds[1]["id"])

    # ---- 7. offers / orders, service reports, contracts
    offers = [d for d in docs if d["doc_type"] in ("offer", "order")]
    for o in offers:
        num = norm_number(o["fields"].get("document_number"))
        limit = o["fields"].get("gross")
        if not num or limit is None:
            continue
        refs = [d for d in bills if d["supplier_id"] == o["supplier_id"] and norm_number(d["fields"].get("order_reference")) == num]
        billed = round(sum(due(d) for d in refs), 2)
        if refs and billed > limit + 0.01:
            point("invoiced_more_than_offered", o["id"], f"Facturé {billed:.2f} pour une offre/commande de {limit:.2f}",
                  f"{company.supplier_by_id.get(o['supplier_id'], {}).get('name', '')} {o['fields'].get('document_number')} — "
                  + ", ".join(d["fields"].get("document_number") or "?" for d in refs), round(billed - limit, 2), refs[-1]["id"])
    reports = collections.defaultdict(list)
    for d in bills:
        for r in d["fields"].get("service_report_numbers") or []:
            if norm_number(r):
                reports[(d["supplier_id"], norm_number(r))].append(d)
    for (sid, r), ds in reports.items():
        if len({d["id"] for d in ds}) > 1:
            point("double_payment", f"report:{sid}:{r}", f"Rapport de service {r} facturé {len(ds)} fois",
                  "documents " + ", ".join(f"#{d['id']}" for d in ds), None, ds[1]["id"])
    for c in company.contracts or []:
        start, end = _d(c.get("start")), _d(c.get("end"))
        for d in bills:
            if d["supplier_id"] != c.get("supplier") or d["doc_type"] == "credit_note":
                continue
            inv = _d(d["fields"].get("invoice_date"))
            if end and inv and inv > end:
                point("invoiced_after_contract", d["id"], f"Facture {d['fields'].get('document_number')} après la fin du contrat ({end})",
                      c.get("covers"), abs(d["fields"].get("gross") or 0), d["id"])
            net = d["fields"].get("net")
            if c.get("price_net") is not None and net is not None and (not start or not inv or inv >= start) \
                    and abs(net - c["price_net"]) > 0.01:
                point("price_differs_contract", d["id"], f"Prix {net:.2f} ≠ contrat {c['price_net']:.2f}",
                      f"{company.supplier_by_id.get(c['supplier'], {}).get('name', '')} {d['fields'].get('document_number')}",
                      round(net - c["price_net"], 2), d["id"])

    # ---- 8. payments without invoice ("À VÉRIFIER" lines) and invoices to request per supplier
    without = [p for p in payments if p["id"] not in used]
    per_supplier = collections.defaultdict(list)
    payment_lines = []
    pdocs = {d["id"]: d for d in docs if d["doc_type"] == "payment_confirmation"}
    for p in without:
        pdoc = pdocs.get(p["document_id"])
        name = company.supplier_by_id.get(p["supplier_id"], {}).get("name") or p["payee"]
        per_supplier[name].append(p)
        point("payment_without_invoice", f"{p['document_id']}:{p['line_no']}", f"Virement sans facture : {name}",
              f"{p['amount']} € le {p['date']} — réf. {p['reference']}", p["amount"], p["document_id"], p["id"])
        line = {c: None for c in rules.COLUMNS}
        line.update({
            "Fichier source": files[pdoc["file_id"]]["orig_name"] if pdoc else None,
            "Page": f"— (facture absente ; virement p. {rules._ranges(pdoc['main_pages'])})" if pdoc else "—",
            "Fournisseur": name, "N° facture": p["reference"], "Type de pièce": "Facture",
            "Destinataire facture": company.name, "Montant payé": p["amount"], "Date paiement": p["date"],
            "Réf. paiement SEPA": p["reference"], "Payeur": company.name, "Statut rapprochement": "À vérifier",
            "Anomalie / point d'attention": "Facture absente des scans — " + company.rules.get("notes", {}).get(
                "payment_without_document", "Factures à réclamer"),
            "Remarques": f"Lot {p['batch']}" if p["batch"] else None, "Document": p["document_id"],
        })
        payment_lines.append(line)
    for name, ps in per_supplier.items():
        point("invoices_to_request", name, f"Factures à réclamer : {name}",
              f"{len(ps)} virement(s) sans facture : " + "; ".join(f"{p['amount']} € ({p['reference']})" for p in ps),
              round(sum(p["amount"] or 0 for p in ps), 2))

    # ---- 9. payment batches <-> bank movements (only once a Multiline export was imported)
    moves = db.q("SELECT * FROM bank_movements WHERE company = ?", company.id)
    if moves:
        for d in pdocs.values():
            batch = norm_number(d["fields"].get("batch_number"))
            if not batch:
                continue
            total = round(sum(t.get("amount") or 0 for t in d["fields"].get("transfers") or []), 2)
            hits = [m for m in moves if batch in norm_number(m["batch"]) or batch in norm_number(m["reference"])]
            if not hits:
                point("batch_without_movement", d["id"], f"Lot {d['fields'].get('batch_number')} sans mouvement bancaire",
                      f"{total:.2f} € le {d['fields'].get('execution_date')}", total, d["id"])
            elif len(hits) > 1 and abs(sum(abs(m["amount"]) for m in hits) - 2 * total) < 0.01:
                point("batch_twice", d["id"], f"Lot {d['fields'].get('batch_number')} débité deux fois", None, total, d["id"])

    # ---- 10. bank fee lines
    fee_lines = []
    for d in docs:
        if d["doc_type"] == "bank_statement":
            fee_lines += rules.bank_fee_lines(company, d, files[d["file_id"]])

    for doc_id, line in lines.items():
        db.update("documents", doc_id, register=line)
    _save_points(company, points)
    return {"lines": list(lines.values()) + fee_lines, "payment_lines": payment_lines, "points": len(points)}


def _save_points(company, points):
    """Upsert by key. A point the run no longer finds becomes inactive; a person's status and answer stay."""
    existing = {r["key"]: r for r in db.q("SELECT * FROM investigations WHERE company = ?", company.id)}
    for key, p in points.items():
        if key in existing:
            db.update("investigations", existing[key]["id"], title=p["title"], details=p["details"], amount=p["amount"],
                      document_id=p["document_id"], payment_id=p["payment_id"], active=1)
        else:
            db.ex("INSERT INTO investigations(company, key, kind, title, details, amount, document_id, payment_id, status, "
                  "active, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)", company.id, key, p["kind"], p["title"],
                  p["details"], p["amount"], p["document_id"], p["payment_id"], "Ouvert", 1, db.now())
    for key, r in existing.items():
        if key not in points and r["active"]:
            db.update("investigations", r["id"], active=0)
