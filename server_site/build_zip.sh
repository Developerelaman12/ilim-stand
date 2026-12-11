#!/bin/sh
# Собирает ../../ilim-stand-site.zip: сайт и MCP-сервер для установки на сервер. Секретов в архиве нет.
set -e
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d)
dst="$tmp/ilim-stand-site"
mkdir "$dst"
cp "$here"/app.py "$here"/index.html "$here"/requirements.txt "$here"/.env.example "$here"/README.md \
   "$here"/ilim-stand-site.service "$here"/ilim-stand-mcp.service "$here"/nginx-stand.conf "$dst"/
cp "$here"/../server.py "$dst"/mcp_server.py
cp "$here"/../stand.py "$dst"/stand.py
cp "$here"/../devices_4ch.json "$dst"/devices.json
out="$here/../../ilim-stand-site.zip"
rm -f "$out"
(cd "$tmp" && zip -qr "$out" ilim-stand-site)
rm -rf "$tmp"
unzip -l "$out"
