// Стенд умного дома на ESP8266 (NodeMCU, Wemos D1 mini): датчик DHT11 и блок из 4 реле.
// Работает сам, без ноутбука: по Wi-Fi подключается к MQTT-брокеру (TLS) и публикует то же, что
// раньше публиковал мост на ноутбуке, поэтому сайт на сервере работает с ним без изменений.
//
//   ilim/stand/availability      online / offline (retained, LWT)
//   ilim/stand/state             {"temp":24.0,"hum":41.0,"ch":[0,1,0,0],"sensor_ok":true} (retained)
//   ilim/stand/humidity          41.0 (retained)
//   ilim/stand/temperature       24.0 (retained)
//   ilim/stand/relay/1..4        ON / OFF (retained)
//   ilim/stand/relay/1..4/set    команда ON / OFF
//
// Wi-Fi настраивается с телефона: если плата не знает сеть, она поднимает свою сеть "Ilim-Stand"
// (пароль ilimstand). Подключитесь к ней, откроется страница: выберите домашний Wi-Fi (2,4 ГГц)
// и введите пароль. Плата запомнит его.
//
// В домашней сети у платы есть и своя страница: http://ilim-stand.local или http://<адрес платы>.
//
// Без Wi-Fi стенд тоже работает: реле и датчик управляются по USB (115200), как у Arduino Mega:
//   S            -> {"temp":..,"hum":..,"ch":[..],"sensor_ok":..,"age_ms":..}
//   R <1..4> <0|1> -> переключить реле и вернуть то же
//   D            -> самопроверка выводов реле (подключён ли провод, нет ли замыканий)
// После включения плата пишет строку READY.
//
// Подключение: DHT11 S -> D7, + -> 3V, - -> G; реле IN1..IN4 -> D2, D3, D5, D6, VCC -> VU (5 В), GND -> G.
// Библиотеки: "DHT sensor library", "Adafruit Unified Sensor", "PubSubClient", "WiFiManager".

#include <ESP8266WiFi.h>
#include <ESP8266WebServer.h>
#include <ESP8266mDNS.h>
#include <WiFiClientSecure.h>
#include <PubSubClient.h>
#include <WiFiManager.h>
#include <DHT.h>
#include <time.h>

#include "secrets.h"  // MQTT_HOST, MQTT_PORT, MQTT_USER, MQTT_PASSWORD, сети Wi-Fi (WIFI_NETWORKS)
#include "certs.h"    // корневые сертификаты Let's Encrypt (ISRG Root X1, X2)
#include "page.h"     // страница стенда

// ---- выводы (номера GPIO; на плате подписаны как D7, D2, D3, D5, D6) ----
const int DHT_PIN = 13;                     // D7
// Провода припаяны со сдвигом на один вывод: IN1 -> D2, IN2 -> D3, IN3 -> D5, IN4 -> D6.
// D3 (GPIO0) участвует в загрузке платы: реле 2 коротко щёлкает при подаче питания и горит во время
// прошивки по USB. Для стенда это не мешает; нагрузку, которой нельзя мигать, вешайте на реле 1, 3, 4.
const int RELAY_PINS[4] = {4, 0, 14, 12};   // D2, D3, D5, D6
// Синие блоки реле включаются низким уровнем (IN = 0). Если у вас наоборот, поставьте false.
const bool RELAY_ACTIVE_LOW = true;
const int RELAYS = 4;

const char *HOSTNAME = "ilim-stand";
const char *BASE = "ilim/stand";
const unsigned long READ_EVERY_MS = 2500;      // DHT11 нельзя опрашивать чаще раза в секунду
const unsigned long HEARTBEAT_MS = 60000;      // state публикуется при изменении и не реже раза в минуту
const unsigned long HISTORY_STEP_MS = 30000;
const int HISTORY = 120;                       // 120 точек по 30 с = час

DHT dht(DHT_PIN, DHT11);
ESP8266WebServer server(80);
BearSSL::WiFiClientSecure tls;
BearSSL::X509List roots;
PubSubClient mqtt(tls);

bool relayOn[RELAYS] = {false, false, false, false};
float temp = NAN, hum = NAN;
unsigned long readAt = 0, goodAt = 0, publishedAt = 0, historyAt = 0, mqttTryAt = 0;
String lastState;
WiFiManager wm;

// Wi-Fi: сохранённая сеть -> сети из secrets.h по очереди -> портал Ilim-Stand. Плата при этом не стоит
// на месте: реле, датчик и команды по USB работают всё время.
struct Net { const char *ssid; const char *pass; };
#if defined(WIFI_NETWORKS)
const Net NETS[] = { WIFI_NETWORKS };
#elif defined(WIFI_SSID)
const Net NETS[] = { {WIFI_SSID, WIFI_PASS} };
#else
const Net NETS[] = { {nullptr, nullptr} };
#endif
const int NET_COUNT = NETS[0].ssid ? sizeof(NETS) / sizeof(NETS[0]) : 0;
int netIdx = 0;
enum NetPhase { TRY_SAVED, TRY_DEFAULT, PORTAL, UP };
NetPhase phase = TRY_SAVED;
unsigned long phaseAt = 0;
unsigned long lostAt = 0;                      // когда пропал Wi-Fi, к которому плата была подключена
const unsigned long TRY_MS = 15000;            // столько ждём подключения к одной сети
const unsigned long LOST_MS = 60000;           // сеть пропала на минуту: пробуем остальные
const unsigned long PORTAL_RETRY_MS = 180000;  // через 3 минуты пустого портала пробуем сети заново
char line[32];
uint8_t lineLen = 0;
void startPhase(NetPhase p);
void startNetwork();
void network();
float histHum[HISTORY], histTemp[HISTORY];
int histLen = 0, histHead = 0;

void publishState(bool force);

// ---------- relays and sensor ----------

void setRelay(int i, bool on) {
  relayOn[i] = on;
  digitalWrite(RELAY_PINS[i], (on != RELAY_ACTIVE_LOW) ? HIGH : LOW);
}

bool sensorOk() {
  return goodAt != 0 && millis() - goodAt < 15000;
}

String num(float v) {
  return isnan(v) ? String("null") : String(v, 1);
}

void readSensor() {
  float h = dht.readHumidity(), t = dht.readTemperature();
  if (!isnan(h) && !isnan(t)) {
    hum = h;
    temp = t;
    goodAt = millis();
  }
}

String stateJson() {
  bool ok = sensorOk();
  String s = "{\"temp\":" + (ok ? num(temp) : String("null")) + ",\"hum\":" + (ok ? num(hum) : String("null")) + ",\"ch\":[";
  for (int i = 0; i < RELAYS; i++) {
    if (i) s += ",";
    s += relayOn[i] ? "1" : "0";
  }
  s += "],\"sensor_ok\":";
  s += ok ? "true" : "false";
  s += "}";
  return s;
}

// ---------- commands over USB ----------

void printState() {
  String s = stateJson();
  s.remove(s.length() - 1);
  s += ",\"age_ms\":" + (goodAt ? String(millis() - goodAt) : String("null")) + "}";
  Serial.println(s);
}

// ---------- self-check over USB: "D" ----------
// Вывод на миг ставится в 0 и отпускается. Если к нему подключён вход блока реле, блок подтянет его
// обратно вверх ("1"); у пустого вывода так и останется "0". Ещё проверяется, что вывод сам выдаёт 0 и 1
// и не замкнут на соседние. Реле на это время отпускаются и потом возвращаются как были.

const char *PIN_NAMES[RELAYS] = {"D2", "D3", "D5", "D6"};

String probe(int pin) {
  const unsigned int waits[] = {20, 200, 2000, 5000};  // мкс после отпускания
  String bits;
  for (unsigned int w : waits) {
    pinMode(pin, OUTPUT);
    digitalWrite(pin, LOW);
    delayMicroseconds(500);
    pinMode(pin, INPUT);
    delayMicroseconds(w);
    bits += digitalRead(pin) ? '1' : '0';
  }
  return bits;
}

bool drives(int pin) {
  pinMode(pin, OUTPUT);
  digitalWrite(pin, LOW);
  delayMicroseconds(50);
  bool lo = digitalRead(pin) == LOW;
  digitalWrite(pin, HIGH);
  delayMicroseconds(50);
  bool hi = digitalRead(pin) == HIGH;
  return lo && hi;
}

void restoreRelays() {
  for (int i = 0; i < RELAYS; i++) {
    digitalWrite(RELAY_PINS[i], (relayOn[i] != RELAY_ACTIVE_LOW) ? HIGH : LOW);
    pinMode(RELAY_PINS[i], OUTPUT);
  }
}

void diagnose() {
  String s = "{\"diag\":{\"pins\":{";
  for (int i = 0; i < RELAYS; i++) {
    if (i) s += ",";
    s += "\"" + String(PIN_NAMES[i]) + "\":{\"probe\":\"" + probe(RELAY_PINS[i]) + "\",\"drives\":";
    s += drives(RELAY_PINS[i]) ? "true" : "false";
    s += "}";
    restoreRelays();
  }
  s += "},\"empty_D0\":\"" + probe(16) + "\"";
  pinMode(16, INPUT);
  // замыкания: один вывод в 0, остальные с подтяжкой вверх; кто тоже показал 0 - замкнут с ним
  s += ",\"shorts\":[";
  bool first = true;
  for (int i = 0; i < RELAYS; i++) {
    for (int j = 0; j < RELAYS; j++)
      if (j != i) pinMode(RELAY_PINS[j], INPUT_PULLUP);
    pinMode(RELAY_PINS[i], OUTPUT);
    digitalWrite(RELAY_PINS[i], LOW);
    delayMicroseconds(300);
    for (int j = i + 1; j < RELAYS; j++) {
      if (digitalRead(RELAY_PINS[j]) == LOW) {
        if (!first) s += ",";
        first = false;
        s += "\"" + String(PIN_NAMES[i]) + "-" + String(PIN_NAMES[j]) + "\"";
      }
    }
  }
  restoreRelays();
  s += "],\"reset\":\"" + ESP.getResetReason() + "\",\"uptime_s\":" + String(millis() / 1000);
  s += ",\"heap\":" + String(ESP.getFreeHeap()) + ",\"ch\":[";
  for (int i = 0; i < RELAYS; i++) {
    if (i) s += ",";
    s += relayOn[i] ? "1" : "0";
  }
  s += "]}}";
  Serial.println(s);
}

void command(char *s) {
  if (s[0] == 'D') {
    diagnose();
  } else if (s[0] == 'S') {
    printState();
  } else if (s[0] == 'R') {
    int ch = 0, on = -1;
    sscanf(s + 1, "%d %d", &ch, &on);
    if (ch < 1 || ch > RELAYS || (on != 0 && on != 1)) {
      Serial.println("{\"error\":\"use R <1..4> <0|1>\"}");
      return;
    }
    setRelay(ch - 1, on == 1);
    printState();
    publishState(true);
  } else if (s[0]) {
    Serial.println("{\"error\":\"unknown command\"}");
  }
}

void readSerial() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') {
      line[lineLen] = 0;
      if (lineLen) command(line);
      lineLen = 0;
    } else if (lineLen < sizeof(line) - 1) {
      line[lineLen++] = c;
    }
  }
}

// ---------- MQTT ----------

String topic(const char *tail) {
  return String(BASE) + "/" + tail;
}

void publishState(bool force) {
  if (!mqtt.connected()) return;
  String s = stateJson();
  if (!force && s == lastState && millis() - publishedAt < HEARTBEAT_MS) return;
  lastState = s;
  publishedAt = millis();
  // "online" повторяется с каждой публикацией: если его затёр кто-то другой (мост на ноутбуке отключился
  // и брокер объявил "offline"), через минуту всё встанет на место
  mqtt.publish(topic("availability").c_str(), "online", true);
  mqtt.publish(topic("state").c_str(), s.c_str(), true);
  if (sensorOk()) {
    mqtt.publish(topic("humidity").c_str(), num(hum).c_str(), true);
    mqtt.publish(topic("temperature").c_str(), num(temp).c_str(), true);
  }
  for (int i = 0; i < RELAYS; i++) {
    String t = topic("relay/") + String(i + 1);
    mqtt.publish(t.c_str(), relayOn[i] ? "ON" : "OFF", true);
  }
}

void onMessage(char *t, byte *payload, unsigned int len) {
  // ilim/stand/relay/N/set  ->  ON / OFF
  String tp(t), word;
  for (unsigned int i = 0; i < len && i < 8; i++) word += (char)toupper(payload[i]);
  word.trim();
  String prefix = topic("relay/");
  if (!tp.startsWith(prefix) || !tp.endsWith("/set")) return;
  int ch = tp.substring(prefix.length(), tp.length() - 4).toInt();
  if (ch < 1 || ch > RELAYS) return;
  if (word == "ON" || word == "1" || word == "TRUE") setRelay(ch - 1, true);
  else if (word == "OFF" || word == "0" || word == "FALSE") setRelay(ch - 1, false);
  else return;
  Serial.printf("mqtt: relay %d %s\n", ch, word.c_str());
  publishState(true);
}

void connectMqtt() {
  if (mqtt.connected() || WiFi.status() != WL_CONNECTED) return;
  if (mqttTryAt && millis() - mqttTryAt < 5000) return;  // не чаще раза в 5 с
  mqttTryAt = millis();
  String id = "ilim-stand-esp-" + String(ESP.getChipId(), HEX);
  Serial.printf("mqtt: connecting to %s:%d ... ", MQTT_HOST, MQTT_PORT);
  if (mqtt.connect(id.c_str(), MQTT_USER, MQTT_PASSWORD, topic("availability").c_str(), 1, true, "offline")) {
    Serial.println("connected");
    mqtt.publish(topic("availability").c_str(), "online", true);
    mqtt.subscribe(topic("relay/+/set").c_str(), 1);
    publishState(true);
  } else {
    char err[80] = "";
    tls.getLastSSLError(err, sizeof(err));
    Serial.printf("failed, state %d %s\n", mqtt.state(), err);
  }
}

// ---------- local web page (same as on the ESP32 version) ----------

void sendJson(const String &body) {
  server.sendHeader("Cache-Control", "no-store");
  server.send(200, "application/json", body);
}

void handleState() {
  String s = stateJson();
  s.remove(s.length() - 1);  // дописываем поля, которые нужны странице
  s += ",\"age_ms\":" + (goodAt ? String(millis() - goodAt) : String("null"));
  s += ",\"uptime_s\":" + String(millis() / 1000);
  s += ",\"rssi\":" + String(WiFi.RSSI());
  s += ",\"ip\":\"" + WiFi.localIP().toString() + "\",\"token\":false,\"mqtt\":";
  s += mqtt.connected() ? "true" : "false";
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
  int pending = -1, changed = 0;
  for (int i = 0; i < server.args(); i++) {
    String k = server.argName(i), v = server.arg(i);
    if (k == "ch") {
      pending = v.toInt();
      if (pending < 1 || pending > RELAYS) {
        server.send(400, "application/json", "{\"error\":\"ch must be 1..4\"}");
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
  publishState(true);
  handleState();
}

// ---------- setup / loop ----------

void setup() {
  for (int i = 0; i < RELAYS; i++) {
    // сначала уровень "выключено", потом выход: реле не щёлкнет при включении
    digitalWrite(RELAY_PINS[i], RELAY_ACTIVE_LOW ? HIGH : LOW);
    pinMode(RELAY_PINS[i], OUTPUT);
  }
  Serial.begin(115200);
  Serial.println();
  Serial.println("=== Ilim stand (ESP8266) ===");
  dht.begin();

  Serial.println("READY");

  WiFi.hostname(HOSTNAME);
  WiFi.mode(WIFI_STA);
  wm.setConfigPortalBlocking(false);
  wm.setTitle("Стенд умного дома");
  startPhase(TRY_SAVED);
}

void startPhase(NetPhase p) {
  phase = p;
  phaseAt = millis();
  if (p == TRY_SAVED) {
    if (WiFi.SSID().length() == 0) return startPhase(TRY_DEFAULT);
    Serial.printf("wifi: trying saved %s\n", WiFi.SSID().c_str());
    WiFi.begin();
  } else if (p == TRY_DEFAULT) {
    if (netIdx >= NET_COUNT) {
      netIdx = 0;
      return startPhase(PORTAL);
    }
    Serial.printf("wifi: trying %s\n", NETS[netIdx].ssid);
    WiFi.persistent(false);  // сеть из secrets.h не затирает ту, что настроили через портал
    WiFi.begin(NETS[netIdx].ssid, NETS[netIdx].pass);
    WiFi.persistent(true);
  } else if (p == PORTAL) {
    Serial.println("wifi: no network, portal Ilim-Stand is open; relays work over USB");
    wm.startConfigPortal("Ilim-Stand", "ilimstand");
  }
}

void startNetwork() {
  if (wm.getConfigPortalActive()) wm.stopConfigPortal();
  phase = UP;
  netIdx = 0;
  lostAt = 0;
  WiFi.setSleepMode(WIFI_NONE_SLEEP);  // без сна плата отвечает сразу
  Serial.printf("wifi: %s, http://%s\n", WiFi.SSID().c_str(), WiFi.localIP().toString().c_str());

  // Сертификат брокера проверяется по корню Let's Encrypt, а для этого нужны точные дата и время.
  configTime(0, 0, "pool.ntp.org", "time.google.com");
  for (int i = 0; i < 40 && time(nullptr) < 1700000000; i++) {
    delay(250);
    readSerial();
  }
  static bool once = false;
  if (!once) {
    once = true;
    roots.append(ISRG_ROOT_X1);
    roots.append(ISRG_ROOT_X2);
    tls.setTrustAnchors(&roots);
    if (tls.probeMaxFragmentLength(MQTT_HOST, MQTT_PORT, 1024)) tls.setBufferSizes(1024, 1024);  // меньше памяти, если брокер умеет
    mqtt.setServer(MQTT_HOST, MQTT_PORT);
    mqtt.setCallback(onMessage);
    mqtt.setBufferSize(512);
    mqtt.setKeepAlive(30);

    MDNS.begin(HOSTNAME);
    MDNS.addService("http", "tcp", 80);
    server.on("/", []() { server.send_P(200, PSTR("text/html; charset=utf-8"), PAGE); });
    server.on("/state", HTTP_GET, handleState);
    server.on("/history", HTTP_GET, handleHistory);
    server.on("/set", HTTP_POST, handleSet);
    server.onNotFound([]() { server.send(404, "text/plain", "not found"); });
    server.begin();
  }
}

void network() {
  if (phase == UP) {
    if (WiFi.status() == WL_CONNECTED) {
      lostAt = 0;
    } else if (!lostAt) {
      lostAt = millis();
    } else if (millis() - lostAt > LOST_MS) {
      // сеть не вернулась: может, стенд перенесли. Пробуем остальные сети, потом портал.
      Serial.println("wifi: lost, trying the known networks again");
      lostAt = 0;
      mqtt.disconnect();
      return startPhase(TRY_SAVED);
    }
    connectMqtt();
    mqtt.loop();
    server.handleClient();
    MDNS.update();
    return;
  }
  if (phase == PORTAL) wm.process();
  if (WiFi.status() == WL_CONNECTED) return startNetwork();
  unsigned long in = millis() - phaseAt;
  if (phase == TRY_SAVED && in > TRY_MS) startPhase(TRY_DEFAULT);
  else if (phase == TRY_DEFAULT && in > TRY_MS) {
    netIdx++;
    startPhase(TRY_DEFAULT);  // следующая сеть из списка, после последней - портал
  }
  else if (phase == PORTAL && in > PORTAL_RETRY_MS && WiFi.softAPgetStationNum() == 0) {
    // в портал никто не зашёл: может, нужная сеть появилась. Реле при этом не трогаем.
    wm.stopConfigPortal();
    WiFi.mode(WIFI_STA);
    startPhase(TRY_SAVED);
  }
}

void loop() {
  unsigned long now = millis();
  if (now - readAt >= READ_EVERY_MS) {
    readAt = now;
    readSensor();
    publishState(false);
  }
  if (now - historyAt >= HISTORY_STEP_MS && sensorOk()) {
    historyAt = now;
    histHum[histHead] = hum;
    histTemp[histHead] = temp;
    histHead = (histHead + 1) % HISTORY;
    if (histLen < HISTORY) histLen++;
  }
  readSerial();
  network();

  static unsigned long printedAt = 0;
  if (now - printedAt > 30000) {
    printedAt = now;
    Serial.printf("hum %s%%  temp %sC  sensor %s  wifi %s  mqtt %s  heap %u\n", num(hum).c_str(), num(temp).c_str(),
                  sensorOk() ? "ok" : "NO DATA", WiFi.status() == WL_CONNECTED ? WiFi.localIP().toString().c_str() : "-",
                  mqtt.connected() ? "ok" : "-", ESP.getFreeHeap());
  }
}
