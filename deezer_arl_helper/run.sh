#!/bin/sh
# Bewusst kein bashio/with-contenv: der Helper liest seine Optionen direkt aus
# /data/options.json, das der Supervisor schreibt. Weniger Abhaengigkeiten im Image.
mkdir -p /data/profile
cd /opt/helper || exit 1
exec python3 main.py
