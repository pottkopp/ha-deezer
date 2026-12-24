#!/usr/bin/env python3
"""Beobachtet den ARL im Profil: rotiert er? verlängert er sich? gilt er noch?"""
import argparse, hashlib, json
from datetime import datetime, timezone
from playwright.sync_api import sync_playwright

PROFILE, LOG = "./dz-arl-profile", "./arl-watch.jsonl"
PROBE = """async () => {
  const r = await fetch('/ajax/gw-light.php?method=deezer_userAutolog&input=3&api_version=1.0&api_token=&cid=' + Date.now(),
    { method: 'POST', credentials: 'include', headers: {'content-type': 'application/json'}, body: '{}' });
  const j = await r.json();
  const e = j.error; return { code: (e && e.USER_AUTH_ERROR) || null, userId: j.results ? j.results.user_id : null };
}"""

def get_arl(ctx):
    return next((c for c in ctx.cookies("https://www.deezer.com") if c["name"] == "arl"), None)

def snap(ctx, page):
    a = get_arl(ctx)
    if a is None:
        return {"present": False}
    try:
        p = page.evaluate(PROBE)
    except Exception as exc:
        p = {"code": f"probe_error:{exc}", "userId": None}
    exp = a.get("expires", -1)
    return {"present": True,
            "hash": hashlib.sha256(str(a["value"]).encode()).hexdigest()[:12],
            "expires": datetime.fromtimestamp(exp, timezone.utc).isoformat() if exp and exp > 0 else "session",
            "days_left": round((exp - datetime.now(timezone.utc).timestamp()) / 86400) if exp and exp > 0 else None,
            "valid": bool(p["userId"]), "code": p["code"]}

ap = argparse.ArgumentParser()
ap.add_argument("--headed", action="store_true", help="mit Fenster; falls Logout noetig ist")
args = ap.parse_args()

with sync_playwright() as pw:
    ctx = pw.chromium.launch_persistent_context(PROFILE, headless=not args.headed,
                                                viewport={"width": 1280, "height": 900})
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto("https://www.deezer.com/en/", wait_until="domcontentloaded"); page.wait_for_timeout(6000)
    s1 = snap(ctx, page)
    if args.headed and not s1["valid"]:
        print("Sitzung scheint weg - bitte im Fenster neu einloggen, danach Enter:")
        input()
        page.goto("https://www.deezer.com/en/", wait_until="domcontentloaded"); page.wait_for_timeout(6000)
        s1 = snap(ctx, page)
    page.reload(wait_until="domcontentloaded"); page.wait_for_timeout(5000)
    s2 = snap(ctx, page)
    row = {"ts": datetime.now(timezone.utc).isoformat(), "beim_besuch": s1, "nach_reload": s2}
    if s1["present"] and s2["present"]:
        row["rotiert"] = s1["hash"] != s2["hash"]
        row["ablauf_veraendert"] = s1["expires"] != s2["expires"]
    print(json.dumps(row, indent=1, ensure_ascii=False))
    with open(LOG, "a") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    ctx.close()
