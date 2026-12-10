# Better AirPlay Receiver for MA (AirPlay 2)

AirPlay-Empfänger-Plugin für Music Assistant: AirPlay 1 mit einstellbarer Latenz und AirPlay 2
für mehrere Räume.

Ein Plugin-Provider für [Music Assistant](https://music-assistant.io), mit dem iPhone, iPad, Mac
oder iTunes per **AirPlay 1 (RAOP) oder AirPlay 2** Musik an Music Assistant senden können.
Jeder ausgewählte Music-Assistant-Player erscheint als eigener AirPlay-Empfänger. Was dorthin
gestreamt wird, spielt auf diesem Player, inklusive Titel, Interpret, Album, Cover und Lautstärke.

Den Empfang übernimmt [shairport-sync](https://github.com/mikebrady/shairport-sync). Das Plugin
baut auf dem eingebauten Plugin „AirPlay Receiver“ von Music Assistant auf und ergänzt es um
**einstellbare Latenz direkt in der Music-Assistant-Oberfläche**.

Früher hieß das Projekt „AirPlay 1 Receiver (adjustable latency)“ (Repository
`ma-airplay1-receiver`, Domain `airplay1_receiver`). **Umstieg von dort:** Seit 0.7.0 heißt
die Domain `better_airplay_receiver`. Music Assistant sieht das als neues Plugin: alte
Plugin-Instanz unter *Einstellungen → Plugins* löschen, `ha-install.sh` ausführen (entfernt
den alten Ordner), das Plugin neu hinzufügen und die Einstellungen (z. B. Latenz-Offsets pro
Player) neu eintragen.

| | eingebauter AirPlay Receiver | dieses Plugin |
|---|---|---|
| AirPlay 1 über shairport-sync | ✅ | ✅ |
| ein Empfänger pro Player, Metadaten, Cover, Lautstärke | ✅ | ✅ |
| Latenz-Offset in der GUI | ❌ | ✅ |
| Latenz-Offset pro Player | ❌ | ✅ |
| feste AirPlay-Latenz | ❌ | ✅ (erweitert) |
| Timeout für das Sitzungsende | ❌ | ✅ (erweitert) |
| Play/Pause, Weiter/Zurück aus MA an den Sender | ❌ | ✅ (AirPlay 1: DACP, AirPlay 2: shairport-sync) |
| Lautstärke aus MA am Sender-Regler | ❌ | ✅ |
| Name des sendenden Geräts in den Metadaten | ❌ | ✅ |
| **AirPlay 2** (mehrere Räume im iPhone, Home-App) | ❌ | ✅ (umschaltbar) |

## Warum Latenz einstellen?

Ein AirPlay-1-Sender gibt eine Latenz vor, meist etwa 2 Sekunden, und verzögert sein **eigenes
Video** um genau diese Zeit. shairport-sync gibt den Ton passend zu dieser Latenz aus. Danach
kommen aber noch die Verarbeitung in Music Assistant und die Puffer der Lautsprecher (Sonos,
Chromecast, Snapcast, AirPlay-Lautsprecher …) dazu. Dadurch läuft der Ton dem Bild hinterher.

Mit dem **Latenz-Offset** gibt shairport-sync den Ton früher (negativer Wert) oder später
(positiver Wert) an Music Assistant weiter. Technisch landet der Wert als
`general.audio_backend_latency_offset_in_seconds` in der shairport-sync-Konfiguration jedes
Empfängers.

## Einstellungen

| Einstellung | Schlüssel | Bereich | Standard | Wirkung |
|---|---|---|---|---|
| Verbundene Wiedergabegeräte | `connected_players` | – | leer | Player, die als AirPlay-Empfänger erscheinen |
| Angegebener Gerätename | `publish_name_template` | – | `Player \| Music Assistant` | Name in der AirPlay-Liste |
| **AirPlay-Version** | `airplay_mode` | AirPlay 1 / AirPlay 2 | AirPlay 1 | siehe [AirPlay 2](#airplay-2) |
| **Latenz-Offset (ms)** | `latency_offset_ms` | −1900 … 2000 | 0 | → `audio_backend_latency_offset_in_seconds` |
| **Latenz-Offset pro Player** | `player_latency_offsets` | Text | leer | ersetzt den globalen Offset für einzelne Player |
| Feste AirPlay-Latenz (ms) *(erweitert)* | `fixed_latency_ms` | 0, 100 … 7600 | 0 = Latenz des Senders | → `latencies.default` (in Frames bei 44,1 kHz) |
| Sitzungsende nach Stille (s) *(erweitert)* | `active_state_timeout` | 1 … 60 | 10 | → `sessioncontrol.active_state_timeout` |
| AirPlay-Sender fernsteuern | `remote_control` | an/aus | an | Play/Pause/Skip an den Sender (DACP bzw. AirPlay 2) |
| Lautstärke an den Sender zurückgeben | `sync_volume_to_sender` | an/aus | an | Player-Lautstärke → Regler am Sender |

**Format für „Latenz-Offset pro Player“:** `Playername oder Player-ID = Offset in ms`, mehrere
Einträge mit `;` getrennt. Groß-/Kleinschreibung ist egal, ein angehängtes `ms` auch:

```
Küche = -800; Wohnzimmer = -1200; media_player.bad = -300
```

**Hinweise**

- Beim Speichern lädt Music Assistant das Plugin neu. Die Empfänger starten mit den neuen Werten
  neu, eine laufende AirPlay-Sitzung bricht dabei kurz ab.
- Der Offset kann nicht kleiner werden als die Latenz des Senders. Darum liegt die Untergrenze bei
  −1900 ms. Bei einer festen Latenz sorgt das Plugin dafür, dass Latenz plus Offset mindestens
  100 ms bleibt, und schreibt eine Warnung ins Log.
- Die **feste Latenz** ist in shairport-sync als veraltet markiert. Sie ersetzt die Latenz des
  Senders, sodass Bild und Ton auf dem Sender auseinanderlaufen können. Nutze sie nur, wenn ein
  Sender eine unpassende Latenz meldet. Für normale Fälle reicht der Offset.
- Die aktive Latenz steht beim Start jedes Empfängers im Log, z. B.
  `Starting AirPlay 1 receiver 'Küche | Music Assistant' on port 7123 (latency: sender latency, offset -800 ms)`.

### Latenz einmessen

1. Spiele auf dem iPhone ein Video mit klar hörbaren Ereignissen ab (z. B. ein Lippensynchron-
   oder „Sync-Test“-Video) und sende es per AirPlay an den Empfänger.
2. Läuft der Ton dem Bild hinterher, mach den Offset negativer, z. B. in 100-ms-Schritten
   (−500, −600 …).
3. Wenn verschiedene Lautsprecher unterschiedlich verzögern, trag eigene Werte pro Player ein.

## Metadaten und Steuerung

**Metadaten:** Titel, Interpret, Album, Cover, Länge und Fortschritt kommen über die
Metadaten-Pipe von shairport-sync und erscheinen am Player in Music Assistant. Der Name des
sendenden Geräts steht in der Beschreibung („AirPlay: iPhone von …“).

**Steuerung aus Music Assistant:** Klassisches AirPlay erlaubt es dem Empfänger, den Sender
fernzusteuern (DACP). Der Sender meldet dazu eine DACP-ID und einen „Active-Remote“-Token, und
shairport-sync reicht beides zusammen mit der Adresse des Senders weiter. Das Plugin sucht den
DACP-Dienst des Senders per mDNS (`iTunes_Ctrl_<ID>._dacp._tcp`) und schickt ihm HTTP-Befehle:

| in Music Assistant | an den Sender |
|---|---|
| Pause / Stopp | `pause`, der Player zeigt sofort „pausiert“ |
| Play | `play`, der Sender spielt weiter und der Player startet wieder |
| Weiter / Zurück | `nextitem` / `previtem` |
| Lautstärke am Player | nur der Regler **dieses Raums** am iPhone/Mac (`getspeakers`, dann `include-speaker-id`/`speaker-id` wie in shairport-sync); ohne Lautsprecherliste die Gesamtlautstärke (`dmcp.volume`) |
| Lautstärke am iPhone/Mac | geht wie bisher an den Player |

Damit Lautstärkeänderungen nicht hin- und herspringen, erkennt das Plugin das Echo eines gerade
gesendeten Werts und ignoriert es. Die Knöpfe erscheinen in Music Assistant nur, solange ein
Sender streamt, der Fernsteuerung anbietet. Die Musik-App auf iPhone/iPad/Mac und iTunes können
das. Manche Drittanbieter-Apps und Systemtöne können es nicht, dann bleiben die Knöpfe
ausgeblendet. Spulen bietet AirPlay 1 über DACP nicht zuverlässig an.

**Fehlersuche:** Sobald ein Sender Fernsteuerung anbietet, steht im Log von Music Assistant
`AirPlay sender … offers remote control (DACP-ID …)`. Fehlt diese Zeile, liefert der Sender
keine DACP-Daten. Schlägt ein Befehl fehl, steht dort `AirPlay remote control (…) failed`
mit dem Grund. Bei Log-Stufe „debug“ zeigt `controls enabled/disabled`, wann die Knöpfe
freigegeben werden.

## AirPlay 2

In den Plugin-Einstellungen lässt sich unter **AirPlay-Version** auf **AirPlay 2 (Multiroom)**
umschalten. Dann kann das iPhone im AirPlay-Menü **mehrere Räume gleichzeitig** wählen, auch
zusammen mit anderen AirPlay-2-Geräten (HomePod, Apple TV …). Die Empfänger lassen sich
außerdem zur Home-App hinzufügen.

**Was beim Umschalten passiert:**

1. Das Music-Assistant-Image enthält nur einen klassischen shairport-sync-Build. Deshalb lädt
   das Plugin beim ersten Start einmalig ein Paket aus den
   [Releases dieses Repositorys](https://github.com/JaKobe924/better-airplay-receiver/releases)
   (ca. 50 MB, Prüfsumme fest im Code hinterlegt). Es enthält shairport-sync 5.6.3 als
   AirPlay-2-Build und den Zeitdienst NQPTP 1.2.9. Das Paket liegt im Datenordner von Music
   Assistant (`/data/better_airplay_receiver/…`) und übersteht so Neustarts und Add-on-Updates. Gebaut
   wird es von [`.github/workflows/airplay2-bundle.yml`](.github/workflows/airplay2-bundle.yml)
   aus [`airplay2/Dockerfile`](airplay2/Dockerfile) und dort im echten MA-Image getestet.
2. Das Plugin startet **einen** NQPTP-Prozess für alle Empfänger und pro Player einen
   shairport-sync. Der Ton kommt dann als PCM 32 Bit/48 kHz bei Music Assistant an.

**Grenzen:**

- **UDP-Ports 319/320:** NQPTP braucht sie exklusiv. Der **AirPlay-Player-Provider** von Music
  Assistant (Streamen *an* AirPlay-Lautsprecher) belegt dieselben Ports. Wer keine
  AirPlay-Lautsprecher in MA nutzt, deaktiviert ihn unter *Einstellungen → Provider*. Sonst
  bricht das Plugin mit „NQPTP … could not start“ ab. Das gilt auch, wenn auf demselben Host
  schon ein anderer AirPlay-2-Empfänger läuft (z. B. ein shairport-sync-Add-on).
- Nur **64-Bit-Systeme** (x86_64, aarch64). 32-Bit-ARM (ältere Raspberry-Pi-Images) geht nicht.
- **Feste AirPlay-Latenz** wirkt nur bei AirPlay 1. Der **Latenz-Offset** wirkt in beiden Modi.
- **Steuerung und Lautstärke:** AirPlay-2-Sender nehmen kein DACP mehr an (iOS ignoriert es,
  siehe [shairport-sync#2186](https://github.com/mikebrady/shairport-sync/issues/2186)).
  shairport-sync steuert sie stattdessen über den verschlüsselten AirPlay-2-Ereigniskanal.
  Das geht ab Werk nur über MQTT, D-Bus oder MPRIS; ein kleiner Patch
  ([airplay2/patches/shairport-sync-remote-pipe.patch](airplay2/patches/shairport-sync-remote-pipe.patch))
  ergänzt eine Steuer-Pipe (`metadata.remote_pipe_name`), in die das Plugin `play`, `pause`,
  `nextitem`, `previtem` und `volume N` schreibt. Das Plugin erkennt eine AirPlay-2-Sitzung am
  Stream-Typ (`Realtime`/`Buffered`) und nutzt dann die Pipe, sonst DACP. Die Lautstärke ändert
  nur den Regler **dieses** Raums am iPhone, nicht die Gesamtlautstärke aller Räume. Pause und
  Fortsetzen meldet ein AirPlay-2-Sender über die Abspielrate (`paus`/`pres`).
- Eigenes Paket statt Download: `MA_AIRPLAY2_BUNDLE=/pfad/zum/ordner` (mit `bin/shairport-sync`
  und `bin/nqptp`).

## Voraussetzungen

- Music Assistant Server **2.11** (Home-Assistant-Add-on „Music Assistant (BETA)“, z. B.
  2.11.0rc5) oder neuer (Entwicklungsstand `dev` @ `d3d40b6`). Die API für Audioquellen hat
  sich zwischen diesen Versionen geändert; `compat.py` nutzt jeweils die passende. Die
  stabile Version 2.10 wird nicht unterstützt.
- shairport-sync **5.6.3 oder neuer**, als **klassischer AirPlay-Build** (nicht AirPlay 2) mit
  Pipe-Backend und Metadaten. Das Docker-Image und das Home-Assistant-Add-on von Music Assistant
  bringen diesen Build schon mit, weil das eingebaute Plugin ihn ebenfalls braucht. Für andere
  Systeme siehe [better_airplay_receiver/bin/README.md](better_airplay_receiver/bin/README.md). Mit der
  Umgebungsvariable `MA_BETTER_AIRPLAY_SHAIRPORT_SYNC=/pfad/zu/shairport-sync` lässt sich ein
  bestimmter Build vorgeben.

## Installation

Das Repository folgt dem Layout, das der **Community-Katalog** von Music Assistant erwartet:
ein Ordner auf oberster Ebene, der wie die Domain heißt (`better_airplay_receiver/`) und eine
`manifest.json`, eine `strings.json` und `translations/` enthält.

### A) Über den Community-Katalog (Ziel)

Sobald das Repository auf GitHub liegt und in der Registry von Music Assistant gelistet ist:
*Einstellungen → Community-Katalog* einschalten, „Better AirPlay Receiver for MA (AirPlay 2)“
installieren und anschließend als Plugin hinzufügen. Updates kommen dann über den Katalog.

### B) Dev-Modus (Entwicklung, ohne Katalog)

Music Assistant lädt Provider aus beliebigen Ordnern, wenn der Server im Dev-Modus läuft:

```bash
PYTHONDEVMODE=1 python -m music_assistant --dev-providers-dir /pfad/zu/diesem/repo
```

### C) Home Assistant (Add-on „Music Assistant (BETA)“)

Bis das Plugin im Community-Katalog liegt, kommt es per Skript in den Container des Add-ons:

1. Das Add-on **„Advanced SSH & Web Terminal“** installieren und dort den **Schutzmodus
   ausschalten**, damit `docker` verfügbar ist. Danach kann das Terminal alle Container
   steuern, also den Schutzmodus nach dem Update wieder einschalten.
2. Im Terminal dieses Add-ons installieren oder aktualisieren:

```bash
curl -fsSL https://raw.githubusercontent.com/JaKobe924/better-airplay-receiver/main/scripts/ha-install.sh | bash
```

Das Skript lädt die neueste Version, **löscht die alte Kopie** im Container, kopiert die
neue hinein und startet den Container mit `docker restart` neu. Beim Laden steht im Log von
Music Assistant `Better AirPlay Receiver <Version> loaded`. Daran sieht man, welche Version läuft.

Wenn Home Assistant das Add-on neu startet oder aktualisiert, legt es den Container neu an,
und das Plugin ist weg. Dann das Skript erneut ausführen. Die Einstellungen des Plugins
bleiben erhalten.

> Ein einfaches `docker cp` über eine bestehende Kopie funktioniert **nicht**: Docker legt
> den Ordner dann *in* den alten (`better_airplay_receiver/better_airplay_receiver`), und die alte
> Version läuft weiter.

### D) In eine bestehende Installation kopieren

```bash
scripts/install.sh --python /pfad/zur/venv/bin/python
```

oder in einen laufenden Docker-Container (hier `music-assistant`):

```bash
scripts/install.sh --container music-assistant && docker restart music-assistant
```

Das Plugin liegt dann im `providers`-Ordner des Servers und ist nach einem Server-Update
(neuer Container) wieder weg. Danach das Skript erneut ausführen.

**Dauerhaft mit Docker Compose:** den Ordner als Volume in den Provider-Ordner des Images
einhängen. Den Pfad zeigt
`docker exec music-assistant python3 -c "import os, music_assistant.providers as p; print(os.path.dirname(p.__file__))"`.

```yaml
services:
  music-assistant:
    image: ghcr.io/music-assistant/server:latest
    network_mode: host
    volumes:
      - ./data:/data
      - ./better-airplay-receiver/better_airplay_receiver:<PROVIDER_ORDNER>/better_airplay_receiver:ro
```

Danach in Music Assistant: *Einstellungen → Plugins → hinzufügen → Better AirPlay Receiver for MA (AirPlay 2)* auswählen, Player wählen und die Latenz einstellen.

### Wichtig: eigene Empfänger nicht als AirPlay-Lautsprecher anzeigen

Der AirPlay-**Player**-Provider von Music Assistant erkennt die Empfänger des eingebauten
Plugins und blendet sie aus. Das passiert bisher nur für die Domain `airplay_receiver`. Ohne
Anpassung erscheinen die Empfänger dieses Plugins deshalb zusätzlich als AirPlay-Lautsprecher.
Wer so einen Lautsprecher auswählt, streamt Music Assistant an sich selbst.

- **Workaround:** diese Lautsprecher in Music Assistant deaktivieren (*Einstellungen → Player*).
- **Saubere Lösung:** [patches/airplay-ignore-better-airplay-receiver.patch](patches/airplay-ignore-better-airplay-receiver.patch)
  bringt dem AirPlay-Provider die Domain `better_airplay_receiver` bei. Diese drei Zeilen sollten
  als Pull Request an `music-assistant/server` gehen. Die Ports werden genauso berechnet wie
  beim eingebauten Plugin, damit die Erkennung über den Port sofort funktioniert.

Den eingebauten „AirPlay Receiver“ und dieses Plugin **nicht für dieselben Player** gleichzeitig
aktivieren. Sonst erscheinen zwei Empfänger mit ähnlichem Namen.

## Aufbau

```
better_airplay_receiver/            ← der Provider (Ordnername = Domain)
├── manifest.json             Typ "plugin", Domain better_airplay_receiver, provides audio_source
├── __init__.py               setup() → BetterAirPlayReceiverProvider
├── provider.py               Provider: shairport-sync-Prozesse, Player-Lebenszyklus, mDNS,
│                             AudioSource, Metadaten, Latenz-Einstellungen
├── shairport.py              reine Logik ohne MA-Abhängigkeit: Latenz-Validierung,
│                             Config-Rendering, Ports, Versionsprüfung (unit-getestet)
├── metadata.py               Parser für die Metadaten-Pipe von shairport-sync
├── dacp.py                   Fernsteuerung des Senders (DACP über HTTP, Port per mDNS)
├── compat.py                 passt Aufrufe an die API der laufenden MA-Version an
├── helpers.py                findet und prüft shairport-sync, lädt das AirPlay-2-Paket
├── strings.json              GUI-Texte (Englisch)
├── translations/de.json      GUI-Texte (Deutsch)
├── icon.svg
└── bin/
    ├── shairport-sync.conf   Konfigurations-Vorlage pro Empfänger (inkl. Latenz-Platzhaltern)
    └── README.md
airplay2/                     Build (Dockerfile, bundle.sh) und Smoke-Test des AirPlay-2-Pakets
patches/                      Patch für den AirPlay-Player-Provider von MA
scripts/install.sh            Installation in eine bestehende MA-Installation / einen Container
tests/                        Unit-Tests (nur Standardbibliothek) + Integrationstests
```

**Ablauf:** Für jeden verbundenen Player startet das Plugin einen eigenen
`shairport-sync`-Prozess mit eigener Konfigurationsdatei, eigenem Port (7000–7999, stabil aus
Instanz- und Player-ID berechnet) und zwei FIFOs (Audio als PCM s16le 44,1 kHz, Metadaten).
shairport-sync gibt seinen mDNS-Dienst über die Metadaten-Pipe weiter, und Music Assistant
veröffentlicht ihn mit dem eigenen Zeroconf. Beginnt ein Sender zu streamen (`abeg`), startet
das Plugin auf dem Player die Wiedergabe der `AudioSource`. Pause, Fortsetzen, Stopp,
Lautstärke, Titel und Cover folgen dem Sender.

## Entwicklung

Unit-Tests (Python ≥ 3.13, keine Abhängigkeiten):

```bash
python3 -m unittest discover -s tests -p "test_shairport.py"
```

Integrationstests gegen einen echten Server (Python 3.14, MA-Server-Checkout im venv):

```bash
python3.14 -m venv .venv && source .venv/bin/activate
pip install -e "/pfad/zu/music-assistant-server[test]"
pytest tests
```

`tests/conftest.py` bindet `music_assistant.testing` ein. Dessen `mass`-Fixture startet einen
Server im Dev-Modus, der die Provider dieses Repositorys lädt.

## Später in Music Assistant integrieren

1. **Community-Katalog (empfohlen):** Releases taggen und die Aufnahme in die Registry von Music Assistant
   beantragen. Das Layout passt bereits.
2. **Patch für den AirPlay-Player-Provider** als PR einreichen (siehe oben).
3. **Alternativ upstream:** Die Latenz-Einstellungen sind bewusst klein gehalten
   (`shairport.py`, `latency_config_entries()`, Platzhalter in `shairport-sync.conf`). Sie
   lassen sich als PR direkt in das eingebaute Plugin `airplay_receiver` übernehmen. Dann
   braucht es kein separates Plugin mehr.

## Lizenz

Apache License 2.0, siehe [LICENSE](LICENSE) und [NOTICE](NOTICE). `provider.py` und
`metadata.py` stammen aus dem AirPlay-Receiver-Plugin von Music Assistant (ebenfalls
Apache-2.0) und wurden erweitert.
