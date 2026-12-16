"""The test: compares what the system produced for the 14 scans of 2026 with the closed 2026 register.

Target (design, "Build order"): zero wrong values accepted without review, plus a measured share of
documents that go to review. Per field the result is one of:
  correct          the accepted value equals the register
  wrong_accepted   the document was accepted (no review) and the value differs  <- must be 0
  wrong_in_review  the value differs, but the document waits for a person (caught)
  empty            the value was not read (caught, goes to a person)
"""
import collections
import csv
import datetime
import json
import re

from . import db
from .config import REPORT_DIR, ROOT, SETTINGS, companies, name_key, norm_number

FIELDS = {"N° facture": "document_number", "Montant TTC": "gross", "Montant HT": "net", "Montant TVA": "vat_amount",
          "Date facture": "invoice_date", "Fournisseur": "supplier"}


def parse_pages(raw):
    """'5–6 (copie 9–10 ; rapport 7)' -> {'main': [5, 6], 'copy': [9, 10], 'scanned': True}"""
    raw = (raw or "").strip()
    if not raw or raw.startswith("—") or raw.startswith("-"):
        return {"main": [], "copy": [], "scanned": False}

    def nums(text):
        out = []
        for a, b in re.findall(r"(\d+)\s*(?:[–-]\s*(\d+))?", text):
            out += list(range(int(a), int(b) + 1)) if b else [int(a)]
        return out
    head, _, rest = raw.partition("(")
    main = nums(head)
    copy = []
    for seg in re.split(r"[;,](?![^()]*\))", rest.rstrip(")")):
        seg = seg.strip()
        if seg.lower().startswith("copie"):
            copy += nums(seg)
    return {"main": main, "copy": copy, "scanned": bool(main)}


def _equal(col, ref, found, company):
    if ref is None:
        return found is None
    if found is None:
        return None
    if col == "N° facture":
        return norm_number(ref) == norm_number(found)
    if col == "Fournisseur":
        s, _ = company.match_supplier(found)
        return (s and s["name"] == ref) or name_key(ref) == name_key(found)
    if col == "Date facture":
        return str(ref)[:10] == str(found)[:10]
    try:
        return abs(abs(float(ref)) - abs(float(found))) < 0.01
    except (TypeError, ValueError):
        return False


def run_test(company_id="immobiliere-feidt", reference=None):
    company = companies()[company_id]
    reference = reference or ROOT / SETTINGS.get("reference_file", "reference/reference_2026.json")
    ref = json.loads(reference.read_text(encoding="utf-8"))
    files = {f["orig_name"]: f for f in db.q("SELECT * FROM files WHERE company = ?", company.id)}
    by_file = collections.defaultdict(list)
    for line in ref:
        by_file[line["Fichier source"]].append(line)
    rows, per_file = [], []
    totals = collections.Counter()
    for fname, lines in sorted(by_file.items()):
        f = files.get(fname)
        expected = [l for l in lines if l["Type de pièce"] != "Frais bancaire" and parse_pages(l["Page"])["scanned"]]
        if not f:
            per_file.append({"file": fname, "status": "pas encore traité", "expected": len(expected)})
            continue
        docs = [d for d in db.q("SELECT * FROM documents WHERE file_id = ?", f["id"])
                if d["doc_type"] in ("invoice", "credit_note", "tax_document")]
        used = set()
        c = collections.Counter(expected=len(expected), found=len(docs))
        for l in expected:
            pages = parse_pages(l["Page"])
            first = pages["main"][0]
            cand = [d for d in docs if d["id"] not in used and first in d["main_pages"]]
            if not cand:
                ref_pages = set(pages["main"] + pages["copy"])
                cand = [d for d in docs if d["id"] not in used
                        and norm_number(d["fields"].get("document_number")) == norm_number(l["N° facture"])
                        and ref_pages & set(d["main_pages"] + d["copy_pages"])]
            if not cand:
                c["missing"] += 1
                rows.append([fname, l["ref_line"], "document non trouvé", "", l["Fournisseur"], l["Page"], "", "", ""])
                continue
            d = cand[0]
            used.add(d["id"])
            accepted = d["status"] in ("ok", "confirmed")
            c["review" if d["status"] == "review" else "accepted" if accepted else d["status"]] += 1
            for col, key in FIELDS.items():
                eq = _equal(col, l.get(col), d["fields"].get(key), company)
                if eq:
                    c["correct"] += 1
                    continue
                if eq is None:
                    c["empty"] += 1
                    result = "vide"
                elif accepted:
                    c["wrong_accepted"] += 1
                    result = "FAUX ACCEPTÉ"
                else:
                    c["wrong_in_review"] += 1
                    result = "faux, en révision"
                rows.append([fname, l["ref_line"], result, col, l["Fournisseur"], l["Page"],
                             d["main_pages"], l.get(col), d["fields"].get(key)])
        extras = [d for d in docs if d["id"] not in used and d["status"] not in ("out_of_scope", "duplicate")]
        c["extra"] = len(extras)
        for d in extras:
            rows.append([fname, "", "document en plus", "", d["fields"].get("supplier"), "", d["main_pages"], "",
                         d["fields"].get("document_number")])
        totals.update(c)
        keys = ("expected", "found", "missing", "accepted", "review", "confirmed", "correct", "wrong_accepted",
                "wrong_in_review", "empty", "extra")
        per_file.append({"file": fname, **{k: c.get(k, 0) for k in keys}, "pass": c["wrong_accepted"] == 0 and c["missing"] == 0})
    matched = totals["accepted"] + totals["review"] + totals["confirmed"]
    result = {
        "at": db.now(), "readers": SETTINGS["active_readers"],
        "models": {n: SETTINGS["readers"][n] for n in SETTINGS["active_readers"]},
        "wrong_accepted": totals["wrong_accepted"], "missing": totals["missing"], "extra": totals["extra"],
        "review_share": round(totals["review"] / matched, 3) if matched else None,
        "fields_correct": totals["correct"], "fields_empty": totals["empty"], "fields_wrong_in_review": totals["wrong_in_review"],
        "verdict": "OK" if totals["wrong_accepted"] == 0 and totals["missing"] == 0 and matched else "PAS OK",
        "files": per_file,
    }
    stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H%M%S")
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (REPORT_DIR / f"test_{stamp}.json").write_text(json.dumps(result, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    with open(REPORT_DIR / f"test_{stamp}.csv", "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(["fichier", "ligne registre", "résultat", "champ", "fournisseur", "pages registre", "pages trouvées",
                    "valeur registre", "valeur lue"])
        w.writerows(rows)
    result["csv"] = str(REPORT_DIR / f"test_{stamp}.csv")
    return result


def latest():
    files = sorted(REPORT_DIR.glob("test_*.json"))
    return json.loads(files[-1].read_text(encoding="utf-8")) if files else None
