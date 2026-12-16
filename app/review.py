"""What a person does on the review page. The system records who confirmed what and when,
and never changes a value a person has confirmed."""
import hashlib
import hmac
import os

from . import checks, db, outputs
from .config import companies
from .read import FAMILIES, family


class ReviewError(ValueError):
    pass


def _company(doc):
    return companies()[doc["company"]]


def confirm(doc_id, user, values):
    """values: {field: value} as the person checked them on the scan."""
    doc = db.q1("SELECT * FROM documents WHERE id = ?", doc_id)
    if not doc:
        raise ReviewError("document introuvable")
    company = _company(doc)
    spec = FAMILIES[family(doc["doc_type"])]["fields"]
    fields = dict(doc["fields"] or {})
    changed = {}
    for k, v in values.items():
        if k not in spec:
            continue
        if isinstance(v, str):
            v = v.strip()
        t = spec[k].get("type")
        kinds = t if isinstance(t, list) else [t]
        if v in ("", None):
            v = [] if t == "array" else None
        elif "number" in kinds:
            try:
                v = round(float(str(v).replace(" ", "").replace(",", ".")), 2)
            except ValueError:
                raise ReviewError(f"{k} : nombre attendu")
        elif "boolean" in kinds:
            v = v in (True, "true", "1", "on", "oui")
        elif t == "array" and isinstance(v, str):
            v = [x.strip() for x in v.split(";") if x.strip()]
        if fields.get(k) != v:
            changed[k] = {"avant": fields.get(k), "après": v}
        fields[k] = v
    supplier_id = doc["supplier_id"]
    if "supplier" in spec:
        s, why = company.match_supplier(fields.get("supplier"))
        if not s and family(doc["doc_type"]) == "bill":
            raise ReviewError(f"{why} — le système ne crée jamais de fournisseur : ajoutez-le d'abord à suppliers.yaml")
        supplier_id = s["id"] if s else None
        if s:
            fields["supplier"] = s["name"]
    if family(doc["doc_type"]) == "bill":
        missing = [f for f in FAMILIES["bill"]["required"] if fields.get(f) in (None, "")]
        if missing:
            raise ReviewError("valeurs manquantes : " + ", ".join(missing))
        net, vat, gross = fields.get("net"), fields.get("vat_amount"), fields.get("gross")
        if abs(round(net + vat - gross, 2)) > 0.01:
            raise ReviewError(f"HT {net} + TVA {vat} ≠ TTC {gross}")
    issues = [dict(i, resolved_by=user) for i in (doc["issues"] or [])]
    locked = sorted(set(doc["locked"] or []) | set(spec))
    status = "confirmed"
    if family(doc["doc_type"]) == "bill" and checks.scope(company, doc, fields, supplier_id):
        status = "out_of_scope"
    db.update("documents", doc_id, fields=fields, supplier_id=supplier_id, status=status, issues=issues, locked=locked,
              confirmed_by=user, confirmed_at=db.now(), updated_at=db.now())
    db.audit(user, "confirm", doc_id, changed)
    refresh(company)
    return status


def set_status(doc_id, user, status, note=None):
    if status not in ("duplicate", "out_of_scope", "review"):
        raise ReviewError("statut non permis")
    doc = db.q1("SELECT * FROM documents WHERE id = ?", doc_id)
    db.update("documents", doc_id, status=status, note=note, confirmed_by=user, confirmed_at=db.now(), updated_at=db.now())
    db.audit(user, f"status:{status}", doc_id, {"note": note})
    refresh(_company(doc))


def assign(doc_id, user, assignee):
    db.update("documents", doc_id, assigned_to=assignee or None, updated_at=db.now())
    db.audit(user, "assign", doc_id, {"to": assignee})


def update_investigation(inv_id, user, status, answer):
    inv = db.q1("SELECT * FROM investigations WHERE id = ?", inv_id)
    allowed = companies()[inv["company"]].rules.get("closed_lists", {}).get("investigation_status",
                                                                           ["Ouvert", "En cours", "Résolu", "Sans suite"])
    if status not in allowed:
        raise ReviewError("statut non permis")
    if status in ("Résolu", "Sans suite") and not (answer or "").strip():
        raise ReviewError("la réponse doit être écrite pour clore un point")
    db.update("investigations", inv_id, status=status, answer=answer, updated_by=user, updated_at=db.now())
    db.audit(user, "investigation", inv["document_id"], {"id": inv_id, "status": status})


def refresh(company):
    """After a confirmation: file the PDF and regenerate the register (no model is called)."""
    outputs.generate_all(company)


# ------------------------------------------------------------------ users

def hash_password(password, salt=None):
    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
    return salt.hex() + "$" + digest.hex()


def check_password(password, stored):
    salt, digest = stored.split("$")
    return hmac.compare_digest(hash_password(password, bytes.fromhex(salt)).split("$")[1], digest)


def add_user(name, password, role="reviewer"):
    db.ex("INSERT OR REPLACE INTO users(name, pw_hash, role, created_at) VALUES (?,?,?,?)", name, hash_password(password), role, db.now())
