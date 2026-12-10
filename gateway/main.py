"""Shared USSD gateway: one Nalo callback URL, many team apps behind a root menu.

The provider talks to us; we talk to each team's app in one small JSON contract
(see README). Sessions live in memory.
"""

import hashlib
import hmac
import json
import logging
import os
import re
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx
import yaml
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse

log = logging.getLogger("ussd")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

HERE = Path(__file__).parent
APPS_FILE = Path(os.environ.get("APPS_FILE", HERE.parent / "apps.yaml"))
APP_TIMEOUT = float(os.environ.get("APP_TIMEOUT_SECONDS", "4"))
SESSION_TTL = 180  # Nalo drops idle sessions after ~3 minutes
MENU_TITLE = os.environ.get("MENU_TITLE", "Choose a service")
SERVICE_CODE = os.environ.get("SERVICE_CODE", "")  # e.g. *920*55#, enables *920*55*0# direct dial
NALO_TOKEN = os.environ.get("NALO_PATH_TOKEN", "")
SIMULATOR = os.environ.get("SIMULATOR_ENABLED", "1") == "1"
DEBUG_NALO = os.environ.get("DEBUG_NALO", "0") == "1"
FORMATS = ("gateway", "africastalking", "nalo")


def load_apps() -> dict[str, dict]:
    apps = {}
    for a in yaml.safe_load(APPS_FILE.read_text())["apps"]:
        if not a.get("enabled", True):
            continue
        env = "SECRET_" + re.sub(r"\W", "_", a["id"]).upper()
        secret = os.environ.get(env)
        if not secret:
            log.warning("app %s hidden from menu: %s is not set", a["id"], env)
            continue
        if a.get("format", "gateway") not in FORMATS:
            raise ValueError(f"app {a['id']}: format must be one of {FORMATS}")
        if str(a["option"]) in apps:
            raise ValueError(f"app {a['id']}: option {a['option']} is already taken")
        apps[str(a["option"])] = {**a, "secret": secret.encode()}
    return apps


APPS = load_apps()
# ponytail: in-memory sessions, one process only; move to Redis if we ever run replicas
sessions: dict[str, dict] = {}
client = httpx.AsyncClient(timeout=APP_TIMEOUT)

app = FastAPI(title="USSD gateway", docs_url=None, redoc_url=None)


def root_menu(prefix: str = "") -> str:
    lines = [f"{o}. {APPS[o]['name']}" for o in sorted(APPS, key=lambda o: (len(o), o))]
    return prefix + MENU_TITLE + "\n" + "\n".join(lines)


def dial_extension(text: str) -> list[str]:
    """'*920*55*0*2#' with SERVICE_CODE '*920*55#' -> ['0', '2']."""
    if not SERVICE_CODE or not (text.startswith("*") and text.endswith("#")):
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


async def call_app(a: dict, key: str, s: dict, phone: str, network: str, simulated: bool):
    fmt = a.get("format", "gateway")
    body, ctype = encode_request(fmt, key, s, phone, network, simulated)
    ts = str(int(time.time()))
    try:
        r = await client.post(
            a["url"],
            content=body,
            headers={
                "Content-Type": ctype,
                "X-USSD-Timestamp": ts,
                "X-USSD-Signature": sign(a["secret"], ts, body),
                "X-USSD-Simulated": "1" if simulated else "0",
            },
        )
        r.raise_for_status()
        return decode_response(fmt, r)
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        log.warning("app %s failed: %s", a["id"], type(e).__name__)
        return f"{a['name']} is not available right now. Please try again later.", False


async def handle(key: str, phone: str, text: str, new: bool, network: str, simulated: bool):
    """Returns (message, continue_session)."""
    now = time.monotonic()
    for k in [k for k, v in sessions.items() if now - v["seen"] > SESSION_TTL]:
        del sessions[k]

    text = (text or "").strip()
    s = None if new else sessions.get(key)
    if s is None:
        s = sessions[key] = {"app": None, "path": [], "seen": now}
        picks = dial_extension(text)
        if not picks:
            return root_menu(), True
        text, s["path"] = picks[0], picks[1:]
    else:
        s["seen"] = now
        if s["app"] is None:
            pass  # text is the root-menu choice
        else:
            s["path"].append(text)

    if s["app"] is None:
        if text not in APPS:
            return root_menu("Invalid choice.\n"), True
        s["app"] = text

    msg, cont = await call_app(APPS[s["app"]], key, s, phone, network, simulated)
    if not cont:
        sessions.pop(key, None)
    return msg, cont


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
    if not SIMULATOR:
        raise HTTPException(404)
    b = await request.json()
    key = "sim:" + str(b.get("session_id", ""))
    msg, cont = await handle(key, str(b.get("phone", "")), str(b.get("input", "")),
                             bool(b.get("new")), "SIM", True)
    return {"message": msg, "end": not cont}


@app.get("/simulator")
async def simulator_page():
    if not SIMULATOR:
        raise HTTPException(404)
    return FileResponse(HERE / "simulator.html")


@app.get("/health")
async def health():
    return {"status": "ok", "apps": len(APPS)}
