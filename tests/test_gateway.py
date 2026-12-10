import asyncio
import json
import os
import tempfile
from pathlib import Path

import httpx
import pytest

os.environ.update(
    DB_PATH=str(Path(tempfile.mkdtemp()) / "test.db"), ALLOW_PRIVATE_URLS="1",
    SERVICE_CODE="*920*260#", NALO_PATH_TOKEN="tok", ADMIN_TOKEN="adm",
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
    if request.url.host == "down":
        return httpx.Response(500)
    if request.url.host == "nalo":
        return httpx.Response(200, json={"MSG": f"N {body['USERDATA']}", "MSGTYPE": body["USERDATA"] != "9"})
    if body["path"] == ["9"]:
        return httpx.Response(200, json={"message": "Bye", "end": True})
    return httpx.Response(200, json={"message": f"AC path={body['path']}"})


main.client = httpx.AsyncClient(transport=httpx.MockTransport(fake_app))
c = TestClient(main.app)
ADMIN = {"Authorization": "Bearer adm"}


def register(name, host, fmt="gateway", option=None):
    r = c.post("/api/apps", json={"name": name, "team": "Team", "contact": "t@x", "url": f"http://{host}/ussd", "format": fmt})
    assert r.status_code == 201, r.text
    a = r.json()
    if option is not None:
        assert c.post(f"/api/admin/apps/{a['id']}/live", json={"option": option}, headers=ADMIN).status_code == 200
    return a


@pytest.fixture(autouse=True)
def reset():
    main.db.execute("delete from apps")
    main.sessions.clear()
    calls.clear()
    global AC, AT, NL, DOWN, SANDBOX
    AC = register("AutoCare", "autocare", option="0")
    DOWN = register("Air Quality Watch", "down", option="1")
    AT = register("AgroConnect", "at", "africastalking", option="3")
    NL = register("Legacy", "nalo", "nalo", option="4")
    SANDBOX = register("Sandboxed", "autocare")
    c.post(f"/api/admin/apps/{SANDBOX['id']}/sandbox", headers=ADMIN)


def nalo(text, new=False, sid="S1"):
    r = c.post("/ussd/nalo/tok", json={"USERID": "U", "MSISDN": "233201", "USERDATA": text,
                                       "MSGTYPE": new, "SESSIONID": sid})
    assert r.status_code == 200, r.text
    return r.json()


def test_registering_goes_live_on_next_free_option():
    a = register("Fresh", "autocare")
    assert a["status"] == "live" and a["option"] == "2"  # 0, 1, 3, 4 are taken
    assert "2. Fresh" in nalo("*920*260#", new=True)["MSG"]
    assert register("Fresher", "autocare")["option"] == "5"


def test_root_menu_lists_live_apps_only():
    r = nalo("*920*260#", new=True)
    assert r["MSGTYPE"] is True
    assert "0. AutoCare" in r["MSG"] and "1. Air Quality Watch" in r["MSG"]
    assert "Sandboxed" not in r["MSG"]


def test_pick_app_then_forward_path_signed():
    nalo("*920*260#", new=True)
    assert nalo("0")["MSG"] == "AC path=[]"
    assert nalo("3")["MSG"] == "AC path=['3']"
    req, body = calls[-1]
    assert body["input"] == "3" and body["phone"] == "233201" and body["simulated"] is False
    ts = req.headers["X-USSD-Timestamp"]
    assert req.headers["X-USSD-Signature"] == main.sign(AC["secret"].encode(), ts, req.content)


def test_app_ending_session_closes_it():
    nalo("*920*260#", new=True)
    nalo("0")
    assert nalo("9") == {"USERID": "U", "MSISDN": "233201", "MSG": "Bye", "MSGTYPE": False}
    assert not main.sessions


def test_direct_dial_into_app():
    assert nalo("*920*260*0*4#", new=True)["MSG"] == "AC path=['4']"


def test_real_nalo_first_request_has_no_hash():
    # captured from a live dial on 2026-12-10: USERDATA='*920*260', MSGTYPE=True
    assert "0. AutoCare" in nalo("*920*260", new=True)["MSG"]
    assert nalo("*920*260*0", new=True, sid="S2")["MSG"] == "AC path=[]"


def test_invalid_choice_and_failing_app():
    nalo("*920*260#", new=True)
    assert nalo("7")["MSG"].startswith("Invalid choice.")
    r = nalo("1")
    assert r["MSGTYPE"] is False and "not available" in r["MSG"]


def test_wrong_token_is_404():
    assert c.post("/ussd/nalo/nope", json={}).status_code == 404


def test_africastalking_app_gets_cumulative_text():
    nalo("*920*260#", new=True)
    assert nalo("3")["MSG"] == "at="
    assert nalo("1")["MSG"] == "at=1"
    r = nalo("2")
    assert r["MSG"] == "Done" and r["MSGTYPE"] is False
    assert calls[-1][1]["serviceCode"] == "*920*260#"


def test_nalo_app_gets_latest_input():
    assert nalo("*920*260*4#", new=True)["MSG"] == "N *920*260#"
    assert calls[-1][1]["MSGTYPE"] is True
    assert nalo("5")["MSG"] == "N 5" and calls[-1][1]["MSGTYPE"] is False
    assert nalo("9")["MSGTYPE"] is False


def test_simulator_reaches_sandbox_app_by_id():
    c.post("/simulator/ussd", json={"session_id": "x", "new": True, "app_id": SANDBOX["id"]})
    r = c.post("/simulator/ussd", json={"session_id": "x", "input": "2"}).json()
    assert r == {"message": "AC path=['2']", "end": False}
    assert calls[-1][1]["simulated"] is True
    assert calls[-1][0].headers["X-USSD-Simulated"] == "1"


def test_owner_can_edit_with_secret_only():
    url = f"/api/apps/{SANDBOX['id']}"
    assert c.get(url, headers={"X-App-Secret": "wrong"}).status_code == 404
    r = c.patch(url, json={"url": "http://nalo/ussd", "format": "nalo"}, headers={"X-App-Secret": SANDBOX["secret"]})
    assert r.status_code == 200 and r.json()["format"] == "nalo"
    assert "secret" not in r.json()
    assert c.patch(url, json={"format": "soap"}, headers={"X-App-Secret": SANDBOX["secret"]}).status_code == 422


def test_admin_required_and_options_unique():
    assert c.get("/api/admin/apps").status_code == 401
    r = c.post(f"/api/admin/apps/{SANDBOX['id']}/live", json={"option": "0"}, headers=ADMIN)
    assert r.status_code == 409
    c.post(f"/api/admin/apps/{AC['id']}/disabled", headers=ADMIN)
    assert "AutoCare" not in nalo("*920*260#", new=True)["MSG"]


def test_private_urls_refused(monkeypatch):
    monkeypatch.setattr(main, "ALLOW_PRIVATE_URLS", False)
    for url in ("http://example.com/ussd", "https://127.0.0.1/ussd", "https://10.0.0.5/ussd", "https://[::1]/x"):
        with pytest.raises(ValueError):
            asyncio.run(main.check_url(url))
    r = c.post("/api/apps", json={"name": "Evil", "team": "Team", "contact": "t@x", "url": "https://169.254.169.254/"})
    assert r.status_code == 422


def test_pages_and_agent_prompt():
    for path in ("/", "/admin", "/static/portal.js", "/static/style.css"):
        assert c.get(path).status_code == 200, path
    r = c.get("/agent.md")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/markdown")
    assert "X-USSD-Signature" in r.text
