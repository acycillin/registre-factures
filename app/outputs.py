"""Outputs, generated from the database after every run. Nobody edits them by hand: a correction is made
on the review page or in decisions.yaml, and the outputs are generated again.

- the folder tree: one PDF per document (annexes and the stamped copy in the same PDF)
- the invoice register: one Excel workbook per company and year, 2026 layout + link to the PDF
- the claims list: money to get back
- the service-charge statements per tenant and year (only for tenants in leases.yaml)
"""
import collections
import datetime
import json
import logging
import os
import pathlib

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from . import db, link, rules
from .config import SETTINGS, WORK_DIR, safe_filename
from .pdfs import extract_pages

log = logging.getLogger("outputs")

FOLDERS = {"invoice": "Factures", "tax_document": "Factures", "credit_note": "Notes de crédit",
           "payment_confirmation": "Paiements", "bank_statement": "Paiements", "offer": "Offres et commandes",
           "order": "Offres et commandes", "service_report": "Rapports et bons", "contract": "Contrats",
           "reminder": "Autres", "plan_or_drawing": "Autres", "other": "Autres"}
TYPE_WORD = {"invoice": "Facture", "tax_document": "Avis", "credit_note": "Note de crédit", "payment_confirmation": "Paiement",
             "bank_statement": "Extrait", "offer": "Offre", "order": "Commande", "service_report": "Rapport",
             "contract": "Contrat", "reminder": "Rappel", "plan_or_drawing": "Plan", "other": "Document"}
DATE_FIELDS = ("invoice_date", "document_date", "execution_date", "statement_date")
NUMBER_FIELDS = ("document_number", "report_number", "batch_number", "statement_number")


# ------------------------------------------------------------------ folder tree

def file_document(company, doc):
    """Writes the document's own PDF into the tree. Only accepted documents are filed."""
    f = doc["fields"] or {}
    date = next((f[k] for k in DATE_FIELDS if f.get(k)), None)
    supplier = company.supplier_by_id.get(doc["supplier_id"], {}).get("name") or f.get("supplier")
    if doc["doc_type"] == "payment_confirmation":
        supplier = "Virements"
    elif doc["doc_type"] == "bank_statement":
        supplier = next((s["name"] for s in company.suppliers if s.get("bank")), "Banque")
    supplier = supplier or "Inconnu"
    word = TYPE_WORD[doc["doc_type"]]
    if doc["doc_type"] == "invoice" and f.get("is_deposit_invoice"):
        word = "Acompte"
    number = next((f[k] for k in NUMBER_FIELDS if f.get(k)), f"doc {doc['id']}")
    folder = company.property_dir(doc["property"]) / FOLDERS[doc["doc_type"]]
    folder = folder / (date[:4] if date else "sans date") / (date[:7] if date else "")
    stem = safe_filename(f"{date.replace('-', '.') if date else 'sans date'} - {supplier.split(' (')[0]} - {word} {number}", 150)
    target = folder / f"{stem}.pdf"
    if doc.get("archive_path") and pathlib.Path(doc["archive_path"]) == target and target.is_file():
        return target
    i = 2
    while target.exists() and str(target) != doc.get("archive_path"):
        target = folder / f"{stem} ({i}).pdf"
        i += 1
    src = db.q1("SELECT stored_path FROM files WHERE id = ?", doc["file_id"])["stored_path"]
    extract_pages(src, doc["main_pages"] + doc["annex_pages"] + doc["copy_pages"], target)
    old = doc.get("archive_path")
    if old and old != str(target) and pathlib.Path(old).is_file():
        pathlib.Path(old).unlink()
    db.update("documents", doc["id"], archive_path=str(target))
    return target


def file_all(company):
    n = 0
    for doc in db.q("SELECT * FROM documents WHERE company = ? AND status IN ('ok', 'confirmed')", company.id):
        before = doc.get("archive_path")
        if file_document(company, doc) and str(before) != db.q1("SELECT archive_path FROM documents WHERE id = ?", doc["id"])["archive_path"]:
            n += 1
    return n


# ------------------------------------------------------------------ register data

def register_cache(company):
    return WORK_DIR / f"register_{company.id}.json"


def build_register(company):
    """Runs the linking and stores the full register (all years) for the dashboard and the workbooks."""
    result = link.link_company(company)
    lines = result["lines"] + result["payment_lines"]
    for line in lines:
        # every line links to its own PDF; a payment without invoice links to the payment confirmation
        doc = db.q1("SELECT archive_path FROM documents WHERE id = ?", line.get("Document")) if line.get("Document") else None
        line["Lien PDF"] = doc["archive_path"] if doc else None
    data = {"generated_at": db.now(), "lines": lines, "payment_lines": result["payment_lines"]}
    register_cache(company).parent.mkdir(parents=True, exist_ok=True)
    register_cache(company).write_text(json.dumps(data, ensure_ascii=False, default=str), encoding="utf-8")
    return data


def load_register(company):
    path = register_cache(company)
    if not path.is_file():
        return build_register(company)
    return json.loads(path.read_text(encoding="utf-8"))


def line_year(line):
    d = line.get("Date facture") or line.get("Date paiement")
    return int(str(d)[:4]) if d else None


def claims(company):
    """The claims list: one query each on the database."""
    rows = db.q("SELECT * FROM investigations WHERE company = ? AND active = 1 AND kind IN (%s) ORDER BY kind, id"
                % ",".join("?" * len(link.CLAIM_KINDS)), company.id, *link.CLAIM_KINDS)
    for r in rows:
        r["kind_label"] = link.CLAIM_KINDS[r["kind"]]
    return rows


def investigations(company, active_only=True):
    rows = db.q("SELECT * FROM investigations WHERE company = ? %s ORDER BY status = 'Résolu', kind, id"
                % ("AND active = 1" if active_only else ""), company.id)
    labels = {**link.CLAIM_KINDS, **link.OTHER_KINDS}
    for r in rows:
        r["kind_label"] = labels.get(r["kind"], r["kind"])
        r["is_claim"] = r["kind"] in link.CLAIM_KINDS
    return rows


# ------------------------------------------------------------------ workbooks

HEAD = Font(bold=True, color="FFFFFF")
FILL = PatternFill("solid", fgColor="1F3A5F")


def _sheet(ws, header, rows, widths=None, link_col=None, base=None):
    ws.append(header)
    for c in ws[1]:
        c.font, c.fill = HEAD, FILL
        c.alignment = Alignment(vertical="center", wrap_text=True)
    for r in rows:
        ws.append([r.get(h) if isinstance(r, dict) else v for h, v in zip(header, r if not isinstance(r, dict) else header)])
        if link_col and isinstance(r, dict) and r.get(link_col):
            cell = ws.cell(row=ws.max_row, column=header.index(link_col) + 1)
            target = r[link_col]
            cell.value = "PDF"
            cell.hyperlink = os.path.relpath(target, base) if base else target
            cell.font = Font(color="0563C1", underline="single")
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for i, h in enumerate(header, 1):
        ws.column_dimensions[get_column_letter(i)].width = (widths or {}).get(h, max(10, min(45, len(str(h)) + 4)))


def write_register(company, year, data=None):
    data = data or load_register(company)
    lines = [l for l in data["lines"] if line_year(l) == year]
    pay_lines = [l for l in data["payment_lines"] if line_year(l) == year]
    out_dir = company.register_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"Registre factures {year} - {safe_filename(company.folder)}.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "Factures"
    cols = [c for c in rules.COLUMNS]
    _sheet(ws, cols, sorted(lines, key=lambda l: (l.get("Date facture") or l.get("Date paiement") or "", l.get("Fournisseur") or "")),
           {"Objet": 50, "Anomalie / point d'attention": 50, "Remarques": 40, "Fournisseur": 32, "Page": 22}, "Lien PDF", out_dir)
    inv = [r for r in investigations(company) if not r["document_id"] or True]
    _sheet(wb.create_sheet("À investiguer"), ["Type", "Point", "Détails", "Montant", "Statut", "Réponse", "Document"],
           [[r["kind_label"], r["title"], r["details"], r["amount"], r["status"], r["answer"], r["document_id"]] for r in inv],
           {"Point": 50, "Détails": 60, "Réponse": 40})
    _sheet(wb.create_sheet("Paiements sans pièce"), ["Fournisseur", "Montant payé", "Date paiement", "Réf. paiement SEPA", "Page", "Fichier source", "Remarques"],
           [[l["Fournisseur"], l["Montant payé"], l["Date paiement"], l["Réf. paiement SEPA"], l["Page"], l["Fichier source"], l["Remarques"]] for l in pay_lines],
           {"Fournisseur": 35, "Réf. paiement SEPA": 30, "Fichier source": 32})
    lists = company.rules.get("closed_lists", {})
    params = [["Société", company.name], ["TVA", company.vat_number], ["Compte principal", company.accounts.get("main")],
              ["Compte charges", company.accounts.get("charges")], ["Généré le", db.now()],
              ["Lecteurs", ", ".join(f"{n}: {_reader_models(n)}" for n in SETTINGS["active_readers"])]]
    params += [[f"Liste : {k}", ", ".join(map(str, v))] for k, v in lists.items()]
    _sheet(wb.create_sheet("Paramètres"), ["Paramètre", "Valeur"], params, {"Paramètre": 28, "Valeur": 100})
    _sheet(wb.create_sheet("Stats"), ["Contrôle / statistique", "Valeur", "Doit être"], stats(company, lines, year),
           {"Contrôle / statistique": 55})
    wb.save(path)
    return path


def _reader_models(name):
    r = SETTINGS["readers"][name]
    return r.get("model") or f"{r.get('ocr_model')} + {r.get('extract_model')}"


def stats(company, lines, year):
    review = db.q1("SELECT COUNT(*) n FROM documents WHERE company = ? AND status = 'review'", company.id)["n"]
    no_supplier = sum(1 for l in lines if not l.get("Fournisseur"))
    no_category = sum(1 for l in lines if l["Type de pièce"] != "Frais bancaire" and l["Statut rapprochement"] != "À vérifier" and not l.get("Catégorie"))
    no_status = sum(1 for l in lines if not l.get("Statut rapprochement"))
    arith = sum(1 for l in lines if None not in (l.get("Montant HT"), l.get("Montant TVA"), l.get("Montant TTC"))
                and abs(l["Montant HT"] + l["Montant TVA"] - l["Montant TTC"]) > 0.011)
    split = sum(1 for l in lines if l.get("Montant HT") is not None and
                abs((l.get("Montant à charge propriétaire") or 0) + (l.get("Montant refacturé locataire") or 0) - l["Montant HT"]) > 0.011)
    rows = [["Documents en attente de révision", review, 0], ["Lignes sans fournisseur", no_supplier, 0],
            ["Lignes sans catégorie", no_category, 0], ["Lignes sans statut", no_status, 0],
            ["Lignes HT + TVA ≠ TTC (au-delà de 0,01)", arith, 0], ["Lignes propriétaire + locataire ≠ HT", split, 0],
            ["", "", ""], ["Lignes au registre", len(lines), ""],
            ["Total TTC", round(sum(l.get("Montant TTC") or 0 for l in lines), 2), ""],
            ["Total payé", round(sum(l.get("Montant payé") or 0 for l in lines), 2), ""]]
    for s, n in collections.Counter(l["Statut rapprochement"] for l in lines).most_common():
        rows.append([f"Statut : {s}", n, ""])
    for c, total in sorted(collections.Counter({l["Catégorie"]: 0 for l in lines if l.get("Catégorie")}).items()):
        rows.append([f"TTC catégorie : {c}", round(sum(l.get("Montant TTC") or 0 for l in lines if l.get("Catégorie") == c), 2), ""])
    return rows


def write_claims(company, year=None):
    rows = claims(company)
    out_dir = company.register_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"Réclamations - {safe_filename(company.folder)}.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "Réclamations"
    _sheet(ws, ["Type", "Point", "Détails", "Montant", "Statut", "Réponse", "Document"],
           [[r["kind_label"], r["title"], r["details"], r["amount"], r["status"], r["answer"], r["document_id"]] for r in rows],
           {"Type": 34, "Point": 50, "Détails": 60, "Réponse": 40})
    summary = collections.defaultdict(lambda: [0, 0.0])
    for r in rows:
        summary[r["kind_label"]][0] += 1
        summary[r["kind_label"]][1] += r["amount"] or 0
    _sheet(wb.create_sheet("Résumé"), ["Type", "Nombre", "Montant"],
           [[k, v[0], round(v[1], 2)] for k, v in summary.items()], {"Type": 40})
    wb.save(path)
    return path


def write_statements(company, year, data=None):
    """Service-charge statement per tenant in leases.yaml: rechargeable costs by the lease key, minus advances."""
    if not company.leases:
        return []
    data = data or load_register(company)
    docs = {d["id"]: d for d in db.q("SELECT id, fields FROM documents WHERE company = ?", company.id)}
    out = []
    for lease in company.leases:
        tenant, share = lease["tenant"], (lease.get("share_percent") or 0) / 100
        allowed = set(lease.get("rechargeable") or [])
        rows, total = [], 0.0
        for l in data["lines"]:
            if l.get("Type de pièce") in ("Frais bancaire",) or l.get("Statut rapprochement") == "À vérifier":
                continue
            f = (docs.get(l.get("Document")) or {}).get("fields") or {}
            period_end = f.get("service_period_end")
            y = int(period_end[:4]) if period_end else line_year(l)
            if y != year:
                continue
            note = "" if period_end else "période non lue : année de la facture"
            if l.get("Locataire concerné") == tenant and (l.get("Montant refacturé locataire") or 0):
                amount = l["Montant refacturé locataire"]
                rows.append([l["Date facture"], l["Fournisseur"], l["N° facture"], l["Catégorie"], l["Montant HT"], "direct 100 %", amount, note])
            elif not l.get("Locataire concerné") and l.get("Catégorie") in allowed and l.get("Montant à charge propriétaire"):
                amount = round(l["Montant à charge propriétaire"] * share, 2)
                rows.append([l["Date facture"], l["Fournisseur"], l["N° facture"], l["Catégorie"], l["Montant HT"],
                             f"{share * 100:.2f} %", amount, note])
            else:
                continue
            total += amount
        cap = lease.get("cap")
        charged = min(total, cap) if cap else total
        advances = (lease.get("advances") or {}).get(year, 0) or 0
        out_dir = company.register_dir() / "Décomptes de charges" / str(year)
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"Décompte charges {year} - {safe_filename(tenant.split(' (')[0])}.xlsx"
        wb = Workbook()
        ws = wb.active
        ws.title = "Décompte"
        _sheet(ws, ["Date", "Fournisseur", "N° facture", "Catégorie", "Montant HT", "Clé", "Part locataire", "Note"], rows,
               {"Fournisseur": 34, "Note": 36})
        ws.append([])
        for label, value in (("Total des charges", round(total, 2)), ("Plafond", cap), ("Charges retenues", round(charged, 2)),
                             ("Avances reçues", advances), ("Solde (à payer + / à rembourser −)", round(charged - advances, 2))):
            ws.append(["", "", "", "", "", label, value])
            ws.cell(row=ws.max_row, column=6).font = Font(bold=True)
        wb.save(path)
        out.append(path)
    return out


def generate_all(company):
    """Register for every year present, claims list, statements, folder tree. Returns written paths."""
    filed = file_all(company)
    data = build_register(company)
    years = sorted({y for y in (line_year(l) for l in data["lines"]) if y})
    paths = [write_register(company, y, data) for y in years]
    paths.append(write_claims(company))
    for y in years:
        paths += write_statements(company, y, data)
    log.info("%s: %s documents filed, %s outputs written", company.id, filed, len(paths))
    return {"filed": filed, "paths": [str(p) for p in paths], "years": years}
