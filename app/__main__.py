"""Command line. Use run.bat (Windows) or run.sh (Linux):

    run setup               install the Python packages (no venv), create .env and the data folder
    run check               model server reachable, models present, configuration loaded
    run serve               start the dashboard (and the nightly run)
    run run [company]       process everything waiting in the intake folders now
    run test                compare the results with the closed 2026 register
    run regenerate          rebuild register, claims list, statements and folder tree from the database
    run adduser NAME [admin]  create or reset a dashboard account
"""
import getpass
import logging
import subprocess
import sys

from .config import DATA_DIR, ROOT, SETTINGS


def main():
    for stream in (sys.stdout, sys.stderr):      # Windows console: never crash on an accent
        try:
            stream.reconfigure(errors="replace")
        except AttributeError:
            pass
    args = sys.argv[1:]
    cmd = args[0] if args else "help"
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S")
    for noisy in ("web",):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    if cmd == "setup":
        req = ROOT / "requirements.txt"
        base = [sys.executable, "-m", "pip", "install", "-r", str(req)]
        if subprocess.run(base).returncode and subprocess.run(base + ["--user"]).returncode:
            sys.exit("pip install failed")
        env = ROOT / ".env"
        if not env.exists():
            env.write_text((ROOT / ".env.example").read_text(encoding="utf-8"), encoding="utf-8")
            print("created .env from .env.example")
        from .config import ensure_dirs
        from . import db
        ensure_dirs()
        db.conn()
        print(f"data folder: {DATA_DIR}")
        print("next: run adduser <your name> admin, then run serve")
        return

    if cmd == "check":
        from . import llm
        from .config import companies, ensure_dirs
        ensure_dirs()
        ok = True
        st = llm.server_status()
        print(f"model server {SETTINGS['llm']['backend']} at {SETTINGS['llm']['endpoint']}: {'OK' if st['ok'] else 'NOT REACHABLE ' + st.get('error', '')}")
        ok &= st["ok"]
        for name in SETTINGS["active_readers"]:
            r = SETTINGS["readers"][name]
            for key in ("model", "ocr_model", "extract_model"):
                m = r.get(key)
                if not m:
                    continue
                there = m in st["models"] or f"{m}:latest" in st["models"]
                ok &= there
                print(f"  {name} {key:13} {m:28} {'OK' if there else 'MISSING  ->  ollama pull ' + m}")
        for c in companies().values():
            print(f"company {c.id}: {len(c.suppliers)} suppliers, {len(c.tenants)} tenants, {len(c.decisions)} decisions, "
                  f"intake folder {c.intake_dir()}")
        from . import db
        n = db.q1("SELECT COUNT(*) n FROM users")["n"]
        print(f"dashboard users: {n}" + ("  ->  run adduser <name> admin" if not n else ""))
        print(f"data folder: {DATA_DIR}")
        print("ALL OK" if ok else "NOT OK")
        sys.exit(0 if ok else 1)

    if cmd == "serve":
        from .web.server import serve
        from .config import ensure_dirs
        ensure_dirs()
        serve()
        return

    if cmd == "run":
        from . import pipeline
        summary = pipeline.run(args[1:] or None)
        print(summary["report"])
        sys.exit(0 if summary["status"] == "ok" else 1)

    if cmd == "test":
        from . import evaluate
        r = evaluate.run_test()
        print(f"verdict {r['verdict']}: wrong values accepted {r['wrong_accepted']}, missing {r['missing']}, "
              f"extra {r['extra']}, share in review {r['review_share']}")
        for f in r["files"]:
            print("  ", f)
        print("details:", r["csv"])
        return

    if cmd == "regenerate":
        from . import outputs
        from .config import companies
        for c in companies().values():
            print(c.id, outputs.generate_all(c))
        return

    if cmd == "adduser":
        if len(args) < 2:
            sys.exit("usage: run adduser NAME [admin]")
        from . import review
        pw = getpass.getpass(f"password for {args[1]}: ")
        if len(pw) < 8:
            sys.exit("8 characters minimum")
        if getpass.getpass("again: ") != pw:
            sys.exit("not the same")
        review.add_user(args[1], pw, "admin" if len(args) > 2 and args[2] == "admin" else "reviewer")
        print("ok")
        return

    print(__doc__)


if __name__ == "__main__":
    main()
