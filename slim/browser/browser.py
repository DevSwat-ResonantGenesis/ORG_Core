"""RG cloud browser: a real Chrome on the server, one per user, that Resonant and the user's agents drive (open sites,
read pages, click, type, fill forms) and that the user watches live and can take over at any moment.

- Each user has a persistent profile (/data/browser/<user>), so logins made once stay (the user logs in themselves).
- Only users in PREVIEW_USERS may use it; every call carries the user's id from the gateway/internal services and the
  internal service key.
- A browser closes after 15 idle minutes; its profile (cookies) stays for next time.
- Who is driving (agent or user) is tracked and shown in the live view.
"""
from __future__ import annotations

import asyncio
import re
from urllib.parse import urlparse
import base64
import os
import time
from typing import Any, Dict, Optional

from fastapi import Body, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import Response
from playwright.async_api import async_playwright

app = FastAPI(title="RG cloud browser")
ALLOWED = {u.strip() for u in (os.getenv("PREVIEW_USERS") or "").split(",") if u.strip()}
KEY = os.getenv("INTERNAL_SERVICE_KEY") or os.getenv("AUTH_INTERNAL_SERVICE_KEY", "")
MEMORY_URL = os.getenv("MEMORY_SERVICE_URL", "http://memory_service:8000")
DATA = os.getenv("BROWSER_DATA", "/data/browser")
IDLE = 900
VIEW = {"width": 1280, "height": 800}
_pw = None
_sessions: Dict[str, Dict[str, Any]] = {}
_lock = asyncio.Lock()

READ_JS = r"""() => {
  const els = [...document.querySelectorAll('a,button,input,textarea,select,[role=button],[role=link],[contenteditable=true]')]
    .filter(e => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
                   return r.width > 2 && r.height > 2 && s.visibility !== 'hidden' && r.bottom > 0 && r.top < innerHeight; })
    .slice(0, 120).map((e, i) => { const r = e.getBoundingClientRect();
      const secret = e.type === 'password' || e.hasAttribute('data-rg-login');
      const label = (e.getAttribute('aria-label') || e.innerText || (secret ? '' : e.value) || e.placeholder || e.name || e.title || '').trim().slice(0, 80);
      return {i, tag: e.tagName.toLowerCase(), type: e.type || '', label, x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2)}; });
  return {url: location.href, title: document.title, text: (document.body ? document.body.innerText : '').slice(0, 12000), elements: els};
}"""


async def _shot(page, quality: int) -> bytes:
    """A frame of the page. Plain CDP capture (Playwright's screenshot waits for web fonts and can hang)."""
    cdp = await page.context.new_cdp_session(page)
    try:
        r = await asyncio.wait_for(cdp.send("Page.captureScreenshot", {"format": "jpeg", "quality": quality}), timeout=10)
        return base64.b64decode(r["data"])
    finally:
        try:
            await cdp.detach()
        except Exception:
            pass


def _check(user: str, key: str) -> str:
    if KEY and key != KEY:
        raise HTTPException(status_code=401, detail="internal key required")
    if not user or (ALLOWED and user not in ALLOWED):
        raise HTTPException(status_code=403, detail="the cloud browser is not enabled for this account")
    return user


async def _session(user: str) -> Dict[str, Any]:
    global _pw
    async with _lock:
        s = _sessions.get(user)
        if s:
            s["last"] = time.time()
            return s
        if _pw is None:
            _pw = await async_playwright().start()
        ctx = await _pw.chromium.launch_persistent_context(
            f"{DATA}/{user}", headless=True, viewport=VIEW, locale="en-US",
            args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled"])
        # nothing driven in this browser may reach the platform's keychain or vault (even if the user is signed in here)
        await ctx.route(re.compile(r".*/memory/(keychain|vault)(/|$|\?).*"), lambda route: route.abort())
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        s = {"ctx": ctx, "page": page, "last": time.time(), "driver": "nobody", "elements": []}
        ctx.on("page", lambda p: s.update(page=p))      # a link that opens a new tab: follow it
        _sessions[user] = s
        return s


async def _act(s: Dict[str, Any], a: Dict[str, Any], driver: str) -> Dict[str, Any]:
    page = s["page"]
    s["driver"], s["last"] = driver, time.time()
    act = a.get("action")
    if act == "open":
        url = str(a.get("url") or "")
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        await page.goto(url, wait_until="domcontentloaded", timeout=45000)
    elif act == "click":
        if a.get("index") is not None:
            el = next((e for e in s.get("elements") or [] if e["i"] == int(a["index"])), None)
            if not el:
                raise HTTPException(status_code=422, detail="no element with that index; read the page again")
            await page.mouse.click(el["x"], el["y"])
        elif a.get("text"):
            await page.get_by_text(str(a["text"]), exact=False).first.click(timeout=10000)
        elif a.get("selector"):
            await page.click(str(a["selector"]), timeout=10000)
        else:
            await page.mouse.click(float(a.get("x", 0)), float(a.get("y", 0)))
    elif act == "fill":
        value = str(a.get("value") or "")
        if a.get("index") is not None:
            el = next((e for e in s.get("elements") or [] if e["i"] == int(a["index"])), None)
            if not el:
                raise HTTPException(status_code=422, detail="no element with that index; read the page again")
            await page.mouse.click(el["x"], el["y"])
            await page.keyboard.press("Control+A")
            await page.keyboard.type(value, delay=15)
        elif a.get("label"):
            await page.get_by_label(str(a["label"]), exact=False).first.fill(value, timeout=10000)
        else:
            await page.fill(str(a.get("selector")), value, timeout=10000)
    elif act == "type":
        await page.keyboard.type(str(a.get("text") or ""), delay=15)
    elif act == "press":
        await page.keyboard.press(str(a.get("key") or "Enter"))
    elif act == "scroll":
        await page.mouse.wheel(0, float(a.get("dy", 600)))
    elif act == "back":
        await page.go_back(timeout=20000)
    elif act == "forward":
        await page.go_forward(timeout=20000)
    elif act == "reload":
        await page.reload(timeout=30000)
    elif act not in ("read", "screenshot"):
        raise HTTPException(status_code=422, detail="unknown action")
    try:
        await page.wait_for_load_state("domcontentloaded", timeout=8000)
    except Exception:
        pass
    await asyncio.sleep(0.4)
    info = None
    for _ in range(6):   # a click may start a navigation: read the new page once it's there
        try:
            page = s["page"]
            await page.wait_for_load_state("domcontentloaded", timeout=8000)
            info = await page.evaluate(READ_JS)
            break
        except Exception as e:
            if "context was destroyed" not in str(e) and "navigat" not in str(e).lower():
                raise
            await asyncio.sleep(0.7)
    if info is None:
        info = {"url": s["page"].url, "title": "", "text": "", "elements": []}
    s["elements"] = info["elements"]
    out: Dict[str, Any] = {"url": info["url"], "title": info["title"], "driver": driver}
    if act in ("read", "open"):
        out.update(text=info["text"], elements=info["elements"])
    else:
        out["elements"] = info["elements"][:40]
    if act == "screenshot" or a.get("screenshot"):
        out["screenshot"] = base64.b64encode(await _shot(s["page"], 60)).decode()
    return out


@app.get("/health")
async def health():
    return {"ok": True, "sessions": len(_sessions)}


@app.post("/browser/act")
async def act(request: Request, payload: Dict[str, Any] = Body(...)):
    user = _check(request.headers.get("x-user-id", ""), request.headers.get("x-internal-service-key", ""))
    s = await _session(user)
    try:
        return await _act(s, payload, str(payload.get("driver") or "agent"))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=422, detail=f"{type(e).__name__}: {str(e)[:300]}")


FIND_LOGIN_JS = r"""() => {
  const vis = e => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
                     return r.width > 2 && r.height > 2 && s.visibility !== 'hidden' && s.display !== 'none' && !e.disabled; };
  const ins = [...document.querySelectorAll('input')].filter(vis);
  const pw = ins.find(e => e.type === 'password');
  const userTypes = ['text', 'email', 'tel', ''];
  let user = ins.find(e => /username|email/.test(e.autocomplete || '') && userTypes.includes(e.type));
  if (!user) {
    const cands = ins.filter(e => userTypes.includes(e.type) && !/search/i.test(e.name + e.id + e.placeholder));
    if (pw) { const before = cands.filter(e => e.compareDocumentPosition(pw) & Node.DOCUMENT_POSITION_FOLLOWING); user = before[before.length - 1]; }
    else user = cands.find(e => /user|mail|login|phone|account/i.test(e.name + e.id + e.placeholder + (e.getAttribute('aria-label') || ''))) || (cands.length === 1 ? cands[0] : undefined);
  }
  const mark = (e, k) => { if (e) e.setAttribute('data-rg-login', k); return !!e; };
  document.querySelectorAll('[data-rg-login]').forEach(e => e.removeAttribute('data-rg-login'));
  return {user: mark(user, 'user'), password: mark(pw, 'password')};
}"""


@app.post("/browser/fill_login")
async def fill_login(request: Request, payload: Dict[str, Any] = Body(...)):
    """Type a keychain login into the current page. The secret comes straight from the memory service and is never
    returned, logged or shown to the agent; memory only releases it for a granted agent on the login's own site."""
    user = _check(request.headers.get("x-user-id", ""), request.headers.get("x-internal-service-key", ""))
    s = await _session(user)
    page = s["page"]
    host = (urlparse(page.url).hostname or "").lower()
    import httpx
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.post(f"{MEMORY_URL}/memory/keychain/internal/use",
                         headers={"x-user-id": user, "x-internal-service-key": KEY},
                         json={"agent_id": str(payload.get("agent_id") or ""), "item_id": str(payload.get("item_id") or ""),
                               "purpose": "login", "host": host})
    if r.status_code != 200:
        try:
            detail = r.json().get("detail")
        except Exception:
            detail = r.text[:200]
        raise HTTPException(status_code=r.status_code, detail=detail)
    cred = r.json()
    found = await page.evaluate(FIND_LOGIN_JS)
    filled = []
    try:
        if found.get("user") and cred.get("username"):
            await page.fill('[data-rg-login="user"]', cred["username"], timeout=8000)
            filled.append("username")
        if found.get("password"):
            await page.fill('[data-rg-login="password"]', cred["password"], timeout=8000)
            filled.append("password")
    finally:
        cred = None
    s["driver"], s["last"] = str(payload.get("driver") or "agent"), time.time()
    if not filled:
        return {"filled": [], "url": page.url, "note": "no login fields on this page; open the sign-in page first"}
    if payload.get("submit") and "password" in filled:
        await page.press('[data-rg-login="password"]', "Enter")
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=10000)
        except Exception:
            pass
    note = None if "password" in filled else "only the username was on this page: continue to the next step, then log in again"
    return {"filled": filled, "url": s["page"].url, "submitted": bool(payload.get("submit") and "password" in filled), "note": note}


@app.get("/browser/state")
async def state(request: Request):
    user = _check(request.headers.get("x-user-id", ""), request.headers.get("x-internal-service-key", ""))
    s = _sessions.get(user)
    if not s:
        return {"open": False}
    return {"open": True, "url": s["page"].url, "driver": s["driver"], "idle_seconds": int(time.time() - s["last"])}


@app.websocket("/browser/stream")
async def stream(ws: WebSocket):
    """Live view: frames out (~3 per second), the user's mouse and keyboard in (the user takes over)."""
    await ws.accept()
    try:
        user = _check(ws.query_params.get("user", ""), ws.query_params.get("key", ""))
    except HTTPException as e:
        await ws.send_json({"type": "error", "error": e.detail})
        await ws.close(code=4003)
        return
    s = await _session(user)

    async def frames():
        while True:
            try:
                img = await _shot(s["page"], 55)
                await ws.send_json({"type": "frame", "data": base64.b64encode(img).decode(), "url": s["page"].url,
                                    "title": await s["page"].title(), "driver": s["driver"], "w": VIEW["width"], "h": VIEW["height"]})
                s["last"] = time.time()
            except Exception:
                return
            await asyncio.sleep(0.33)

    task = asyncio.create_task(frames())
    try:
        while True:
            ev = await ws.receive_json()
            t = ev.get("type")
            try:
                page = s["page"]
                s["driver"], s["last"] = "user", time.time()
                if t == "click":
                    await page.mouse.click(float(ev["x"]), float(ev["y"]))
                elif t == "key":
                    await page.keyboard.press(str(ev["key"]))
                elif t == "text":
                    await page.keyboard.type(str(ev["text"]))
                elif t == "scroll":
                    await page.mouse.wheel(0, float(ev.get("dy", 300)))
                elif t == "nav":
                    await _act(s, {"action": "open", "url": ev.get("url")}, "user")
                elif t in ("back", "forward", "reload"):
                    await _act(s, {"action": t}, "user")
            except Exception as e:
                await ws.send_json({"type": "error", "error": str(e)[:200]})
    except WebSocketDisconnect:
        pass
    finally:
        task.cancel()


async def _reaper():
    while True:
        await asyncio.sleep(60)
        for user, s in list(_sessions.items()):
            if time.time() - s["last"] > IDLE:
                _sessions.pop(user, None)
                try:
                    await s["ctx"].close()       # the profile (logins) stays on disk
                except Exception:
                    pass


@app.on_event("startup")
async def _start():
    asyncio.create_task(_reaper())
