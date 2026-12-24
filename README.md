# Deezer ARL Helper (HA-Add-on + Begleit-Integration)

Hält den **ARL-Token** der Deezer-Quelle in Music Assistant dauerhaft gültig und meldet
zuverlässig, wenn er abläuft - statt blind nach einem Monat zu raten.

## Warum das funktioniert (gemessen, 2026-12-24)

| Fait | Beleg |
|---|---|
| Der ARL gilt **exakt 180 Tage ab Ausstellung** | Selbsttest: Login 06:06:28 -> Ablauf `2027-06-22T06:06:28` |
| Beim **Besuch von deezer.com** wird derselbe Token neu ausgestellt und sein Ablauf auf `jetzt + 180 Tage` geschoben | Watch: `rotiert: false`, `ablauf_verändert: true`; Helper-Lauf: 07:51 -> 09:02, Hash identisch |
| Ein **erneuter Login entwertet den alten Token NICHT** | Selbsttest Frage A: "alter ARL nach Re-Login noch gültig? JA" |
| Das Profil braucht **kein gespeichertes Passwort**, solange der `refresh-token-Deezer` lebt | Peek: kein `arl`-Cookie im Profil, aber Autolog liefert `userId` und mintet `arl` neu |
| Deezer meldet kaputte Tokens explizit | `deezer_userAutolog` -> `{"error":{"USER_AUTH_ERROR":"arl_expired"}}` |
| Login liegt auf `account.deezer.com` (nicht mehr `www.deezer.com/#login_mail`), Akamai-PoW-Challenge (HTTP 428) löst ein echter Browser selbst | PoC mit Headless-Chromium: Versuch 1 = 428, Versuch 2/3 = 200 |

Daraus die Strategie: **wöchentlich deezer.com besuchen** (schiebt das Fenster des Tokens,
den MA bereits besitzt) -> kein MA-Write, kein Passwort, keine Unterbrechung. Nur wenn der
Token-Wert doch rotiert oder ungültig wird, schreibt der Helper neu in MA.

## Aufbau

```
repository.yaml                     # Supervisor-Add-on-Quelle (Git-URL eintragen!)
deezer_arl_helper/
  config.yaml                       # Add-on-Manifest (host_network, ingress, discovery)
  Dockerfile                        # Alpine-Basis + System-Chromium
  run.sh                            # s6-Service
  app/
    main.py                         # HTTP-API + Ingress-UI + Scheduler
    deezer.py                       # Browserprofil, ARL lesen, Gültigkeit, Login + 428-Retry
    cdp.py                          # minimaler Chrome-DevTools-Client (ohne Playwright)
    masset.py                       # MA-WebSocket: config/providers/save + reload + Status
    bootstrap.py                    # spielt die Integration nach /config/custom_components
    store.py                        # /data/state.json + /data/secrets.json (0600)
  integration/custom_components/deezer_arl/   # wird vom Add-on selbst installiert
```

## Installation

1. Git-Repo anlegen (z. B. GitHub, privat) und den Inhalt dieses Ordners pushen.
   In `repository.yaml` und `deezer_arl_helper/config.yaml` die `DEIN-*`-Platzhalter ersetzen.
2. HA: Einstellungen -> Systemeinstellungen -> Add-ons -> Add-on-Store -> ⋮ -> **Add-on-Quellen**
   -> Repo-URL hinzufügen.
3. **Deezer ARL Helper** installieren und starten.
4. Im Add-on-Log steht das generierte **API-Token** (auch in der Ingress-Oberfläche).
5. Das Add-on kopiert die Integration nach `/config/custom_components/deezer_arl` und startet
   HA Core einmalig neu. Danach erscheint der Config-Flow "Deezer ARL Helper" (per Discovery
   vorbefüllt) -> API-Token eintragen.
6. In der Ingress-UI den **MA-Token** eintragen (MA -> Einstellungen -> Benutzer, Scope
   `CONFIG_PROVIDERS_OWN`). Optional Deezer-Zugangsdaten, falls das Profil jemals rausfällt.

## Optionen

| Option | Default | Bedeutung |
|---|---|---|
| `ma_url` | `http://localhost:8095` | Adresse des MA-Add-on (host_network) |
| `deezer_instance` | leer | MA-Instanz-ID; leer = automatisch, bei mehreren Deezer-Quellen verpflichtend |
| `renew_mode` | `manual` | `manual` = nur Flag + Taste, `auto` = volle Automatik |
| `warn_days` | 21 | ab so vielen Resttagen gilt `arl_expires_soon` |
| `check_interval_days` | 5 | Rhythmus des Profil-Besuchs |
| `install_integration` | true | Integration selbst in /config ablegen |
| `auto_restart_core` | true | Nach einem Integrations-Update selbst HA Core neu starten; `false` setzt nur das Flag `restart_pending` |

## Entitäten

* `binary_sensor.*_arl_ok` - **Hauptflag**: an = alles gut
* `binary_sensor.*_arl_expired_or_missing`, `..._arl_expires_soon`,
  `..._relogin_needed`, `..._push_pending` - `device_class: problem`
* `sensor.*_arl_restlaufzeit` (Tage), `sensor.*_arl_läuft_ab` (Datum),
  `sensor.*_ma_quellenstatus`, `sensor.*_deezer_fehlercode`, `sensor.*_arl_fingerprint`
* `button.*_arl_jetzt_prüfen`, `button.*_arl_jetzt_erneuern`

## Beispiel-Automation

```yaml
- alias: "Deezer ARL: Quelle stirbt"
  trigger:
    - platform: state
      entity_id: binary_sensor.deezer_arl_helper_arl_gultig
      to: "off"
  action:
    - service: notify.mobile_app_handy
      data:
        title: "Music Assistant: Deezer defekt"
        message: >-
          Code: {{ state_attr('binary_sensor.deezer_arl_helper_arl_gultig','arl_code') }}
          / MA-Status: {{ state_attr('binary_sensor.deezer_arl_helper_arl_gultig','ma_status') }}
- alias: "Deezer ARL: Vorwarnung"
  trigger:
    - platform: numeric_state
      entity_id: sensor.deezer_arl_helper_arl_restlaufzeit
      below: 14
  action:
    - service: notify.mobile_app_handy
      data: { message: "Deezer-Token läuft in {{ states(...) }} Tagen ab" }
```

## Stand: was getestet ist und was nicht

**Getestet:** ARL-Sliding/-Rotation/-Gültigkeit (gegen dein Profil), Helper-Kern
(Chromium-CDP, ARL lesen, Autolog-Probe), YAML/Manifest-Struktur, Selbstinstallations-Logik.

**Noch nicht getestet:** MA-WebSocket-Push gegen deine MA-Instanz (braucht MA-Token),
Build des Add-on-Images auf deiner HAOS-Instanz, Akamai-Verhalten von deiner Wohn-IP aus
(im Testlabor trat die 428-Challenge auf, wurde aber vom Browser selbst gelöst),
Langzeitleben von `refresh-token-Deezer` (löst die Frage, ab wann wieder ein Passwort nötig ist).

## ARL aus MA lesen und prüfen

Der Knopf **„ARL aus MA prüfen"** holt den bei Music Assistant hinterlegten ARL
(`config/providers/get_value`, Schlüssel `arl_token`), prüft ihn **ohne Browser**
gegen Deezer (`deezer_userAutolog`, bei kaputtem Token `arl_expired`) und vergleicht
ihn mit dem ARL des Browserprofils. Endpunkt: `POST /api/ma_arl_check`.

Gespeichert wird ausschließlich der Fingerabdruck (SHA-256, gekürzt) samt Gültigkeit,
Fehlercode, Instanz und Zeitstempel — der ARL-Wert selbst landet in keiner Datei,
nicht in `state.json`, nicht in `secrets.json` und nicht in einer API-Antwort.
Daraus entstehen zwei zusätzliche Sensoren:

| Sensor | Bedeutung |
| --- | --- |
| `binary_sensor.deezer_arl_helper_arl_in_ma_von_deezer_abgelehnt` | Deezer nimmt den in MA gespeicherten ARL nicht mehr an — die Quelle spielt stumm, ohne dass HA es bisher wüsste |
| `binary_sensor.deezer_arl_helper_ma_hat_einen_anderen_arl_als_das_profil` | Profil und MA haben unterschiedliche ARLs, eine Übernahme steht aus |

Beachte den Umfang des MA-Tokens: `config/providers/get_value` braucht
`CONFIG_PROVIDERS_READ`, das Schreiben in `push_arl` braucht `CONFIG_PROVIDERS_OWN`.
Fehlt beides, meldet der Helper 403 mit Klartext.

## Sicherheit

* `/data/profile` (135 MB) enthält den **live Abo-Login** (ARL + refresh-token) -> das Add-on
  setzt `backup: disable`, es steckt also in **keiner** HA-Sicherung.
* Das Deezer-Passwort wird nur gespeichert, wenn in der UI ausdrücklich "speichern" gewählt wird
  (`/data/secrets.json`, Modus 0600).
* Der ARL-Wert selbst wird nirgends geloggt, nur sein SHA-256-Fingerprint (12 Zeichen).
* Ein ARL ist ein Vollzugriff-Token: niemals in Issues/Screenshots teilen.
