// Стенд умного дома на Arduino Mega: датчик DHT11 (влажность, температура) и блок из 4 реле.
//
// У Mega нет Wi-Fi: она подключена к ноутбуку USB-кабелем и отвечает ему строками (115200 бод).
// Сайт и MCP работают на ноутбуке (site_server.py, server.py) и спрашивают её через этот кабель.
//
//   S            -> {"temp":24.0,"hum":41.0,"ch":[0,1,0,0],"sensor_ok":true,"age_ms":800}
//   R 2 1        -> включить реле 2 (R <1..4> <0|1>), ответ - то же состояние
// После включения плата пишет строку READY.
//
// Подключение: DHT11 S -> 2, + -> 5V, - -> GND; реле IN1..IN4 -> 4, 5, 6, 7, VCC -> 5V, GND -> GND.
// Нужны библиотеки "DHT sensor library" и "Adafruit Unified Sensor" (Adafruit).

#include <DHT.h>

const int DHT_PIN = 2;
const int RELAY_PINS[4] = {4, 5, 6, 7};
// Синие блоки реле включаются низким уровнем (IN = 0). Если у вас наоборот, поставьте false.
const bool RELAY_ACTIVE_LOW = true;
const int RELAYS = 4;
const unsigned long READ_EVERY_MS = 2500;  // DHT11 нельзя опрашивать чаще раза в секунду

DHT dht(DHT_PIN, DHT11);
bool relayOn[RELAYS] = {false, false, false, false};
float temp = NAN, hum = NAN;
unsigned long readAt = 0, goodAt = 0;
char line[32];
byte len = 0;

void setRelay(int i, bool on) {
  relayOn[i] = on;
  digitalWrite(RELAY_PINS[i], (on != RELAY_ACTIVE_LOW) ? HIGH : LOW);
}

bool sensorOk() {
  return goodAt != 0 && millis() - goodAt < 15000;
}

void printState() {
  bool ok = sensorOk();
  Serial.print(F("{\"temp\":"));
  if (ok) Serial.print(temp, 1); else Serial.print(F("null"));
  Serial.print(F(",\"hum\":"));
  if (ok) Serial.print(hum, 1); else Serial.print(F("null"));
  Serial.print(F(",\"ch\":["));
  for (int i = 0; i < RELAYS; i++) {
    if (i) Serial.print(',');
    Serial.print(relayOn[i] ? 1 : 0);
  }
  Serial.print(F("],\"sensor_ok\":"));
  Serial.print(ok ? F("true") : F("false"));
  Serial.print(F(",\"age_ms\":"));
  if (goodAt) Serial.print(millis() - goodAt); else Serial.print(F("null"));
  Serial.println('}');
}

void command(char *s) {
  if (s[0] == 'S') {
    printState();
  } else if (s[0] == 'R') {
    int ch = 0, on = -1;
    sscanf(s + 1, "%d %d", &ch, &on);
    if (ch < 1 || ch > RELAYS || (on != 0 && on != 1)) {
      Serial.println(F("{\"error\":\"use R <1..4> <0|1>\"}"));
      return;
    }
    setRelay(ch - 1, on == 1);
    printState();
  } else if (s[0]) {
    Serial.println(F("{\"error\":\"unknown command\"}"));
  }
}

void setup() {
  for (int i = 0; i < RELAYS; i++) {
    // сначала уровень "выключено", потом выход: реле не щёлкнет при включении
    digitalWrite(RELAY_PINS[i], RELAY_ACTIVE_LOW ? HIGH : LOW);
    pinMode(RELAY_PINS[i], OUTPUT);
  }
  Serial.begin(115200);
  dht.begin();
  Serial.println(F("READY"));
}

void loop() {
  unsigned long now = millis();
  if (now - readAt >= READ_EVERY_MS) {
    readAt = now;
    float h = dht.readHumidity(), t = dht.readTemperature();
    if (!isnan(h) && !isnan(t)) {
      hum = h;
      temp = t;
      goodAt = now;
    }
  }
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') {
      line[len] = 0;
      if (len) command(line);
      len = 0;
    } else if (len < sizeof(line) - 1) {
      line[len++] = c;
    }
  }
}
