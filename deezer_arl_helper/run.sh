#!/usr/bin/with-contenv bashio
# with-contenv ist Pflicht: s6-rc startet Dienste ohne das Container-Environment.
# Ohne diesen Shebang fehlen SUPERVISOR_TOKEN & Co. (Optionen lesen wir trotzdem
# direkt aus /data/options.json).
mkdir -p /data/profile
cd /opt/helper || exit 1
exec python3 main.py
