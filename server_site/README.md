# Стенд умного дома: сайт и MCP-сервер для бота

Задача: поставить на сервер `ruba.memorymee.org` две службы из этого архива.

| Служба | Адрес после установки | Для кого | Вход |
|---|---|---|---|
| Сайт | `https://ruba.memorymee.org/stand/` | люди: влажность, температура, кнопки 4 реле | логин и пароль |
| MCP-сервер | `https://ruba.memorymee.org/stand-mcp/mcp` | Илим-бот: включает реле и читает датчик | токен |

## Как это устроено

- Стенд — плата ESP8266 с датчиком DHT11 и 4 реле. Она по Wi-Fi публикует данные в MQTT-брокер на этом сервере (`ilim/stand/...`) и слушает там команды. Если стенд подключён к ноутбуку по USB, то же самое делает за него мост на ноутбуке.
- Сайт (`app.py`) и MCP-сервер (`mcp_server.py`) подключаются к брокеру под MQTT-логином `app`. Команда реле — это `ON`/`OFF` в `ilim/stand/relay/N/set`; обе службы ждут, пока стенд подтвердит переключение.
- Обе службы слушают только `127.0.0.1` (порты 8090 и 8766). Наружу их выпускает nginx по https.
- Без пароля сайт не запускается, без токена не запускается MCP-сервер: через них включают реле.

## Файлы

| Файл | Что это |
|---|---|
| `app.py`, `index.html` | сайт |
| `mcp_server.py`, `stand.py` | MCP-сервер |
| `devices.json` | названия устройств на реле 1–4 и сценарии для бота |
| `requirements.txt` | зависимости |
| `.env.example` | образец настроек (общий для обеих служб) |
| `ilim-stand-site.service`, `ilim-stand-mcp.service` | службы systemd |
| `nginx-stand.conf` | кусок конфига nginx для `/stand/` и `/stand-mcp/` |

## Установка

Работай только с тем, что нужно этим двум службам: не останавливай и не перенастраивай чужие службы и сайты.

1. **Проверь сервер.**
   - Свободны ли порты `127.0.0.1:8090` и `127.0.0.1:8766` (`ss -ltnp | grep -E '8090|8766'`). Если порт занят, возьми другой и поменяй его в `.env` и в `nginx-stand.conf`.
   - Какой веб-сервер отвечает на 443 для `ruba.memorymee.org` (nginx, caddy, apache или никакой).
   - Версия Python: нужен **3.10 или новее** с модулем `venv` (`python3 --version`).
2. **Разложи файлы.**
   ```bash
   unzip ilim-stand-site.zip -d /opt/      # файлы окажутся в /opt/ilim-stand-site
   cd /opt/ilim-stand-site
   python3 -m venv venv
   venv/bin/pip install -r requirements.txt
   ```
   Если сайт из прошлой версии архива уже стоит в `/opt/ilim-stand-site`, распакуй поверх (`unzip -o`), файл `.env` при этом сохранится. Потом добавь в него новые строки про MCP из `.env.example`.
3. **Настрой.**

   Если вместе с архивом тебе дали готовый файл `ilim-stand-site.env`, положи его как `/opt/ilim-stand-site/.env`, сделай `chmod 600 .env` и переходи к шагу 4: пароли и токен в нём уже вписаны.

   Если готового файла нет:
   ```bash
   cp -n .env.example .env
   chmod 600 .env
   ```
   В `.env` впиши:
   - `MQTT_PASSWORD` — пароль MQTT-пользователя `app`, его ты создавал при настройке брокера;
   - `SITE_PASSWORD` — новый случайный пароль для входа на сайт: `openssl rand -hex 16`;
   - `STAND_MCP_TOKEN` — новый случайный токен для бота: `openssl rand -hex 24`.

   `MQTT_HOST=ruba.memorymee.org` и порт `8883` оставь как есть, даже если брокер на этом же сервере: сертификат выписан на домен, и по `localhost` TLS не пройдёт.
4. **Проверь вручную.**
   ```bash
   set -a; . ./.env; set +a
   venv/bin/python app.py &                                   # должно напечатать "mqtt: connected"
   STAND_MQTT=1 STAND_MCP_PUBLIC=1 STAND_CONFIG=$PWD/devices.json \
     venv/bin/python mcp_server.py --http --port 8766 &
   sleep 10
   curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8090/state          # 401
   curl -s -u "admin:$SITE_PASSWORD" http://127.0.0.1:8090/state                 # JSON
   curl -s -o /dev/null -w "%{http_code}\n" -X POST http://127.0.0.1:8766/mcp    # 401
   kill %1 %2
   ```
   В JSON сайта должно быть `"broker": true`. Если стенд включён и в сети, там же будут `"online": true` и влажность в `"hum"`. Если `"online": false`, службы настроены правильно, просто стенд сейчас выключен.
5. **Службы systemd.**
   ```bash
   cp ilim-stand-site.service ilim-stand-mcp.service /etc/systemd/system/
   systemctl daemon-reload
   systemctl enable --now ilim-stand-site ilim-stand-mcp
   journalctl -u ilim-stand-site -n 20 --no-pager      # "mqtt: connected"
   systemctl is-active ilim-stand-mcp                  # active
   ```
6. **Веб-сервер.**
   - **nginx уже обслуживает `ruba.memorymee.org` на 443.** Вставь содержимое `nginx-stand.conf` внутрь его блока `server { ... }`, затем `nginx -t && systemctl reload nginx`.
   - **Другой веб-сервер** (caddy, apache). Сделай то же самое его средствами: `/stand/` проксировать на `http://127.0.0.1:8090/`, а `/stand-mcp/` на `http://127.0.0.1:8766/`, в обоих случаях отрезая префикс. Для `/stand-mcp/` выключи буферизацию ответа: MCP отвечает потоком.
   - **Веб-сервера нет.** Поставь nginx и выпусти сертификат `certbot --nginx -d ruba.memorymee.org`. Перед этим посмотри, как продлевается сертификат брокера (`/etc/letsencrypt/renewal/ruba.memorymee.org.conf`). Если там `authenticator = standalone`, после установки nginx порт 80 будет занят, и продление сломается. Переведи продление на nginx или webroot и сохрани хук, который перезапускает mosquitto после продления.
   - Порт 443 (и 80 для сертификата) должен быть открыт в файрволе. Остальные правила не трогай.
7. **Проверь снаружи.**
   ```bash
   curl -s -o /dev/null -w "%{http_code}\n" https://ruba.memorymee.org/stand/state            # 401
   curl -s -u "admin:<пароль>" https://ruba.memorymee.org/stand/state                        # JSON
   curl -s -o /dev/null -w "%{http_code}\n" -X POST https://ruba.memorymee.org/stand-mcp/mcp  # 401
   curl -s -X POST https://ruba.memorymee.org/stand-mcp/mcp \
     -H "Authorization: Bearer <токен>" -H "Content-Type: application/json" \
     -H "Accept: application/json, text/event-stream" \
     -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"check","version":"1"}}}'
   ```
   Последняя команда должна вернуть ответ со словом `smart-stand`.

## Как подключить бота

MCP-сервер работает по протоколу Streamable HTTP.

- Адрес: `https://ruba.memorymee.org/stand-mcp/mcp`
- Заголовок: `Authorization: Bearer <STAND_MCP_TOKEN>`

Инструменты, которые получит бот:

| Инструмент | Что делает |
|---|---|
| `stand_status` | что включено, показания датчика, список сценариев |
| `stand_climate` | влажность и температура словами: сухо / норма / влажно |
| `stand_set(device, on)` | включить или выключить устройство: по id, по названию или «реле 2»; `all` — всё сразу |
| `stand_scene(name)` | сценарий: `leave`, `home`, `night`, `morning` |

Пример для бота на LiveKit Agents (Python):

```python
from livekit.agents import mcp

session = AgentSession(
    ...,
    mcp_servers=[
        mcp.MCPServerHTTP(
            url="https://ruba.memorymee.org/stand-mcp/mcp",
            headers={"Authorization": "Bearer " + os.environ["STAND_MCP_TOKEN"]},
        ),
    ],
)
```

Токен храни в `.env` бота, не в коде. Для Claude Code и других клиентов с файлом `.mcp.json`:

```json
{"mcpServers": {"smart-stand": {"type": "http", "url": "https://ruba.memorymee.org/stand-mcp/mcp",
  "headers": {"Authorization": "Bearer <токен>"}}}}
```

## Что на каком реле

Названия для бота — в `devices.json`: реле 1 «Свет в гостиной», 2 «Свет на кухне», 3 «Вентилятор», 4 «Розетка». Бот понимает и «реле 1»…«реле 4». Если к реле подключено другое, поменяй `name` и `aliases` в `devices.json` и `RELAY_NAMES` в `.env`, затем `systemctl restart ilim-stand-site ilim-stand-mcp`.

## Что вернуть в ответе

- Адрес сайта и адрес MCP-сервера.
- Что изменил в nginx (или в другом веб-сервере) и в файрволе.
- Вывод проверок из шагов 4 и 7.
- Логин и пароль сайта и токен MCP — одним блоком в самом конце ответа.

## Обновление

Распакуй новый архив поверх (`unzip -o`), затем `systemctl restart ilim-stand-site ilim-stand-mcp`. Файл `.env` не трогай.
