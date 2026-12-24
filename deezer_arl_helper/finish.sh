#!/bin/sh
# Wird von s6 nach jedem Ende des Helper-Prozesses aufgerufen: macht den Exit-Grund
# sichtbar (sonst sieht man im Add-on-Log nur, dass der Dienst neu startet).
echo "[finish] deezer_arl beendet, exit-code=$1"
sleep 3
