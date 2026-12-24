"""Minimaler Chrome-DevTools-Protocol-Client (bewusst ohne Playwright/Selenium:
das ist exakt der Weg, der im PoC gegen deezer.com funktioniert hat)."""
import json

import websockets


class CDPError(RuntimeError):
    pass


class CDP:
    def __init__(self, ws_url: str):
        self.ws_url = ws_url
        self._ws = None
        self._id = 0
        self._events: list[dict] = []

    async def __aenter__(self):
        self._ws = await websockets.connect(self.ws_url, max_size=64 * 1024 * 1024)
        return self

    async def __aexit__(self, *_exc):
        if self._ws is not None:
            await self._ws.close()
            self._ws = None

    async def cmd(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        mine = self._id
        await self._ws.send(json.dumps({"id": mine, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(await self._ws.recv())
            if msg.get("id") == mine:
                if "error" in msg:
                    raise CDPError(f"{method}: {msg['error']}")
                return msg.get("result", {})
            if msg.get("method"):
                self._events.append(msg)

    # --- Events -----------------------------------------------------------------
    def clear_events(self) -> None:
        self._events.clear()

    def responses(self, url_pattern: str) -> list[dict]:
        return [
            e["params"]
            for e in self._events
            if e.get("method") == "Network.responseReceived" and url_pattern in e["params"]["response"]["url"]
        ]

    async def body(self, request_id: str) -> str:
        res = await self.cmd("Network.getResponseBody", {"requestId": request_id})
        return res.get("body", "") or ""

    # --- Komfort ----------------------------------------------------------------
    async def goto(self, url: str) -> None:
        await self.cmd("Page.navigate", {"url": url})

    async def enable_default_domains(self) -> None:
        await self.cmd("Page.enable")
        await self.cmd("Network.enable")

    async def evaluate(self, expression: str):
        res = await self.cmd(
            "Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": True}
        )
        if "exceptionDetails" in res:
            raise CDPError(f"JS: {res['exceptionDetails'].get('text')}")
        result = res.get("result", {})
        if "value" not in result:
            # faengt klassische Fehler wie "Ausdruck war ein nicht aufgerufener
            # Arrow-Function" oder blockierte Ausfuehrungen (CSP)
            raise CDPError(f"JS ohne Wert: type={result.get('type')} subtype={result.get('subtype')}")
        return result["value"]

    async def cookies(self, url: str) -> list[dict]:
        res = await self.cmd("Network.getCookies", {"urls": [url]})
        return res.get("cookies", [])
