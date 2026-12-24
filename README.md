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

## Deezer-Quelle in MA prüfen und erneuern

Der Knopf **„Deezer-Quelle in MA prüfen"** (`POST /api/ma_arl_check`) liest den
Deezer-Eintrag aus `config/providers` und meldet `status` samt `last_error`
(`translation_key`, Grund). Das ist das eigentliche Signal für den Fall, den diese
Kombination verhindern soll: der ARL ist abgelaufen und die Quelle spielt still.

**Wichtig, weil es jede Doku anders darstellt:** Music Assistant hält den
Deezer-ARL in `setup_data`, nicht in den Config-`values`
(`DeezerProvider.handle_async_init` → `get_setup_value("arl_token")`).
`setup_data` wird **nie über die API serialisiert** — `config/providers/get_value`
findet den Schlüssel nicht. Ein Schreiben auf `values` (`config/providers/save`)
überschreibt ihn ebenfalls nicht, weil `get_setup_value` zuerst `setup_data`
ansieht. Der Helper geht deshalb den von MA dafür vorgesehenen Weg:

1. `config/providers/reconfigure` mit der Instanz-ID
2. Formularschritt `user` mit dem neuen `arl_token` beantworten
3. `progress`-Schritt abwarten (`config/flows/get`)
4. Formularschritt `profile` (Family-Profil) bestätigen
5. `finish` — MA schreibt `setup_data` und lädt die Quelle neu

Nur wenn dieser Flow nicht existiert (ältere MA-Version), fällt der Helper auf
`config/providers/save` zurück; welcher Weg genommen wurde, steht in
`ma_push_weg` und `ma_push_schritte`.

**Der Nachweis geht aber trotzdem – über MA selbst:** die Schaltfläche
„MA-Quelle neu laden und ARL nachweisen" (`POST /api/ma_deep_check`) löst
`config/providers/reload` aus. Beim Neuladen verbindet sich Deezer mit dem in
`setup_data` gespeicherten ARL; scheitert das, merkt sich MA den Fehler und
meldet ihn als `last_error` mit `translation_key: arl_rejected`. Der Helper liest
nur dieses Urteil aus – der Tokenwert selbst erreicht ihn zu keinem Zeitpunkt.
Dafür muss der MA-Token den Umfang `CONFIG_PROVIDERS_OWN` haben, und die Quelle
wird dabei kurz neu geladen (laufende Wiedergabe kann einen Moment unterbrochen
werden). Die flache Prüfung ohne dieses Wort lädt nichts neu.

Eine eigene Validierung des in MA gespeicherten ARLs ist über die API nicht möglich.
Der Helper fragt `config/providers/get_value` trotzdem – mit `default: ""`, weil MA
einen fehlenden Schlüssel sonst als KeyError und damit als **HTTP 500 „Internal
server error"** zurückgibt (die 500 ist also MA's Antwort auf „Schlüssel nicht
gefunden", kein Defekt des Helper). Falls eine MA-Version den Wert doch liefert,
prüft der Helper ihn gegen Deezer (`deezer_userAutolog`) und meldet
`ma_arl_invalid`; ein verschlüsselte Wert käme nur als Platzhalter
`this_value_is_encrypted` zurück und wird als „nicht auslesbar" geführt.

| Sensor | löst aus bei |
| --- | --- |
| `binary_sensor.deezer_arl_helper_deezer_quelle_in_ma_gestort` | MA-Status ≠ `loaded` **oder** `last_error` gesetzt (z. B. `arl_rejected`) |

Sichtbar macht das die Begleit-Integration ohne Log:

| Entität | Inhalt |
| --- | --- |
| `button.deezer_arl_helper_token_status_in_ma_abfragen` | flacher Blick auf MA (kein Reload) |
| `button.deezer_arl_helper_token_in_ma_neu_nachweisen_lassen` | Reload der Quelle, Deezer weist den MA-ARL neu aus |
| `sensor.deezer_arl_helper_ma_quellenstatus` | `loaded` / `unloaded` … mit Attributen `letzter_fehler`, `fehlergrund`, `geprueft_am`, `tiefgeprueft`, `push_weg` |
| `sensor.deezer_arl_helper_ma_fehler_an_der_deezer_quelle` | MA's Fehlerkennung, z. B. `arl_rejected` |

(Die Entitätsnamen entstehen aus den deutschen Anzeigenamen; falls HA sie anders
transliteriert, hilft die Geräteansicht unter „Deezer ARL Helper".)
| `binary_sensor.deezer_arl_helper_arl_in_ma_von_deezer_abgelehnt` | nur wenn der MA-ARL aus der API lesbar war und Deezer ihn ablehnt |

## Neuladen statt Core-Neustart

Nach einem Add-on-Update liegen die Integrationsdateien frisch in `/config`, aber
Home Assistant hat sie schon importiert. Ein einfacher Reload des Config-Eintrags
würde den neuen Code **nicht** laden: `loader.py` prüft
`f"{pkg_path}.{platform}" not in sys.modules` und bedient sich sonst am Cache.
Deshalb entfernt die Begleit-Integration beim Pollen (alle 2 Minuten) ihre eigenen
Module aus `sys.modules`, wirft den Integrations-Cache des Loaders raus und lädt den
Config-Eintrag neu – **ohne Core-Neustart**. Das Add-on wartet bis zu fünf Minuten
auf die Rückmeldung der Integration (`POST /api/restart_ack`) und fordert nur wenn
die ausbleibt einen Core-Neustart an (Option `auto_restart_core`).

Sofort statt bis zu zwei Minuten warten: Dienst `deezer_arl.reload_self` aufrufen,
z. B. als Automation, wenn der Sensor „Integration neu laden nötig" auf `on` geht.

Die Rohdaten in der Add-on-Oberfläche werden nach jeder Aktion automatisch aus
`/api/state` neu gezeichnet (vorher blieb der Stand des Seitenaufrufs stehen).

## Sicherheit

* `/data/profile` (135 MB) enthält den **live Abo-Login** (ARL + refresh-token) -> das Add-on
  setzt `backup: disable`, es steckt also in **keiner** HA-Sicherung.
* Das Deezer-Passwort wird nur gespeichert, wenn in der UI ausdrücklich "speichern" gewählt wird
  (`/data/secrets.json`, Modus 0600).
* Der ARL-Wert selbst wird nirgends geloggt, nur sein SHA-256-Fingerprint (12 Zeichen).
* Ein ARL ist ein Vollzugriff-Token: niemals in Issues/Screenshots teilen.
