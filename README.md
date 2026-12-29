# Innebandy för Home Assistant

[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2025.2+-blue?logo=home-assistant)](https://www.home-assistant.io/)
[![Release](https://img.shields.io/github/v/release/fatuuse/ha-innebandy)](https://github.com/fatuuse/ha-innebandy/releases)
[![HACS](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://hacs.xyz)
[![stats.innebandy.se](https://img.shields.io/website?url=https%3A%2F%2Fstats.innebandy.se&label=stats.innebandy.se&up_message=online&down_message=nere)](https://stats.innebandy.se)
[![Tester och kontroller](https://img.shields.io/github/check-runs/fatuuse/ha-innebandy/main?label=tester)](https://github.com/fatuuse/ha-innebandy/actions)
[![Installationer](https://img.shields.io/badge/dynamic/json?label=installationer&query=%24.innebandy.total&url=https%3A%2F%2Fanalytics.home-assistant.io%2Fcustom_integrations.json)](https://analytics.home-assistant.io/custom_integrations.json)

> **Varning:** Integrationen använder inget officiellt, dokumenterat API. Den kan
> sluta fungera utan förvarning, och användningen kan stå i strid med
> innebandy.se:s villkor – använd på eget ansvar.

Visar matcher för en innebandyhall eller ett lag från stats.innebandy.se som
kalender och sensorer i Home Assistant, och statistik för enskilda spelare.

## Installation (HACS)

[![Lägg till i HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=fatuuse&repository=ha-innebandy&category=integration)

1. HACS → Integrationer → ⋮ → Anpassade arkiv → lägg till
   `https://github.com/fatuuse/ha-innebandy` som *Integration*.
2. Installera **Innebandy** och starta om Home Assistant.
3. Inställningar → Enheter & tjänster → Lägg till integration → **Innebandy**.
4. Välj hall eller lag och sök på namnet.

## Ta bort
Inställningar → Enheter & tjänster → Innebandy → ⋮ → *Ta bort*. Avinstallera
sedan via HACS och starta om Home Assistant.

## Vad den gör
**Kalender** per hall eller lag med alla matcher för säsongen.

**Länk till stats.innebandy.se:** enheten har länken *Besök* till lagets
spelprogram eller hallens sida för säsongen.

**Sensorer**
| Sensor | Värde | Attribut i urval |
|---|---|---|
| Nästa match | starttid | lag, hall, tävling, koordinater, TV- och biljettlänk, domare |
| Pågående match | ställning | periodresultat, skott, utvisningar, senaste mål |
| Senaste resultat | slutresultat | periodresultat, utfall, publik |
| Senaste utfall (lag) | vinst/oavgjort/förlust | – |
| Trupp (lag) | antal spelare | spelare (namn, nummer, position, kapten, matcher, mål, assist, poäng), ledare (namn, roll) |
| Tabell *tävling* (lag) | placering | poäng, matcher, målskillnad, hela tabellen |
| *Spelare* (lag, valfritt) | poäng | mål, assist, matcher, utvisningsminuter |

Matchsensorerna visar motståndarens logga (hallar: hemmalagets); den egna
loggan finns i attributet `own_logo` och visas på truppsensorn. Attributet
`url` länkar till matchsidan på stats.innebandy.se, och kalenderns händelser
har samma länk i beskrivningen. Hela tabellen (`table`) och truppen
(`players`, `leaders`) sparas inte i historiken. Tabellsensorer skapas för lagets tävlingar och läggs till automatiskt när
en ny tävling dyker upp. Vid säsongsbyte tas förra säsongens tabellsensorer bort.
En tävling utan tabell kontrolleras igen en gång i veckan.

**Händelseentitet** per lag/hall (Matchhändelser) med händelsetyperna
avspark, mål, assist, utvisning, periodpaus, periodstart, slutsignal och
matchändring. Kan väljas direkt i automationsredigeraren (Utlösare → Entitet
→ Händelse); attributen innehåller match, ställning, spelare och lag.

**Spelare**
Välj *Spelare* när integrationen läggs till och sök på namn, ange spelar-ID
eller klistra in länken till spelarsidan (`https://stats.innebandy.se/spelare/<id>`).
Träfflistan visar förening och senast aktiva säsong.
Sensorer:
- Matcher denna säsong, med lag och tävlingar (matcher, mål, assist, poäng
  per tävling) som attribut, och Poäng denna säsong.
- Totalt: poäng (med karriären per säsong som attribut), mål, assist,
  matcher och utvisningsminuter.
- Förening, med licenstyp och säsonger som attribut.

I ungdomsserier förs ofta inga mål eller assist; då är poängsensorn för
säsongen okänd. Ålder och födelseår hämtas inte till Home Assistant.
Uppdateras en gång per dygn (två anrop).

**Innebandy Play** (valfritt, lag): kryssa i *Kontrollera Innebandy Play* i
lagets alternativ. Lagets kanal på play.innebandy.se hittas på lagets namn
(eller ange kanalens namn eller länk). Då tillkommer:
- sensorn *Innebandy Play* med senaste repris, länk till höjdpunkter och en
  lista med de senaste repriserna,
- attributen `play_url`, `livestream` och `highlight_url` på matchsensorerna,
- eventtyperna `broadcast_started` (sändningen har startat, `url` till
  sändningen) och `highlight` (nya höjdpunkter, `url` till videon).

Play kontrolleras en gång per dygn, efter varje match och var 5:e minut kring
och under match. Fel mot Play påverkar aldrig resten av integrationen.

**Laguppställning** (lag): från tre dygn före avspark kontrolleras om laget
lagt in spelare i matchens laguppställning. Saknas spelare skickas eventtypen
`lineup_missing` (en gång per match, med `url` till matchen), och sensorn
*Nästa match* får attributen `lineup_players` och `lineup_registered`. Ett
anrop var 6:e timme tills spelare finns, bara inom de tre dygnen. När matchen
startat hämtas uppställningen en gång till, och sensorn *Pågående match* visar
den senaste (`lineup_players`). Se
`examples/notis_laguppstallning.yaml`.

**Knappen Uppdatera** (under Kontroller på enheten) hämtar lagets, hallens
eller spelarens data direkt, inklusive tabell och trupp. Samma sak som
tjänsten `innebandy.refresh` med `include_standings`.

**Event**
- Alla event innehåller `entry_id`, `name` (lagets/hallens namn),
  `object_type` och `url` (länk till matchsidan på stats.innebandy.se), så en
  automation kan lyssna på alla lag samtidigt och länka till matchen.
- `innebandy_match_event`: `goal`, `assist`, `penalty`, `match_started`,
  `period_ended`, `period_started`, `match_ended` – med match, ställning,
  period, tid och (för mål, assist, utvisning) spelare och lag.
  Målets event har även `assist` och `assist_id`, så en notis kan visa
  målskytt och assist i ett; assist skickas dessutom som eget event.
- `innebandy_match_changed`: `time`, `venue`, `cancelled`, `postponed` –
  med gammalt och nytt värde.

Händelser som redan fanns när Home Assistant startade skickas inte. Bevakar
flera poster samma match (t.ex. lag och hall) skickas varje händelse bara
en gång på eventbussen, och laget har företräde framför hallen;
händelseentiteterna utlöses per post.

**Tjänst**
- `innebandy.refresh`: uppdatera direkt. Valfritt: `config_entry_id` (en
  post, annars alla) och `include_standings: true` (även tabell och
  spelarstatistik). Användbart i en knapp eller automation strax före match.

**Uppdatering**
- Hallar: en gång per dygn, även på speldagar (används som kalender).
- Lag utan match i närheten: en gång per dygn, varannan timme om nästa match är
  inom ett dygn. Integrationen vaknar när förfönstret 30 minuter före
  avspark börjar.
- Lag kring och under match: enligt valt intervall (30 s, 60 s eller 2 min;
  standard 2 min). Bara tävlingen med pågående match hämtas; övriga
  tävlingar hämtas när matchen är slut.
- Mål, utvisningar och skott: när ställning eller status ändras, och annars
  var 3:e uppdatering (lag). Kan stängas av.
- Tabell och spelarstatistik: vid start och direkt efter slutsignal.

**Alternativ** (kugghjulet): säsongs-ID (0 = automatiskt; kontrolleras en
gång per månad, så att ny säsong tas upp utan omstart) och, för lag,
uppdateringsintervall under match, matchhändelser på/av och spelare att följa
(namn, spelar-ID:n eller länkar, separerade med komma). Lagets spelarsensorer
visar statistik för just det laget; posttypen *Spelare* visar spelarens
samlade statistik och karriär.
Byt hall/lag: ⋮ → *Konfigurera om*.

Exempel på automationer finns i `examples/`.

## API
Integrationen använder IBIS API v2 (api.innebandy.se). Specen finns här:
<https://api.innebandy.se/v2/swagger/v2/swagger.json>

## Tider
Matchtider från API:et saknar tidszon och tolkas som svensk lokal tid
(Europe/Stockholm) samt normaliseras till UTC internt.

## Begränsningar
- API:et är inte officiellt och kan ändras utan förvarning.
- Med automatisk säsong kan det dröja upp till en månad innan en ny säsong
  används. Starta om integrationen eller välj säsongs-ID i alternativen för
  att byta direkt.
- I ungdomsserier förs ofta inga mål, assist eller tabeller.
- Spelare uppdateras en gång per dygn och får inga matchhändelser.

## Felsökning
- **Debugloggning:** Inställningar → Enheter & tjänster → Innebandy → ⋮ →
  *Aktivera felsökningsloggning*. Loggar varje anrop (metod, sökväg, HTTP-status,
  svarstid), token-förnyelser, retries och en sammanfattning
  per uppdatering (antal matcher, live, antal anrop, nästa intervall).
  Token, hemligheter och request-body loggas aldrig. Alternativt i YAML:
  ```yaml
  logger:
    logs:
      custom_components.innebandy: debug
  ```
- **Diagnostik:** ⋮ → *Ladda ned diagnostik*. Innehåller status för
  coordinator och autentisering, API-räknare (anrop, retries, fel, senaste status, cacheträffar; gemensamma för alla poster)
  och antal matcher per status – inga namn, ID:n eller hemligheter.
