# Better AirPlay Receiver for MA (AirPlay 2)

**Jeder Player von [Music Assistant](https://music-assistant.io) wird zum AirPlay-2-Lautsprecher.**
Im AirPlay-Menü von iPhone, iPad oder Mac erscheinen alle Räume einzeln und lassen sich
**gleichzeitig** auswählen, auch zusammen mit HomePods oder einem Apple TV. Music Assistant
spielt den Ton auf dem jeweiligen Player ab, egal ob Sonos, Chromecast, Snapcast, DLNA oder
ein anderer Lautsprecher.

- 🏠 **Multiroom vom iPhone:** mehrere Räume im AirPlay-Menü anhaken, synchron über AirPlay 2
- ⏯️ **Steuerung aus Music Assistant:** Play/Pause, Weiter und Zurück gehen ans iPhone zurück
- 🔊 **Lautstärke pro Raum:** die Lautstärke eines Players bewegt am iPhone nur den Regler
  dieses Raums, und umgekehrt
- 🎵 **Metadaten:** Titel, Interpret, Album, Cover und Fortschritt am Player in Music Assistant
- ⏱️ **Latenz einstellbar:** global oder pro Player, direkt in der Music-Assistant-Oberfläche
- 🔁 **AirPlay 1 weiterhin möglich:** für ältere Sender oder Video mit passender Latenz

Den Empfang übernimmt [shairport-sync](https://github.com/mikebrady/shairport-sync). Das Plugin
basiert auf dem eingebauten Plugin „AirPlay Receiver“ von Music Assistant, das nur AirPlay 1
kann.

| | eingebauter AirPlay Receiver | dieses Plugin |
|---|---|---|
| ein AirPlay-Empfänger pro Player, Metadaten, Cover, Lautstärke | ✅ | ✅ |
| **AirPlay 2** (mehrere Räume gleichzeitig, Home-App) | ❌ | ✅ |
| Play/Pause, Weiter/Zurück aus MA an das iPhone | ❌ | ✅ |
| Lautstärke aus MA am Regler des Raums am iPhone | ❌ | ✅ |
| Latenz-Offset in der GUI, auch pro Player | ❌ | ✅ |
| Name des sendenden Geräts in den Metadaten | ❌ | ✅ |
| feste AirPlay-Latenz, Timeout für das Sitzungsende | ❌ | ✅ (erweitert) |

## Schnellstart (Home Assistant)

Voraussetzung: das Add-on **„Music Assistant (BETA)“** (Server 2.11) auf einem 64-Bit-System.

1. **Plugin installieren.** Im Add-on **„Advanced SSH & Web Terminal“** (Schutzmodus aus,
   damit `docker` verfügbar ist):

   ```bash
   curl -fsSL https://raw.githubusercontent.com/JaKobe924/better-airplay-receiver/main/scripts/ha-install.sh | bash
   ```

   Das Skript kopiert das Plugin in den Container von Music Assistant und startet ihn neu.
   Danach den Schutzmodus wieder einschalten.
2. **AirPlay-Player-Provider abschalten.** Unter *Einstellungen → Provider* den Provider
   „AirPlay“ deaktivieren (er streamt *an* AirPlay-Lautsprecher und belegt die Ports, die
   AirPlay 2 braucht, siehe [Grenzen](#grenzen)).
3. **Plugin hinzufügen.** *Einstellungen → Plugins → hinzufügen → Better AirPlay Receiver for MA
   (AirPlay 2)*, die Player auswählen und **AirPlay-Version: AirPlay 2 (Multiroom)** setzen.
   Beim ersten Start lädt das Plugin einmalig das AirPlay-2-Paket (ca. 50 MB).
4. **Abspielen.** Am iPhone im Kontrollzentrum auf AirPlay tippen und einen oder mehrere Räume
   wählen.

Im Log von Music Assistant steht dann
`Better AirPlay Receiver <Version> loaded in AirPlay 2 mode`.

> **Nach einem Update des Add-ons** legt Home Assistant den Container neu an, und das Plugin ist
> weg. Dann das Skript erneut ausführen. Die Einstellungen bleiben erhalten.

## Benutzung

**Mehrere Räume:** Im AirPlay-Menü des iPhones hat jeder Raum ein Häkchen und einen eigenen
Lautstärkeregler. AirPlay 2 hält die Räume synchron. Jeder Raum lässt sich auch zur Home-App
hinzufügen.

**Räume eines Geräts gruppieren** (Einstellung, standardmäßig an): Spielt ein iPhone auf
diese Räume, legt das Plugin in Music Assistant eine vorübergehende Gruppe an, benannt nach dem
Gerät („Jakobs iPhone AirPlay“), auch wenn nur ein Raum gewählt ist. Auf ihr spielt der Ton
eines Raums, und Music Assistant hält die Lautsprecher synchron; der Ton der anderen Räume wird
nicht benutzt.

- Jedes Gerät bekommt seine eigene Gruppe: Du hörst in Diele und Wohnzimmer, jemand anderes im
  Schlafzimmer, ohne dass sich etwas in die Quere kommt. Ein Raum gehört immer nur einem Gerät.
- Der Lautstärkeregler jedes Raums am iPhone stellt weiter diesen Raum ein.
- Einen Raum während der Wiedergabe dazu- oder abwählen ändert nur die Mitglieder der Gruppe.
  Wählst du den Raum ab, dessen Ton spielt, übernimmt ein anderer; das gibt eine kurze Lücke.
- Trennt das Gerät die Verbindung (alle Räume abgewählt), wird die Gruppe gelöscht; bei einer
  Pause bleibt sie. Gruppen, die ein Absturz oder Neustart übrig lässt, löscht das Plugin beim
  nächsten Start; Gruppen, die du selbst angelegt hast, fasst es nie an.
- Ist ein Raum in Music Assistant selbst eine Gruppe, kommen ihre Lautsprecher in die
  Gruppe des Geräts.
- Lautsprecher, die Music Assistant nicht zusammen abspielen kann, bleiben in der Gruppe
  stumm. Im Log steht dann `Music Assistant left … out of group …`.
- Das Gruppieren braucht den Anbieter „Sync Group Player“. Fehlt er, spielt jeder Raum für sich.

**Steuerung:** Solange ein iPhone streamt, zeigt Music Assistant an diesem Player die Knöpfe
Play/Pause, Weiter und Zurück. Sie steuern die Wiedergabe auf dem iPhone, zum Beispiel in
Apple Music. Pausiert das iPhone, zeigt der Player „pausiert“, auch eine Gruppe: bei
AirPlay 2 sofort (bei Apps, die in Echtzeit streamen, nach etwa einer Sekunde), bei
AirPlay 1 nach 2 Sekunden. Die Sitzung hält die ganze Pause über, auch länger als die
Leerlaufzeit; erst wenn das iPhone die Verbindung trennt, ist sie zu Ende.

**Lautstärke:** Die Lautstärke eines Players in Music Assistant ändert am iPhone nur den Regler
dieses Raums, nicht die Gesamtlautstärke. Ein Regler am iPhone ändert die Lautstärke des
Players. Das Plugin erkennt das Echo eines gerade gesendeten Werts, damit nichts hin und her
springt.

**Latenz:** Je nach Lautsprecher kommt der Ton unterschiedlich spät. Mit dem
**Latenz-Offset pro Player** lassen sich die Räume angleichen:

```
Diele = -80; Küche = -120; media_player.bad = -300
```

Negativ heißt früher, positiv später; Player per Name oder Player-ID, mehrere Einträge mit `;`.
Werte in kleinen Schritten (z. B. 20 ms) ändern, bis die Räume gleichzeitig klingen.

## Einstellungen

| Einstellung | Schlüssel | Bereich | Standard | Wirkung |
|---|---|---|---|---|
| Verbundene Wiedergabegeräte | `connected_players` | – | leer | Player, die als AirPlay-Empfänger erscheinen |
| Angegebener Gerätename | `publish_name_template` | – | `Player \| Music Assistant` | Name im AirPlay-Menü |
| **AirPlay-Version** | `airplay_mode` | AirPlay 1 / AirPlay 2 | AirPlay 1 | AirPlay 2 für mehrere Räume |
| **Latenz-Offset (ms)** | `latency_offset_ms` | −1900 … 2000 | 0 | gilt für alle Player |
| **Latenz-Offset pro Player** | `player_latency_offsets` | Text | leer | ersetzt den globalen Offset für einzelne Player |
| AirPlay-Sender fernsteuern | `remote_control` | an/aus | an | Knöpfe in Music Assistant steuern das iPhone |
| Lautstärke an den Sender zurückgeben | `sync_volume_to_sender` | an/aus | an | Player-Lautstärke → Regler am iPhone |
| Feste AirPlay-Latenz (ms) *(erweitert)* | `fixed_latency_ms` | 0, 100 … 7600 | 0 = Latenz des Senders | nur AirPlay 1 |
| Sitzungsende nach Stille (s) *(erweitert)* | `active_state_timeout` | 1 … 60 | 10 | → `sessioncontrol.active_state_timeout` |
| Räume eines Geräts gruppieren | `group_rooms` | an/aus | an | jedes iPhone spielt auf einer vorübergehenden Gruppe, siehe [Benutzung](#benutzung) |
| Diagnose (Aussetzer) *(erweitert)* | `diagnostics` | an/aus | aus | siehe [Stottern untersuchen](#stottern-untersuchen) |

Beim Speichern lädt Music Assistant das Plugin neu. Eine laufende AirPlay-Sitzung bricht dabei
kurz ab. Die aktive Latenz steht beim Start jedes Empfängers im Log
(`Starting AirPlay 2 receiver '…' on port … (latency: …)`).

## Grenzen

- **UDP-Ports 319/320:** AirPlay 2 braucht den Zeitdienst NQPTP, und der braucht diese Ports
  exklusiv. Der **AirPlay-Player-Provider** von Music Assistant belegt dieselben Ports. Beide
  zusammen gehen nicht: Das Plugin bricht dann mit „NQPTP … can not start: UDP port(s) … are in
  use“ ab. Dasselbe gilt, wenn auf dem Host schon ein anderer AirPlay-2-Empfänger läuft (z. B.
  ein shairport-sync-Add-on).
- Nur **64-Bit-Systeme** (x86_64, aarch64). 32-Bit-ARM (ältere Raspberry-Pi-Images) geht nicht.
- Die Knöpfe erscheinen nur, solange ein Sender streamt. Spulen geht nicht.
- Den eingebauten „AirPlay Receiver“ und dieses Plugin **nicht für dieselben Player**
  gleichzeitig aktivieren, sonst erscheinen zwei Empfänger mit ähnlichem Namen.

## Fehlersuche

| Log-Zeile | Bedeutung |
|---|---|
| `loaded in AirPlay 1 mode` | Die AirPlay-Version steht noch auf AirPlay 1. |
| `NQPTP … can not start` | Ports 319/320 belegt, AirPlay-Player-Provider abschalten. |
| `AirPlay 2 sender on '…' is controlled through shairport-sync` | Steuerung und Lautstärke sind für diese Sitzung aktiv. |
| `AirPlay remote control failed: …` | Ein Befehl kam nicht beim Empfänger an. |

Mit der Log-Stufe „debug“ zeigt das Plugin zusätzlich jeden Befehl
(`AirPlay 2 remote control of '…': …`) und wann die Knöpfe freigegeben werden
(`controls enabled/disabled`).

### Stottern untersuchen

Die erweiterte Einstellung **Diagnose (Aussetzer)** schreibt pro Empfänger ins Log, was bei
der Ursachensuche hilft. Alle Zeilen beginnen mit dem Namen des Empfängers in eckigen Klammern:

| Log-Zeile | Bedeutung |
|---|---|
| `[…] statistics: Missing: 0, Late: 0, Too Late: 0, Resend Reqs: 0, …` | Statistik von shairport-sync, alle paar Sekunden während einer Sitzung |
| `[…] audio problems since the last statistics: missing +4, …` (Warnung) | Pakete vom iPhone fehlten oder kamen zu spät, meist WLAN |
| `[…] shairport-sync: …` (Warnung) | shairport-sync hat Ton verworfen oder nichts empfangen |
| `[…] audio pipe: min … max … of …` | Füllstand der Pipe zu Music Assistant, alle 10 s |
| `[…] audio pipe ran full: … had to wait` (Warnung) | Music Assistant kam nicht hinterher, shairport-sync musste warten (knapp, meist noch nicht hörbar) |
| `[…] audio pipe ran full: … and dropped audio` (Warnung) | dabei ging Ton verloren (`Too Late` stieg): ein hörbarer Aussetzer |
| `[…] session summary: …` | Zusammenfassung am Ende jeder Sitzung |

So lässt sich die Ursache eingrenzen:

- **Fehlende oder späte Pakete:** Der Ton kommt schon lückenhaft vom iPhone an (WLAN, Abstand
  zum Router, 2,4 GHz). Host per LAN anbinden, iPhone näher an den Router.
- **Pipe läuft voll:** Music Assistant oder der Lautsprecher kommt nicht hinterher (CPU-Last,
  langsamer Player-Stream). Das Plugin vergrößert die Pipe ab 0.8.2 auf 1 MiB (bei AirPlay 2
  etwa 2,7 s Ton statt der üblichen 64 KiB / 170 ms). Läuft sie trotzdem voll, hängt Music
  Assistant über Sekunden.
- **Beides unauffällig, trotzdem Stottern:** Dann liegt es hinter Music Assistant, beim
  Player oder seinem Netzwerk. Gegenprobe: dieselbe Musik direkt aus Music Assistant auf den
  Lautsprecher spielen.

**Synchron bleiben:** Ton, der in der Pipe wartet, spielt um genau diese Zeit später, und
shairport-sync weiß davon nichts. Darum hält das Plugin die Pipe jedes Raums kurz, auch ohne
Diagnose:

- Beim Start und beim Fortsetzen eines Streams verwirft es Ton, der noch von vorher in der
  Pipe liegt (`discarded … ms of stale audio at the stream start`).
- Bleibt die Pipe eines Raums drei Sekunden lang über 60 ms gefüllt, auch an ihrem tiefsten
  Punkt, verwirft es den Rückstand bis auf 20 ms (`Music Assistant lagged … ms behind,
  discarded it to stay in sync`). Das ist ein kurzer Sprung im Ton, danach ist der Raum
  wieder im Takt. Kurze Spitzen, weil Music Assistant stoßweise liest, bleiben unangetastet,
  ebenso die ersten 10 Sekunden eines Streams und Pausen.

Shairport-sync gibt am Pipe-Ausgang nur einen Teil seiner Statistik aus; bei AirPlay 2
„Buffered“ (Apple Music) ist es vor allem der minimale Pufferstand (`Min Buffer Size`).
In den ersten 10 Sekunden eines Streams schreibt shairport-sync schneller, als Music
Assistant liest; eine volle Pipe in dieser Zeit wird nur in der Zusammenfassung gezählt
(`at stream starts`), nicht gewarnt. Die Konfiguration, die shairport-sync beim Start
ausgibt, steht nur auf der Log-Stufe „debug“. Die Diagnose erzeugt viele Log-Zeilen; danach
wieder ausschalten.

## Wie AirPlay 2 funktioniert

1. **Das AirPlay-2-Paket.** Music Assistant bringt nur einen klassischen shairport-sync mit.
   Darum lädt das Plugin beim ersten Start einmalig ein Paket aus den
   [Releases dieses Repositorys](https://github.com/JaKobe924/better-airplay-receiver/releases)
   (Prüfsumme fest im Code). Es enthält shairport-sync 5.6.3 als AirPlay-2-Build und NQPTP 1.2.9
   und liegt im Datenordner (`/data/better_airplay_receiver/…`), übersteht also Neustarts.
   Gebaut wird es von [`.github/workflows/airplay2-bundle.yml`](.github/workflows/airplay2-bundle.yml)
   aus [`airplay2/Dockerfile`](airplay2/Dockerfile) und dort im echten Music-Assistant-Image
   getestet. Eigenes Paket statt Download: `MA_AIRPLAY2_BUNDLE=/pfad/zum/ordner`
   (mit `bin/shairport-sync` und `bin/nqptp`).
2. **Ein Empfänger pro Player.** Das Plugin startet einen NQPTP für alle und pro Player einen
   shairport-sync mit eigenem Port und eigener Konfiguration. Den mDNS-Dienst
   (`_airplay._tcp`, `_raop._tcp`) veröffentlicht Music Assistant mit dem eigenen Zeroconf. Der
   Ton kommt als PCM 32 Bit/48 kHz über eine Pipe bei Music Assistant an.
3. **Steuerung und Lautstärke.** iOS nimmt von AirPlay-2-Empfängern keine DACP-Befehle mehr an
   ([shairport-sync#2186](https://github.com/mikebrady/shairport-sync/issues/2186)).
   shairport-sync kann das iPhone stattdessen über den verschlüsselten AirPlay-2-Ereigniskanal
   steuern, ab Werk aber nur per MQTT, D-Bus oder MPRIS. Ein kleiner Patch
   ([`airplay2/patches/shairport-sync-remote-pipe.patch`](airplay2/patches/shairport-sync-remote-pipe.patch))
   ergänzt eine Steuer-Pipe, in die das Plugin `play`, `pause`, `nextitem`, `previtem` und
   `volume N` schreibt. Eine AirPlay-2-Sitzung erkennt das Plugin am Stream-Typ
   (`Realtime`/`Buffered`). Bei `Buffered` meldet das iPhone Pause und Fortsetzen über die
   Abspielrate (`paus`/`pres`). Bei `Realtime` beendet es zum Pausieren nur den Stream; ob es
   pausiert oder getrennt hat, erkennt das Plugin daran, ob die Verbindung noch steht.

## AirPlay 1

Mit **AirPlay-Version: AirPlay 1** läuft das Plugin wie das eingebaute, nur mit mehr
Einstellungen. Es braucht kein Zusatzpaket (der klassische shairport-sync steckt im Image von
Music Assistant) und belegt die Ports 319/320 nicht. Mehrere Räume gleichzeitig gehen dann
aber nicht.

Interessant ist AirPlay 1 vor allem für **Video**: Ein AirPlay-1-Sender verzögert sein eigenes
Bild um die Latenz, die er vorgibt (meist etwa 2 Sekunden). Kommen die Verarbeitung in Music
Assistant und die Puffer der Lautsprecher dazu, läuft der Ton dem Bild hinterher. Ein
negativer Latenz-Offset gleicht das aus: ein Sync-Test-Video abspielen und den Offset in
100-ms-Schritten negativer machen, bis Bild und Ton passen. Der Offset kann nicht kleiner
werden als die Latenz des Senders, deshalb liegt die Untergrenze bei −1900 ms.

Die **feste AirPlay-Latenz** ersetzt die Latenz des Senders. shairport-sync markiert sie als
veraltet, und Bild und Ton auf dem Sender können damit auseinanderlaufen. Sie ist nur für
Sender gedacht, die eine unpassende Latenz melden.

Die Steuerung läuft bei AirPlay 1 über DACP: Das Plugin sucht den Dienst des Senders per mDNS
(`iTunes_Ctrl_<ID>._dacp._tcp`) und schickt ihm HTTP-Befehle. Die Musik-App und iTunes können
das, manche Drittanbieter-Apps nicht. Im Log steht dann
`AirPlay sender … offers remote control (DACP-ID …)`.

## Andere Installationen

Voraussetzung ist Music Assistant Server **2.11** oder neuer. Die API für Audioquellen hat sich
in 2.11 geändert; `compat.py` nutzt jeweils die passende. Version 2.10 wird nicht unterstützt.

**In eine bestehende Installation oder einen Docker-Container kopieren:**

```bash
scripts/install.sh --python /pfad/zur/venv/bin/python
```

```bash
scripts/install.sh --container music-assistant && docker restart music-assistant
```

Nach einem Server-Update (neuer Container) ist das Plugin wieder weg; dann das Skript erneut
ausführen.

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

**Dev-Modus:** `python -m music_assistant --dev-providers-dir /pfad/zu/diesem/repo`

Für AirPlay 1 außerhalb des offiziellen Images braucht es shairport-sync **5.6.3 oder neuer**
als klassischen Build mit Pipe-Backend und Metadaten, siehe
[better_airplay_receiver/bin/README.md](better_airplay_receiver/bin/README.md). Ein bestimmter
Build lässt sich mit `MA_BETTER_AIRPLAY_SHAIRPORT_SYNC=/pfad/zu/shairport-sync` vorgeben.

### Eigene Empfänger nicht als AirPlay-Lautsprecher anzeigen

Wer den AirPlay-Player-Provider trotzdem nutzt (nur mit AirPlay 1 möglich), sieht die
Empfänger dieses Plugins zusätzlich als AirPlay-Lautsprecher. Der Provider blendet bisher nur
die des eingebauten Plugins aus. Wer so einen Lautsprecher wählt, streamt Music Assistant an
sich selbst.

- **Workaround:** diese Lautsprecher unter *Einstellungen → Player* deaktivieren.
- **Saubere Lösung:** [patches/airplay-ignore-better-airplay-receiver.patch](patches/airplay-ignore-better-airplay-receiver.patch)
  bringt dem AirPlay-Provider die Domain `better_airplay_receiver` bei (drei Zeilen, gedacht als
  Pull Request an `music-assistant/server`).

## Umstieg vom alten Namen

Bis 0.6 hieß das Projekt „AirPlay 1 Receiver (adjustable latency)“ (Repository
`ma-airplay1-receiver`, Domain `airplay1_receiver`). Seit 0.7.0 heißt die Domain
`better_airplay_receiver`, und Music Assistant sieht das als neues Plugin:

1. die alte Plugin-Instanz unter *Einstellungen → Plugins* löschen,
2. `ha-install.sh` ausführen (es entfernt den alten Ordner und das alte AirPlay-2-Paket),
3. das Plugin neu hinzufügen und die Einstellungen neu eintragen.

## Aufbau

```
better_airplay_receiver/      ← der Provider (Ordnername = Domain)
├── manifest.json             Typ "plugin", provides audio_source
├── __init__.py               setup() → BetterAirPlayReceiverProvider
├── provider.py               shairport-sync- und NQPTP-Prozesse, Player, mDNS, AudioSource,
│                             Metadaten, Steuerung, Lautstärke, Latenz
├── shairport.py              reine Logik ohne MA-Abhängigkeit: Latenz, Config-Rendering,
│                             Ports, Versionsprüfung, Befehle der Steuer-Pipe (unit-getestet)
├── metadata.py               Parser für die Metadaten-Pipe von shairport-sync
├── diagnostics.py            Diagnose: Statistik, Pipe-Füllstand, Sitzungszusammenfassung
├── grouping.py               Gruppen der Räume eines Geräts: Namen, Leader, Aufräumliste
├── dacp.py                   Fernsteuerung von AirPlay-1-Sendern (DACP über HTTP)
├── compat.py                 passt Aufrufe an die API der laufenden MA-Version an
├── helpers.py                findet shairport-sync, lädt und prüft das AirPlay-2-Paket
├── strings.json, translations/de.json   GUI-Texte
├── icon.svg
└── bin/shairport-sync.conf   Konfigurations-Vorlage pro Empfänger
airplay2/                     Build des AirPlay-2-Pakets (Dockerfile, bundle.sh, Patch, Smoke-Test)
patches/                      Patch für den AirPlay-Player-Provider von MA
scripts/                      ha-install.sh (Home Assistant), install.sh (andere Installationen)
tests/                        Unit-Tests (nur Standardbibliothek) + Integrationstests
```

## Entwicklung

Unit-Tests (Python ≥ 3.13, keine Abhängigkeiten):

```bash
python3 -m unittest discover -s tests -p "test_*.py"
```

Integrationstests gegen einen echten Server (Python 3.14, MA-Server-Checkout im venv):

```bash
python3.14 -m venv .venv && source .venv/bin/activate
pip install -e "/pfad/zu/music-assistant-server[test]"
pytest tests
```

`tests/conftest.py` bindet `music_assistant.testing` ein; dessen `mass`-Fixture startet einen
Server im Dev-Modus, der die Provider dieses Repositorys lädt. Die CI baut das AirPlay-2-Paket
für x86_64 und aarch64 und führt alle Tests im offiziellen Music-Assistant-Image aus.

## Lizenz

Apache License 2.0, siehe [LICENSE](LICENSE) und [NOTICE](NOTICE). `provider.py` und
`metadata.py` stammen aus dem AirPlay-Receiver-Plugin von Music Assistant (ebenfalls
Apache-2.0) und wurden erweitert. Der Patch für shairport-sync steht unter dessen Lizenz (MIT).
