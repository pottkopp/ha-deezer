"""Minimaler Music-Assistant-WebSocket-Client (eigener, abhaengigkeitsfreier Kern).

Protokoll wie in der MA-Doku:
  ws://<host>:8095/api/ws?authorization=bearer <token>
  {"message_type":"command","command":"config/providers/get","args":{},"message_id":1}
Geraetet auf Serverseite (dev-Stand, verifiziert):
  config/providers/save  -> args: provider_domain, values, instance_id
  config/providers/reload-> args: instance_id
  config/providers/get   -> Liste aller Provider-Configs inkl. status
Wichtig: save mit Teil-Update laesst andere Werte (z.B. family_profile) erhalten, und
_update_provider_config laedt die Quelle nach dem Speichern automatisch neu.
"""
import asyncio
import json
import logging
from urllib.parse import urlencode

import aiohttp

LOG = logging.getLogger("ma")


class MAError(RuntimeError):
    pass


class MAClient:
    def __init__(self, base_url: str, token: str, timeout: float = 20.0):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self._ws = None
        self._id = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._reader = None

    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self, *_exc):
        await self.close()

    async def connect(self):
        host = self.base_url.replace("http://", "").replace("https://", "")
        url = f"ws://{host}/api/ws?" + urlencode({"authorization": f"bearer {self.token}"})
        self._ws = await aiohttp.ClientSession().ws_connect(
            url, timeout=aiohttp.ClientWSTimeout(ws_close=self.timeout)
        )
        self._reader = asyncio.create_task(self._read_loop())

    async def close(self):
        if self._reader:
            self._reader.cancel()
            self._reader = None
        if self._ws:
            await self._ws.close()
            self._ws = None

    async def _read_loop(self):
        try:
            async for raw in self._ws:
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

    async def command(self, command: str, args: dict | None = None):
        if self._ws is None:
            raise MAError("nicht verbunden")
        self._id += 1
        fut = asyncio.get_running_loop().create_future()
        self._pending[self._id] = fut
        await self._ws.send_str(
            json.dumps(
                {
                    "message_type": "command",
                    "command": command,
                    "args": args or {},
                    "message_id": self._id,
                }
            )
        )
        return await asyncio.wait_for(fut, timeout=self.timeout)

    # --- Domaene ----------------------------------------------------------------
    async def providers(self) -> list[dict]:
        result = await self.command("config/providers/get")
        return list(result or [])

    async def find_deezer_instances(self, wanted: str | None = None) -> list[dict]:
        """Ohne explizite Instanz: die Deezer-Instanz(en) aufloesen. multi_instance ist
        bei MA moeglich, aber nicht empfohlen - mehrere Treffer muessen quittiert werden."""
        all_providers = await self.providers()
        matches = [p for p in all_providers if p.get("domain") == "deezer"]
        if wanted:
            matches = [p for p in matches if p.get("id") == wanted or p.get("instance_id") == wanted]
        return matches

    async def push_arl(self, instance_id: str, arl: str) -> dict:
        await self.command(
            "config/providers/save",
            {"provider_domain": "deezer", "instance_id": instance_id, "values": {"arl_token": arl}},
        )
        try:
            await self.command("config/providers/reload", {"instance_id": instance_id})
        except MAError as exc:
            LOG.warning("reload nach save fehlgeschlagen (save laedt normalerweise selbst): %s", exc)
        await asyncio.sleep(3)
        fresh = await self.providers()
        match = next((p for p in fresh if (p.get("id") or p.get("instance_id")) == instance_id), {})
        return {"status": match.get("status"), "last_error": match.get("last_error")}
