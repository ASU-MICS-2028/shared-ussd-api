# Shared USSD gateway

One USSD short code (`*920*260#`, through Nalo) shared by several class projects. People dial it and see a menu of team apps. When they pick one, the gateway passes the rest of the session to that team's own endpoint.

**Teams: start at https://ussd.mesorablocks.online.** The portal has the full docs. You register your endpoint there, test it in the simulator, and change it later. You don't need to touch this repo.

1. Register your endpoint. You get an app ID and a secret. Your app starts in *sandbox*, which only the simulator can reach.
2. Test it in the simulator with your app ID.
3. Ask the gateway owner to put it live. You get a menu number, and people can also dial straight to you with `*920*260*N#`.

You can keep an existing Africa's Talking or Nalo endpoint as it is; pick its format when you register.

## How it works

```
Phone ─▶ Nalo ─▶ POST /ussd/nalo/<token> ─▶ root menu (live apps)
                                          └▶ the chosen app's URL, in its format, signed with its secret
```

- `gateway/main.py` holds everything: the Nalo adapter, the session router, the per-app formats (`gateway`, `africastalking`, `nalo`), and the portal and admin API.
- `gateway/static/` holds the portal (`/`) and the admin page (`/admin`).
- Apps are stored in SQLite at `DB_PATH` on a volume. Sessions are kept in memory, so run one instance only.
- The portal only accepts public `https` URLs, so the gateway can't be pointed at internal addresses on the server.

## Settings

| Variable | Purpose |
|---|---|
| `NALO_PATH_TOKEN` | Random token in the callback URL given to Nalo (`/ussd/nalo/<token>`). Nalo doesn't sign its requests, so this token is what stops other people from posting fake sessions with any phone number. |
| `ADMIN_TOKEN` | Unlocks `/admin`, where you put apps live, move them back to sandbox, or disable them. |
| `SERVICE_CODE` | `*920*260#`. Enables direct dial (`*920*260*N#`). |
| `DB_PATH` | Default `/data/gateway.db`. |
| `MENU_TITLE` | First line of the root menu. Default: `Choose a service`. |
| `APP_TIMEOUT_SECONDS` | How long to wait for an app. Default: 4. |
| `DEBUG_NALO` | `1` logs the shape of each Nalo request (field names, `MSGTYPE`, `USERDATA`), never the phone number. |
| `ALLOW_PRIVATE_URLS` | `1` allows `http://` and private addresses. Local development only. |

## Development

```bash
DB_PATH=./dev.db ALLOW_PRIVATE_URLS=1 ADMIN_TOKEN=dev \
  uv run --python 3.12 --with-requirements requirements.txt uvicorn gateway.main:app --reload
uv run --python 3.12 --with-requirements requirements.txt --with pytest pytest -q
```
