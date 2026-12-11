// Скопируйте в secrets.h и впишите данные MQTT-брокера (пользователь stand).
#pragma once
#define MQTT_HOST "ruba.memorymee.org"
#define MQTT_PORT 8883
#define MQTT_USER "stand"
#define MQTT_PASSWORD "пароль пользователя stand"
// Необязательно: сети Wi-Fi (только 2,4 ГГц), к которым плата подключается сама. Пробует по порядку;
// если ни одной нет рядом, раздаёт сеть Ilim-Stand для настройки с телефона.
// #define WIFI_NETWORKS {"домашняя сеть", "пароль"}, {"телефон", "пароль"}
