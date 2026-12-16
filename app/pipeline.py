"""The run: intake, sort, read, check, link, apply rules, file the PDFs, regenerate the outputs, report.

Runs every night while the dashboard runs, or by hand ("run.bat run" / the dashboard's button).
Only one run at a time. Every run writes a log and a short report.
"""
import datetime
import logging
import os
import traceback

from . import checks, db, intake, llm, outputs, read, report, sort
from .config import LOG_DIR, SYSTEM_DIR, companies, ensure_dirs

log = logging.getLogger("run")
LOCK = SYSTEM_DIR / "run.lock"


class RunBusy(RuntimeError):
    pass


def _lock():
    if LOCK.exists():
        age = datetime.datetime.now().timestamp() - LOCK.stat().st_mtime
        if age < 6 * 3600:
            raise RunBusy(f"a run is already going on (since {int(age // 60)} min)")
    LOCK.write_text(str(os.getpid()))


def process_document(company, doc):
    result = read.read_document(company, doc)
    issues = (doc["issues"] or []) + result["issues"]
    status, supplier_id = checks.check_document(company, doc, result["fields"], issues)
    db.update("documents", doc["id"], fields=result["fields"], readings=result["readings"], field_pages=result["field_pages"],
              issues=issues, status=status, supplier_id=supplier_id, updated_at=db.now())
    return status


def run(company_ids=None, trigger="manuel"):
    ensure_dirs()
    _lock()
    started = datetime.datetime.now()
    log_path = LOG_DIR / f"run_{started:%Y-%m-%d_%H%M%S}.log"
    handler = logging.FileHandler(log_path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.getLogger().addHandler(handler)
    run_id = db.ex("INSERT INTO runs(started_at, status, log_path) VALUES (?,?,?)", started.isoformat(timespec="seconds"), "running", str(log_path))
    summary = {"trigger": trigger, "companies": {}, "failures": []}
    status = "ok"
    try:
        for c in companies().values():
            if company_ids and c.id not in company_ids:
                continue
            s = summary["companies"][c.id] = {"files_in": 0, "pages": 0, "documents": 0, "accepted": 0, "to_review": 0,
                                              "out_of_scope": 0, "errors": 0}
            for f in intake.take_in(c):
                s["files_in"] += 1
                s["pages"] += f["page_count"] or 0
            for f in db.q("SELECT * FROM files WHERE company = ? AND status = 'new' AND kind = 'pdf'", c.id):
                try:
                    s["documents"] += len(sort.sort_file(c, f))
                except llm.ModelError:
                    raise
                except Exception as e:  # noqa: BLE001 - one bad file must not stop the run
                    log.exception("file #%s failed", f["id"])
                    db.update("files", f["id"], status="error", error=str(e))
                    summary["failures"].append(f"fichier {f['orig_name']} : {e}")
            for doc in db.q("SELECT * FROM documents WHERE company = ? AND status = 'sorted' ORDER BY id", c.id):
                try:
                    st = process_document(c, doc)
                except llm.ModelError:
                    raise
                except Exception as e:  # noqa: BLE001
                    log.exception("document #%s failed", doc["id"])
                    db.update("documents", doc["id"], status="error", note=str(e), updated_at=db.now())
                    summary["failures"].append(f"document #{doc['id']} : {e}")
                    s["errors"] += 1
                    continue
                s["accepted" if st == "ok" else "to_review" if st == "review" else "out_of_scope"] += 1
                log.info("document #%s (%s, pages %s): %s", doc["id"], doc["doc_type"], doc["main_pages"], st)
            out = outputs.generate_all(c)
            s["filed"] = out["filed"]
            s["waiting_review"] = db.q1("SELECT COUNT(*) n FROM documents WHERE company = ? AND status = 'review'", c.id)["n"]
            s["new_points"] = db.q1("SELECT COUNT(*) n FROM investigations WHERE company = ? AND created_at >= ?",
                                    c.id, started.isoformat(timespec="seconds"))["n"]
            s["new_claims"] = len([r for r in outputs.claims(c) if r["created_at"] >= started.isoformat(timespec="seconds")])
    except llm.ModelError as e:
        status = "failed"
        summary["failures"].append(f"serveur de modèles : {e}")
        log.error("model server: %s", e)
    except Exception as e:  # noqa: BLE001
        status = "failed"
        summary["failures"].append(f"{type(e).__name__}: {e}")
        log.error(traceback.format_exc())
    finally:
        if summary["failures"] and status == "ok":
            status = "failed"
        db.update("runs", run_id, finished_at=db.now(), status=status, summary=summary)
        logging.getLogger().removeHandler(handler)
        handler.close()
        LOCK.unlink(missing_ok=True)
    summary["status"] = status
    summary["run_id"] = run_id
    summary["report"] = report.daily_report(summary, started)
    return summary
