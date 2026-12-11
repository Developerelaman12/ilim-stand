"""Checks without any hardware: the simulator, a fake ESP32 over HTTP, and the MCP server end to end.

    .venv/bin/python test_stand.py
"""
import asyncio
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from stand import Config, Esp32Stand, Home, SimStand, StandError  # noqa: E402


def on_ids(home):
    return sorted(d["id"] for d in home.status()["devices"] if d["on"])


def check_home(home, label):
    home.set("all", False)
    home.set("door", False)
    assert on_ids(home) == [], on_ids(home)
    home.set("кухня", True)                      # a Russian alias
    home.set("желдеткич", True)                  # a Kyrgyz alias
    assert on_ids(home) == ["fan", "light_kitchen"], on_ids(home)
    assert home.set("Свет в спальне", True)["changed"][0]["id"] == "light_bedroom"
    home.set("баары", True)                      # "all" in Kyrgyz: lights, fan, socket - not the siren or the lock
    assert on_ids(home) == ["fan", "light_bedroom", "light_kitchen", "light_living", "light_yard", "socket"]
    home.scene("night")                          # everything off, door locked, yard light on
    assert on_ids(home) == ["door", "light_yard"], on_ids(home)
    st = home.status()
    assert next(d for d in st["devices"] if d["id"] == "door")["locked"] is True
    home.scene("Тревога")                        # a scene by its name
    assert "siren" in on_ids(home)
    home.set("all", False)                       # "everything off" silences the siren, keeps the door locked
    assert on_ids(home) == ["door"], on_ids(home)
    for bad in ("гараж", "свет"):                # unknown; ambiguous (four lights)
        try:
            home.set(bad, True)
            raise AssertionError(f"{bad!r} should not be accepted")
        except StandError:
            pass
    try:
        home.scene("отпуск")
        raise AssertionError("unknown scene accepted")
    except StandError:
        pass
    assert {"temp", "hum"} <= set(st["sensors"]), st["sensors"]
    print(f"ok: {label}")


class FakeEsp(BaseHTTPRequestHandler):
    ch = [0] * 8
    token = "secret"

    def log_message(self, *a):
        pass

    def _reply(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _state(self):
        return {"temp": 23.4, "hum": 31.0, "motion": False, "gas": 120, "light": 500, "ch": FakeEsp.ch}

    def do_GET(self):
        if self.headers.get("X-Token") != self.token:
            return self._reply(401, {"error": "token"})
        self._reply(200, self._state())

    def do_POST(self):
        if self.headers.get("X-Token") != self.token:
            return self._reply(401, {"error": "token"})
        q = parse_qs(urlparse(self.path).query)
        for ch, on in zip(q.get("ch", []), q.get("on", [])):
            FakeEsp.ch[int(ch) - 1] = int(on)
        self._reply(200, self._state())


async def check_mcp(env):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(command=sys.executable, args=[os.path.join(HERE, "server.py")], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = sorted(t.name for t in (await session.list_tools()).tools)
            assert tools == ["stand_climate", "stand_scene", "stand_set", "stand_status"], tools

            async def call(tool, **args):
                result = await session.call_tool(tool, args)
                return json.loads(result.content[0].text)

            await call("stand_scene", name="leave")
            changed = await call("stand_set", device="ашкана", on=True)
            assert changed["changed"][0]["id"] == "light_kitchen", changed
            st = await call("stand_status")
            assert st["mode"] == "simulator" and st["online"] is True
            assert sorted(d["id"] for d in st["devices"] if d["on"]) == ["door", "light_kitchen"]
            err = await call("stand_set", device="гараж", on=True)
            assert "error" in err, err
    print("ok: MCP server over stdio (3 tools)")


async def check_http(env, tmp):
    """The network server: open to all, then with a token (refused without it, served with it)."""
    import socket
    import subprocess
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async def tools(url, headers=None):
        async with httpx.AsyncClient(headers=headers or {}, timeout=10) as http:
            async with streamable_http_client(url, http_client=http) as streams:
                async with ClientSession(streams[0], streams[1]) as session:
                    await session.initialize()
                    result = await session.call_tool("stand_set", {"device": "fan", "on": True})
                    assert json.loads(result.content[0].text)["changed"][0]["id"] == "fan"
                    return len((await session.list_tools()).tools)

    for token in (None, "s3cret"):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        cmd = [sys.executable, os.path.join(HERE, "server.py"), "--http", "--host", "0.0.0.0", "--port", str(port)]
        proc = subprocess.Popen(cmd + (["--token", token] if token else []), env=env)
        try:
            url = f"http://127.0.0.1:{port}/mcp"
            for _ in range(50):
                try:
                    httpx.get(url, timeout=1)
                    break
                except httpx.HTTPError:
                    await asyncio.sleep(0.2)
            if token:
                r = httpx.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, timeout=5)
                assert r.status_code == 401, r.status_code
                assert await tools(url, {"Authorization": "Bearer " + token}) == 4
                print("ok: network server with a token (401 without it, works with it)")
            else:
                assert await tools(url) == 4
                print("ok: network server open to everyone")
        finally:
            proc.terminate()
            proc.wait(5)


def main():
    config = Config()
    with tempfile.TemporaryDirectory() as tmp:
        check_home(Home(SimStand(config, os.path.join(tmp, "s.json")), config), "simulator")

        server = HTTPServer(("127.0.0.1", 0), FakeEsp)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}"
        check_home(Home(Esp32Stand(config, url, "secret"), config), "ESP32 protocol (fake board)")
        for stand, why in ((Esp32Stand(config, url, "wrong"), "wrong token"),
                           (Esp32Stand(config, "http://127.0.0.1:9", None, timeout=1), "board offline")):
            try:
                Home(stand, config).status()
                raise AssertionError(why + " not reported")
            except StandError as e:
                print(f"ok: {why} -> {e}")
        server.shutdown()

        env = {**os.environ, "STAND_STATE": os.path.join(tmp, "mcp.json")}
        env.pop("STAND_URL", None)
        asyncio.run(check_mcp(env))
        asyncio.run(check_http(env, tmp))
    print("ALL OK")


if __name__ == "__main__":
    main()
