"""The morning message: one short report after every run, also when nothing came in.
Silence never means success. Written to data/system/reports/, and e-mailed when SMTP is set in .env."""
import datetime
import logging
import smtplib
from email.message import EmailMessage

from .config import REPORT_DIR, companies, env

log = logging.getLogger("report")


def daily_report(summary, started):
    ok = summary.get("status") == "ok"
    lines = [f"Registre factures — run du {started:%d/%m/%Y %H:%M} ({summary.get('trigger')}) : {'OK' if ok else 'ÉCHEC'}", ""]
    for cid, s in summary.get("companies", {}).items():
        name = companies()[cid].name if cid in companies() else cid
        lines += [name,
                  f"  documents reçus : {s.get('files_in', 0)} fichier(s), {s.get('pages', 0)} page(s), {s.get('documents', 0)} document(s)",
                  f"  lignes acceptées : {s.get('accepted', 0)}   hors périmètre : {s.get('out_of_scope', 0)}",
                  f"  en attente de révision : {s.get('waiting_review', 0)} (dont {s.get('to_review', 0)} nouveaux)",
                  f"  nouveaux points à investiguer : {s.get('new_points', 0)}   nouvelles réclamations : {s.get('new_claims', 0)}",
                  ""]
    if summary.get("failures"):
        lines += ["Échecs :"] + [f"  - {f}" for f in summary["failures"]] + [""]
    if not summary.get("companies"):
        lines.append("Aucune société traitée.")
    text = "\n".join(lines)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (REPORT_DIR / f"{started:%Y-%m-%d_%H%M}.txt").write_text(text, encoding="utf-8")
    send(f"Registre factures {started:%d/%m} : {'OK' if ok else 'ÉCHEC'}", text, failed=not ok)
    return text


def send(subject, text, failed=False):
    host, to = env("SMTP_HOST"), env("MAIL_TO")
    if not host or not to:
        return False
    recipients = [a.strip() for a in to.split(",") if a.strip()]
    if failed and env("MAIL_TO_ON_FAILURE"):
        recipients += [a.strip() for a in env("MAIL_TO_ON_FAILURE").split(",") if a.strip()]
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, env("MAIL_FROM", env("SMTP_USER", "registre@localhost")), ", ".join(recipients)
    msg.set_content(text)
    try:
        port = int(env("SMTP_PORT", "587"))
        with (smtplib.SMTP_SSL(host, port, timeout=30) if port == 465 else smtplib.SMTP(host, port, timeout=30)) as s:
            if port != 465:
                s.starttls()
            if env("SMTP_USER"):
                s.login(env("SMTP_USER"), env("SMTP_PASSWORD", ""))
            s.send_message(msg)
        return True
    except Exception as e:  # noqa: BLE001 - a mail problem must not fail the run
        log.error("mail not sent: %s", e)
        return False
