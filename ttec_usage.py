"""
T&TEC energy usage exporter.

Logs in to the T&TEC customer portal (portal.ttec.co.tt), finds your linked
accounts, pulls the usage data the portal's "Energy Usage" page shows
(served by ttec.screamingpower.ca), and writes it to CSV + raw JSON.

Standard library only - no pip installs needed.

First run (asks for your login and output folder; the login goes to Windows
Credential Manager, never to a file):
    python ttec_usage.py --setup

Normal run (use this in Task Scheduler):
    python ttec_usage.py

Options:
    --out PATH     output folder for this run (local path, mapped drive or
                   UNC share such as \\\\server\\share\\TTEC). With --setup or
                   --save-out it becomes the saved default.
    --save-out     save --out as the default output folder
    --setup        prompt for email/password and output folder, and save them
    --forget       remove saved credentials, cached tokens and settings
    -v             verbose logging

Output folder is chosen in this order: --out, the TTEC_OUT environment
variable, the folder saved by --setup (config.json next to this script).

Note: this uses the portal's unofficial internal API, which can change at any
time. Email/password login only (not Google/Apple/Microsoft sign-in).
"""

import argparse
import csv
import ctypes
import ctypes.wintypes as wt
import datetime as dt
import getpass
import json
import logging
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API_BASE = "https://portal-api.ttec.co.tt/api"
USAGE_URL = "https://ttec.screamingpower.ca/usage"
CRED_TARGET = "ttec_usage_portal"
if getattr(sys, "frozen", False):  # packaged .exe: keep state in the user's app data
    STATE_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "TTEC Usage"
    STATE_DIR.mkdir(parents=True, exist_ok=True)
else:
    STATE_DIR = Path(__file__).resolve().parent
TOKEN_FILE = STATE_DIR / ".ttec_token.json"
CONFIG_FILE = STATE_DIR / "config.json"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ttec-usage-export/1.0"

log = logging.getLogger("ttec")


# --------------------------------------------------------------------------
# Windows Credential Manager (generic credential) via ctypes
# --------------------------------------------------------------------------
class _CREDENTIAL(ctypes.Structure):
    _fields_ = [
        ("Flags", wt.DWORD),
        ("Type", wt.DWORD),
        ("TargetName", wt.LPWSTR),
        ("Comment", wt.LPWSTR),
        ("LastWritten", wt.FILETIME),
        ("CredentialBlobSize", wt.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_byte)),
        ("Persist", wt.DWORD),
        ("AttributeCount", wt.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wt.LPWSTR),
        ("UserName", wt.LPWSTR),
    ]


_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2


def _advapi():
    a = ctypes.WinDLL("advapi32", use_last_error=True)
    a.CredReadW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.POINTER(ctypes.POINTER(_CREDENTIAL))]
    a.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIAL), wt.DWORD]
    a.CredDeleteW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD]
    a.CredFree.argtypes = [ctypes.c_void_p]
    return a


def cred_save(username: str, password: str) -> None:
    blob = password.encode("utf-16-le")
    buf = (ctypes.c_byte * len(blob)).from_buffer_copy(blob)
    c = _CREDENTIAL()
    c.Type = _CRED_TYPE_GENERIC
    c.TargetName = CRED_TARGET
    c.UserName = username
    c.CredentialBlobSize = len(blob)
    c.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte))
    c.Persist = _CRED_PERSIST_LOCAL_MACHINE
    if not _advapi().CredWriteW(ctypes.byref(c), 0):
        raise OSError(ctypes.get_last_error(), "CredWriteW failed")


def cred_load():
    p = ctypes.POINTER(_CREDENTIAL)()
    a = _advapi()
    if not a.CredReadW(CRED_TARGET, _CRED_TYPE_GENERIC, 0, ctypes.byref(p)):
        return None, None
    try:
        c = p.contents
        pw = ctypes.string_at(c.CredentialBlob, c.CredentialBlobSize).decode("utf-16-le")
        return c.UserName, pw
    finally:
        a.CredFree(p)


def cred_delete() -> None:
    _advapi().CredDeleteW(CRED_TARGET, _CRED_TYPE_GENERIC, 0)


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------
class ApiError(Exception):
    def __init__(self, status, body):
        super().__init__(f"HTTP {status}: {str(body)[:300]}")
        self.status = status
        self.body = body


def http(method, url, *, json_body=None, form=None, token=None, timeout=45):
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    data = None
    if json_body is not None:
        data = json.dumps(json_body).encode()
        headers["Content-Type"] = "application/json"
    elif form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
        headers["Origin"] = "https://portal.ttec.co.tt"
        headers["Referer"] = "https://portal.ttec.co.tt/"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    log.debug("%s %s", method, url)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            raw = json.loads(raw)
        except ValueError:
            pass
        raise ApiError(e.code, raw) from None
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return raw


# --------------------------------------------------------------------------
# Auth
# --------------------------------------------------------------------------
def _store_token(tok: dict) -> dict:
    tok = dict(tok)
    tok["expiresAt"] = (dt.datetime.now() + dt.timedelta(seconds=int(tok.get("expiresIn", 0)) - 60)).isoformat()
    TOKEN_FILE.write_text(json.dumps(tok), encoding="utf-8")
    return tok


def _load_token():
    try:
        return json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _needs_2fa(err: ApiError) -> bool:
    return "twofactor" in json.dumps(err.body).lower().replace("_", "").replace(" ", "")


class TwoFactorRequired(Exception):
    """T&TEC wants a verification code; call login_request again with code=..."""


def login_request(email, password, code=None):
    """Log in once. Raises TwoFactorRequired if T&TEC asks for a code."""
    body = {"email": email, "password": password, "twoFactorCode": code or None}
    try:
        return _store_token(http("POST", f"{API_BASE}/identity/login", json_body=body))
    except ApiError as e:
        if _needs_2fa(e):
            raise TwoFactorRequired() from None
        raise


def login(email, password, interactive):
    try:
        return login_request(email, password)
    except TwoFactorRequired:
        if not interactive:
            raise SystemExit(
                "T&TEC asked for a two-factor code. Run 'python ttec_usage.py' once "
                "in a terminal to enter it; scheduled runs will then reuse the saved token."
            )
        log.info("T&TEC sent a verification code (check your email/phone).")
        return login_request(email, password, input("Verification code: ").strip())


def saved_token():
    """Access token from the cache (refreshing if needed), or None. Never prompts."""
    tok = _load_token()
    if tok and tok.get("expiresAt") and dt.datetime.fromisoformat(tok["expiresAt"]) > dt.datetime.now():
        return tok["accessToken"]
    if tok and tok.get("refreshToken"):
        try:
            log.debug("Refreshing access token")
            return _store_token(
                http("POST", f"{API_BASE}/identity/refresh", json_body={"refreshToken": tok["refreshToken"]})
            )["accessToken"]
        except ApiError as e:
            log.info("Token refresh failed (%s).", e.status)
    return None


def get_access_token(interactive: bool) -> str:
    token = saved_token()
    if token:
        return token

    email, password = cred_load()
    if not email:
        email = os.environ.get("TTEC_EMAIL")
        password = os.environ.get("TTEC_PASSWORD")
    if not email or not password:
        if not interactive:
            raise SystemExit("No saved credentials. Run: python ttec_usage.py --setup")
        email = input("T&TEC email: ").strip()
        password = getpass.getpass("T&TEC password: ")
    return login(email, password, interactive)["accessToken"]


# --------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------
def find_usage_accounts(obj, found=None):
    """Walk the /accounts response and collect accounts that have a screamingPowerId."""
    if found is None:
        found = {}
    if isinstance(obj, dict):
        vd = obj.get("verifiedData") if isinstance(obj.get("verifiedData"), dict) else None
        sp = (vd or {}).get("screamingPowerId") or obj.get("screamingPowerId")
        if sp and sp not in found:
            label = (
                obj.get("accountNumber")
                or (vd or {}).get("accountNumber")
                or obj.get("nickname")
                or obj.get("linkedAccountId")
                or sp
            )
            found[sp] = str(label)
        for v in obj.values():
            find_usage_accounts(v, found)
    elif isinstance(obj, list):
        for v in obj:
            find_usage_accounts(v, found)
    return found


def get_accounts(token):
    accounts = http("GET", f"{API_BASE}/accounts", token=token)
    found = find_usage_accounts(accounts)
    if not found:
        # Fall back to per-account detail calls
        ids = set()

        def collect(o):
            if isinstance(o, dict):
                if o.get("linkedAccountId"):
                    ids.add(o["linkedAccountId"])
                for v in o.values():
                    collect(v)
            elif isinstance(o, list):
                for v in o:
                    collect(v)

        collect(accounts)
        for i in ids:
            find_usage_accounts(http("GET", f"{API_BASE}/accounts/{i}", token=token), found)
    return accounts, found


def safe(name: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in name)


def iso_date(value) -> str:
    """Normalise a date key to YYYY-MM-DD, also accepting what Excel writes back (10/19/2026, 19/10/2026)."""
    s = str(value).strip()
    try:
        return dt.date.fromisoformat(s[:10]).isoformat()
    except ValueError:
        pass
    for fmt in ("%m/%d/%Y", "%d/%m/%Y", "%m/%d/%y", "%d-%b-%y", "%d-%b-%Y"):
        try:
            return dt.datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return s


def merge_csv(path: Path, rows: list, key: str, fields: list) -> int:
    norm = iso_date if key in ("date", "bill_date") else str
    existing = {}
    if path.exists():
        # utf-8-sig: Excel may add a byte-order mark when it re-saves the file
        with path.open(newline="", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                if r.get(key):
                    k = norm(r[key])
                    r[key] = k
                    existing[k] = r
    before = len(existing)
    for r in rows:
        k = norm(r[key])
        existing[k] = {**{f: r.get(f, "") for f in fields}, key: k}
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for k in sorted(existing):
            w.writerow(existing[k])
    os.replace(tmp, path)
    return len(existing) - before


def fetch_usage(sp_id) -> dict:
    data = http("POST", USAGE_URL, form={"accountNumber": sp_id})
    if not isinstance(data, dict):
        raise RuntimeError(f"Unexpected usage response: {str(data)[:200]}")
    if data.get("error"):
        raise RuntimeError(f"Usage service error: {data.get('message')}")
    return data


def export_account(sp_id, label, out: Path, stamp: str, data: dict | None = None):
    if data is None:
        data = fetch_usage(sp_id)

    acct_dir = out / safe(label)
    (acct_dir / "raw").mkdir(parents=True, exist_ok=True)
    (acct_dir / "raw" / f"usage_{stamp}.json").write_text(json.dumps(data, indent=2), encoding="utf-8")

    daily = (data.get("dailyUsage") or {})
    if daily.get("error"):
        log.warning("[%s] daily usage unavailable: %s", label, daily.get("message"))
    daily_rows = [
        {
            "date": (u.get("date") or "")[:10],
            "date_human": u.get("dateHuman", ""),
            "kwh": u.get("energy", ""),
            "estimated": u.get("estimated", ""),
        }
        for u in daily.get("usage") or []
        if u.get("date")
    ]
    new_days = merge_csv(acct_dir / "daily_usage.csv", daily_rows, "date",
                         ["date", "date_human", "kwh", "estimated"])

    bills = (data.get("billingCycleUsage") or {}).get("bills") or []
    bill_rows = []
    for b in bills:
        if not b.get("date"):
            continue
        ec, oc = b.get("energyCost") or 0, b.get("otherCost") or 0
        bill_rows.append({
            "bill_date": b["date"][:10],
            "date_human": b.get("dateHuman", ""),
            "kwh": b.get("energy", ""),
            "energy_cost": ec,
            "other_cost": oc,
            "total_cost": round(float(ec) + float(oc), 2),
            "days_of_service": b.get("daysOfService", ""),
        })
    new_bills = merge_csv(acct_dir / "billing_cycles.csv", bill_rows, "bill_date",
                          ["bill_date", "date_human", "kwh", "energy_cost", "other_cost",
                           "total_cost", "days_of_service"])

    log.info("[%s] %d daily rows (%d new), %d bills (%d new), rolling avg %s kWh/day -> %s",
             label, len(daily_rows), new_days, len(bill_rows), new_bills,
             daily.get("dailyUsageRollingAvg", "?"), acct_dir)


def load_config() -> dict:
    try:
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_config(cfg: dict) -> None:
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def check_out_dir(path: str) -> Path:
    """Create the folder if needed and confirm we can write to it."""
    p = Path(os.path.expandvars(os.path.expanduser(path.strip().strip('"'))))
    p.mkdir(parents=True, exist_ok=True)
    probe = p / ".ttec_write_test"
    probe.write_text("ok", encoding="utf-8")
    probe.unlink()
    return p


def ask_out_dir(current: str = "") -> str:
    while True:
        prompt = "Output folder (local path, mapped drive or \\\\server\\share\\folder)"
        prompt += f" [{current}]: " if current else ": "
        value = input(prompt).strip().strip('"') or current
        if not value:
            print("Please enter a folder.")
            continue
        try:
            return str(check_out_dir(value))
        except OSError as e:
            print(f"Can't write to {value}: {e}. Try another folder.")


def resolve_out_dir(args, interactive: bool) -> Path:
    cfg = load_config()
    chosen = args.out or os.environ.get("TTEC_OUT") or cfg.get("out_dir")
    if not chosen:
        if not interactive:
            raise SystemExit("No output folder set. Run: python ttec_usage.py --setup  (or pass --out PATH)")
        chosen = ask_out_dir()
        cfg["out_dir"] = chosen
        save_config(cfg)
        log.info("Saved output folder: %s", chosen)
    elif args.out and args.save_out:
        cfg["out_dir"] = str(check_out_dir(args.out))
        save_config(cfg)
        log.info("Saved output folder: %s", cfg["out_dir"])
    try:
        return check_out_dir(chosen)
    except OSError as e:
        raise SystemExit(f"Can't write to output folder {chosen}: {e}")


def main():
    ap = argparse.ArgumentParser(description="Export T&TEC energy usage to CSV.")
    ap.add_argument("--out", help="output folder for this run")
    ap.add_argument("--save-out", action="store_true", help="save --out as the default folder")
    ap.add_argument("--setup", action="store_true")
    ap.add_argument("--forget", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    interactive = sys.stdin.isatty()

    if args.forget:
        cred_delete()
        TOKEN_FILE.unlink(missing_ok=True)
        CONFIG_FILE.unlink(missing_ok=True)
        log.info("Saved credentials, token and settings removed.")
        return
    if args.setup:
        email = input("T&TEC email: ").strip()
        password = getpass.getpass("T&TEC password: ")
        login(email, password, interactive=True)  # verify before saving
        cred_save(email, password)
        log.info("Login OK. Credentials saved to Windows Credential Manager (%s).", CRED_TARGET)
        cfg = load_config()
        cfg["out_dir"] = str(check_out_dir(args.out)) if args.out else ask_out_dir(cfg.get("out_dir", ""))
        save_config(cfg)
        log.info("Output folder saved: %s", cfg["out_dir"])

    out = resolve_out_dir(args, interactive)
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")

    token = get_access_token(interactive)
    try:
        accounts_raw, accounts = get_accounts(token)
    except ApiError as e:
        if e.status != 401:
            raise
        TOKEN_FILE.unlink(missing_ok=True)
        token = get_access_token(interactive)
        accounts_raw, accounts = get_accounts(token)

    (out / "accounts_latest.json").write_text(json.dumps(accounts_raw, indent=2), encoding="utf-8")
    if not accounts:
        raise SystemExit(
            "Logged in, but no linked account has energy usage enabled (no screamingPowerId). "
            f"See {out / 'accounts_latest.json'}."
        )

    failures = 0
    for sp_id, label in accounts.items():
        try:
            export_account(sp_id, label, out, stamp)
        except Exception as e:  # keep going for other accounts
            failures += 1
            log.error("[%s] export failed: %s", label, e)
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
