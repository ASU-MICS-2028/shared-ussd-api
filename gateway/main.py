"""Shared USSD gateway: one Nalo callback URL, many team apps behind a root menu.

Teams register their endpoint on the portal (sandbox), test it in the simulator,
and an admin puts it live on the real menu. Apps live in SQLite; sessions in memory.
"""

import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import secrets
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode, urlparse

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

log = logging.getLogger("ussd")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # don't log every app request URL

HERE = Path(__file__).parent
DB_PATH = os.environ.get("DB_PATH", "/data/gateway.db")
APP_TIMEOUT = float(os.environ.get("APP_TIMEOUT_SECONDS", "4"))
SESSION_TTL = 180  # Nalo drops idle sessions after ~3 minutes
MENU_TITLE = os.environ.get("MENU_TITLE", "Choose a service")
SERVICE_CODE = os.environ.get("SERVICE_CODE", "")  # e.g. *920*260#, enables *920*260*0# direct dial
NALO_TOKEN = os.environ.get("NALO_PATH_TOKEN", "")
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "")
DEBUG_NALO = os.environ.get("DEBUG_NALO", "0") == "1"
ALLOW_PRIVATE_URLS = os.environ.get("ALLOW_PRIVATE_URLS", "0") == "1"  # local dev and tests only
FORMATS = ("gateway", "africastalking", "nalo")

db = sqlite3.connect(DB_PATH, isolation_level=None, check_same_thread=False)
db.row_factory = sqlite3.Row
db.execute(
    """create table if not exists apps(
        id text primary key, name text not null, team text not null, contact text not null,
        url text not null, format text not null, secret text not null,
        option text unique, status text not null default 'sandbox', created_at text not null)"""
)

# ponytail: in-memory sessions, one process only; move to Redis if we ever run replicas
sessions: dict[str, dict] = {}
client = httpx.AsyncClient(timeout=APP_TIMEOUT)

app = FastAPI(title="Shared USSD gateway", docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")


# ---------- apps ----------

def live_apps() -> dict[str, sqlite3.Row]:
    rows = db.execute("select * from apps where status = 'live'").fetchall()
    return {r["option"]: r for r in rows}


def get_app(app_id: str) -> sqlite3.Row | None:
    return db.execute("select * from apps where id = ?", (app_id,)).fetchone()


async def check_url(url: str) -> None:
    """Only public https endpoints: the portal is open, so block requests into our own network."""
    u = urlparse(url)
    if ALLOW_PRIVATE_URLS:
        if u.scheme not in ("http", "https") or not u.hostname:
            raise ValueError("URL must start with http:// or https://")
        return
    if u.scheme != "https" or not u.hostname:
        raise ValueError("URL must start with https://")
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(u.hostname, u.port or 443)
    except OSError:
        raise ValueError(f"Can't resolve {u.hostname}") from None
    # ponytail: checked before connecting, so DNS rebinding could slip past; pin the IP if abused
    if any(not ipaddress.ip_address(i[4][0]).is_global for i in infos):
        raise ValueError("URL must point to a public internet address")


# ---------- USSD core ----------

def root_menu(prefix: str = "") -> str:
    apps = live_apps()
    lines = [f"{o}. {apps[o]['name']}" for o in sorted(apps, key=lambda o: (len(o), o))]
    return prefix + MENU_TITLE + "\n" + "\n".join(lines)


def dial_extension(text: str) -> list[str]:
    """'*920*260*0*2#' with SERVICE_CODE '*920*260#' -> ['0', '2']. Nalo drops the '#'."""
    if not SERVICE_CODE or not text.startswith("*"):
        return []
    base = SERVICE_CODE.strip("*#").split("*")
    parts = text.strip("*#").split("*")
    return parts[len(base):] if parts[: len(base)] == base else []


def sign(secret: bytes, ts: str, body: bytes) -> str:
    return hmac.new(secret, ts.encode() + b"." + body, hashlib.sha256).hexdigest()


def encode_request(fmt: str, key: str, s: dict, phone: str, network: str, simulated: bool):
    """(body, content_type) in the format the team's endpoint already speaks."""
    path = s["path"]
    last = path[-1] if path else ""
    if fmt == "africastalking":  # form post; text is cumulative, "" on the first screen
        form = {"sessionId": key, "serviceCode": SERVICE_CODE, "phoneNumber": phone,
                "networkCode": network, "text": "*".join(path)}
        return urlencode(form).encode(), "application/x-www-form-urlencoded"
    if fmt == "nalo":  # MSGTYPE true = new session; first USERDATA is the dialled code
        payload = {"USERID": "gateway", "MSISDN": phone, "NETWORK": network, "SESSIONID": key,
                   "MSGTYPE": not path, "USERDATA": last if path else SERVICE_CODE}
    else:
        payload = {"session_id": key, "phone": phone, "network": network, "input": last,
                   "path": path, "simulated": simulated}
    return json.dumps(payload).encode(), "application/json"


def decode_response(fmt: str, r: httpx.Response) -> tuple[str, bool]:
    """(message, continue_session)."""
    if fmt == "africastalking":
        text = r.text
        if not text.startswith(("CON ", "END ")):
            raise ValueError("reply must start with CON or END")
        return text[4:], text.startswith("CON ")
    data = r.json()
    if fmt == "nalo":
        return str(data["MSG"]), data["MSGTYPE"] in (True, 1, "1", "true", "True")
    return str(data["message"]), not bool(data.get("end", False))


async def call_app(a, key: str, s: dict, phone: str, network: str, simulated: bool):
    body, ctype = encode_request(a["format"], key, s, phone, network, simulated)
    ts = str(int(time.time()))
    try:
        await check_url(a["url"])
        r = await client.post(
            a["url"],
            content=body,
            headers={
                "Content-Type": ctype,
                "X-USSD-Timestamp": ts,
                "X-USSD-Signature": sign(a["secret"].encode(), ts, body),
                "X-USSD-Simulated": "1" if simulated else "0",
            },
        )
        r.raise_for_status()
        return decode_response(a["format"], r)
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        log.warning("app %s failed: %s", a["id"], type(e).__name__)
        return f"{a['name']} is not available right now. Please try again later.", False


async def handle(key, phone, text, new, network, simulated, app_id=None):
    """Returns (message, continue_session). app_id pins a simulator session to one app."""
    now = time.monotonic()
    for k in [k for k, v in sessions.items() if now - v["seen"] > SESSION_TTL]:
        del sessions[k]

    text = (text or "").strip()
    s = None if new else sessions.get(key)
    if s is None:
        s = sessions[key] = {"app": app_id, "path": [], "seen": now}
        if app_id is None:
            picks = dial_extension(text)
            if not picks:
                return root_menu(), True
            text, s["path"] = picks[0], picks[1:]
    else:
        s["seen"] = now
        if s["app"] is not None:
            s["path"].append(text)

    if s["app"] is None:
        chosen = live_apps().get(text)
        if chosen is None:
            return root_menu("Invalid choice.\n"), True
        s["app"] = chosen["id"]

    a = get_app(s["app"])
    if a is None or a["status"] == "disabled":
        sessions.pop(key, None)
        return "This service is no longer available.", False
    msg, cont = await call_app(a, key, s, phone, network, simulated)
    if not cont:
        sessions.pop(key, None)
    return msg, cont


# ---------- provider + simulator ----------

def field(body: dict, name: str):
    return body.get(name, body.get(name.lower()))


@app.post("/ussd/nalo/{token}")
async def nalo(token: str, request: Request):
    if not NALO_TOKEN or not hmac.compare_digest(token, NALO_TOKEN):
        raise HTTPException(404)
    body = await request.json()
    msisdn = str(field(body, "MSISDN") or "")
    userdata = str(field(body, "USERDATA") or "")
    msgtype = field(body, "MSGTYPE")
    if DEBUG_NALO:  # shape only; never log the phone number
        log.info("nalo keys=%s MSGTYPE=%r USERDATA=%r", sorted(body), msgtype, userdata)
    key = "nalo:" + str(field(body, "SESSIONID") or msisdn)
    new = msgtype in (True, 1, "1", "true", "True")
    msg, cont = await handle(key, msisdn, userdata, new, str(field(body, "NETWORK") or ""), False)
    return {"USERID": field(body, "USERID"), "MSISDN": msisdn, "MSG": msg, "MSGTYPE": cont}


@app.post("/simulator/ussd")
async def simulate(request: Request):
    b = await request.json()
    app_id = b.get("app_id") or None
    if app_id and get_app(app_id) is None:
        raise HTTPException(404, "No app with that ID")
    key = "sim:" + str(b.get("session_id", ""))
    msg, cont = await handle(key, str(b.get("phone", "")), str(b.get("input", "")),
                             bool(b.get("new")), "SIM", True, app_id)
    return {"message": msg, "end": not cont}


# ---------- portal API ----------

class AppIn(BaseModel):
    name: str = Field(min_length=2, max_length=24)
    team: str = Field(min_length=2, max_length=60)
    contact: str = Field(min_length=3, max_length=100)
    url: str = Field(max_length=300)
    format: str = "gateway"


class AppUpdate(BaseModel):
    name: str | None = Field(None, min_length=2, max_length=24)
    url: str | None = Field(None, max_length=300)
    format: str | None = None


def public(a: sqlite3.Row) -> dict:
    return {k: a[k] for k in ("id", "name", "team", "contact", "url", "format", "option", "status")}


async def validate(url: str | None, fmt: str | None):
    if fmt is not None and fmt not in FORMATS:
        raise HTTPException(422, f"format must be one of {', '.join(FORMATS)}")
    if url is not None:
        try:
            await check_url(url)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None


def owned(app_id: str, secret: str) -> sqlite3.Row:
    a = get_app(app_id)
    if a is None or not hmac.compare_digest(a["secret"], secret):
        raise HTTPException(404, "No app with that ID and secret")
    return a


def next_option() -> str:
    used = {r[0] for r in db.execute("select option from apps where option is not null")}
    n = 0
    while str(n) in used:
        n += 1
    return str(n)


# ponytail: no rate limit and no review: registering goes straight onto the menu; admin can disable.
# Menu text grows with each app; paginate the root menu if it nears ~160 chars.
@app.post("/api/apps", status_code=201)
async def register(body: AppIn):
    await validate(body.url, body.format)
    app_id, secret = secrets.token_hex(4), secrets.token_hex(32)
    # no await between picking the option and inserting it, so one process can't hand it out twice
    db.execute(
        "insert into apps(id, name, team, contact, url, format, secret, option, status, created_at)"
        " values (?,?,?,?,?,?,?,?,'live',?)",
        (app_id, body.name.strip(), body.team.strip(), body.contact.strip(), body.url.strip(),
         body.format, secret, next_option(), datetime.now(UTC).isoformat(timespec="seconds")),
    )
    return {**public(get_app(app_id)), "secret": secret}


@app.get("/api/apps/{app_id}")
async def my_app(app_id: str, x_app_secret: str = Header()):
    return public(owned(app_id, x_app_secret))


@app.patch("/api/apps/{app_id}")
async def update_app(app_id: str, body: AppUpdate, x_app_secret: str = Header()):
    owned(app_id, x_app_secret)
    await validate(body.url, body.format)
    changes = {k: v.strip() for k, v in body.model_dump(exclude_none=True).items()}
    for k, v in changes.items():  # k is a validated model field name
        db.execute(f"update apps set {k} = ? where id = ?", (v, app_id))
    return public(get_app(app_id))


def admin(authorization: str) -> None:
    if not ADMIN_TOKEN or not hmac.compare_digest(authorization, f"Bearer {ADMIN_TOKEN}"):
        raise HTTPException(401)


@app.get("/api/admin/apps")
async def admin_list(authorization: str = Header("")):
    admin(authorization)
    rows = db.execute("select * from apps order by created_at").fetchall()
    return [{**public(a), "created_at": a["created_at"]} for a in rows]


class Approve(BaseModel):
    option: str = Field(pattern=r"^\d{1,2}$")


@app.post("/api/admin/apps/{app_id}/live")
async def admin_live(app_id: str, body: Approve, authorization: str = Header("")):
    admin(authorization)
    if get_app(app_id) is None:
        raise HTTPException(404)
    taken = db.execute("select id from apps where option = ? and id != ?", (body.option, app_id)).fetchone()
    if taken:
        raise HTTPException(409, f"Option {body.option} is taken by {taken['id']}")
    db.execute("update apps set status = 'live', option = ? where id = ?", (body.option, app_id))
    return public(get_app(app_id))


@app.post("/api/admin/apps/{app_id}/{status}")
async def admin_status(app_id: str, status: str, authorization: str = Header("")):
    admin(authorization)
    if status not in ("sandbox", "disabled") or get_app(app_id) is None:
        raise HTTPException(404)
    db.execute("update apps set status = ?, option = null where id = ?", (status, app_id))
    return public(get_app(app_id))


# ---------- pages ----------

@app.get("/")
async def portal():
    return FileResponse(HERE / "static" / "index.html")


@app.get("/admin")
async def admin_page():
    return FileResponse(HERE / "static" / "admin.html")


@app.get("/simulator")
async def simulator_redirect():
    return RedirectResponse("/#top")


@app.get("/agent.md")
async def agent_prompt():
    return FileResponse(HERE / "static" / "agent.md", media_type="text/markdown; charset=utf-8")


@app.get("/api/info")
async def info():
    return {"service_code": SERVICE_CODE, "menu": root_menu()}


@app.get("/health")
async def health():
    return {"status": "ok", "apps": len(live_apps())}
