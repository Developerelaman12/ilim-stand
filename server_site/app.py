#!/usr/bin/env python3
"""Сайт стенда умного дома для сервера.

Стенд (ESP8266 с датчиком DHT11 и 4 реле) сам по Wi-Fi публикует данные в MQTT-брокер под
ilim/stand/... (или это делает за него мост на ноутбуке, если стенд подключён к нему по USB).
Этот сайт подписан на те же топики под логином app: показывает влажность, температуру и реле,
а кнопки реле отправляют ON/OFF в ilim/stand/relay/N/set.

Вход на сайт - по логину и паролю (HTTP Basic). Слушает только 127.0.0.1: наружу его выпускает
nginx с https (см. README.md). Настройки - переменные окружения, образец в .env.example.

    venv/bin/python app.py
"""
import base64
import hmac
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlparse

import paho.mqtt.client as mqtt

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.environ.get("MQTT_BASE", "ilim/stand").strip("/")
RELAYS = 4
STEP_S = 30      # шаг графика влажности
HISTORY = 120    # 120 точек по 30 с = час
CONFIRM_S = 8    # столько ждём, пока стенд подтвердит переключение реле


class Stand:
    """Последнее, что стенд прислал в MQTT, и отправка ему команд."""

    def __init__(self):
        self.cond = threading.Condition()
        self.temp = self.hum = None
        self.ch = [0] * RELAYS
        self.sensor_ok = False
        self.online = False        # ilim/stand/availability == online (стенд на связи с брокером)
        self.broker = False        # сам сайт подключён к брокеру
        self.started = time.time()
        self.hist_hum, self.hist_temp = [], []
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                  client_id=os.environ.get("MQTT_CLIENT_ID", "ilim-stand-site"))
        self.client.username_pw_set(os.environ.get("MQTT_USER"), os.environ.get("MQTT_PASSWORD"))
        if os.environ.get("MQTT_TLS", "1") == "1":
            self.client.tls_set()  # системный список центров сертификации: Let's Encrypt в нём есть
        self.client.on_connect = self.connected
        self.client.on_disconnect = self.disconnected
        self.client.on_message = self.message
        self.client.reconnect_delay_set(1, 30)

    def start(self):
        self.client.connect_async(os.environ.get("MQTT_HOST", "localhost"),
                                  int(os.environ.get("MQTT_PORT", "8883")), keepalive=30)
        self.client.loop_start()
        threading.Thread(target=self.record, daemon=True).start()

    # --- MQTT ---

    def connected(self, client, userdata, flags, reason, properties):
        print("mqtt:", "connected" if not reason.is_failure else "refused: %s" % reason, flush=True)
        if not reason.is_failure:
            client.subscribe(BASE + "/#", qos=1)
            with self.cond:
                self.broker = True

    def disconnected(self, client, userdata, flags, reason, properties):
        print("mqtt: disconnected: %s" % reason, flush=True)
        with self.cond:
            self.broker = False

    def message(self, client, userdata, msg):
        if not msg.topic.startswith(BASE + "/"):
            return
        topic = msg.topic[len(BASE) + 1:]
        text = msg.payload.decode(errors="replace").strip()
        with self.cond:
            if topic == "availability":
                self.online = text == "online"
            elif topic == "state":
                try:
                    data = json.loads(text)
                except ValueError:
                    return
                self.temp, self.hum = data.get("temp"), data.get("hum")
                self.sensor_ok = bool(data.get("sensor_ok"))
                if isinstance(data.get("ch"), list):
                    self.ch = ([int(bool(v)) for v in data["ch"]] + [0] * RELAYS)[:RELAYS]
            else:
                m = re.fullmatch(r"relay/(\d+)", topic)  # relay/N/set - это команды, их пропускаем
                if m and 1 <= int(m.group(1)) <= RELAYS:
                    self.ch[int(m.group(1)) - 1] = int(text.upper() in ("ON", "1", "TRUE"))
            self.cond.notify_all()

    # --- what the page asks ---

    def snapshot(self):
        with self.cond:
            return {"temp": self.temp, "hum": self.hum, "ch": list(self.ch), "sensor_ok": self.sensor_ok,
                    "online": self.online, "broker": self.broker, "base": BASE, "names": NAMES,
                    "uptime_s": int(time.time() - self.started)}

    def history(self):
        with self.cond:
            return {"step_s": STEP_S, "hum": list(self.hist_hum), "temp": list(self.hist_temp)}

    def switch(self, ch, on):
        """Отправить команду и дождаться, пока стенд сообщит, что реле переключилось.

        -> (ошибка или None, подтвердил ли стенд)"""
        with self.cond:
            if not self.broker:
                return "сайт не подключён к MQTT-брокеру", False
            if not self.online:
                return "стенд не в сети: у него нет питания или Wi-Fi", False
        info = self.client.publish("%s/relay/%d/set" % (BASE, ch), "ON" if on else "OFF", qos=1)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            return "команда не отправилась в MQTT", False
        deadline = time.time() + CONFIRM_S
        with self.cond:
            while self.ch[ch - 1] != int(on) and time.time() < deadline:
                self.cond.wait(max(0.05, deadline - time.time()))
            return None, self.ch[ch - 1] == int(on)

    def record(self):
        while True:
            time.sleep(STEP_S)
            with self.cond:
                if self.online and self.sensor_ok and self.hum is not None:
                    self.hist_hum = (self.hist_hum + [self.hum])[-HISTORY:]
                    self.hist_temp = (self.hist_temp + [self.temp])[-HISTORY:]


def handler(stand, page, want_auth):
    class H(BaseHTTPRequestHandler):
        server_version = "ilim-stand-site"
        sys_version = ""

        def log_message(self, *a):
            pass

        def send(self, code, body, kind="application/json; charset=utf-8", extra=()):
            data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def allowed(self):
            got = (self.headers.get("Authorization") or "").encode("utf-8", "replace")
            if hmac.compare_digest(got, want_auth):
                return True
            self.send(401, {"error": "нужен логин и пароль"},
                      extra=[("WWW-Authenticate", 'Basic realm="ilim-stand", charset="UTF-8"')])
            return False

        def do_GET(self):
            if not self.allowed():
                return
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                self.send(200, page, "text/html; charset=utf-8")
            elif path == "/state":
                self.send(200, stand.snapshot())
            elif path == "/history":
                self.send(200, stand.history())
            else:
                self.send(404, {"error": "not found"})

        def do_POST(self):
            if not self.allowed():
                return
            url = urlparse(self.path)
            if url.path != "/set":
                return self.send(404, {"error": "not found"})
            # Чужой сайт не сможет нажать кнопку от имени вошедшего: свой заголовок браузер без
            # разрешения CORS не отправит, а разрешения мы не даём.
            if self.headers.get("X-Stand") != "1":
                return self.send(403, {"error": "запрос не со страницы стенда"})
            q = dict(parse_qsl(url.query))
            ch, on = q.get("ch", ""), q.get("on", "")
            if not ch.isdigit() or not 1 <= int(ch) <= RELAYS or on not in ("0", "1"):
                return self.send(400, {"error": "нужно ch=1..%d и on=0|1" % RELAYS})
            error, confirmed = stand.switch(int(ch), on == "1")
            if error:
                return self.send(503, {"error": error})
            state = stand.snapshot()
            if not confirmed:  # медленная сеть у стенда: страница увидит перемену при следующем опросе
                state["note"] = "команда отправлена, ждём ответа стенда"
            self.send(200, state)

    return H


NAMES = [n.strip() for n in os.environ.get("RELAY_NAMES", "Реле 1,Реле 2,Реле 3,Реле 4").split(",")][:RELAYS]


def main():
    user, password = os.environ.get("SITE_USER", "admin"), os.environ.get("SITE_PASSWORD", "")
    if not password:
        sys.exit("SITE_PASSWORD не задан: сайт управляет реле и без пароля не запускается (см. .env.example)")
    if not os.environ.get("MQTT_PASSWORD"):
        sys.exit("MQTT_PASSWORD не задан (пароль пользователя app в MQTT-брокере, см. .env.example)")
    want_auth = ("Basic " + base64.b64encode(("%s:%s" % (user, password)).encode()).decode()).encode()
    with open(os.path.join(HERE, "index.html"), "rb") as f:
        page = f.read()
    stand = Stand()
    stand.start()
    host, port = os.environ.get("SITE_HOST", "127.0.0.1"), int(os.environ.get("SITE_PORT", "8090"))
    print("site: http://%s:%d/" % (host, port), flush=True)
    ThreadingHTTPServer((host, port), handler(stand, page, want_auth)).serve_forever()


if __name__ == "__main__":
    main()
