"""Deezer-Session: persistentes Chromium-Profil, ARL ablesen, Gültigkeit prüfen,
Login inkl. Akamai-Challenge-Wiederholung.

Alle Abläufe sind aus dem PoC gegen deezer.com übernommen:
  * Login liegt nicht mehr auf www.deezer.com, sondern auf account.deezer.com
    (Felder input[type=email] / input[type=password], Button "Log in").
  * Der erste Login-Versuch liefert oft HTTP 428 mit {"sec-cp-challenge":"true"} -
    das Akamai-JS löst die Proof-of-Work im Browser selbst, also: warten und erneut
    versuchen (max. 3x), nicht aufgeben.
  * Werte müssen über den NATIVEN Value-Setter gesetzt werden, sonst ignoriert das
    React-Frontend die Eingabe.
"""
import asyncio
import hashlib
import json
import logging
import os
import signal
import time
from datetime import datetime, timezone

import aiohttp

from cdp import CDP

LOG = logging.getLogger("deezer")

HOME_URL = "https://www.deezer.com/en/"
LOGIN_URL = "https://account.deezer.com/en/login/"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36"
)
GW_URL = os.environ.get("DEEZER_GW_URL", "https://www.deezer.com/ajax/gw-light.php")


def hash_arl(value: str) -> str:
    """Nicht umkehrbarer Fingerabdruck. Der ARL selbst wird nirgends abgelegt."""
    return hashlib.sha256(str(value).encode()).hexdigest()[:12]


async def probe_arl(arl: str, timeout: float = 15.0) -> dict:
    """Beliebigen ARL per HTTP gegen Deezer prüfen - ohne Browser, ohne Profil.

    Deezer antwortet auf deezer_userAutolog mit kaputtem Token:
      {"error": {"USER_AUTH_ERROR": "arl_expired"}, "results": []}
    Bei gültigem Token kommt results.user_id. Der ARL wird nur als Cookie gesendet,
    nie geloggt und nie zurückgegeben."""
    url = (f"{GW_URL}?method=deezer_userAutolog&input=3&api_version=1.0"
           f"&api_token=&cid={int(time.time() * 1000)}")
    headers = {"User-Agent": USER_AGENT, "Cookie": f"arl={arl}", "Referer": HOME_URL,
               "content-type": "application/json"}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as http:
            async with http.post(url, data=b"{}", headers=headers) as resp:
                status = resp.status
                try:
                    data = await resp.json(content_type=None)
                except (ValueError, aiohttp.ContentTypeError):
                    data = {}
    except (aiohttp.ClientError, OSError) as exc:
        return {"arl_valid": False, "arl_code": f"probe_error: {type(exc).__name__}", "http_status": None}
    if not isinstance(data, dict):
        data = {}
    error = data.get("error")
    code = None
    if isinstance(error, dict) and error:
        code = error.get("USER_AUTH_ERROR") or next(iter(error.values()), None)
    elif isinstance(error, str) and error:
        code = error
    results = data.get("results")
    user_id = results.get("user_id") if isinstance(results, dict) else None
    return {"arl_valid": bool(user_id), "arl_code": code, "http_status": status}

# Deezers eigener Autolog-Endpunkt antwortet bei kaputtem Token mit USER_AUTH_ERROR
# "arl_expired" - genau das Signal, das uns eine echten Vorwarnung ermöglicht.
# Wichtig: als IIFE ((async()=>{})()), weil CDP - anders als Playwright - einen
# nackten Arrow-Function-Ausdruck nicht ausführt (sonst kommt kein "value" zurück).
PROBE_JS = """(async () => {
  const r = await fetch('/ajax/gw-light.php?method=deezer_userAutolog&input=3&api_version=1.0&api_token=&cid=' + Date.now(),
    { method: 'POST', credentials: 'include', headers: {'content-type': 'application/json'}, body: '{}' });
  const j = await r.json();
  const e = j.error;
  return JSON.stringify({ status: r.status, code: (e && e.USER_AUTH_ERROR) || null, userId: j.results ? j.results.user_id : null });
})()"""

FILL_AND_SUBMIT_JS = """(() => {
  const set = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
  const mail = document.querySelector('input[type=email], #email');
  const pass = document.querySelector('input[type=password], #password');
  if (!mail || !pass) return 'FORM_NOT_FOUND';
  set.call(mail, %s);
  mail.dispatchEvent(new Event('input', { bubbles: true }));
  set.call(pass, %s);
  pass.dispatchEvent(new Event('input', { bubbles: true }));
  const btn = [...document.querySelectorAll('button, [type=submit]')]
    .find((b) => /log in|anmelden|einloggen/i.test(b.innerText || b.value || ''));
  if (!btn) return 'NO_BUTTON';
  btn.click();
  return 'CLICKED';
})()"""


class Session:
    """Ein Chromium-Prozess mit angeschlossener CDP-Verbindung."""

    def __init__(self, profile_dir: str, port: int = 9222):
        self.profile_dir = profile_dir
        self.port = port
        self._proc = None
        self._cdp = None

    async def __aenter__(self):
        await self._start_browser()
        ws_url = await self._page_target()
        self._cdp = CDP(ws_url)
        await self._cdp.__aenter__()
        await self._cdp.enable_default_domains()
        return self

    async def __aexit__(self, *_exc):
        if self._cdp is not None:
            await self._cdp.__aexit__()
            self._cdp = None
        await self._stop_browser()

    async def _start_browser(self):
        os.makedirs(self.profile_dir, exist_ok=True)
        # Wichtig aus dem PoC: ohne beschreibbares HOME/XDG_RUNTIME_DIR/TMPDIR bricht
        # Chromium mit "Failed to create socket directory" ab.
        env = dict(os.environ)
        env.setdefault("HOME", self.profile_dir)
        env["XDG_RUNTIME_DIR"] = os.path.join(self.profile_dir, "runtime")
        env["TMPDIR"] = os.path.join(self.profile_dir, "tmp")
        os.makedirs(env["XDG_RUNTIME_DIR"], exist_ok=True)
        os.makedirs(env["TMPDIR"], exist_ok=True)
        self._proc = await asyncio.create_subprocess_exec(
            "chromium",
            "--headless=new",
            "--no-sandbox",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-crash-reporter",
            f"--user-data-dir={self.profile_dir}",
            f"--remote-debugging-port={self.port}",
            "--window-size=1280,900",
            f"--user-agent={USER_AGENT}",
            "about:blank",
            env=env,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )

    async def _stop_browser(self):
        if self._proc is None:
            return
        try:
            self._proc.send_signal(signal.SIGTERM)
            await asyncio.wait_for(self._proc.wait(), timeout=10)
        except (ProcessLookupError, asyncio.TimeoutError):
            try:
                self._proc.kill()
            except ProcessLookupError:
                pass
        self._proc = None

    async def _page_target(self) -> str:
        url = f"http://127.0.0.1:{self.port}/json/list"
        async with aiohttp.ClientSession() as http:
            for _ in range(80):
                try:
                    async with http.get(url, timeout=aiohttp.ClientTimeout(total=3)) as resp:
                        targets = await resp.json()
                    page = next((t for t in targets if t.get("type") == "page"), None)
                    if page:
                        return page["webSocketDebuggerUrl"]
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    pass
                await asyncio.sleep(0.25)
        raise RuntimeError("Chromium-CDP-Ziel nicht gefunden")

    # --- Flows ------------------------------------------------------------------
    @property
    def cdp(self) -> CDP:
        assert self._cdp is not None, "Session nicht gestartet"
        return self._cdp

    async def visit_and_slide(self) -> dict:
        """deezer.com laden: das stellt den arl-Cookie neu aus und schiebt seinen
        Ablauf auf Besuchszeitpunkt + 180 Tage (gemessen: 2026-12-24)."""
        await self.cdp.goto(HOME_URL)
        await asyncio.sleep(7)
        arl = await self.read_arl()
        probe = await self.probe()
        return {**arl, **probe}

    async def read_arl(self) -> dict:
        cookies = await self.cdp.cookies("https://www.deezer.com/")
        arl = next((c for c in cookies if c["name"] == "arl"), None)
        if arl is None:
            return {"arl_present": False, "arl_hash": None, "expires_iso": None, "days_left": None}
        expires = arl.get("expires", -1)
        days = None
        iso = None
        if expires and expires > 0:
            iso = datetime.fromtimestamp(expires, timezone.utc).isoformat()
            days = round((expires - datetime.now(timezone.utc).timestamp()) / 86400)
        value = str(arl["value"])
        return {
            "arl_present": True,
            "arl_value": value,
            "arl_hash": hash_arl(value),
            "expires_iso": iso,
            "days_left": days,
        }

    async def probe(self) -> dict:
        """Gültigkeit serverseitig prüfen (nicht nur dem Cookie-Datum vertrauen).
        Setzt voraus, dass die Seite geladen ist (gleiche Origin für fetch)."""
        try:
            raw = await self.cdp.evaluate(PROBE_JS)
        except CDPError as exc:
            return {"arl_valid": False, "arl_code": f"probe_error: {exc}", "profile_logged_in": False}
        try:
            data = json.loads(raw or "{}")
        except json.JSONDecodeError:
            data = {"code": "probe_unparsable", "userId": None}
        return {"arl_valid": bool(data.get("userId")), "arl_code": data.get("code"),
                "profile_logged_in": bool(data.get("userId"))}

    async def login(self, email: str, password: str, max_attempts: int = 3) -> dict:
        """Login auf account.deezer.com. 428/sec-cp-challenge => warten, erneut."""
        await self.cdp.goto(LOGIN_URL)
        await asyncio.sleep(12)  # Next.js-Hydration: vorher existieren die Felder nicht
        for attempt in range(1, max_attempts + 1):
            self.cdp.clear_events()
            js = FILL_AND_SUBMIT_JS % (json.dumps(email), json.dumps(password))
            outcome = await self.cdp.evaluate(js)
            if outcome in ("FORM_NOT_FOUND", "NO_BUTTON"):
                return {"ok": False, "reason": outcome, "attempt": attempt}
            await asyncio.sleep(34 if attempt == 1 else 20)
            challenged = False
            for resp in self.cdp.responses("deezer_userAuth"):
                if resp["response"]["status"] == 428:
                    challenged = True
                elif resp["response"]["status"] == 200:
                    body = await self.cdp.body(resp["requestId"])
                    if "sec-cp-challenge" in body:
                        challenged = True
                    elif "Auth Failed" in body or "USER_NOT_FOUND" in body:
                        return {"ok": False, "reason": "credentials_rejected", "attempt": attempt}
            state = await self.read_arl()
            if state.get("arl_present"):
                probe = await self.probe()
                if probe.get("arl_valid"):
                    return {"ok": True, "attempt": attempt, **state, **probe}
            if challenged:
                LOG.info("Akamai-Challenge aktiv, Versuch %d - warte und wiederhole", attempt)
                await self.cdp.goto(LOGIN_URL)
                await asyncio.sleep(8)
                continue
            await asyncio.sleep(6)
        return {"ok": False, "reason": "no_session_after_attempts", "attempt": max_attempts}
