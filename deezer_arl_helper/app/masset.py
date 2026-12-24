"""Music-Assistant-Anbindung (HTTP zuerst, WebSocket als Fallback).

Aktuelle MA-API (Quelle: music_assistant/controllers/webserver/controller.py):
  POST <base>/api
  Header:  Authorization: Bearer <token>
  Body:    {"command": "...", "args": {...}, "message_id": "..."}
  Antwort: das Ergebnis direkt als JSON; Fehler mit HTTP-Status (401/403/404/503).

Aeltere MA-Stände kennen nur den WebSocket. Dort heißt der Pfad inzwischen '/ws' und
der Client muss zuerst {"type": "auth", "token": ...} senden; die noch ältere Form
'/api/ws?authorization=bearer <token>' bleibt als letzte Variante erhalten.

Verifizierte Kommandos (config/providers/* in controllers/config/providers.py):
  config/providers/get   -> alle Provider-Configs inkl. status und last_error
  config/providers/save  -> args: provider_domain, values, instance_id   (Scope: Provider-Konfiguration)
  config/providers/reload-> args: instance_id
ARL-Feld des Deezer-Provders: "arl_token" (providers/deezer/provider.py: CONF_ARL_TOKEN).
"""
import asyncio
import json
import logging
import uuid

import aiohttp

LOG = logging.getLogger("ma")
# MA-Modellkonstante für verschlüsselte Werte (music_assistant_models.constants)
SECURE_PLACEHOLDER = "this_value_is_encrypted"
DEFAULT_MA_URL = "http://localhost:8095"


def _compact(text: str) -> str:
    """MA-Fehlerkörper auf eine lesbare Zeile kürzen (details-Feld bevorzugen)."""
    body = text.strip()
    start = body.find("{")
    if start >= 0:
        try:
            data = json.loads(body[start:])
            details = data.get("details") or data.get("message")
            if details:
                code = data.get("error_code")
                return f"{details}" + (f" (error_code {code})" if code not in (None, 999) else "")
        except ValueError:
            pass
    return body[:160]


class MAError(RuntimeError):
    """MA hat geantwortet, aber den Zugriff abgelehnt oder einen Fehler gemeldet."""


class MAUnsupported(MAError):
    """Endpunkt existiert nicht - anderer Transport muss probiert werden."""


class MAClient:
    def __init__(self, base_url: str, token: str, timeout: float = 20.0):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self.mode: str | None = None
        self._ws = None
        self._session: aiohttp.ClientSession | None = None
        self._pending: dict[str, asyncio.Future] = {}
        self._reader: asyncio.Task | None = None

    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self, *_exc):
        await self.close()

    # --- Verbindung aufbauen ---------------------------------------------------
    async def connect(self):
        """HTTP versuchen, bei einem 404 auf WebSocket umsteigen."""
        if not self.base_url.startswith(("http://", "https://")):
            raise MAError(
                f"ma_url ist ungültig (wert: {self.base_url!r}). Erwartet wird eine Adresse "
                f"wie {DEFAULT_MA_URL}."
            )
        try:
            await self._http_call("config/providers", {})
            self.mode = "http"
            LOG.info("MA erreichbar über POST %s/api", self.base_url)
            return
        except MAUnsupported as exc:
            LOG.info("MA ohne POST /api (%s) - versuche WebSocket", exc)
        except MAError:
            raise

        try:
            await self._ws_connect()
            self.mode = "ws"
            LOG.info("MA erreichbar über WebSocket (%s)", self._ws_url)
        except MAError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise MAError(
                f"Music Assistant nicht erreichbar unter {self.base_url}: {exc}. "
                "Option ma_url prüfen (Standard: http://localhost:8095)."
            ) from exc

    async def close(self):
        if self._reader:
            self._reader.cancel()
            self._reader = None
        if self._ws:
            try:
                await self._ws.close()
            finally:
                self._ws = None
        if self._session:
            try:
                await self._session.close()
            finally:
                self._session = None
        if self._session:
            await self._session.close()
            self._session = None

    # --- HTTP ------------------------------------------------------------------
    async def _http_call(self, command: str, args: dict | None):
        url = f"{self.base_url}/api"
        payload = {"command": command, "args": args or {}, "message_id": uuid.uuid4().hex[:8]}
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.timeout)
            ) as session:
                async with session.post(
                    url, json=payload, headers={"Authorization": f"Bearer {self.token}"}
                ) as resp:
                    status, text = resp.status, await resp.text()
        except (aiohttp.ClientError, OSError) as exc:
            raise MAError(
                f"Music Assistant nicht erreichbar unter {url}: {exc}. "
                "Option ma_url prüfen (Standard: http://localhost:8095)."
            ) from exc

        if status == 404:
            raise MAUnsupported("POST /api liefert 404")
        if status == 401:
            raise MAError(
                "MA-Token abgelehnt (401). In Music Assistant unter Einstellungen → "
                "API einen Token anlegen und im Add-on eintragen."
            )
        if status == 403:
            raise MAError(
                f"MA verweigert den Zugriff (403): {text[:200]} - dem Token fehlt "
                "wahrscheinlich der Umfang für die Provider-Konfiguration."
            )
        if status == 503:
            raise MAError("MA erwartet zuerst die Erst-Einrichtung (503).")
        if status >= 400:
            raise MAError(f"MA antwortete HTTP {status}: {text[:200]}")
        try:
            data = json.loads(text)
        except ValueError:
            raise MAError(f"MA antwortete ohne JSON (HTTP {status}): {text[:200]}") from None
        if isinstance(data, dict) and data.get("error"):
            raise MAError(f"MA-Fehler: {json.dumps(data['error'], ensure_ascii=False)[:300]}")
        return data

    # --- WebSocket (Fallback für ältere MA-Versionen) --------------------------
    async def _ws_connect(self):
        root = self.base_url.replace("https://", "wss://").replace("http://", "ws://")
        candidates = (
            (f"{root}/ws", "auth-message"),
            (f"{root}/api/ws", "auth-message"),
            (f"{root}/api/ws?authorization=bearer {self.token}", "query"),
        )
        errors = []
        for url, auth_style in candidates:
            self._session = aiohttp.ClientSession()
            try:
                self._ws = await self._session.ws_connect(
                    url, timeout=aiohttp.ClientWSTimeout(ws_close=self.timeout)
                )
            except (aiohttp.ClientError, OSError) as exc:
                errors.append(f"{url}: {exc}")
                await self._session.close()
                self._session = None
                continue
            self._ws_url = url
            self._reader = asyncio.create_task(self._read_loop())
            if auth_style == "auth-message":
                await self._ws.send_str(json.dumps({"type": "auth", "token": self.token}))
            try:
                await self._ws_call("config/providers", {})
                return
            except MAError as exc:
                errors.append(f"{url}: {exc}")
                await self.close()
        raise MAError("Kein WebSocket-Zugang bei MA: " + " | ".join(errors))

    async def _read_loop(self):
        try:
            while True:
                packet = await self._ws.receive()
                if packet.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED,
                                   aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.ERROR):
                    for fut in self._pending.values():
                        if not fut.done():
                            fut.set_exception(MAError("WebSocket von MA geschlossen"))
                    return
                # packet.data ist der Text/Bytes-Inhalt - packet selbst ist kein JSON
                raw = packet.data
                if isinstance(raw, (bytes, bytearray)):
                    raw = raw.decode("utf-8", "replace")
                try:
                    msg = json.loads(raw)
                except (json.JSONDecodeError, TypeError):
                    continue
                mid = msg.get("message_id") or msg.get("id")
                fut = self._pending.pop(mid, None)
                if fut is None or fut.done():
                    continue
                if msg.get("message_type") == "error" or "error" in msg:
                    fut.set_exception(MAError(json.dumps(msg.get("error") or msg)[:400]))
                else:
                    fut.set_result(msg.get("result"))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(MAError(f"verbindung_abgebrochen: {exc}"))

    async def _ws_call(self, command: str, args: dict | None):
        if self._ws is None:
            raise MAError("nicht verbunden")
        mid = uuid.uuid4().hex[:8]
        fut = asyncio.get_running_loop().create_future()
        self._pending[mid] = fut
        await self._ws.send_str(
            json.dumps({"message_type": "command", "command": command, "args": args or {}, "message_id": mid})
        )
        return await asyncio.wait_for(fut, timeout=self.timeout)

    # --- Kommandos -------------------------------------------------------------
    async def command(self, command: str, args: dict | None = None):
        if self.mode == "http":
            return await self._http_call(command, args)
        if self.mode == "ws":
            return await self._ws_call(command, args)
        raise MAError("nicht mit Music Assistant verbunden")

    # --- Domäne ----------------------------------------------------------------
    async def providers(self, domain: str | None = None) -> list[dict]:
        """Alle Provider-Konfigurationen. Das Listen-Kommando heißt 'config/providers';
        'config/providers/get' dagegen verlangt instance_id und scheitert ohne."""
        args = {"provider_domain": domain} if domain else {}
        result = await self.command("config/providers", args)
        if isinstance(result, dict):
            result = result.get("providers", result.get("result", []))
        return list(result or [])

    async def find_deezer_instances(self, wanted: str | None = None) -> list[dict]:
        """Ohne explizite Instanz: die Deezer-Instanz(en) auflösen. multi_instance ist
        bei MA möglich, aber nicht empfohlen - mehrere Treffer müssen quittiert werden."""
        all_providers = await self.providers()
        matches = [p for p in all_providers if p.get("domain") == "deezer"]
        if wanted:
            matches = [p for p in matches if p.get("instance_id") == wanted]
        return matches

    async def get_arl_value(self, instance_id: str, key: str = "arl_token") -> dict:
        """Nachsehen, was MA über den ARL preisgibt - bewusst ohne Logausgabe des Werts.

        Der Schlüssel wird als leerer Default abgefragt: wirft MA einen KeyError
        (arl_token liegt in setup_data, nicht in den Config-Werten), antwortet der
        Endpunkt mit HTTP 500 - das ist kein Defekt hier, sondern MA's Antwort auf
        "Schlüssel nicht gefunden". Mit default="" liefert dasselbe Kommando ""."""
        args = {"instance_id": instance_id, "key": key, "default": ""}
        try:
            result = await self.command("config/providers/get_value", args)
        except MAError as exc:
            return {"readable": False, "value": None, "why": _compact(str(exc))}
        if isinstance(result, dict):
            result = result.get("result")
        if result == SECURE_PLACEHOLDER:
            return {"readable": False, "value": None,
                    "why": "MA verschlüsselt den Wert und gibt nur den Platzhalter zurück"}
        if not result:
            return {"readable": False, "value": None,
                    "why": f"MA führt {key} nicht in den Config-Werten "
                           "(der Deezer-ARL liegt in setup_data, das nie über die API geliefert wird)"}
        return {"readable": True, "value": str(result), "why": None}

    async def reload_provider(self, instance_id: str) -> None:
        """Quelle in MA neu laden. Dabei läuft Deezer's eigener ARL-Nachweis:
        scheitert er, merkt sich MA den Fehler in last_error (arl_rejected).
        Benötigt den Token-Umfang CONFIG_PROVIDERS_OWN."""
        await self.command("config/providers/reload", {"instance_id": instance_id})

    async def provider_entry(self, instance_id: str) -> dict:
        """Ein einzelnen Provider-Eintrag frisch holen (Status, last_error)."""
        for entry in await self.providers():
            if entry.get("instance_id") == instance_id:
                return entry
        return {}

    async def push_arl(self, instance_id: str, arl: str) -> dict:
        """Neuen ARL in MA hinterlegen.

        MA liest den Deezer-ARL über get_setup_value(), zuerst also aus setup_data.
        setup_data schreibt ausschließlich der (Re)configure-Flow - ein save auf die
        values wird ignoriert, solange setup_data den Schlüssel enthält. Deshalb wird
        der Flow durchlaufen (ARL ins Formular, Family-Profil bestätigen); der Weg über
        config/providers/save bleibt Fallback für Installationen, deren ARL in den
        values liegt (dorthin fällt get_setup_value zurück)."""
        flow = await self._run_reconfigure(instance_id, arl)
        if not flow.get("ok"):
            LOG.warning("Reconfigure-Flow ohne Erfolg (%s) - Fallback auf values", flow.get("reason"))
            try:
                await self.command("config/providers/save", {
                    "provider_domain": "deezer", "instance_id": instance_id,
                    "values": {"arl_token": arl}})
                await self.command("config/providers/reload", {"instance_id": instance_id})
                flow["fallback"] = "save"
                flow["weg"] = "save (Fallback)"
            except MAError as exc:
                flow["fallback_fehler"] = str(exc)
        await asyncio.sleep(3)
        fresh = await self.providers()
        match = next((x for x in fresh if x.get("instance_id") == instance_id), {})
        return {"status": match.get("status"), "last_error": match.get("last_error"),
                "weg": flow.get("weg"), "flow_schritte": flow.get("schritte"),
                "hinweis": flow.get("reason")}

    async def _run_reconfigure(self, instance_id: str, arl: str) -> dict:
        """Reconfigure-Flow starten und seine Schritte beantworten (höchstens 10)."""
        try:
            step = await self.command("config/providers/reconfigure", {"instance_id": instance_id})
        except MAError as exc:
            return {"ok": False, "reason": f"reconfigure nicht möglich: {exc}"}
        schritte: list[str] = []
        for _ in range(10):
            if not isinstance(step, dict):
                return {"ok": False, "reason": "unerwartete Flow-Antwort", "schritte": schritte}
            flow_id = step.get("flow_id")
            kind = str(step.get("type") or "").lower()
            schritte.append(f"{kind}:{step.get('step_id')}")
            if kind == "finish":
                return {"ok": True, "weg": "reconfigure", "schritte": schritte}
            if kind == "progress":
                await asyncio.sleep(1)
                step = await self.command("config/flows/get", {"flow_id": flow_id})
                continue
            if kind == "external":
                return {"ok": False, "weg": "reconfigure", "schritte": schritte,
                        "reason": "Der Flow erwartet einen Schritt im Browser (URL) - "
                                  "das ist nicht automatisch beantwortbar."}
            if kind != "form":
                return {"ok": False, "weg": "reconfigure", "schritte": schritte,
                        "reason": f"unbekannter Flow-Schritt {kind}"}
            values = {}
            for entry in step.get("entries") or []:
                key = entry.get("key")
                if not key:
                    continue
                if key in ("arl_token", "arl"):
                    values[key] = arl
                elif entry.get("options"):
                    first = entry["options"][0]
                    values[key] = first.get("value") if isinstance(first, dict) else first
                elif entry.get("default_value") is not None:
                    values[key] = entry["default_value"]
            step = await self.command("config/flows/submit", {"flow_id": flow_id, "values": values})
            if isinstance(step, dict) and step.get("errors"):
                return {"ok": False, "weg": "reconfigure", "schritte": schritte,
                        "reason": f"MA lehnte die Formularwerte ab: {step['errors']}"}
        return {"ok": False, "weg": "reconfigure", "schritte": schritte,
                "reason": "Flow auch nach 10 Schritten nicht fertig"}
