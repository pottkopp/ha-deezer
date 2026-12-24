"""HTTP-API, Ingress-UI und Scheduler für den Deezer-ARL-Helper.

Zustände werden ausschließlich in /data/state.json abgelegt; die Begleit-Integration
pollt GET /api/state und baut daraus die HA-Entitäten.
"""
import asyncio
import json
import logging
import os
import secrets
import time
from pathlib import Path

from aiohttp import web

import bootstrap
import masset
import store
from deezer import Session, hash_arl, probe_arl

LOG = logging.getLogger("helper")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

PORT = int(os.environ.get("DEEZER_ARL_PORT", "8099"))
OPTIONS_FILE = Path("/data/options.json")
TOKEN_FILE = store.DATA + "/api_token"
DEFAULT_MA_URL = "http://localhost:8095"   # wie in config.yaml als Option-Default


def options() -> dict:
    try:
        return json.loads(OPTIONS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def api_token() -> str:
    """Eigenes Token für die Begleit-Integration (steht im Add-on-Log und in der UI)."""
    path = Path(TOKEN_FILE)
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    token = secrets.token_urlsafe(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(token, encoding="utf-8")
    os.chmod(path, 0o600)
    LOG.info("API-Token für die Begleit-Integration: %s", token)
    return token


# --- Kernabläufe ---------------------------------------------------------------
async def check(push: bool = False) -> dict:
    """Browserprofil besuchen -> ARL slide/ablesen -> optional in MA schreiben."""
    opts = options()
    result = {"started_at": store._now()}
    try:
        async with Session(store.PROFILE_DIR) as ses:
            slid = await ses.visit_and_slide()
            state = {
                "arl_present": slid["arl_present"],
                "arl_hash": slid["arl_hash"],
                "expires_iso": slid["expires_iso"],
                "days_left": slid["days_left"],
                "arl_valid": slid["arl_valid"],
                "arl_code": slid["arl_code"],
                "profile_logged_in": slid["profile_logged_in"],
                "last_check": store._now(),
                "last_error": None,
            }
            if push and slid.get("arl_value"):
                state["arl_value_cached"] = True
                result["push"] = await push_to_ma(slid["arl_value"], slid["arl_hash"])
            state = store.write_state(**state)
            result["state"] = store.derive_flags(state, int(opts.get("warn_days", 21)))
            return result
    except Exception as exc:  # noqa: BLE001
        LOG.exception("check fehlgeschlagen")
        state = store.write_state(last_check=store._now(), last_error=f"check: {exc}")
        result["error"] = str(exc)
        result["state"] = store.derive_flags(state, int(opts.get("warn_days", 21)))
        return result


async def push_to_ma(arl: str, arl_hash: str) -> dict:
    opts = options()
    token = store.read_secrets().get("ma_token")
    if not token:
        return {"ok": False, "reason": "ma_token fehlt (UI ausfüllen)"}
    try:
        async with masset.MAClient(str(opts.get("ma_url") or DEFAULT_MA_URL), token) as ma:
            matches = await ma.find_deezer_instances(opts.get("deezer_instance") or None)
            if not matches:
                store.write_state(ma_status="not_found")
                return {"ok": False, "reason": "keine Deezer-Instanz in MA gefunden"}
            if len(matches) > 1:
                return {"ok": False, "reason": f"{len(matches)} Deezer-Instanzen, deezer_instance setzen",
                        "instances": [m.get("instance_id") for m in matches]}
            instance_id = matches[0].get("instance_id")
            outcome = await ma.push_arl(instance_id, arl)
            store.write_state(
                last_push=store._now(),
                last_pushed_hash=arl_hash,
                ma_status=outcome.get("status"),
                ma_instance=instance_id,
                ma_push_weg=outcome.get("weg"),
                ma_push_schritte=outcome.get("flow_schritte"),
                ma_last_error_key=(outcome.get("last_error") or {}).get("translation_key")
                if isinstance(outcome.get("last_error"), dict) else outcome.get("last_error"),
                last_error=None if outcome.get("status") == "loaded" else str(outcome.get("last_error")),
            )
            return {"ok": outcome.get("status") == "loaded", "instance_id": instance_id, **outcome}
    except Exception as exc:  # noqa: BLE001
        LOG.exception("MA-Push fehlgeschlagen")
        store.write_state(ma_status="error", last_error=f"push: {exc}")
        return {"ok": False, "reason": str(exc)}


async def ma_test() -> dict:
    """Verbindung zu Music Assistant durchspielen, ohne etwas zu aendern."""
    opts = options()
    token = store.read_secrets().get("ma_token")
    url = str(opts.get("ma_url") or DEFAULT_MA_URL)
    if not token:
        return {"ok": False, "reason": "ma_token fehlt (UI ausfüllen)", "ma_url": url}
    try:
        async with masset.MAClient(url, token) as ma:
            matches = await ma.find_deezer_instances(opts.get("deezer_instance") or None)
            found = [{"instance_id": m.get("instance_id"),
                      "status": m.get("status"), "last_error": m.get("last_error")} for m in matches]
            store.write_state(ma_test_at=store._now(), ma_test_ok=True, last_error=None)
            if not matches:
                # nicht gefunden ist kein Verbindungsfehler - Status getrennt markieren
                store.write_state(ma_status="not_found", ma_instance=None)
                return {"ok": False, "ma_url": url, "transport": ma.mode,
                        "reason": "MA erreichbar, aber keine Deezer-Instanz gefunden",
                        "provider": [m.get("domain") for m in await ma.providers()][:20]}
            first = matches[0]
            store.write_state(ma_instance=first.get("instance_id"),
                              ma_status=first.get("status"))
            return {"ok": True, "ma_url": url, "transport": ma.mode, "instances": found}
    except Exception as exc:  # noqa: BLE001
        LOG.exception("MA-Test fehlgeschlagen")
        store.write_state(ma_status="error", ma_test_ok=False, last_error=f"ma_test: {exc}")
        return {"ok": False, "ma_url": url, "reason": str(exc)}


def _flatten_error(err):
    """MA meldet ProviderError als Objekt (translation_key/reason). Zu zwei Spalten geebnet."""
    if isinstance(err, dict):
        return (err.get("translation_key") or err.get("code") or err.get("message"),
                err.get("reason") or err.get("message"))
    return (str(err) if err else None, None)


async def ma_arl_check(deep: bool = False) -> dict:
    """Deezer-Quelle in MA prüfen: Status und gemeldeter Fehler.

    deep=True lädt die Quelle in MA neu - dabei weist Deezer den dort gespeicherten
    ARL neu nach, ohne dass der Wert selbst jemals bei uns landet."

    MA hält den Deezer-ARL in setup_data und liefert ihn über die API nicht zurück
    (config/providers/get_value sucht in den values). Dann entfällt die eigene
    Deezer-Probe - die Quelle ist aber trotzdem beurteilbar, weil MA seinen
    Setup-Fehler in last_error ablegt (translation_key arl_rejected)."""
    opts = options()
    token = store.read_secrets().get("ma_token")
    url = str(opts.get("ma_url") or DEFAULT_MA_URL)
    if not token:
        return {"ok": False, "reason": "ma_token fehlt (UI ausfüllen)", "ma_url": url}
    try:
        async with masset.MAClient(url, token) as ma:
            matches = await ma.find_deezer_instances(opts.get("deezer_instance") or None)
            if not matches:
                store.write_state(ma_status="not_found")
                return {"ok": False, "ma_url": url, "reason": "keine Deezer-Instanz in MA gefunden"}
            if len(matches) > 1:
                return {"ok": False, "ma_url": url,
                        "reason": f"{len(matches)} Deezer-Instanzen, deezer_instance setzen",
                        "instances": [m.get("instance_id") for m in matches]}
            entry = matches[0]
            instance_id = entry.get("instance_id")
            dauer = None
            if deep:
                # Neu laden, dann warten bis MA seinen Ladezustand gemeldet hat
                started = time.monotonic()
                await ma.reload_provider(instance_id)
                for _ in range(20):
                    await asyncio.sleep(1)
                    fresh = await ma.provider_entry(instance_id)
                    if fresh and fresh.get("status") in ("loaded", "unloaded", "invalid", "not_loaded"):
                        entry = fresh
                        break
                dauer = round(time.monotonic() - started, 1)
            status = entry.get("status")
            err_key, err_reason = _flatten_error(entry.get("last_error"))
            probe = None
            lookup = await ma.get_arl_value(instance_id)
            value, why = lookup["value"], lookup["why"]
            if not lookup["readable"]:
                why = f"ARL in MA nicht auslesbar: {why}"
            if value:
                probe = await probe_arl(value)
            store.write_state(
                ma_instance=instance_id, ma_status=status, ma_check_deep=bool(deep),
                ma_last_error_key=err_key, ma_last_error_reason=err_reason,
                ma_arl_readable=bool(value), ma_arl_note=why,
                ma_arl_hash=(hash_arl(value) if value else None),
                ma_arl_valid=(probe or {}).get("arl_valid"),
                ma_arl_code=(probe or {}).get("arl_code") or err_key,
                ma_arl_checked_at=store._now(),
                last_error=None,
            )
            return {"ok": status == "loaded" and not err_key,
                    "instance_id": instance_id, "status": status,
                    "tiefgeprueft": bool(deep), "ladezeit_s": dauer,
                    "letzter_fehler": err_key, "fehlergrund": err_reason,
                    "arl_aus_api_lesbar": bool(value), "hinweis": why,
                    "arl_pruefung": ({"gueltig_bei_deezer": probe["arl_valid"],
                                      "code": probe.get("arl_code"),
                                      "http_status": probe.get("http_status")} if probe else None)}
    except Exception as exc:  # noqa: BLE001
        LOG.exception("MA-Quellenprüfung fehlgeschlagen")
        store.write_state(ma_status="error", last_error=f"ma_arl_check: {exc}")
        return {"ok": False, "ma_url": url, "reason": str(exc)}


async def renew(email: str | None = None, password: str | None = None, persist: bool = False) -> dict:
    """Login (nur nötig, wenn das Profil raus ist) und anschl. Push nach MA."""
    secrets_store = store.read_secrets()
    email = email or secrets_store.get("deezer_email")
    password = password or secrets_store.get("deezer_password")
    if persist and email and password:
        store.write_secrets(deezer_email=email, deezer_password=password)
    elif persist:
        store.write_secrets(deezer_email=None, deezer_password=None)
    if not (email and password):
        outcome = await check(push=True)
        outcome["reason"] = "keine Zugangsdaten: Profil muss eingeloggt sein (UI-Login)"
        return outcome
    try:
        async with Session(store.PROFILE_DIR) as ses:
            res = await ses.login(str(email), str(password))
            if not res.get("ok"):
                store.write_state(last_error=f"login: {res.get('reason')}", profile_logged_in=False)
                return {"ok": False, **res}
            store.write_state(
                last_renew=store._now(),
                arl_present=True,
                arl_hash=res["arl_hash"],
                expires_iso=res["expires_iso"],
                days_left=res["days_left"],
                arl_valid=res["arl_valid"],
                profile_logged_in=True,
                rotation_seen=True,
                last_error=None,
            )
            push = await push_to_ma(res["arl_value"], res["arl_hash"])
            return {"ok": True, "login": res, "push": push}
    except Exception as exc:  # noqa: BLE001
        LOG.exception("renew fehlgeschlagen")
        store.write_state(last_error=f"renew: {exc}")
        return {"ok": False, "reason": str(exc)}


async def scheduler():
    while True:
        opts = options()
        interval = max(1, int(opts.get("check_interval_days", 5))) * 86400
        state = store.read_state()
        flags = store.derive_flags(state, int(opts.get("warn_days", 21)))
        try:
            needs_work = (
                not flags["arl_ok"]
                or flags["push_pending"]
                or (state.get("days_left") is not None and state["days_left"] <= int(opts.get("warn_days", 21)))
            )
            await check(push=bool(needs_work))
        except Exception:  # noqa: BLE001
            LOG.exception("Scheduler-Lauf fehlgeschlagen")
        await asyncio.sleep(interval)


# --- HTTP -----------------------------------------------------------------------
def _authorized(request: web.Request) -> bool:
    """Zugriff erlaubt für die Begleit-Integration (Bearer) und für HA-Ingress.

    HA Core setzt beim Ingress-Proxy 'X-Hass-Source: core.ingress' und
    'X-Ingress-Path' (homeassistant/components/hassio/const.py). Ein Header namens
    'X-Ingress-UserId' existiert nicht - die frühere Prüfung lieferte deshalb 401.

    Ein fremder Browser kann diesen Header nicht mitschicken: ein POST mit eigenen
    Headers löst einen CORS-Preflight aus, den dieser Server nicht bedient. Von der
    Maschine selbst aus ist er natürlich setzbar - das LAN abzuschirmen bleibt
    Sache des Betreibers."""
    if request.headers.get("X-Hass-Source", "").lower() == "core.ingress":
        return True
    if request.headers.get("X-Ingress-Path"):
        return True
    supplied = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    return bool(supplied) and secrets.compare_digest(supplied, api_token())


async def api_state(request: web.Request):
    if not _authorized(request):
        return web.json_response({"error": "unauthorized"}, status=401)
    return web.json_response(state_payload())


async def api_check(request: web.Request):
    if not _authorized(request):
        return web.json_response({"error": "unauthorized"}, status=401)
    return web.json_response(await check(push=True))


async def api_renew(request: web.Request):
    if not _authorized(request):
        return web.json_response({"error": "unauthorized"}, status=401)
    data = await request.json() if request.can_read_body else {}
    return web.json_response(
        await renew(
            email=data.get("email") or None,
            password=data.get("password") or None,
            persist=bool(data.get("persist")),
        )
    )


async def api_ma_token(request: web.Request):
    """MA-Token setzen (Passwort des Nutzers, nicht das API-Token dieses Add-ons)."""
    if not _authorized(request):
        return web.json_response({"error": "unauthorized"}, status=401)
    data = await request.json()
    store.write_secrets(ma_token=data.get("ma_token") or None)
    return web.json_response({"ok": True})


async def api_ma_test(request: web.Request):
    if not _authorized(request):
        return web.json_response({"error": "unauthorized"}, status=401)
    return web.json_response(await ma_test())


async def api_ma_arl_check(request: web.Request):
    if not _authorized(request):
        return web.json_response({"error": "unauthorized"}, status=401)
    return web.json_response(await ma_arl_check())


async def api_ma_deep_check(request: web.Request):
    """Wie ma_arl_check, aber mit Reload der Quelle - Deezer weist den MA-ARL dabei neu nach."""
    if not _authorized(request):
        return web.json_response({"error": "unauthorized"}, status=401)
    return web.json_response(await ma_arl_check(deep=True))


async def api_restart_ack(request: web.Request):
    """Die Integration meldet ihre geladene Version. Nur wenn sie zur Version im Image
    passt, war der Neustart wirklich - sonst wuerde ein wartendes Flag zu frueh loeschen."""
    if not _authorized(request):
        return web.json_response({"error": "unauthorized"}, status=401)
    data = await request.json()
    expected = bootstrap._version(bootstrap.SRC_DIR)
    got = data.get("integration_version")
    store.write_state(integration_loaded_version=got)
    if got != expected:
        return web.json_response({"ok": False, "expected": expected, "got": got})
    store.write_state(core_restart_needed=False, core_restart_ack_at=store._now())
    return web.json_response({"ok": True, "version": expected})


def state_payload() -> dict:
    """Eine Quelle für UI-Tabelle und /api/state - sonst zeigen Seite und JSON Verschiedenes."""
    state = store.read_state()
    flags = store.derive_flags(state, int(options().get("warn_days", 21)))
    return {
        "helper_alive": True,
        "server_time": int(time.time()),
        "mode": str(options().get("renew_mode", "manual")),
        "arl_present": state["arl_present"],
        "arl_hash": state["arl_hash"],
        "arl_valid": state["arl_valid"],
        "arl_code": state["arl_code"],
        "expires_iso": state["expires_iso"],
        "days_left": state["days_left"],
        "profile_logged_in": state["profile_logged_in"],
        "ma_status": state["ma_status"],
        "ma_instance": state["ma_instance"],
        "ma_test_ok": state.get("ma_test_ok"),
        "ma_test_at": state.get("ma_test_at"),
        "ma_last_error_key": state.get("ma_last_error_key"),
        "ma_last_error_reason": state.get("ma_last_error_reason"),
        "ma_arl_readable": state.get("ma_arl_readable"),
        "ma_arl_note": state.get("ma_arl_note"),
        "ma_arl_checked_at": state.get("ma_arl_checked_at"),
        "ma_check_deep": state.get("ma_check_deep"),
        "ma_push_weg": state.get("ma_push_weg"),
        "last_check": state["last_check"],
        "last_renew": state["last_renew"],
        "last_push": state["last_push"],
        "last_error": state["last_error"],
        "core_restart_needed": bool(state.get("core_restart_needed")),
        "integration_version": state.get("integration_version"),
        "integration_loaded_version": state.get("integration_loaded_version"),
        "ma_token_present": bool(store.read_secrets().get("ma_token")),
        "state_age_s": state.get("state_age_s"),
        **flags,
    }


async def ui(request: web.Request):
    state = store.read_state()
    flags = store.derive_flags(state, int(options().get("warn_days", 21)))
    payload = state_payload()

    def cell(value):
        if isinstance(value, (list, dict)):
            return json.dumps(value, ensure_ascii=False)
        return "" if value is None else str(value)

    rows = "".join(f"<tr><th>{k}</th><td>{cell(v)}</td></tr>" for k, v in payload.items())
    html = f"""<!doctype html><meta charset=utf-8><title>Deezer ARL Helper</title>
<style>body{{font:15px system-ui;margin:2rem;max-width:52rem}}table{{border-collapse:collapse}}
th,td{{text-align:left;padding:.3rem .6rem;border-bottom:1px solid #ddd}}.ok{{color:#179c48}}.bad{{color:#d1242f}}
#out{{white-space:pre-wrap;background:#f6f8fa;border:1px solid #ddd;padding:.6rem;font:13px ui-monospace,SFMono-Regular,Menlo,monospace;max-height:26rem;overflow:auto}}button{{padding:.35rem .8rem}}button[disabled]{{opacity:.6}}</style>
<h1>Deezer ARL Helper</h1>
<p>Status: <b class="{'ok' if flags['arl_ok'] else 'bad'}">
{'ARL gültig' if flags['arl_ok'] else 'ARL NICHT gültig (' + str(state.get('arl_code')) + ')'}</b>
 &middot; Resttage: <b>{state.get('days_left')}</b> &middot; Ablauf: {state.get('expires_iso')}
 &middot; Profil eingeloggt: {state.get('profile_logged_in')}</p>
<form method=post onsubmit="return send(event,'api/renew')">
  <h2>Erneuern</h2>
  <label>E-Mail <input name=email value="{state.get('ma_instance') or ''}"></label>
  <label>Passwort <input name=password type=password placeholder='nur wenn Profil raus'></label>
  <label><input type=checkbox name=persist> Zugangsdaten im Add-on speichern</label>
  <button type=submit>Jetzt erneuern</button>
</form>
<form method=post onsubmit="return send(event,'api/check')">
  <button>Jetzt prüfen und an MA übergeben</button> <small> startet kurz Chromium, kann 30–60 s dauern</small>
</form>
<form method=post onsubmit="return send(event,'api/ma_token')"><label>MA-Token <input name=ma_token></label><button>Speichern</button></form>
<form method=post onsubmit="return send(event,'api/ma_test')"><button>MA-Verbindung prüfen</button></form>
<form method=post onsubmit="return send(event,'api/ma_arl_check')"><button>Token-Status in MA abfragen</button></form>
<form method=post onsubmit="return send(event,'api/ma_deep_check')"><button>Token in MA neu nachweisen lassen</button> <small> lädt die Quelle in MA kurz neu; Deezer weist den dort gespeicherten ARL dabei neu aus, sein Wert erreicht uns nie</small></form>
<form onsubmit="return refresh(event)"><button>Status neu laden</button></form>
<h2>Ergebnis</h2><pre id=out>Noch keine Aktion ausgeführt.</pre>
<h2>Rohdaten <small>(nach jeder Aktion automatisch neu geladen)</small></h2>
<table><tbody id="raw">{rows}</tbody></table>
<script>
// Kein alert(): Home Assistant bettet die Seite in ein Iframe, und dort werden
// Dialoge unterdrueckt - der Klick wirkte dann wie wirkungslos.
function show(text) {{ const out = document.getElementById('out'); if (out) out.textContent = text; }}
async function send(e, url) {{
  e.preventDefault();
  const btn = e.target.querySelector('button');
  if (btn) {{ btn.disabled = true; btn.dataset.label = btn.textContent; btn.textContent = 'läuft…'; }}
  show('Anfrage an ' + url + ' läuft…');
  try {{
    const f = new FormData(e.target), body = {{}};
    for (const [k, v] of f) body[k] = (v === undefined || v === 'on') ? true : v;
    const cb = e.target.querySelector('[type=checkbox]');
    if (cb) body.persist = cb.checked;
    const r = await fetch(url, {{ method: 'POST', headers: {{ 'content-type': 'application/json' }},
                                   body: JSON.stringify(body) }});
    const data = await r.json();
    if (r.status === 401) show(url + ': 401 – diese Seite braucht die Ingress-Sitzung von Home Assistant.');
    else show(url + ' → HTTP ' + r.status + '\\n' + JSON.stringify(data, null, 2));
  }} catch (err) {{
    show('Fehler bei ' + url + ': ' + err);
  }} finally {{
    if (btn) {{ btn.disabled = false; btn.textContent = btn.dataset.label; }}
    await renderRaw();
  }}
  return false;
}}
// Die Rohdaten kamen bisher nur aus dem Seitenaufruf und blieben nach einem Klick
// stehen. Nach jeder Aktion werden sie aus /api/state neu gezeichnet.
function drawRaw(data) {{
  const body = document.getElementById('raw');
  if (!body) return;
  body.textContent = '';
  for (const [k, v] of Object.entries(data)) {{
    const tr = document.createElement('tr');
    const th = document.createElement('th'); th.textContent = k;
    const td = document.createElement('td');
    td.textContent = (v !== null && typeof v === 'object') ? JSON.stringify(v) : (v === null ? '' : String(v));
    tr.append(th, td); body.append(tr);
  }}
}}
async function renderRaw() {{
  try {{
    const r = await fetch('api/state');
    if (r.ok) drawRaw(await r.json());
  }} catch (err) {{ /* ohne /api/state bleibt至少 die serverseitige Tabelle stehen */ }}
}}
async function refresh(e) {{
  e.preventDefault();
  try {{
    const r = await fetch('api/state');
    const data = await r.json();
    show('/api/state → HTTP ' + r.status + '\\n' + JSON.stringify(data, null, 2));
    drawRaw(data);
  }} catch (err) {{ show('Fehler: ' + err); }}
  return false;
}}
renderRaw();
</script>"""
    return web.Response(text=html, content_type="text/html")


async def main():
    api_token()  # erzeugt/protokolliert das Token früh
    opts = options()
    store.write_state(mode=str(opts.get("renew_mode", "manual")))
    # 1) Begleit-Integration in /config/custom_components bereitstellen
    boot = bootstrap.sync_integration(bool(opts.get("install_integration", True)))
    LOG.info("Bootstrap Integration: %s", boot)
    app = web.Application()
    app.router.add_get("/", ui)
    app.router.add_get("/api/state", api_state)
    app.router.add_post("/api/check", api_check)
    app.router.add_post("/api/renew", api_renew)
    app.router.add_post("/api/ma_token", api_ma_token)
    app.router.add_post("/api/restart_ack", api_restart_ack)
    app.router.add_post("/api/ma_test", api_ma_test)
    app.router.add_post("/api/ma_arl_check", api_ma_arl_check)
    app.router.add_post("/api/ma_deep_check", api_ma_deep_check)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    LOG.info("Deezer ARL Helper läuft auf Port %d", PORT)
    # Einmal pro Start, damit das Token auch nach einem Update auffindbar bleibt
    LOG.info("API-Token für die Begleit-Integration: %s", api_token())
    # 2) Discovery melden, damit die Begleit-Integration automatisch auftaucht
    try:
        LOG.info("Discovery: %s", await bootstrap.publish_discovery(PORT, api_token=api_token()))
    except Exception as err:  # noqa: BLE001 - UI/API bleiben wichtig, Discovery ist nur Komfort
        LOG.exception("Discovery fehlgeschlagen (Helper laeuft trotzdem): %s", err)
    # 3) erst nach dem Hochfahren neu laden/neustarten, sonst droht eine Endlosschleife
    asyncio.create_task(
        bootstrap.reload_or_restart_if_needed(boot, enabled=bool(opts.get("auto_restart_core", True)))
    )
    asyncio.create_task(scheduler())
    while True:
        await asyncio.sleep(3600)


if __name__ == "__main__":
    asyncio.run(main())
