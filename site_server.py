"""The stand's site on this computer: the page, the relays, and the API an AI connects through.

One port (8080 by default) serves everything:

    /                    the page: humidity, temperature, chart, relay buttons, "Подключить ИИ"
    /state /history /set the page's own calls (and what stand.py's Esp32Stand speaks)
    /keys                API keys: created and deleted only from this computer (http://localhost:8080)
    /api/...             plain HTTP API for an AI or a script, "Authorization: Bearer <key>"
    /mcp                 the MCP server (the tools of server.py) under the same key

The data comes from stand.py: the board on USB (STAND_SERIAL), another stand (STAND_URL) or the simulator.

    .venv/bin/python site_server.py --port 8080      # http://localhost:8080

With MQTT_HOST set (see mqtt.env) it is also the stand's MQTT bridge: it publishes the readings and
the relays under ilim/stand/... and switches a relay on "ON"/"OFF" in ilim/stand/relay/N/set.
PUBLIC_URL=https://... tells the page the address the site has on the internet, if it has one.
"""
import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import threading
import time
from urllib.parse import urlparse

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from stand import Home, StandError

HERE = os.path.dirname(os.path.abspath(__file__))
RELAYS = 4
STEP_S = 30
HISTORY = 120
KEYS_FILE = os.environ.get("STAND_KEYS", os.path.join(HERE, "api_keys.json"))
MAX_KEYS = 20


class Site:
    def __init__(self):
        self.home = Home()
        self.started = time.time()
        self.hum, self.temp = [], []
        self.lock = threading.Lock()
        self.bridge = None
        by_channel = {d["channel"]: d for d in self.home.config.devices}
        self.names = [by_channel.get(i + 1, {}).get("name", f"Реле {i + 1}") for i in range(RELAYS)]
        self.kinds = [by_channel.get(i + 1, {}).get("kind", "") for i in range(RELAYS)]

    def state(self, host):
        raw = self.home.stand.read()
        s = raw["sensors"]
        ok = raw.get("sensor_ok", True) and s.get("hum") is not None
        age = raw.get("age_sec")
        return {"temp": s.get("temp"), "hum": s.get("hum"),
                "ch": [int(bool(raw["channels"].get(i + 1, False))) for i in range(RELAYS)],
                "sensor_ok": ok, "age_ms": int(age * 1000) if age is not None else None,
                "uptime_s": int(time.time() - self.started), "rssi": 0, "ip": host,
                "token": False, "mode": self.home.stand.mode,
                "names": self.names, "kinds": self.kinds,
                "scenes": {k: v.get("name", k) for k, v in self.home.config.scenes.items()},
                "mqtt": self.bridge.client.is_connected() if self.bridge and self.bridge.running else None}

    def on_usb(self):
        """False when the board is reached through the broker: it is on Wi-Fi by itself, the cable is out."""
        return getattr(self.home.stand, "on_usb", lambda: True)()

    def write(self, changes):
        self.home.stand.write(changes)
        self.changed()

    def changed(self):
        """A relay was switched: tell the broker now, not at the next tick."""
        if self.bridge and self.bridge.running and self.bridge.client.is_connected():
            self.bridge.publish()

    def record(self):
        while True:
            try:
                s = self.home.stand.read()["sensors"]
                with self.lock:
                    self.hum = (self.hum + [s.get("hum")])[-HISTORY:]
                    self.temp = (self.temp + [s.get("temp")])[-HISTORY:]
            except StandError:
                pass
            time.sleep(STEP_S)


class Keys:
    """API keys for /api and /mcp. Only a hash of each key is kept: the key itself is shown once."""

    def __init__(self, path=KEYS_FILE):
        self.path, self.lock, self.saved = path, threading.Lock(), 0.0
        try:
            with open(path, encoding="utf-8") as f:
                self.items = json.load(f)["keys"]
        except (OSError, ValueError, KeyError):
            self.items = []

    def _save(self):
        tmp = self.path + ".tmp"
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            json.dump({"keys": self.items}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)
        self.saved = time.time()

    @staticmethod
    def _hash(key):
        return hashlib.sha256(key.encode()).hexdigest()

    def public(self):
        with self.lock:
            return [{k: i.get(k) for k in ("id", "name", "prefix", "created", "last_used")} for i in self.items]

    def create(self, name):
        key = "ilim_" + secrets.token_urlsafe(30)
        item = {"id": secrets.token_hex(4), "name": name, "prefix": key[:9], "hash": self._hash(key),
                "created": int(time.time()), "last_used": None}
        with self.lock:
            if len(self.items) >= MAX_KEYS:
                raise ValueError(f"ключей уже {MAX_KEYS}: удалите лишние")
            self.items.append(item)
            self._save()
        return dict({k: item[k] for k in ("id", "name", "prefix", "created", "last_used")}, key=key)

    def delete(self, key_id):
        with self.lock:
            before = len(self.items)
            self.items = [i for i in self.items if i["id"] != key_id]
            if len(self.items) != before:
                self._save()
            return len(self.items) != before

    def check(self, key):
        if not key:
            return False
        h = self._hash(key)
        with self.lock:
            hit = None
            for i in self.items:  # every hash is compared: the time taken does not point at a key
                if hmac.compare_digest(i["hash"], h):
                    hit = i
            if hit:
                hit["last_used"] = int(time.time())
                if time.time() - self.saved > 60:
                    self._save()
            return hit is not None

    def bearer(self, header):
        return header.startswith("Bearer ") and self.check(header[7:].strip())


class MqttBridge:
    """Publishes the stand to an MQTT broker and takes relay commands from it.

    Works only while the board is on this computer's USB. With the cable out the board talks to the broker
    itself, and this bridge leaves the broker so the two do not answer for one stand."""
    BASE = "ilim/stand"
    EVERY_S = 5
    running = False

    def __init__(self, site):
        import paho.mqtt.client as mqtt
        self.site, self.last = site, None
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="ilim-stand-bridge")
        self.client.username_pw_set(os.environ.get("MQTT_USER"), os.environ.get("MQTT_PASSWORD"))
        if os.environ.get("MQTT_TLS", "1") == "1":
            self.client.tls_set()  # the system's CA list: Let's Encrypt is in it
        self.client.will_set(self.BASE + "/availability", "offline", qos=1, retain=True)
        self.client.on_connect = self.connected
        self.client.on_message = self.command
        self.client.reconnect_delay_set(1, 30)

    def start(self):
        threading.Thread(target=self.loop, daemon=True).start()

    def join(self):
        self.client.connect_async(os.environ["MQTT_HOST"], int(os.environ.get("MQTT_PORT", 8883)), keepalive=30)
        self.client.loop_start()
        self.running = True

    def leave(self):
        """A clean goodbye: the broker does not mark the stand "offline", the board itself is still there."""
        self.running = False
        self.client.disconnect()
        self.client.loop_stop()
        print("mqtt: the board is not on USB, the bridge is off", flush=True)

    def connected(self, client, userdata, flags, reason, properties):
        print("mqtt:", "connected" if not reason.is_failure else f"refused: {reason}", flush=True)
        if not reason.is_failure:
            client.publish(self.BASE + "/availability", "online", qos=1, retain=True)
            client.subscribe(self.BASE + "/relay/+/set", qos=1)
            self.last = None  # publish everything again after a reconnect

    def command(self, client, userdata, msg):
        m = re.fullmatch(re.escape(self.BASE) + r"/relay/(\d)/set", msg.topic)
        word = msg.payload.decode(errors="replace").strip().upper()
        if not m or not 1 <= int(m.group(1)) <= RELAYS or word not in ("ON", "OFF", "1", "0", "TRUE", "FALSE"):
            print("mqtt: ignored", msg.topic, msg.payload[:40], flush=True)
            return
        if not self.site.on_usb():
            return  # the board hears this command itself
        try:
            self.site.home.stand.write({int(m.group(1)): word in ("ON", "1", "TRUE")})
            print("mqtt: relay", m.group(1), word, flush=True)
        except StandError as e:
            print("mqtt: relay failed:", e, flush=True)
        self.publish()

    def publish(self):
        if not self.site.on_usb():
            return
        try:
            st = self.site.state("")
        except StandError:
            self.client.publish(self.BASE + "/state", json.dumps({"sensor_ok": False, "error": "board offline"}), retain=True)
            return
        state = {k: st[k] for k in ("temp", "hum", "ch", "sensor_ok")}
        if state == self.last:
            return
        self.last = state
        pub = lambda t, v: self.client.publish(self.BASE + t, v, qos=0, retain=True)  # noqa: E731
        pub("/state", json.dumps(state))
        if state["sensor_ok"]:
            pub("/humidity", str(state["hum"]))
            pub("/temperature", str(state["temp"]))
        for i, on in enumerate(state["ch"], 1):
            pub(f"/relay/{i}", "ON" if on else "OFF")

    def loop(self):
        beat = 0.0
        while True:
            usb = self.site.on_usb()
            if usb and not self.running:
                self.join()
            elif not usb and self.running:
                self.leave()
            if self.running and self.client.is_connected():
                # The board on Wi-Fi publishes the same topics itself. When it drops off, the broker marks
                # the stand "offline" on its behalf; this bridge is still here, so it says "online" again.
                if time.time() - beat > 60:
                    beat = time.time()
                    self.client.publish(self.BASE + "/availability", "online", qos=1, retain=True)
                self.publish()
            time.sleep(self.EVERY_S)


def lan_address():
    """This computer's address in the local network (no packet is sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def is_local(request):
    """True when the page is open on this very computer, not through the network, a proxy or a tunnel."""
    client = request.client.host if request.client else ""
    forwarded = any(h in request.headers for h in ("x-forwarded-for", "forwarded", "x-real-ip", "cf-connecting-ip"))
    return (client in ("127.0.0.1", "::1") and request.url.hostname in ("localhost", "127.0.0.1", "::1")
            and not forwarded)


def same_site(request):
    """A button on someone else's web page must not switch a relay: the browser names that page in Origin."""
    origin = request.headers.get("origin")
    return not origin or urlparse(origin).netloc == request.headers.get("host")


def js(body, code=200):
    return JSONResponse(body, status_code=code, headers={"Cache-Control": "no-store",
                                                         "X-Content-Type-Options": "nosniff"})


def build(site, keys, port):
    with open(os.path.join(HERE, "site", "index.html"), "rb") as f:
        page = f.read()

    def host(request):
        return request.url.hostname or ""

    # --- the page and its own calls ---

    def index(request):
        return Response(page, media_type="text/html; charset=utf-8",
                        headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY",
                                 "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"})

    def state(request):
        try:
            return js(site.state(host(request)))
        except StandError as e:
            return js({"error": str(e)}, 502)

    def history(request):
        with site.lock:
            return js({"step_s": STEP_S, "hum": list(site.hum), "temp": list(site.temp)})

    def set_relays(request):
        if not same_site(request):
            return js({"error": "запрос не со страницы стенда"}, 403)
        changes, pending = {}, None
        for k, v in request.query_params.multi_items():
            if k == "ch":
                pending = int(v) if v.isdigit() else 0
                if not 1 <= pending <= RELAYS:
                    return js({"error": f"ch must be 1..{RELAYS}"}, 400)
            elif k == "on" and pending:
                changes[pending] = v in ("1", "true")
                pending = None
        if not changes:
            return js({"error": "need ch=N&on=0|1"}, 400)
        try:
            site.write(changes)
            return js(site.state(host(request)))
        except StandError as e:
            return js({"error": str(e)}, 502)

    def scene(request):
        if not same_site(request):
            return js({"error": "запрос не со страницы стенда"}, 403)
        try:
            done = site.home.scene(request.query_params.get("name", ""))
            site.changed()
            return js(dict(site.state(host(request)), scene=done["name"]))
        except StandError as e:
            return js({"error": str(e)}, 400 if "нет сценария" in str(e) else 502)

    # --- API keys: only from this computer ---

    def keys_info(request):
        lan = lan_address()
        info = {"can_manage": is_local(request),
                "urls": {"local": f"http://127.0.0.1:{port}", "lan": f"http://{lan}:{port}" if lan else None,
                         "public": (os.environ.get("PUBLIC_URL") or "").rstrip("/") or None}}
        if info["can_manage"]:
            info["keys"] = keys.public()
        return js(info)

    def keys_guard(request):
        if not is_local(request):
            return js({"error": f"ключи создаются только на самом компьютере: откройте http://localhost:{port}"}, 403)
        if not same_site(request) or request.headers.get("x-stand") != "1":
            return js({"error": "запрос не со страницы стенда"}, 403)
        return None

    async def keys_create(request):
        denied = keys_guard(request)
        if denied:
            return denied
        try:
            body = await request.json()
        except ValueError:
            body = {}
        name = " ".join(str(body.get("name", "") if isinstance(body, dict) else "").split())[:40] or "Без названия"
        try:
            return js(keys.create(name), 201)
        except ValueError as e:
            return js({"error": str(e)}, 400)

    def keys_delete(request):
        denied = keys_guard(request)
        if denied:
            return denied
        return js({"deleted": True}) if keys.delete(request.path_params["key_id"]) else js({"error": "нет такого ключа"}, 404)

    # --- HTTP API for an AI or a script: every call carries a key ---

    def api_auth(request):
        if keys.bearer(request.headers.get("authorization", "")):
            return None
        return JSONResponse({"error": "нужен API-ключ: заголовок Authorization: Bearer <ключ>. "
                                      f"Ключ создаётся на сайте стенда (http://localhost:{port})"},
                            status_code=401, headers={"WWW-Authenticate": "Bearer"})

    def api_view():
        try:
            st = site.state("")
        except StandError as e:
            return js({"online": False, "error": str(e)}, 502)
        return js({"online": True, "mode": st["mode"], "sensor_ok": st["sensor_ok"],
                   "humidity_pct": st["hum"], "temperature_c": st["temp"],
                   "relays": [{"relay": i + 1, "name": site.names[i], "on": bool(on)} for i, on in enumerate(st["ch"])],
                   "scenes": st["scenes"]})

    def api_state(request):
        return api_auth(request) or api_view()

    async def api_relay(request):
        denied = api_auth(request)
        if denied:
            return denied
        which = request.path_params["which"]
        try:
            body = await request.json()
        except ValueError:
            body = {}
        on = body.get("on") if isinstance(body, dict) else None
        if not isinstance(on, bool):
            return js({"error": 'в теле запроса нужен JSON {"on": true} или {"on": false}'}, 400)
        if which == "all":
            changes = {i + 1: on for i in range(RELAYS)}
        elif which.isdigit() and 1 <= int(which) <= RELAYS:
            changes = {int(which): on}
        else:
            return js({"error": f"реле: число от 1 до {RELAYS} или all"}, 404)
        try:
            await run_in_threadpool(site.write, changes)
        except StandError as e:
            return js({"online": False, "error": str(e)}, 502)
        return await run_in_threadpool(api_view)

    def api_scene(request):
        denied = api_auth(request)
        if denied:
            return denied
        try:
            site.home.scene(request.path_params["name"])
            site.changed()
        except StandError as e:
            return js({"error": str(e)}, 404 if "нет сценария" in str(e) else 502)
        return api_view()

    def openapi(request):
        ok = {"200": {"description": "Состояние стенда: датчик и реле"}}
        relay = {"name": "relay", "in": "path", "required": True, "schema": {"type": "string"},
                 "description": f"Номер реле 1–{RELAYS} или all"}
        body = {"required": True, "content": {"application/json": {"schema": {
            "type": "object", "required": ["on"], "properties": {"on": {"type": "boolean"}}}}}}
        return js({
            "openapi": "3.1.0",
            "info": {"title": "Стенд умного дома", "version": "1",
                     "description": "Влажность, температура и 4 реле стенда. " + "; ".join(
                         f"реле {i + 1} — {n}" for i, n in enumerate(site.names))},
            "servers": [{"url": str(request.base_url).rstrip("/")}],
            "components": {"securitySchemes": {"key": {"type": "http", "scheme": "bearer"}}},
            "security": [{"key": []}],
            "paths": {
                "/api/state": {"get": {"operationId": "getState", "summary": "Что включено, влажность и температура",
                                       "responses": ok}},
                "/api/relay/{relay}": {"post": {"operationId": "setRelay", "summary": "Включить или выключить реле",
                                                "parameters": [relay], "requestBody": body, "responses": ok}},
                "/api/scene/{name}": {"post": {"operationId": "runScene", "summary": "Запустить сценарий",
                                               "parameters": [{"name": "name", "in": "path", "required": True,
                                                               "schema": {"type": "string",
                                                                          "enum": list(site.home.config.scenes)}}],
                                               "responses": ok}}}})

    return Starlette(routes=[
        Route("/", index), Route("/index.html", index),
        Route("/state", state), Route("/history", history),
        Route("/set", set_relays, methods=["POST"]), Route("/scene", scene, methods=["POST"]),
        Route("/keys", keys_info), Route("/keys", keys_create, methods=["POST"]),
        Route("/keys/{key_id}", keys_delete, methods=["DELETE"]),
        Route("/api/state", api_state), Route("/api/relay/{which}", api_relay, methods=["POST"]),
        Route("/api/scene/{name}", api_scene, methods=["POST"]), Route("/api/openapi.json", openapi),
    ])


class Root:
    """/mcp goes to the MCP server (behind the key check), everything else to the site."""

    def __init__(self, site_app, mcp_app, keys):
        self.site, self.mcp, self.keys = site_app, mcp_app, keys

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":  # the MCP server starts and stops its sessions here
            return await self.mcp(scope, receive, send)
        path = scope.get("path", "")
        if scope["type"] != "http" or not (path == "/mcp" or path.startswith("/mcp/")):
            return await self.site(scope, receive, send)
        header = dict(scope["headers"]).get(b"authorization", b"").decode("latin-1")
        if not await run_in_threadpool(self.keys.bearer, header):
            await send({"type": "http.response.start", "status": 401,
                        "headers": [(b"content-type", b"application/json"), (b"www-authenticate", b"Bearer")]})
            await send({"type": "http.response.body", "body": b'{"error": "API key required: Authorization: Bearer <key>"}'})
            return
        await self.mcp(scope, receive, send)


def main():
    ap = argparse.ArgumentParser(description="the stand's site and API, served from this computer")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8080)
    args = ap.parse_args()

    import uvicorn
    from mcp.server.transport_security import TransportSecuritySettings

    import server as mcp_server

    site, keys = Site(), Keys()
    mcp_server._home = site.home  # the MCP tools work with the same board: a USB port opens only once
    threading.Thread(target=site.record, daemon=True).start()
    if os.environ.get("MQTT_HOST"):
        site.bridge = MqttBridge(site)
        site.bridge.start()
    # Reached by address from other machines, so the "Host must be localhost" check is off: the key guards it.
    # Stateless with plain JSON answers: a client keeps working after this site restarts.
    mcp_app = mcp_server.mcp.streamable_http_app(
        host=args.host, stateless_http=True, json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
    print(f"site: http://localhost:{args.port}/", flush=True)
    uvicorn.run(Root(build(site, keys, args.port), mcp_app, keys), host=args.host, port=args.port,
                log_level="warning")


if __name__ == "__main__":
    main()
