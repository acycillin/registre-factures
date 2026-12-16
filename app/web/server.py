"""The dashboard: a small web server (standard library only) serving one page and a JSON API.
Open http://127.0.0.1:8765 (host/port in .env). Also runs the nightly run at the time set in NIGHTLY_RUN."""
import datetime
import json
import logging
import mimetypes
import pathlib
import re
import secrets
import threading
import time
import urllib.parse
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .. import db, evaluate, outputs, pipeline, review
from ..config import LOG_DIR, REPORT_DIR, SETTINGS, companies
from ..pdfs import page_png
from ..read import FAMILIES, family

log = logging.getLogger("web")
STATIC = pathlib.Path(__file__).parent / "static"
SESSIONS = {}          # token -> (user, role, expires)
RUN_STATE = {"running": False, "last": None, "error": None}


def start_run(trigger):
    if RUN_STATE["running"]:
        return False

    def work():
        RUN_STATE.update(running=True, error=None)
        try:
            RUN_STATE["last"] = pipeline.run(trigger=trigger)
        except Exception as e:  # noqa: BLE001
            RUN_STATE["error"] = str(e)
            log.exception("run failed")
        finally:
            RUN_STATE["running"] = False
    threading.Thread(target=work, daemon=True).start()
    return True


def scheduler():
    """Nightly run at NIGHTLY_RUN (HH:MM), once per day."""
    at = SETTINGS["dashboard"].get("nightly_run")
    if not at or not re.fullmatch(r"\d{1,2}:\d{2}", at):
        return
    done = None
    while True:
        now = datetime.datetime.now()
        if now.strftime("%H:%M") == at.zfill(5) and done != now.date():
            done = now.date()
            start_run("nuit")
        time.sleep(20)


def _doc_summary(d):
    f = d["fields"] or {}
    return {"id": d["id"], "company": d["company"], "type": d["doc_type"], "status": d["status"],
            "supplier": f.get("supplier"), "number": f.get("document_number") or f.get("batch_number") or f.get("report_number")
            or f.get("statement_number"), "date": f.get("invoice_date") or f.get("document_date") or f.get("execution_date")
            or f.get("statement_date"), "gross": f.get("gross"), "pages": d["main_pages"], "file_id": d["file_id"],
            "issues": [i for i in d["issues"] or [] if i["level"] == "review"], "assigned_to": d["assigned_to"],
            "confirmed_by": d["confirmed_by"]}


class Handler(BaseHTTPRequestHandler):
    server_version = "registre/1"

    def log_message(self, fmt, *args):
        log.debug(fmt, *args)

    # ---- helpers
    def send_json(self, obj, code=200, extra_headers=()):
        body = json.dumps(obj, ensure_ascii=False, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in extra_headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path, ctype=None, download_name=None):
        data = pathlib.Path(path).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype or mimetypes.guess_type(str(path))[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        if download_name:
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{urllib.parse.quote(download_name)}")
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def user(self):
        c = cookies.SimpleCookie(self.headers.get("Cookie") or "")
        tok = c.get("session")
        s = SESSIONS.get(tok.value) if tok else None
        if s and s[2] > time.time():
            return {"name": s[0], "role": s[1]}
        return None

    def local(self):
        return self.client_address[0] in ("127.0.0.1", "::1")

    def route(self):
        url = urllib.parse.urlparse(self.path)
        return url.path, {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}

    # ---- GET
    def do_GET(self):
        path, qs = self.route()
        if path == "/" or path == "/index.html":
            return self.send_file(STATIC / "index.html", "text/html; charset=utf-8")
        if path.startswith("/static/"):
            f = (STATIC / path[len("/static/"):]).resolve()
            if STATIC.resolve() in f.parents and f.is_file():
                return self.send_file(f)
            return self.send_json({"error": "not found"}, 404)
        if path == "/api/me":
            u = self.user()
            first = db.q1("SELECT COUNT(*) n FROM users")["n"] == 0
            return self.send_json({"user": u, "first_user_setup": first and self.local(), "no_users": first})
        u = self.user()
        if not u:
            return self.send_json({"error": "login"}, 401)
        try:
            return self.get_api(path, qs, u)
        except Exception as e:  # noqa: BLE001
            log.exception("GET %s", path)
            return self.send_json({"error": str(e)}, 500)

    def get_api(self, path, qs, u):
        comp = companies()
        cid = qs.get("company") or next(iter(comp))
        if cid not in comp:
            return self.send_json({"error": "société inconnue"}, 404)
        company = comp[cid]
        if path == "/api/overview":
            counts = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM documents WHERE company = ? GROUP BY status", cid)}
            reports = sorted(p for p in REPORT_DIR.glob("*.txt"))
            last_run = db.q1("SELECT * FROM runs ORDER BY id DESC LIMIT 1")
            inv = outputs.investigations(company)
            intake = [p.name for p in company.intake_dir().glob("*") if p.is_file()] if company.intake_dir().exists() else []
            return self.send_json({
                "companies": [{"id": c.id, "name": c.name} for c in comp.values()], "company": cid,
                "counts": counts, "files": db.q1("SELECT COUNT(*) n FROM files WHERE company = ?", cid)["n"],
                "intake_waiting": intake, "intake_dir": str(company.intake_dir()),
                "open_points": sum(1 for r in inv if r["status"] in ("Ouvert", "En cours")),
                "open_claims": sum(1 for r in inv if r["is_claim"] and r["status"] in ("Ouvert", "En cours")),
                "claims_amount": round(sum(r["amount"] or 0 for r in inv if r["is_claim"] and r["status"] in ("Ouvert", "En cours")), 2),
                "last_run": last_run, "run_state": {k: v for k, v in RUN_STATE.items() if k != "last"},
                "last_report": reports[-1].read_text(encoding="utf-8") if reports else None,
                "nightly_run": SETTINGS["dashboard"].get("nightly_run"),
                "readers": {n: SETTINGS["readers"][n] for n in SETTINGS["active_readers"]},
            })
        if path == "/api/documents":
            sql, args = "SELECT * FROM documents WHERE company = ?", [cid]
            if qs.get("status"):
                sql += " AND status = ?"
                args.append(qs["status"])
            if qs.get("type"):
                sql += " AND doc_type = ?"
                args.append(qs["type"])
            if qs.get("mine") and qs["mine"] == "1":
                sql += " AND assigned_to = ?"
                args.append(u["name"])
            rows = [_doc_summary(d) for d in db.q(sql + " ORDER BY id DESC LIMIT 2000", *args)]
            if qs.get("q"):
                needle = qs["q"].lower()
                rows = [r for r in rows if needle in json.dumps(r, ensure_ascii=False).lower()]
            return self.send_json(rows)
        m = re.fullmatch(r"/api/document/(\d+)", path)
        if m:
            d = db.q1("SELECT * FROM documents WHERE id = ?", int(m.group(1)))
            if not d:
                return self.send_json({"error": "introuvable"}, 404)
            fam = family(d["doc_type"])
            spec = FAMILIES[fam]["fields"]
            f = db.q1("SELECT id, orig_name, page_count, received_at FROM files WHERE id = ?", d["file_id"])
            hist = db.q("SELECT * FROM audit WHERE document_id = ? ORDER BY id", d["id"])
            return self.send_json({**d, "family": fam, "file": f, "history": hist,
                                   "field_spec": {k: (v.get("type") if not isinstance(v.get("type"), list) else v["type"][0]) for k, v in spec.items()},
                                   "required": FAMILIES[fam]["required"],
                                   "suppliers": [s["name"] for s in company.suppliers],
                                   "users": [r["name"] for r in db.q("SELECT name FROM users ORDER BY name")]})
        m = re.fullmatch(r"/api/page/(\d+)/(\d+)\.png", path)
        if m:
            f = db.q1("SELECT * FROM files WHERE id = ?", int(m.group(1)))
            png = page_png(f, int(m.group(2)), dpi=int(qs.get("dpi", 110)))
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(png)))
            self.send_header("Cache-Control", "private, max-age=3600")
            self.end_headers()
            return self.wfile.write(png)
        m = re.fullmatch(r"/api/pdf/(\d+)", path)
        if m:
            d = db.q1("SELECT * FROM documents WHERE id = ?", int(m.group(1)))
            p = d and d["archive_path"]
            if not p or not pathlib.Path(p).is_file():
                p = db.q1("SELECT stored_path FROM files WHERE id = ?", d["file_id"])["stored_path"]
            return self.send_file(p, "application/pdf")
        if path == "/api/investigations":
            return self.send_json(outputs.investigations(company, active_only=qs.get("all") != "1"))
        if path == "/api/register":
            data = outputs.load_register(company)
            years = sorted({y for y in (outputs.line_year(l) for l in data["lines"]) if y}, reverse=True)
            year = int(qs.get("year") or (years[0] if years else datetime.date.today().year))
            return self.send_json({"years": years, "year": year, "generated_at": data["generated_at"],
                                   "lines": [l for l in data["lines"] if outputs.line_year(l) == year]})
        if path == "/api/register/download":
            p = outputs.write_register(company, int(qs["year"]))
            return self.send_file(p, download_name=p.name)
        if path == "/api/claims":
            return self.send_json(outputs.claims(company))
        if path == "/api/claims/download":
            p = outputs.write_claims(company)
            return self.send_file(p, download_name=p.name)
        if path == "/api/runs":
            return self.send_json(db.q("SELECT * FROM runs ORDER BY id DESC LIMIT 50"))
        m = re.fullmatch(r"/api/runs/(\d+)/log", path)
        if m:
            r = db.q1("SELECT log_path FROM runs WHERE id = ?", int(m.group(1)))
            p = pathlib.Path(r["log_path"]) if r else None
            if p and p.is_file() and LOG_DIR in p.parents:
                return self.send_json({"log": p.read_text(encoding="utf-8")[-200_000:]})
            return self.send_json({"log": ""})
        if path == "/api/test":
            return self.send_json(evaluate.latest())
        if path == "/api/users":
            return self.send_json(db.q("SELECT name, role, created_at FROM users ORDER BY name"))
        return self.send_json({"error": "not found"}, 404)

    # ---- POST
    def do_POST(self):
        path, qs = self.route()
        try:
            data = self.body()
        except json.JSONDecodeError:
            return self.send_json({"error": "bad json"}, 400)
        if path == "/api/login":
            r = db.q1("SELECT * FROM users WHERE name = ?", data.get("name", ""))
            if not r or not review.check_password(data.get("password", ""), r["pw_hash"]):
                time.sleep(1)
                return self.send_json({"error": "nom ou mot de passe incorrect"}, 403)
            tok = secrets.token_urlsafe(32)
            SESSIONS[tok] = (r["name"], r["role"], time.time() + 12 * 3600)
            return self.send_json({"ok": True}, extra_headers=[("Set-Cookie", f"session={tok}; HttpOnly; SameSite=Strict; Path=/")])
        if path == "/api/setup":
            if db.q1("SELECT COUNT(*) n FROM users")["n"] or not self.local():
                return self.send_json({"error": "déjà configuré"}, 403)
            if len(data.get("password", "")) < 8 or not data.get("name"):
                return self.send_json({"error": "nom et mot de passe (8 caractères min.)"}, 400)
            review.add_user(data["name"], data["password"], "admin")
            return self.send_json({"ok": True})
        u = self.user()
        if not u:
            return self.send_json({"error": "login"}, 401)
        try:
            return self.post_api(path, data, u)
        except review.ReviewError as e:
            return self.send_json({"error": str(e)}, 400)
        except pipeline.RunBusy as e:
            return self.send_json({"error": str(e)}, 409)
        except Exception as e:  # noqa: BLE001
            log.exception("POST %s", path)
            return self.send_json({"error": str(e)}, 500)

    def post_api(self, path, data, u):
        if path == "/api/logout":
            for k, v in list(SESSIONS.items()):
                if v[0] == u["name"]:
                    SESSIONS.pop(k)
            return self.send_json({"ok": True})
        if path == "/api/run":
            return self.send_json({"started": start_run(f"tableau de bord ({u['name']})")})
        if path == "/api/test":
            return self.send_json(evaluate.run_test(data.get("company") or next(iter(companies()))))
        m = re.fullmatch(r"/api/document/(\d+)/(confirm|status|assign)", path)
        if m:
            doc_id, action = int(m.group(1)), m.group(2)
            if action == "confirm":
                return self.send_json({"status": review.confirm(doc_id, u["name"], data.get("values", {}))})
            if action == "status":
                review.set_status(doc_id, u["name"], data.get("status"), data.get("note"))
                return self.send_json({"ok": True})
            review.assign(doc_id, u["name"], data.get("to"))
            return self.send_json({"ok": True})
        m = re.fullmatch(r"/api/investigation/(\d+)", path)
        if m:
            review.update_investigation(int(m.group(1)), u["name"], data.get("status"), data.get("answer"))
            return self.send_json({"ok": True})
        if path == "/api/users":
            if u["role"] != "admin":
                return self.send_json({"error": "réservé aux administrateurs"}, 403)
            if len(data.get("password", "")) < 8:
                return self.send_json({"error": "mot de passe : 8 caractères min."}, 400)
            review.add_user(data["name"], data["password"], data.get("role", "reviewer"))
            return self.send_json({"ok": True})
        return self.send_json({"error": "not found"}, 404)


def serve():
    host, port = SETTINGS["dashboard"]["host"], SETTINGS["dashboard"]["port"]
    threading.Thread(target=scheduler, daemon=True).start()
    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"Tableau de bord : http://{'127.0.0.1' if host in ('0.0.0.0', '') else host}:{port}")
    if SETTINGS["dashboard"].get("nightly_run"):
        print(f"Run automatique chaque nuit à {SETTINGS['dashboard']['nightly_run']} (tant que ce programme tourne)")
    print("Ctrl+C pour arrêter.")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
