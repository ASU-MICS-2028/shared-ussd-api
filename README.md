# USSD gateway

One USSD short code, shared by several class projects. People dial the code and get a menu:

```
Choose a service
0. AutoCare
1. Air Quality Watch
2. AgroConnect
```

When they pick a number, the gateway hands the rest of the session to that team's app. Each team only builds a small `/ussd` endpoint in their own backend. You never deal with the USSD provider.

Dialling `*920*55*0#` (the code plus your option number) skips the menu and goes straight to your app.

## Add your app

1. Point the gateway at a USSD endpoint in your backend. If you already have one built for a provider, keep it as it is and set `format` to match it:

   | `format` | Your endpoint already speaks |
   |---|---|
   | `gateway` (default) | Our JSON contract, below. Use this for new endpoints. |
   | `africastalking` | Africa's Talking: form post with `sessionId`, `serviceCode`, `phoneNumber`, `text` (cumulative, e.g. `1*2`); replies with `CON …` or `END …` |
   | `nalo` | Nalo: JSON with `USERID`, `MSISDN`, `USERDATA`, `MSGTYPE`; replies with `MSG` and `MSGTYPE` |

   Under every format, your endpoint sees only what users type after picking your app, as though they had dialled you directly.
2. Open a PR that adds your app to `apps.yaml`:
   ```yaml
   - option: 1               # next free number
     id: air-watch           # lowercase, no spaces
     name: Air Quality Watch # what shows on the menu (keep it short)
     url: https://your-backend.example.com/ussd
     format: africastalking  # leave out for the gateway contract
   ```
3. Ask the gateway owner for your secret. They store it on the gateway as `SECRET_AIR_WATCH` and send it to you privately. Your app shows on the menu only once the secret is set.
4. Test it with the simulator at `https://<gateway>/simulator`. It works without dialling anything.

## The contract (`format: gateway`)

For every screen, the gateway `POST`s JSON to your `url`:

```json
{
  "session_id": "nalo:8f2c…",
  "phone": "233201234567",
  "network": "MTN",
  "input": "2",
  "path": ["1", "2"],
  "simulated": false
}
```

- `path` holds everything the user has typed since entering *your* app. It is `[]` on your first screen. Route on it the same way you would route a URL: `[]` is your main menu, `["1"]` means they picked 1, and so on.
- `input` is the last item in `path`, or `""` when `path` is empty.
- `simulated: true` means the request came from the browser simulator, where anyone can type any phone number. Don't send real SMS messages or make real bookings on the strength of it.

You reply with:

```json
{ "message": "Pick a service:\n1. Brakes\n2. Battery", "end": false }
```

Set `"end": true` on the last screen. The user's phone then shows the message and closes the session.

### Rules

- **Reply within 4 seconds.** If your app is slower, down, or returns anything other than a 200 with valid JSON, the gateway shows "<Your app> is not available right now" and ends the session.
- **Keep each `message` under about 160 characters.** Some networks cut off longer text.
- **Sessions expire** after about 3 minutes of inactivity.

### Verify that a request really came from the gateway

Each request carries these headers, whatever its format. Existing provider endpoints can ignore them at first, but should check them before going live. `X-USSD-Simulated: 1` marks simulator traffic.

- `X-USSD-Timestamp`: Unix seconds.
- `X-USSD-Signature`: hex HMAC-SHA256 of `timestamp + "." + raw body`, signed with your secret.

Reject a request if the signature doesn't match, or if the timestamp is more than 5 minutes old.

```python
import hashlib, hmac, time

def is_from_gateway(secret: bytes, timestamp: str, signature: str, raw_body: bytes) -> bool:
    if abs(time.time() - int(timestamp)) > 300:
        return False
    expected = hmac.new(secret, timestamp.encode() + b"." + raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)
```

```js
const crypto = require("crypto");
function isFromGateway(secret, timestamp, signature, rawBody) {
  if (Math.abs(Date.now() / 1000 - Number(timestamp)) > 300) return false;
  const expected = crypto.createHmac("sha256", secret).update(`${timestamp}.${rawBody}`).digest("hex");
  return expected.length === signature.length &&
    crypto.timingSafeEqual(Buffer.from(expected), Buffer.from(signature));
}
```

Verify against the raw body bytes, before you parse the JSON.

### Minimal example (FastAPI)

```python
@app.post("/ussd")
async def ussd(request: Request):
    raw = await request.body()
    h = request.headers
    if not is_from_gateway(SECRET, h["X-USSD-Timestamp"], h["X-USSD-Signature"], raw):
        raise HTTPException(401)
    path = (await request.json())["path"]
    if path == []:
        return {"message": "Air Quality Watch\n1. Today's AQI\n2. Alerts", "end": False}
    if path == ["1"]:
        return {"message": "Accra AQI: 87 (moderate)", "end": True}
    return {"message": "Invalid choice.", "end": True}
```

## Running the gateway

```bash
uv run --python 3.12 --with-requirements requirements.txt uvicorn gateway.main:app --reload
uv run --python 3.12 --with-requirements requirements.txt --with pytest pytest -q
```

Settings come from environment variables:

| Variable | Purpose |
|---|---|
| `NALO_PATH_TOKEN` | Random token in the callback URL given to Nalo: `https://<gateway>/ussd/nalo/<token>`. Without it, anyone could pretend to be Nalo. |
| `SECRET_<ID>` | One per app, used to sign requests to it. An app with no secret is hidden from the menu. |
| `SERVICE_CODE` | The short code, e.g. `*920*55#`. Enables direct dial (`*920*55*0#`). |
| `MENU_TITLE` | First line of the root menu. Default: `Choose a service`. |
| `APP_TIMEOUT_SECONDS` | How long to wait for an app. Default: 4. |
| `SIMULATOR_ENABLED` | `1` (default) serves `/simulator`. Set to `0` to turn it off. |
| `DEBUG_NALO` | `1` logs the shape of each Nalo request (field names, `MSGTYPE`, `USERDATA`, never the phone number). Use it only to check the provider format, then turn it off. |

Sessions are kept in memory, so run one instance only.
