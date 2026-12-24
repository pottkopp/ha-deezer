#!/usr/bin/env python3
"""Deezer-ARL-Selbsttest. Beantwortet 3 Fragen:
A) Entwertet ein erneuter Login den bisherigen ARL?
B) Bleibt ein persistentes Profil eingeloggt (Modus --check nach ein paar Tagen)?
C) Gibt es eine SMS-/Login-Link-Stufe?  (URL-Verlauf im Protokoll)
Du loggst dich im sichtbaren Browserfenster SELBST -> das Passwort landet nirgends im Skript.
"""
import argparse, json, sys
from datetime import datetime, timezone
from playwright.sync_api import sync_playwright

HOME_URL = "https://www.deezer.com/en/"
LOGIN_URL = "https://account.deezer.com/en/login/"
PROFILE = "./dz-arl-profile"
REPORT = "dz-arl-selbsttest.json"

# Prüft den ARL über Deezers eigenen Autolog-Endpunkt (antwortet u.a. mit "arl_expired")
PROBE = """async () => {
  const r = await fetch('/ajax/gw-light.php?method=deezer_userAutolog&input=3&api_version=1.0&api_token=&cid=' + Date.now(),
    { method: 'POST', credentials: 'include', headers: {'content-type': 'application/json'}, body: '{}' });
  const j = await r.json();
  const e = j.error; const code = e && e.USER_AUTH_ERROR ? e.USER_AUTH_ERROR : (Array.isArray(e) && e.length ? JSON.stringify(e) : null);
  return { code: code, userId: j.results ? j.results.user_id : null };
}"""

def read_arl(ctx):
    for c in ctx.cookies("https://www.deezer.com"):
        if c["name"] == "arl":
            exp = c.get("expires")
            iso = datetime.fromtimestamp(exp, timezone.utc).isoformat() if exp and exp > 0 else "Session-Cookie (läuft mit Browser-Session ab)"
            days = round(exp - datetime.now(timezone.utc).timestamp()) // 86400 if exp and exp > 0 else None
            return {"value": c["value"], "expires_iso": iso, "days_left": days}
    return None

def probe(page):
    try:
        return page.evaluate(PROBE)
    except Exception as e:
        return {"code": f"probe_error: {e}", "userId": None}

def mask(v, show):
    return v if show else f"{v[:6]}…{v[-4:]} (len={len(v)})"

def run(headful, check_only, show):
    log = []
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(PROFILE, headless=not headful, viewport={"width": 1280, "height": 900})
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.on("framenavigated", lambda f: log.append(f.url) if f is page.main_frame else None)
        page.goto(HOME_URL, wait_until="domcontentloaded"); page.wait_for_timeout(6000)

        arl = read_arl(ctx)
        print("\n== Ist-Zustand ==")
        if not arl:
            print("Kein ARL-Cookie gefunden.")
            if check_only:
                print("ERGEBNIS B: Profil NICHT mehr eingeloggt."); return
            print("Bitte im sichtbaren Fenster bei Deezer einloggen, danach hier Enter drücken.")
            input(); page.goto(HOME_URL, wait_until="domcontentloaded"); page.wait_for_timeout(6000)
            arl = read_arl(ctx)
            if not arl:
                print("Immer noch kein ARL-Cookie -> Login fehlgeschlagen."); return
        st = probe(page)
        print(f"ARL      : {mask(arl['value'], show)}")
        print(f"gültig   : {'JA' if st['userId'] else 'NEIN'}  (Code: {st['code']})")
        print(f"läuft ab : {arl['expires_iso']}  (noch {arl['days_left']} Tage)")
        if check_only:
            print(f"\nERGEBNIS B: persistentes Profil nach erneutem Start noch gültig = {bool(st['userId'])}"); return

        a_old = arl["value"]
        print("\n== Jetzt: einmal ABMELDEN und erneut ANMELDEN im Browserfenster ==")
        print("(danach Enter hier)")
        input()
        page.goto(HOME_URL, wait_until="domcontentloaded"); page.wait_for_timeout(6000)
        arl2 = read_arl(ctx)
        if not arl2:
            print("Kein ARL nach erneutem Login -> bitte Verlauf prüfen (URLs unten).")
        else:
            rotated = arl2["value"] != a_old
            st2 = probe(page)
            print(f"neuer ARL identisch zum alten? {'JA - Token bleibt gleich' if not rotated else 'NEIN - Token wurde rotiert'}")
            if rotated:
                # alter ARL wieder einsetzen und prüfen  -> Kernfrage A
                ctx.add_cookies([{"name": "arl", "value": a_old, "domain": ".deezer.com", "path": "/", "secure": True}])
                page.goto(HOME_URL, wait_until="domcontentloaded"); page.wait_for_timeout(4000)
                st_old = probe(page)
                print(f"\n*** ERGEBNIS A: alter ARL nach Re-Login noch gültig? {'JA' if st_old['userId'] else 'NEIN (' + str(st_old['code']) + ')'} ***")
                ctx.add_cookies([{"name": "arl", "value": arl2["value"], "domain": ".deezer.com", "path": "/", "secure": True}])
            else:
                print("\n*** ERGEBNIS A: nicht rotiert -> alter ARL bleibt gültig ***")
            print(f"neuer ARL läuft ab: {arl2['expires_iso']} (noch {arl2['days_left']} Tage)")

        two = [u for u in log if any(k in u.lower() for k in ("verif", "otp", "sms", "challenge", "captcha", "second"))]
        print(f"\nERGEBNIS C: Verifizierungs-/Challenge-URLs im Verlauf: {two if two else 'keine erkannt'}")
        json.dump({"arl": mask(a_old, show), "expires": arl["expires_iso"], "days_left": arl["days_left"],
                   "url_log": log[-40:]}, open(REPORT, "w"), indent=1)
        print(f"Bericht (maskiert) -> {REPORT}")
        ctx.close()

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="nur prüfen (für Frage B, ein paar Tage später erneut starten)")
    ap.add_argument("--show-secrets", action="store_true")
    ap.add_argument("--headless", action="store_true", help="ohne Fenster (für Frage B)")
    a = ap.parse_args()
    run(headful=not a.headless, check_only=a.check, show=a.show_secrets)
