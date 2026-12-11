"""The smart-home stand: its devices, and the two ways to reach it.

- SimStand: a stand that exists only in a file. Lets the MCP server be used and shown before any
  hardware is built; sensor values are made up, but they react to the devices (the fan cools, lamps
  add light).
- Esp32Stand: the real stand, an ESP32 with a relay board and sensors, over HTTP on the local
  network (see firmware/stand_esp32/stand_esp32.ino for the other end). site_server.py speaks the
  same HTTP, so the MCP server can also point at it.
- SerialStand: an Arduino Mega with the sensor and relays on a USB cable
  (firmware/stand_mega/stand_mega.ino). Only one program can hold the cable: site_server.py.

- MqttStand: the stand through the MQTT broker (topics ilim/stand/...). For a server on the internet:
  it needs no route to the stand, only to the broker the stand (or the laptop bridge) publishes to.

Which one is used: STAND_SERIAL set (e.g. /dev/ttyUSB0) -> the board on USB (with APP_MQTT_PASSWORD also set:
USB while the cable is in, the MQTT broker when it is out); STAND_URL set
(e.g. http://192.168.0.50) -> an ESP32 or site_server.py; STAND_MQTT=1 (+ MQTT_HOST, MQTT_USER,
MQTT_PASSWORD...) -> the broker; otherwise the simulator.
"""
import json
import math
import os
import re
import threading
import time

import httpx

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.environ.get("STAND_CONFIG") or os.path.join(HERE, "devices.json")
STATE = os.environ.get("STAND_STATE") or os.path.join(HERE, "sim_state.json")

# "all" switches these kinds; a lock is never opened and a siren never started by "all"
BULK_KINDS = ("light", "fan", "socket")
ALL_WORDS = {"all", "все", "всё", "баары", "бардыгы", "everything"}


class StandError(Exception):
    """Something the caller should be told in plain words (unknown device, stand offline...)."""


def _norm(text):
    return " ".join(re.sub(r"[^\w\s]", " ", str(text).lower().replace("ё", "е")).split())


class Config:
    def __init__(self, path=CONFIG):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        self.devices = data["devices"]
        self.scenes = data.get("scenes", {})
        channels = [d["channel"] for d in self.devices]
        ids = [d["id"] for d in self.devices]
        if len(set(channels)) != len(channels) or len(set(ids)) != len(ids):
            raise ValueError("devices.json: every device needs its own id and channel")
        self.by_id = {d["id"]: d for d in self.devices}

    def find(self, name):
        """A device by id, name or alias (case and punctuation do not matter)."""
        want = _norm(name)
        if not want:
            raise StandError("не указано устройство")
        exact, partial = [], []
        for d in self.devices:
            names = [_norm(x) for x in (d["id"], d["name"], d["id"].replace("_", " "), *d.get("aliases", []))]
            if want in names:
                exact.append(d)
            elif any(want in n or n in want for n in names):
                partial.append(d)
        found = exact or partial
        if len(found) == 1:
            return found[0]
        known = ", ".join(f"{d['id']} ({d['name']})" for d in (found or self.devices))
        raise StandError(("неясно, какое устройство «%s»: " if found else "нет устройства «%s». Есть: ") % name + known)

    def targets(self, device, on):
        """The devices a "set" request means: one device, or the bulk ones for "all"."""
        if _norm(device) in ALL_WORDS:
            kinds = BULK_KINDS + (() if on else ("siren",))  # "everything off" also silences the siren
            return [d for d in self.devices if d["kind"] in kinds]
        return [self.find(device)]


class SimStand:
    """A stand kept in a JSON file, so its state survives restarts of the server."""
    mode = "simulator"

    def __init__(self, config, path=STATE):
        self.config = config
        self.path = path
        self.lock = threading.Lock()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                saved = json.load(f)
        except (OSError, ValueError):
            saved = {}
        return {str(d["channel"]): bool(saved.get(str(d["channel"]), False)) for d in self.config.devices}

    def _save(self, channels):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(channels, f)
        os.replace(tmp, self.path)

    def read(self):
        with self.lock:
            channels = self._load()
        on = {d["kind"]: 0 for d in self.config.devices}
        for d in self.config.devices:
            on[d["kind"]] += channels[str(d["channel"])]
        t = time.time()
        day = 0.5 + 0.5 * math.sin(2 * math.pi * ((t % 86400) / 86400 - 0.25))  # 0 at night, 1 at noon
        return {
            "channels": {int(k): v for k, v in channels.items()},
            "sensors": {
                "temp": round(24.0 + 1.5 * math.sin(t / 900) - 1.2 * on.get("fan", 0), 1),
                "hum": round(32.0 + 4.0 * math.sin(t / 1300 + 1), 1),
                "motion": int(t) % 40 < 6,
                "gas": int(110 + 15 * math.sin(t / 200)),
                "light": int(60 + 700 * day + 180 * on.get("light", 0)),
            },
            "age_sec": 0.0,
        }

    def write(self, changes):
        """changes: {channel: bool}"""
        with self.lock:
            channels = self._load()
            channels.update({str(k): bool(v) for k, v in changes.items()})
            self._save(channels)


class Esp32Stand:
    """The real stand: GET /state, POST /set?ch=N&on=0|1 (several ch/on pairs in one request)."""
    mode = "esp32"

    def __init__(self, config, url, token=None, timeout=3.0):
        self.config = config
        self.url = url.rstrip("/")
        headers = {"X-Token": token} if token else {}
        self.http = httpx.Client(timeout=timeout, headers=headers)

    def _call(self, method, path, **kw):
        try:
            r = self.http.request(method, self.url + path, **kw)
        except httpx.HTTPError as e:
            raise StandError(f"стенд не отвечает ({self.url}): {type(e).__name__}") from None
        if r.status_code == 401:
            raise StandError("стенд отклонил запрос: неверный STAND_TOKEN")
        if r.status_code != 200:
            raise StandError(f"стенд ответил ошибкой HTTP {r.status_code}")
        try:
            return r.json()
        except ValueError:
            raise StandError("стенд прислал непонятный ответ (не JSON)") from None

    def _state(self, data):
        ch = data.get("ch") or []
        sensors = {k: data[k] for k in ("temp", "hum", "motion", "gas", "light") if data.get(k) is not None}
        age = data.get("age_ms")
        return {"channels": {i + 1: bool(v) for i, v in enumerate(ch)}, "sensors": sensors,
                "sensor_ok": bool(data.get("sensor_ok", bool(sensors))),
                "age_sec": round(age / 1000, 1) if isinstance(age, (int, float)) else None}

    def read(self):
        data = self._call("GET", "/state")
        if data.get("mode") in ("arduino", "simulator"):  # site_server.py in front of another stand
            self.mode = data["mode"]
        return self._state(data)

    def write(self, changes):
        params = []
        for channel, on in changes.items():
            params += [("ch", str(channel)), ("on", "1" if on else "0")]
        self._call("POST", "/set", params=params)


class SerialStand:
    """The Mega on a USB cable: "S" -> state as JSON, "R <ch> <0|1>" -> switch a relay."""
    mode = "arduino"

    def __init__(self, config, port, baud=115200):
        self.config = config
        self.port, self.baud = port, baud
        self.lock = threading.Lock()
        self.link = None

    def _open(self):
        import serial  # pyserial: only needed for this stand
        link = serial.Serial(self.port, self.baud, timeout=2)
        # opening the port restarts the board: wait for its READY line
        deadline = time.time() + 4
        while time.time() < deadline and b"READY" not in link.readline():
            pass
        return link

    def _ask(self, line):
        with self.lock:
            for attempt in (1, 2):
                try:
                    if self.link is None:
                        self.link = self._open()
                    self.link.reset_input_buffer()
                    self.link.write(line.encode() + b"\n")
                    # the ESP8266 also prints its own log lines (wifi, status): skip them, the answer is JSON
                    deadline = time.time() + 3
                    while time.time() < deadline:
                        reply = self.link.readline().decode(errors="replace").strip()
                        if reply.startswith("{"):
                            data = json.loads(reply)
                            if "error" in data:
                                raise StandError("плата: " + data["error"])
                            return data
                    raise OSError("no answer")
                except StandError:
                    raise
                except Exception as e:  # noqa: BLE001 - a pulled cable shows up as OSError, termios.error...
                    if self.link is not None:
                        try:
                            self.link.close()
                        except Exception:  # noqa: BLE001
                            pass
                    self.link = None
                    if attempt == 2:
                        raise StandError(f"плата на {self.port} не отвечает: {e}") from None

    def read(self):
        return Esp32Stand._state(None, self._ask("S"))

    def write(self, changes):
        for channel, on in changes.items():
            self._ask(f"R {int(channel)} {1 if on else 0}")


class MqttStand:
    """The stand as the MQTT broker shows it: reads ilim/stand/state and availability, switches a relay
    by publishing ON/OFF to ilim/stand/relay/N/set and waiting until the stand reports the new state."""
    mode = "mqtt"
    CONFIRM_S = 8    # how long to wait for the stand to confirm a switch
    FIRST_S = 5      # how long the first read waits for the broker's retained messages

    def __init__(self, config, env=os.environ):
        import paho.mqtt.client as mqtt  # only needed for this stand
        self.config = config
        self.base = env.get("MQTT_BASE", "ilim/stand").strip("/")
        self.cond = threading.Condition()
        self.state, self.state_at = None, 0.0
        self.online = self.broker = False
        self.refused = None
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                  client_id=env.get("MQTT_MCP_CLIENT_ID", "ilim-stand-mcp"))
        self.client.username_pw_set(env.get("MQTT_USER"), env.get("MQTT_PASSWORD"))
        if env.get("MQTT_TLS", "1") == "1":
            self.client.tls_set()
        self.client.on_connect = self._connected
        self.client.on_disconnect = self._disconnected
        self.client.on_message = self._message
        self.client.reconnect_delay_set(1, 30)
        self.client.connect_async(env.get("MQTT_HOST", "localhost"), int(env.get("MQTT_PORT", "8883")), keepalive=30)
        self.client.loop_start()
        self.started = time.time()

    def _connected(self, client, userdata, flags, reason, properties):
        with self.cond:
            self.broker = not reason.is_failure
            self.refused = str(reason) if reason.is_failure else None
            self.cond.notify_all()
        if not reason.is_failure:
            client.subscribe(self.base + "/#", qos=1)

    def _disconnected(self, client, userdata, flags, reason, properties):
        with self.cond:
            self.broker = False

    def _message(self, client, userdata, msg):
        topic = msg.topic[len(self.base) + 1:]
        text = msg.payload.decode(errors="replace").strip()
        with self.cond:
            if topic == "availability":
                self.online = text == "online"
            elif topic == "state":
                try:
                    data = json.loads(text)
                except ValueError:
                    return
                if isinstance(data, dict):
                    self.state, self.state_at = data, time.time()
            self.cond.notify_all()

    def _ready(self):
        """Call with self.cond held. Waits for the first data after start, then says what is wrong, if anything."""
        deadline = self.started + self.FIRST_S
        while (not self.broker or self.state is None) and time.time() < deadline:
            self.cond.wait(max(0.05, deadline - time.time()))
        if not self.broker:
            raise StandError("MQTT-брокер не отвечает" + (f" ({self.refused})" if self.refused else ""))
        if not self.online or self.state is None:
            raise StandError("стенд не отвечает: он не в сети (нет питания или Wi-Fi)")

    def read(self):
        with self.cond:
            self._ready()
            out = Esp32Stand._state(None, self.state)
            out["age_sec"] = round(time.time() - self.state_at, 1)
            return out

    def write(self, changes):
        with self.cond:
            self._ready()
        for channel, on in changes.items():
            info = self.client.publish(f"{self.base}/relay/{int(channel)}/set", "ON" if on else "OFF", qos=1)
            if info.rc != 0:
                raise StandError("MQTT-брокер не отвечает: команда не отправилась")
        deadline = time.time() + self.CONFIRM_S
        with self.cond:
            def done():
                ch = self.state.get("ch") or []
                return all(int(c) <= len(ch) and bool(ch[int(c) - 1]) == bool(on) for c, on in changes.items())
            while not done() and time.time() < deadline:
                self.cond.wait(max(0.05, deadline - time.time()))
            if not done():
                raise StandError("стенд не отвечает: команда отправлена, но он не подтвердил переключение")


class AutoStand:
    """The board on USB while it is plugged into this computer; otherwise the same board through the MQTT
    broker: it is then on a charger somewhere and on Wi-Fi by itself."""

    def __init__(self, config, port, env):
        self.config, self.port, self.env = config, port, env
        self.usb = SerialStand(config, port)
        self.remote = None
        self.lock = threading.Lock()

    def on_usb(self):
        return os.path.exists(self.port)

    def _stand(self):
        if self.on_usb():
            return self.usb
        with self.lock:
            if self.remote is None:
                self.remote = MqttStand(self.config, self.env)
            return self.remote

    @property
    def mode(self):
        return "arduino" if self.on_usb() else "mqtt"

    def read(self):
        return self._stand().read()

    def write(self, changes):
        return self._stand().write(changes)


def open_stand(config=None):
    config = config or Config()
    port = os.environ.get("STAND_SERIAL", "").strip()
    if port:
        # With the broker login of an app (APP_MQTT_PASSWORD) the stand is still reachable when the cable is out
        app_password = os.environ.get("APP_MQTT_PASSWORD", "").strip()
        if app_password and os.environ.get("MQTT_HOST"):
            env = dict(os.environ, MQTT_USER=os.environ.get("APP_MQTT_USER", "app"), MQTT_PASSWORD=app_password,
                       MQTT_MCP_CLIENT_ID=os.environ.get("APP_MQTT_CLIENT_ID", "ilim-stand-laptop"))
            return AutoStand(config, port, env)
        return SerialStand(config, port)
    url = os.environ.get("STAND_URL", "").strip()
    if url:
        return Esp32Stand(config, url, os.environ.get("STAND_TOKEN") or None)
    if os.environ.get("STAND_MQTT", "").strip() == "1":
        return MqttStand(config)
    return SimStand(config)


class Home:
    """What the MCP tools do, in terms of devices and scenes (not channels)."""

    def __init__(self, stand=None, config=None):
        self.config = config or Config()
        self.stand = stand or open_stand(self.config)

    def status(self):
        raw = self.stand.read()
        devices = [{"id": d["id"], "name": d["name"], "kind": d["kind"],
                    "on": bool(raw["channels"].get(d["channel"], False))} for d in self.config.devices]
        for d in devices:
            if d["kind"] == "lock":
                d["locked"] = d["on"]
        return {"online": True, "mode": self.stand.mode, "sensors": raw["sensors"], "devices": devices,
                "scenes": {k: v.get("name", k) for k, v in self.config.scenes.items()}}

    def climate(self):
        """Humidity and temperature, with a plain-words verdict (comfort: 30-60 %, 18-27 °C)."""
        raw = self.stand.read()
        hum, temp = raw["sensors"].get("hum"), raw["sensors"].get("temp")
        if hum is None and temp is None:
            return {"online": True, "mode": self.stand.mode, "sensor_ok": False,
                    "error": "датчик влажности не отвечает: проверьте провода DHT11"}
        out = {"online": True, "mode": self.stand.mode, "sensor_ok": raw.get("sensor_ok", True),
               "humidity_pct": hum, "temperature_c": temp, "age_sec": raw.get("age_sec")}
        if hum is not None:
            out["humidity"] = "сухо" if hum < 30 else "влажно" if hum > 60 else "норма"
        if temp is not None:
            out["temperature"] = "прохладно" if temp < 18 else "жарко" if temp > 27 else "комфортно"
        return out

    def set(self, device, on):
        targets = self.config.targets(device, bool(on))
        self.stand.write({d["channel"]: bool(on) for d in targets})
        return {"changed": [{"id": d["id"], "name": d["name"], "on": bool(on)} for d in targets]}

    def scene(self, name):
        key = _norm(name)
        match = [k for k, v in self.config.scenes.items() if key in (_norm(k), _norm(v.get("name", "")))]
        if not match:
            known = ", ".join(f"{k} ({v.get('name', k)})" for k, v in self.config.scenes.items())
            raise StandError(f"нет сценария «{name}». Есть: {known}")
        steps = self.config.scenes[match[0]]["set"]
        changes = {}
        # "all" first, so a scene can say "everything off, but the yard light on"
        for device, on in sorted(steps.items(), key=lambda kv: _norm(kv[0]) not in ALL_WORDS):
            for d in self.config.targets(device, bool(on)):
                changes[d["channel"]] = bool(on)
        self.stand.write(changes)
        by_channel = {d["channel"]: d for d in self.config.devices}
        return {"scene": match[0], "name": self.config.scenes[match[0]].get("name", match[0]),
                "changed": [{"id": by_channel[c]["id"], "name": by_channel[c]["name"], "on": on}
                            for c, on in sorted(changes.items())]}
