// Стенд умного дома на ESP32: датчик DHT11 (влажность, температура) и блок из 4 реле.
//
// Плата сама держит сайт: откройте http://ilim-stand.local или http://<адрес платы> в браузере
// (телефон или ноутбук в том же Wi-Fi). MCP-сервер стенда читает её по тому же адресу:
//   GET  /state                 -> {"temp":24.0,"hum":41.0,"ch":[0,1,0,0],"sensor_ok":true,"age_ms":800,...}
//   POST /set?ch=2&on=1         -> включить реле 2 (пар ch/on в одном запросе может быть несколько)
//   GET  /history               -> {"step_s":30,"hum":[...],"temp":[...]} за последний час
// Если в secrets.h задан STAND_TOKEN, /set принимает только запросы с заголовком X-Token.
//
// Wi-Fi: имя и пароль в secrets.h (образец - secrets.example.h). Не удалось подключиться за 20 с -
// плата поднимает свою сеть "Ilim-Stand" (пароль ilimstand), сайт тогда на http://192.168.4.1,
// и продолжает искать домашний Wi-Fi.
//
// Нужны библиотеки: "DHT sensor library" и "Adafruit Unified Sensor" (Adafruit).

#include <WiFi.h>
#include <WebServer.h>
#include <ESPmDNS.h>
#include <DHT.h>

#include "secrets.h"
#include "page.h"

#ifndef STAND_TOKEN
#define STAND_TOKEN ""
#endif

// ---- выводы: свои для каждого вида ESP32 (поменяйте, если подключили иначе) ----
#if defined(CONFIG_IDF_TARGET_ESP32C3) || defined(CONFIG_IDF_TARGET_ESP32C6)
const int DHT_PIN = 4;
const int RELAY_PINS[4] = {5, 6, 7, 10};
#elif defined(CONFIG_IDF_TARGET_ESP32S3) || defined(CONFIG_IDF_TARGET_ESP32S2)
const int DHT_PIN = 4;
const int RELAY_PINS[4] = {5, 6, 7, 15};
#else  // обычный ESP32 (DevKit, WROOM)
const int DHT_PIN = 4;
const int RELAY_PINS[4] = {16, 17, 18, 19};
#endif

// Синие блоки реле на 5 В включаются низким уровнем (IN = 0 -> реле щёлкает). Если у вас
// наоборот (реле включено, когда на сайте "выкл"), поставьте false.
const bool RELAY_ACTIVE_LOW = true;
const int RELAYS = 4;

const char *HOSTNAME = "ilim-stand";       // -> http://ilim-stand.local
const unsigned long READ_EVERY_MS = 2500;   // DHT11 нельзя опрашивать чаще раза в секунду
const unsigned long HISTORY_STEP_MS = 30000;
const int HISTORY = 120;                    // 120 точек по 30 с = час

DHT dht(DHT_PIN, DHT11);
WebServer server(80);

bool relayOn[RELAYS] = {false, false, false, false};
float temp = NAN, hum = NAN;
unsigned long readAt = 0, goodAt = 0, historyAt = 0;
int failsInRow = 0;
float histHum[HISTORY], histTemp[HISTORY];
int histLen = 0, histHead = 0;
bool apStarted = false;
unsigned long wifiStartedAt = 0;

void setRelay(int i, bool on) {
  relayOn[i] = on;
  digitalWrite(RELAY_PINS[i], (on != RELAY_ACTIVE_LOW) ? HIGH : LOW);
}

void readSensor() {
  float h = dht.readHumidity();
  float t = dht.readTemperature();
  if (isnan(h) || isnan(t)) {
    failsInRow++;
    return;
  }
  hum = h;
  temp = t;
  goodAt = millis();
  failsInRow = 0;
}

void remember() {
  histHum[histHead] = hum;
  histTemp[histHead] = temp;
  histHead = (histHead + 1) % HISTORY;
  if (histLen < HISTORY) histLen++;
}

bool sensorOk() {
  return goodAt != 0 && millis() - goodAt < 15000;
}

String num(float v) {
  return isnan(v) ? String("null") : String(v, 1);
}

bool allowed() {
  if (strlen(STAND_TOKEN) == 0) return true;
  if (server.header("X-Token") == STAND_TOKEN) return true;
  server.send(401, "application/json", "{\"error\":\"token required\"}");
  return false;
}

void sendJson(const String &body) {
  server.sendHeader("Cache-Control", "no-store");
  server.sendHeader("Access-Control-Allow-Origin", "*");
  server.send(200, "application/json", body);
}

void handleState() {
  String s = "{\"temp\":";
  s += sensorOk() ? num(temp) : "null";
  s += ",\"hum\":";
  s += sensorOk() ? num(hum) : "null";
  s += ",\"ch\":[";
  for (int i = 0; i < RELAYS; i++) {
    if (i) s += ",";
    s += relayOn[i] ? "1" : "0";
  }
  s += "],\"sensor_ok\":";
  s += sensorOk() ? "true" : "false";
  s += ",\"age_ms\":";
  s += goodAt ? String(millis() - goodAt) : "null";
  s += ",\"uptime_s\":" + String(millis() / 1000);
  s += ",\"rssi\":" + String(WiFi.status() == WL_CONNECTED ? WiFi.RSSI() : 0);
  s += ",\"ip\":\"" + (WiFi.status() == WL_CONNECTED ? WiFi.localIP().toString() : WiFi.softAPIP().toString()) + "\"";
  s += ",\"token\":";
  s += strlen(STAND_TOKEN) ? "true" : "false";
  s += "}";
  sendJson(s);
}

void handleHistory() {
  String s = "{\"step_s\":" + String(HISTORY_STEP_MS / 1000) + ",\"hum\":[";
  int start = (histHead - histLen + HISTORY) % HISTORY;
  for (int i = 0; i < histLen; i++) {
    if (i) s += ",";
    s += num(histHum[(start + i) % HISTORY]);
  }
  s += "],\"temp\":[";
  for (int i = 0; i < histLen; i++) {
    if (i) s += ",";
    s += num(histTemp[(start + i) % HISTORY]);
  }
  s += "]}";
  sendJson(s);
}

void handleSet() {
  if (!allowed()) return;
  // ch и on идут парами: ?ch=1&on=1&ch=3&on=0
  int pending = -1, changed = 0;
  for (int i = 0; i < server.args(); i++) {
    String k = server.argName(i), v = server.arg(i);
    if (k == "ch") {
      pending = v.toInt();
      if (pending < 1 || pending > RELAYS) {
        server.send(400, "application/json", "{\"error\":\"ch must be 1.." + String(RELAYS) + "\"}");
        return;
      }
    } else if (k == "on" && pending > 0) {
      setRelay(pending - 1, v == "1" || v == "true");
      pending = -1;
      changed++;
    }
  }
  if (!changed) {
    server.send(400, "application/json", "{\"error\":\"need ch=N&on=0|1\"}");
    return;
  }
  handleState();
}

void startWifi() {
  WiFi.mode(WIFI_STA);
  WiFi.setHostname(HOSTNAME);
  WiFi.setSleep(false);  // без сна плата отвечает сразу, а не через сотни миллисекунд
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  wifiStartedAt = millis();
}

void setup() {
  for (int i = 0; i < RELAYS; i++) {
    // сначала уровень "выключено", потом выход: реле не щёлкнет при включении платы
    digitalWrite(RELAY_PINS[i], RELAY_ACTIVE_LOW ? HIGH : LOW);
    pinMode(RELAY_PINS[i], OUTPUT);
  }
  Serial.begin(115200);
  dht.begin();
  startWifi();

  server.on("/", []() { server.send_P(200, "text/html; charset=utf-8", PAGE); });
  server.on("/state", HTTP_GET, handleState);
  server.on("/history", HTTP_GET, handleHistory);
  server.on("/set", HTTP_POST, handleSet);
  server.on("/set", HTTP_OPTIONS, []() {
    server.sendHeader("Access-Control-Allow-Origin", "*");
    server.sendHeader("Access-Control-Allow-Headers", "X-Token");
    server.send(204);
  });
  server.onNotFound([]() { server.send(404, "text/plain", "not found"); });
  const char *headers[] = {"X-Token"};
  server.collectHeaders(headers, 1);
  server.begin();
}

void loop() {
  server.handleClient();
  unsigned long now = millis();

  if (now - readAt >= READ_EVERY_MS) {
    readAt = now;
    readSensor();
  }
  if (now - historyAt >= HISTORY_STEP_MS && sensorOk()) {
    historyAt = now;
    remember();
  }

  static bool announced = false;
  if (WiFi.status() == WL_CONNECTED) {
    if (!announced) {
      announced = true;
      MDNS.begin(HOSTNAME);
      MDNS.addService("http", "tcp", 80);
      Serial.printf("stand: http://%s  (http://%s.local)\n", WiFi.localIP().toString().c_str(), HOSTNAME);
    }
  } else {
    announced = false;
    if (!apStarted && now - wifiStartedAt > 20000) {
      // домашний Wi-Fi не нашёлся: своя сеть, чтобы до сайта всё равно можно было дойти
      WiFi.mode(WIFI_AP_STA);
      WiFi.softAP("Ilim-Stand", "ilimstand");
      WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
      apStarted = true;
      Serial.println("stand: no Wi-Fi, own network Ilim-Stand, http://192.168.4.1");
    }
  }

  static unsigned long printedAt = 0;
  if (now - printedAt > 10000) {
    printedAt = now;
    Serial.printf("hum %s%%  temp %sC  sensor %s  wifi %s\n", num(hum).c_str(), num(temp).c_str(),
                  sensorOk() ? "ok" : "NO DATA (check wiring)",
                  WiFi.status() == WL_CONNECTED ? WiFi.localIP().toString().c_str() : "-");
  }
}
