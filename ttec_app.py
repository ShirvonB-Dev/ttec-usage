"""
T&TEC Usage - desktop app.

A native window (Edge WebView2 via pywebview) with a login screen and a usage
dashboard. Reuses the login, token and export code from ttec_usage.py.

Run from source:   pip install pywebview  &&  python ttec_app.py
Build the .exe:    see build_exe.ps1
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import sys
import threading
import urllib.error
from pathlib import Path

import webview

import ttec_usage as core

log = logging.getLogger("ttec.app")
APP_TITLE = "T&TEC Usage"


def resource_path(*parts: str) -> str:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return str(base.joinpath(*parts))


def _friendly(err: Exception) -> str:
    if isinstance(err, core.ApiError):
        if err.status in (400, 401, 403):
            return "T&TEC did not accept that email or password."
        return f"T&TEC returned an error (HTTP {err.status}). Try again later."
    if isinstance(err, (urllib.error.URLError, TimeoutError, ConnectionError)):
        return "Can't reach T&TEC. Check your internet connection and try again."
    return f"Something went wrong: {err}"


def _num(v, default=0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def shape_usage(label: str, data: dict) -> dict:
    """Turn the usage service response into what the dashboard draws."""
    daily_block = data.get("dailyUsage") or {}
    daily = sorted(
        (
            {"date": str(u["date"])[:10], "kwh": round(_num(u.get("energy")), 3), "estimated": bool(u.get("estimated"))}
            for u in daily_block.get("usage") or []
            if u.get("date")
        ),
        key=lambda r: r["date"],
    )
    bills = []
    for b in (data.get("billingCycleUsage") or {}).get("bills") or []:
        if not b.get("date"):
            continue
        kwh, ec, oc = _num(b.get("energy")), _num(b.get("energyCost")), _num(b.get("otherCost"))
        bills.append({
            "date": str(b["date"])[:10],
            "kwh": round(kwh, 1),
            "energy_cost": round(ec, 2),
            "other_cost": round(oc, 2),
            "total": round(ec + oc, 2),
            "days": b.get("daysOfService"),
            "price": round(ec / kwh, 4) if kwh else None,
        })
    bills.sort(key=lambda r: r["date"])
    avg = daily_block.get("dailyUsageRollingAvg")
    return {
        "label": label,
        "daily": daily,
        "daily_error": daily_block.get("message") if daily_block.get("error") else None,
        "bills": bills,
        "rolling_avg": round(_num(avg), 2) if avg is not None else None,
    }


class Api:
    """Methods callable from the page as window.pywebview.api.<name>()."""

    def __init__(self) -> None:
        self._window: webview.Window | None = None
        self.demo = False
        self._pending: tuple[str, str, bool] | None = None
        self._raw: dict[str, tuple[str, dict]] = {}  # label -> (usage id, raw data)
        self._lock = threading.Lock()

    # ---- session -----------------------------------------------------------
    def is_demo(self) -> bool:
        return self.demo

    def startup(self) -> dict:
        email, _ = core.cred_load()
        cfg = core.load_config()
        return {
            "saved_email": email or "",
            "remembered": bool(email),
            "export_dir": cfg.get("out_dir", ""),
            "auto_export": bool(cfg.get("auto_export", False)),
        }

    def login(self, email: str, password: str, remember: bool) -> dict:
        email = (email or "").strip()
        if not email or not password:
            return {"error": "Enter your email and password."}
        try:
            core.login_request(email, password)
        except core.TwoFactorRequired:
            self._pending = (email, password, remember)
            return {"need_code": True, "email": email}
        except Exception as e:  # noqa: BLE001
            return {"error": _friendly(e)}
        self._after_login(email, password, remember)
        return {"ok": True}

    def submit_code(self, code: str) -> dict:
        if not self._pending:
            return {"error": "Start again from the sign-in screen."}
        email, password, remember = self._pending
        try:
            core.login_request(email, password, (code or "").strip())
        except core.TwoFactorRequired:
            return {"error": "That code wasn't accepted. Check the latest email from T&TEC."}
        except Exception as e:  # noqa: BLE001
            return {"error": _friendly(e)}
        self._pending = None
        self._after_login(email, password, remember)
        return {"ok": True}

    def _after_login(self, email: str, password: str, remember: bool) -> None:
        if remember:
            core.cred_save(email, password)
        else:
            core.cred_delete()

    def logout(self, forget: bool) -> dict:
        core.TOKEN_FILE.unlink(missing_ok=True)
        if forget:
            core.cred_delete()
        self._raw.clear()
        return {"ok": True}

    # ---- data --------------------------------------------------------------
    def _token(self) -> str | None:
        token = core.saved_token()
        if token:
            return token
        email, password = core.cred_load()
        if email and password:
            try:
                return core.login_request(email, password)["accessToken"]
            except core.TwoFactorRequired:
                self._pending = (email, password, True)
                raise
        return None

    def load(self) -> dict:
        """Fetch accounts and usage. Returns {need_login}, {need_code}, {error} or the data."""
        with self._lock:
            try:
                token = self._token()
            except core.TwoFactorRequired:
                return {"need_code": True, "email": self._pending[0] if self._pending else ""}
            except Exception as e:  # noqa: BLE001
                return {"error": _friendly(e)}
            if not token:
                return {"need_login": True}
            try:
                try:
                    _, accounts = core.get_accounts(token)
                except core.ApiError as e:
                    if e.status != 401:
                        raise
                    core.TOKEN_FILE.unlink(missing_ok=True)
                    return {"need_login": True}
                if not accounts:
                    return {"error": "You're signed in, but none of your linked accounts has Energy Usage in the T&TEC portal."}
                result = []
                self._raw.clear()
                for usage_id, label in accounts.items():
                    raw = core.fetch_usage(usage_id)
                    self._raw[label] = (usage_id, raw)
                    result.append(shape_usage(label, raw))
            except Exception as e:  # noqa: BLE001
                log.exception("load failed")
                return {"error": _friendly(e)}

            exported = None
            cfg = core.load_config()
            if cfg.get("auto_export") and cfg.get("out_dir"):
                exported = self._export_to(cfg["out_dir"]).get("path")
            return {
                "accounts": result,
                "fetched_at": dt.datetime.now().strftime("%d %b %Y, %I:%M %p"),
                "auto_exported_to": exported,
            }

    # ---- export ------------------------------------------------------------
    def choose_folder(self) -> dict:
        if not self._window:
            return {"error": "Window not ready."}
        picked = self._window.create_file_dialog(webview.FOLDER_DIALOG)
        if not picked:
            return {"cancelled": True}
        folder = picked[0] if isinstance(picked, (list, tuple)) else picked
        try:
            path = str(core.check_out_dir(folder))
        except OSError as e:
            return {"error": f"Can't write to {folder}: {e}"}
        cfg = core.load_config()
        cfg["out_dir"] = path
        core.save_config(cfg)
        return {"path": path}

    def set_auto_export(self, enabled: bool) -> dict:
        cfg = core.load_config()
        cfg["auto_export"] = bool(enabled)
        core.save_config(cfg)
        return {"ok": True}

    def export(self) -> dict:
        cfg = core.load_config()
        folder = cfg.get("out_dir")
        if not folder:
            chosen = self.choose_folder()
            if "path" not in chosen:
                return chosen
            folder = chosen["path"]
        return self._export_to(folder)

    def _export_to(self, folder: str) -> dict:
        if not self._raw:
            return {"error": "Nothing to export yet. Refresh first."}
        try:
            out = core.check_out_dir(folder)
            stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
            for label, (usage_id, raw) in self._raw.items():
                core.export_account(usage_id, label, out, stamp, data=raw)
            return {"path": str(out)}
        except Exception as e:  # noqa: BLE001
            return {"error": f"Export failed: {e}"}

    def open_folder(self) -> dict:
        folder = core.load_config().get("out_dir")
        if folder and Path(folder).exists():
            os.startfile(folder)  # noqa: S606 - user's own folder
            return {"ok": True}
        return {"error": "No export folder set yet."}


def main() -> None:
    handlers: list[logging.Handler] = [logging.FileHandler(core.STATE_DIR / "ttec_app.log", encoding="utf-8")]
    if sys.stderr:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.DEBUG if "--debug" in sys.argv else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s", handlers=handlers)
    api = Api()
    api.demo = "--demo" in sys.argv  # sample data only, never contacts T&TEC
    window = webview.create_window(
        APP_TITLE + (" (demo)" if api.demo else ""),
        url=resource_path("ui", "index.html"),
        js_api=api,
        width=1240,
        height=860,
        min_size=(960, 640),
        background_color="#F4F5F7",
    )
    api._window = window
    webview.start(debug="--debug" in sys.argv)


if __name__ == "__main__":
    main()
