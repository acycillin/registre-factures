"""Settings, paths and company configuration.

Order of precedence: environment variables > .env > config/settings.yaml.
Everything the system saves lives under DATA_DIR (default: ./data).
"""
import os
import pathlib
import re
import unicodedata

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"


def _load_dotenv():
    path = ROOT / ".env"
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        value = value.split(" #")[0].strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


_load_dotenv()


def env(name, default=None):
    value = os.environ.get(name)
    return default if value in (None, "") else value


def _settings():
    s = yaml.safe_load((CONFIG_DIR / "settings.yaml").read_text(encoding="utf-8")) or {}
    llm = s.setdefault("llm", {})
    llm["backend"] = env("LLM_BACKEND", llm.get("backend", "ollama"))
    llm["endpoint"] = env("LLM_ENDPOINT", llm.get("endpoint", "http://localhost:11434"))
    llm["api_key"] = env("LLM_API_KEY", llm.get("api_key"))
    llm["timeout_seconds"] = int(env("LLM_TIMEOUT", llm.get("timeout_seconds", 600)))
    s["dpi"] = int(env("DPI", s.get("dpi", 200)))
    readers = s.setdefault("readers", {})
    a, b = readers.get("reader_a", {}), readers.get("reader_b", {})
    a["model"] = env("READER_A_MODEL", a.get("model"))
    b["ocr_model"] = env("READER_B_OCR_MODEL", b.get("ocr_model"))
    b["extract_model"] = env("READER_B_EXTRACT_MODEL", b.get("extract_model"))
    active = env("READERS", "reader_a,reader_b")
    s["active_readers"] = [r.strip() for r in active.split(",") if r.strip() in readers]
    d = s.setdefault("dashboard", {})
    d["host"] = env("DASHBOARD_HOST", d.get("host", "127.0.0.1"))
    d["port"] = int(env("DASHBOARD_PORT", d.get("port", 8765)))
    d["nightly_run"] = env("NIGHTLY_RUN", d.get("nightly_run") or "")
    return s


SETTINGS = _settings()

DATA_DIR = pathlib.Path(env("DATA_DIR", SETTINGS.get("data_dir", "data")))
if not DATA_DIR.is_absolute():
    DATA_DIR = ROOT / DATA_DIR

INTAKE_DIR = DATA_DIR / "intake"            # people drop documents here, one folder per company
COMPANIES_DIR = DATA_DIR / "companies"      # the folder tree: originals, filed documents, register
SYSTEM_DIR = DATA_DIR / "system"
DB_PATH = SYSTEM_DIR / "registre.sqlite"
WORK_DIR = SYSTEM_DIR / "work"              # page images, OCR text (cache, can be deleted)
LOG_DIR = SYSTEM_DIR / "logs"
REPORT_DIR = SYSTEM_DIR / "reports"


def ensure_dirs():
    for d in (INTAKE_DIR, COMPANIES_DIR, SYSTEM_DIR, WORK_DIR, LOG_DIR, REPORT_DIR):
        d.mkdir(parents=True, exist_ok=True)
    for c in companies().values():
        (INTAKE_DIR / c.id).mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------- text helpers

LEGAL_FORMS = r"\b(s ?a ?r ?l ?s?|sarl ?s?|s ?a|s ?e ?n ?c|gmbh|b ?v|asbl|ag|sa|nv|sas|ltd)\b"


def plain(text):
    """Lowercase, no accents, only letters/digits/spaces."""
    if text is None:
        return ""
    text = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode().lower()
    text = text.replace("'", " ").replace("’", " ")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", text)).strip()


def name_key(text):
    """Company name without legal form, for matching."""
    return re.sub(r"\s+", " ", re.sub(LEGAL_FORMS, " ", plain(re.sub(r"\(.*?\)", " ", text or "")))).strip()


def norm_number(text):
    """Document numbers compared without spaces, dashes or case."""
    return re.sub(r"[^A-Z0-9]", "", str(text or "").upper())


def safe_filename(text, limit=90):
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", str(text))
    text = re.sub(r"\s+", " ", text).strip().rstrip(".")
    return text[:limit].strip()


# ---------------------------------------------------------------- companies

class Company:
    def __init__(self, folder):
        self.dir = folder
        load = lambda name: yaml.safe_load((folder / name).read_text(encoding="utf-8")) if (folder / name).is_file() else None
        info = load("company.yaml") or {}
        self.id = info.get("id", folder.name)
        self.name = info["name"]
        self.folder = info.get("folder", self.name)
        self.vat_number = info.get("vat_number")
        self.aliases = [plain(a) for a in info.get("aliases", [])] + [name_key(self.name)]
        self.accounts = info.get("accounts", {})
        self.properties = info.get("properties", [])
        self.default_property = info.get("default_property") or (self.properties[0]["id"] if self.properties else None)
        self.group_companies = info.get("group_companies", [])
        self.suppliers = load("suppliers.yaml") or []
        self.tenants = load("tenants.yaml") or []
        self.rules = load("rules.yaml") or {}
        self.decisions = load("decisions.yaml") or []
        self.contracts = load("contracts.yaml") or []
        self.leases = load("leases.yaml") or []
        self.supplier_by_id = {s["id"]: s for s in self.suppliers}

    # -- paths
    @property
    def root(self):
        return COMPANIES_DIR / safe_filename(self.folder)

    def property(self, prop_id=None):
        prop_id = prop_id or self.default_property
        for p in self.properties:
            if p["id"] == prop_id:
                return p
        return {"id": "general", "name": "Général", "folder": "General"}

    def property_dir(self, prop_id=None):
        return self.root / safe_filename(self.property(prop_id)["folder"])

    def originals_dir(self):
        return self.root / "Originaux"

    def register_dir(self, prop_id=None):
        return self.property_dir(prop_id) / "Registre"

    def intake_dir(self):
        return INTAKE_DIR / self.id

    # -- matching against the closed lists
    def match_supplier(self, printed):
        """Returns (supplier, None) or (None, reason). Never invents a supplier."""
        if not printed:
            return None, "fournisseur non lu"
        key = name_key(printed)
        words = f" {plain(printed)} "
        exact = [s for s in self.suppliers if name_key(s["name"]) == key]
        if len(exact) == 1:
            return exact[0], None
        hits = []
        for s in self.suppliers:
            for alias in s.get("aliases", []):
                a = plain(alias)
                if a and (f" {a} " in words or key == a):
                    hits.append((len(a), s))
                    break
        if not hits:
            return None, f"fournisseur inconnu : « {printed} »"
        hits.sort(key=lambda h: -h[0])
        best = [s for n, s in hits if n == hits[0][0]]
        if len({s["id"] for s in best}) > 1:
            return None, f"fournisseur ambigu : « {printed} »"
        return best[0], None

    def match_addressee(self, printed):
        """('self' | 'group' | 'other' | 'unknown', name)"""
        if not printed:
            return "unknown", None
        words = f" {plain(printed)} "
        if any(f" {a} " in words for a in self.aliases if a):
            return "self", self.name
        for g in self.group_companies:
            if any(f" {plain(a)} " in words for a in g.get("aliases", [])):
                return "group", g["name"]
        return "other", printed

    def match_tenants(self, texts):
        """Tenants named (by name or unit) in the given texts."""
        blob = " " + " ".join(plain(t) for t in texts if t) + " "
        found = []
        for t in self.tenants:
            if any(f" {plain(m)} " in blob for m in t.get("mentions", [])):
                found.append(t["name"])
        return found


_COMPANIES = None


def companies():
    global _COMPANIES
    if _COMPANIES is None:
        _COMPANIES = {}
        for folder in sorted((CONFIG_DIR / "companies").iterdir()):
            if (folder / "company.yaml").is_file():
                c = Company(folder)
                _COMPANIES[c.id] = c
    return _COMPANIES


def reload_companies():
    global _COMPANIES
    _COMPANIES = None
    return companies()
