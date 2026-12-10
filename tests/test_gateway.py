import json
import os
import tempfile
from pathlib import Path

import httpx
import pytest

APPS = Path(tempfile.mkdtemp()) / "apps.yaml"
APPS.write_text(
    "apps:\n"
    "  - {option: 0, id: autocare, name: AutoCare, url: http://autocare/ussd}\n"
    "  - {option: 1, id: air-watch, name: Air Quality Watch, url: http://air/ussd}\n"
    "  - {option: 2, id: nosecret, name: Hidden, url: http://x/ussd}\n"
    "  - {option: 3, id: agro, name: AgroConnect, url: http://at/ussd, format: africastalking}\n"
    "  - {option: 4, id: legacy, name: Legacy, url: http://nalo/ussd, format: nalo}\n"
)
os.environ.update(
    APPS_FILE=str(APPS), SECRET_AUTOCARE="s1", SECRET_AIR_WATCH="s2", SECRET_AGRO="s3", SECRET_LEGACY="s4",
    SERVICE_CODE="*920*55#", NALO_PATH_TOKEN="tok",
)

from fastapi.testclient import TestClient  # noqa: E402

from gateway import main  # noqa: E402

calls = []


def fake_app(request: httpx.Request) -> httpx.Response:
    if request.url.host == "at":
        form = dict(x.split("=", 1) for x in request.content.decode().split("&"))
        form = {k: v.replace("%2A", "*").replace("%23", "#") for k, v in form.items()}
        calls.append((request, form))
        return httpx.Response(200, text="END Done" if form["text"] == "1*2" else f"CON at={form['text']}")
    body = json.loads(request.content)
    calls.append((request, body))
    if request.url.host == "nalo":
        return httpx.Response(200, json={"MSG": f"N {body['USERDATA']}", "MSGTYPE": body["USERDATA"] != "9"})
    if request.url.host == "air":
        return httpx.Response(500)
    if body["path"] == ["9"]:
        return httpx.Response(200, json={"message": "Bye", "end": True})
    return httpx.Response(200, json={"message": f"AC path={body['path']}"})


main.client = httpx.AsyncClient(transport=httpx.MockTransport(fake_app))
c = TestClient(main.app)


def nalo(text, new=False, sid="S1"):
    r = c.post("/ussd/nalo/tok", json={"USERID": "U", "MSISDN": "233201", "USERDATA": text,
                                       "MSGTYPE": new, "SESSIONID": sid})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture(autouse=True)
def reset():
    main.sessions.clear()
    calls.clear()


def test_root_menu_lists_apps_with_secrets_only():
    r = nalo("*920*55#", new=True)
    assert r["MSGTYPE"] is True
    assert "0. AutoCare" in r["MSG"] and "1. Air Quality Watch" in r["MSG"]
    assert "Hidden" not in r["MSG"]


def test_pick_app_then_forward_path_signed():
    nalo("*920*55#", new=True)
    assert nalo("0")["MSG"] == "AC path=[]"
    assert nalo("3")["MSG"] == "AC path=['3']"
    req, body = calls[-1]
    assert body["input"] == "3" and body["phone"] == "233201" and body["simulated"] is False
    ts = req.headers["X-USSD-Timestamp"]
    assert req.headers["X-USSD-Signature"] == main.sign(b"s1", ts, req.content)


def test_app_ending_session_closes_it():
    nalo("*920*55#", new=True)
    nalo("0")
    r = nalo("9")
    assert r == {"USERID": "U", "MSISDN": "233201", "MSG": "Bye", "MSGTYPE": False}
    assert not main.sessions


def test_direct_dial_into_app():
    assert nalo("*920*55*0*4#", new=True)["MSG"] == "AC path=['4']"


def test_invalid_choice_and_failing_app():
    nalo("*920*55#", new=True)
    assert nalo("7")["MSG"].startswith("Invalid choice.")
    r = nalo("1")
    assert r["MSGTYPE"] is False and "not available" in r["MSG"]


def test_wrong_token_is_404():
    assert c.post("/ussd/nalo/nope", json={}).status_code == 404


def test_simulator_marks_simulated():
    c.post("/simulator/ussd", json={"session_id": "x", "input": "", "new": True})
    r = c.post("/simulator/ussd", json={"session_id": "x", "input": "0"}).json()
    assert r == {"message": "AC path=[]", "end": False}
    assert calls[-1][1]["simulated"] is True


def test_africastalking_app_gets_cumulative_text():
    nalo("*920*55#", new=True)
    assert nalo("3")["MSG"] == "at="
    assert nalo("1")["MSG"] == "at=1"
    r = nalo("2")
    assert r["MSG"] == "Done" and r["MSGTYPE"] is False
    assert calls[-1][1]["serviceCode"] == "*920*55#"


def test_nalo_app_gets_latest_input():
    assert nalo("*920*55*4#", new=True)["MSG"] == "N *920*55#"
    assert calls[-1][1]["MSGTYPE"] is True
    assert nalo("5")["MSG"] == "N 5" and calls[-1][1]["MSGTYPE"] is False
    assert nalo("9")["MSGTYPE"] is False
