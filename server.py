"""MCP server for the smart-home stand.

Tools: stand_status, stand_climate, stand_set, stand_scene. Any MCP client (Claude Code, Claude Desktop, a bot)
can read the sensors and switch the stand's devices through them.

Run:
    python server.py                      # stdio: for Claude Code / Claude Desktop
    python server.py --http --host 0.0.0.0 --port 8765   # for everyone on the network: http://<address>:8765/mcp

With STAND_MCP_TOKEN set (or --token), the network server only answers requests that carry
"Authorization: Bearer <token>"; without it, anyone who can reach the port can switch the stand.

Behind a reverse proxy on a server (nginx with https in front, see server_site/README.md): add --public
(or STAND_MCP_PUBLIC=1). It accepts the proxy's Host header and refuses to start without a token.

The stand itself: STAND_URL=http://<ESP32 address> (+ STAND_TOKEN) for the real one, STAND_MQTT=1 for
the stand behind an MQTT broker; without them a simulated stand is used. Devices and scenes are in
devices.json (STAND_CONFIG).
"""
import argparse
import hmac
import os

from mcp.server.mcpserver import MCPServer

from stand import Home, StandError

mcp = MCPServer("smart-stand", instructions="Стенд умного дома: датчики, свет по комнатам, вентилятор, "
                "розетка, сирена, замок двери. Сначала stand_status, потом stand_set / stand_scene.")
_home = None


def home():
    global _home
    if _home is None:
        _home = Home()
    return _home


def _safe(fn, *args):
    try:
        return fn(*args)
    except StandError as e:
        return {"online": "не отвечает" not in str(e), "error": str(e)}


@mcp.tool()
def stand_status() -> dict:
    """Состояние стенда умного дома: датчики (температура temp °C, влажность hum %, движение motion,
    газ gas, освещённость light), все устройства (свет по комнатам, вентилятор, розетка, сирена,
    замок двери: on/off, для замка locked) и список сценариев. Вызывай перед ответом на вопросы
    «что включено», «какая температура», «закрыта ли дверь».

    Returns {online, mode: "simulator"|"esp32"|"arduino"|"mqtt", sensors{...}, devices[{id, name, kind, on}], scenes{id: название}}.
    mode="simulator" — железа нет, стенд имитируется (так и скажи, если спросят).
    """
    return _safe(home().status)


@mcp.tool()
def stand_climate() -> dict:
    """Влажность и температура с датчика стенда (DHT11). Вызывай на вопросы «какая влажность»,
    «сухо ли в комнате», «сколько градусов».

    Returns {online, mode, sensor_ok, humidity_pct, temperature_c, humidity: "сухо"|"норма"|"влажно",
    temperature: "прохладно"|"комфортно"|"жарко", age_sec — сколько секунд назад снято значение}
    или {error}. Норма влажности 30–60 %. mode="simulator" — значения придуманы, железа нет.
    """
    return _safe(home().climate)


@mcp.tool()
def stand_set(device: str, on: bool) -> dict:
    """Включить (on=true) или выключить (on=false) устройство стенда.

    device — id из stand_status (light_living, light_kitchen, light_bedroom, light_yard, fan,
    socket, siren, door) или название/синоним по-русски или по-кыргызски («кухня», «ашкана»,
    «желдеткич», «эшик»). «all» / «все» / «баары» — весь свет, вентилятор и розетка сразу
    (при выключении ещё и сирена; замок «all» не трогает).
    Замок двери: on=true — закрыть, on=false — открыть.

    Returns {changed[{id, name, on}]} или {error} (нет такого устройства, стенд не отвечает).
    """
    return _safe(home().set, device, on)


@mcp.tool()
def stand_scene(name: str) -> dict:
    """Запустить сценарий — несколько действий одной командой. Сценарии (id или название):
    leave «Ухожу из дома» (всё выключить, дверь закрыть), home «Я дома», night «Ночь»,
    morning «Утро», alarm «Тревога» (сирена и весь свет), calm «Отбой тревоги».
    Точный список — в stand_status.scenes.

    Returns {scene, name, changed[{id, name, on}]} или {error}.
    """
    return _safe(home().scene, name)


class TokenGate:
    """Lets an HTTP request through only with "Authorization: Bearer <token>"."""

    def __init__(self, app, token):
        self.app = app
        self.want = ("Bearer " + token).encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            got = dict(scope["headers"]).get(b"authorization", b"")
            if not hmac.compare_digest(got, self.want):
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"application/json")]})
                await send({"type": "http.response.body", "body": b'{"error": "token required"}'})
                return
        await self.app(scope, receive, send)


def serve_http(host, port, token=None, public=False):
    import uvicorn
    from mcp.server.transport_security import TransportSecuritySettings

    # Reached by address from other machines, or through a proxy under the site's own name:
    # the "Host must be localhost" check does not apply
    open_lan = public or host not in ("127.0.0.1", "localhost", "::1")
    security = TransportSecuritySettings(enable_dns_rebinding_protection=False) if open_lan else None
    app = mcp.streamable_http_app(host=host, transport_security=security)
    if token:
        app = TokenGate(app, token)
    uvicorn.run(app, host=host, port=port, log_level="warning")


def main():
    ap = argparse.ArgumentParser(description="MCP server for the smart-home stand")
    ap.add_argument("--http", action="store_true", help="serve over HTTP instead of stdio")
    ap.add_argument("--host", default="127.0.0.1", help="HTTP address to listen on (0.0.0.0 = the whole local network)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--token", default=os.environ.get("STAND_MCP_TOKEN") or None,
                    help="require this token from HTTP clients (default: STAND_MCP_TOKEN, none = open)")
    ap.add_argument("--public", action="store_true", default=os.environ.get("STAND_MCP_PUBLIC") == "1",
                    help="served to the internet through a reverse proxy: a token is required")
    args = ap.parse_args()
    if args.public and not args.token:
        raise SystemExit("STAND_MCP_TOKEN не задан: открытый в интернет MCP-сервер управляет реле "
                         "и без токена не запускается")
    if args.http or args.public:
        serve_http(args.host, args.port, args.token, args.public)
    else:
        mcp.run()


if __name__ == "__main__":
    main()
