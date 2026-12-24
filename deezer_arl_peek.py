#!/usr/bin/env python3
"""Nur lesen: Was liegt im Profil? Kein Klick, kein Login."""
from playwright.sync_api import sync_playwright

PROBE = """async () => {
  const r = await fetch('/ajax/gw-light.php?method=deezer_userAutolog&input=3&api_version=1.0&api_token=&cid=' + Date.now(),
    { method: 'POST', credentials: 'include', headers: {'content-type': 'application/json'}, body: '{}' });
  const j = await r.json();
  const e = j.error; return { code: (e && e.USER_AUTH_ERROR) || null, userId: j.results ? j.results.user_id : null };
}"""

with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context("./dz-arl-profile", headless=True,
                                               viewport={"width": 1280, "height": 900})
    print("Cookies VOR Seitenaufruf:", [(c["name"], len(str(c["value"])), c.get("httpOnly"), c.get("sameSite"))
                                        for c in ctx.cookies("https://www.deezer.com")])
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto("https://www.deezer.com/en/", wait_until="domcontentloaded")
    page.wait_for_timeout(7000)
    print("Autolog-Antwort:", page.evaluate(PROBE))
    print("Cookies DANACH      :", [(c["name"], len(str(c["value"])), c.get("httpOnly"), c.get("sameSite"))
                                    for c in ctx.cookies("https://www.deezer.com")])
    ctx.close()
