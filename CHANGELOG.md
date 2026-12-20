# Changelog

## [0.3.5] - 2026-12-20
### Ändrat
- Matchsensorerna (nästa, pågående, senaste) visar motståndarens logga i stället för den egna; hallar visar hemmalagets
- Truppsensorn visar lagets egen logga
- Tidszonen läses först när den behövs (inte vid import)

### Tillagt
- Matchsensorerna har attributen url (matchsidan på stats.innebandy.se), own_logo, opponent_logo, home_logo och away_logo
- Kalenderns händelser har länken till matchsidan i beskrivningen; kalenderentiteten har next_url och live_url
- CI: månatlig kontroll mot det riktiga API:et (live-check.yml, scripts/live_check.py) med integrationens egen klient
- CI: hassfest och HACS-validering körs en gång i månaden (efter Home Assistants månadsrelease) i stället för varje dygn

### Fixat
- Svar med HTTP 200 men ogiltig JSON (t.ex. HTML från en proxy) räknas som tillfälligt fel och försöks igen med backoff, i stället för ett oväntat fel
- Matcher som inte går att tolka hoppas över och räknas; varning i loggen om inga matcher alls kunde tolkas
- Tokenets utgångstid läses ur JWT:ets exp-claim (tidigare antogs 28 minuter)

## [0.3.4] - 2026-12-19
### Fixat
- period_started, period_ended och match_ended har periodnummer (tidigare null); avspark är period 1

### Ändrat
- /matcheventtypes anropas inte längre (gav alltid 404); mål känns igen på att ställningen ökar och utvisningar på PenaltyCode

### Tillagt
- Målets event har fälten assist och assist_id, så målskytt och assist kan visas i samma notis; assist skickas fortfarande även som eget event
- Exempel: upplasning_hogtalare.yaml (uppläsning i högtalare); notisexemplen visar assist i målnotisen

## [0.3.3] - 2026-12-19
### Tillagt
- Event (innebandy_match_event, innebandy_match_changed och händelseentiteten) har fältet url med länk till matchsidan på stats.innebandy.se; exemplen har knappen Öppna match

### Fixat
- Lag har företräde framför hall: bevakar ett lag matchen skickas händelserna av laget, med lagets namn i eventet
- Namn på hall, lag och spelare rensas från avslutande mellanslag (syntes i eventens name och i enhetsnamnet)

### Ändrat
- Tävlingar utan tabell (vanligt i ungdomsserier) kontrolleras en gång i veckan i stället för varje dygn och efter varje match; innebandy.refresh med include_standings hämtar alla direkt
- Lagets tävlingar och trupp sparas i 24 timmar i stället för 6 (färre anrop); de hämtas ändå om efter varje match
- hacs.json: hide_default_branch och country (SE); render_readme borttagen

## [0.3.2] - 2026-12-18
### Ändrat
- Repot heter nu fatuuse/ha-innebandy; länkar i manifest uppdaterade

### Fixat
- Debuglogg: "N anrop" räknar bara postens egna anrop (tidigare en löpande summa för den delade klienten)
- Debuglogg: aktuell säsong loggas en gång i stället för en gång per post

## [0.3.1] - 2026-12-13
### Fixat
- Tabellsensorer från förra säsongen tas bort vid säsongsbyte
- Spelarsensorer (mål, poäng, matcher, utvisningsminuter) har state_class total_increasing i stället för measurement, så långtidsstatistiken blir rätt
- README: nya tävlingar får tabellsensorer automatiskt, ingen omladdning behövs

### Ändrat
- Spelare att följa i lagets alternativ kan anges med namn (och länk) förutom ID; namn söks upp och träffar i lagets förening föredras
- CI slår ihop testtäckningen från tests och tests_ha och visar den i sammanfattningen

## [0.3.0] - 2026-12-13
### Fixat
- Automatisk säsong kontrolleras en gång per månad; ny säsong tas upp utan omstart och länken Besök uppdateras
- Konfigurationsflödet stänger sin HTTP-session när flödet är klart eller avbryts (tidigare låg en session kvar per flöde tills Home Assistant stängdes)

### Tillagt
- Ny posttyp Spelare: sök på namn eller ange spelar-ID eller länk till spelarsidan. Sensorer för matcher och poäng denna säsong (per tävling och lag), totalt poäng, mål, assist, matcher och utvisningsminuter, karriär per säsong samt förening; två anrop per dygn
- Enheten länkar till lagets spelprogram, hallens eller spelarens sida på stats.innebandy.se (Besök)

## [0.2.0] - 2026-12-12
### Ändrat
- Lag utan match inom ett dygn uppdateras en gång per dygn (tidigare var 3:e timme) och varannan timme inom ett dygn före match (tidigare varje timme)
- Standard för uppdateringsintervall under match är nu 2 min (tidigare 60 s); befintliga val behålls

### Fixat
- "Session is closed" efter att en post laddats om (t.ex. ändrade alternativ): den delade sessionen stängdes tillsammans med posten som skapade den
- Dubbla notiser när flera poster bevakar samma match (t.ex. ett lag och hallen det spelar i, eller två lag som möter varandra): samma händelse skickas nu bara en gång på eventbussen, oavsett vilken post som ser den först. Händelseentiteten per post påverkas inte

### Ändrat
- Hallar hämtas en gång per dygn, även på speldagar – ingen snabbpolling under match. Alternativen för live-intervall och matchhändelser visas bara för lag. Uppdatera direkt med `innebandy.refresh` vid behov

### Fixat
- Lag gör ingen full hämtning av alla tävlingar under match (tidigare var 15:e minut); övriga tävlingar hämtas när matchen är slut, som reserv var 3:e timme
- Snabbpolling kring och under match använde `livematches`, som inte finns i det publika API:et (HTTP 404). Matchstart upptäcktes därför först vid nästa fulla hämtning (upp till 15–30 min sent). Lag hämtar nu i stället matcherna för tävlingen med aktiv match; hallar hämtar sin matchlista
- Mål och utvisningar utan lagnamn i API:et (`MatchTeamName` tom) får laget från vilken siffra i ställningen som ökade, annars från `IsHomeTeam`/`MatchTeamID` – gäller `team` i eventen, `last_goal` och utvisningar per lag
- Debuglogg visar fälten i matchens första händelse (en gång per match)
- Debugraden "Lagfält i första matchen" skrivs en gång per tävling i stället för vid varje uppdatering
- Lag utan publicerad tabell (vanligt i ungdomsserier) hämtar inte längre tabellen på nytt varje timme; nytt försök görs bara efter fel, annars efter nästa slutsignal
- Kalendern visar hela klassnamnet, t.ex. "Pantamera Flickor 2010/2011 C", i stället för en förkortning som "F2010"
- Tävlingsnamn från lagobjektet utan avslutande mellanslag (syntes i tabellsensorns namn)

### Tillagt
- CodeQL-analys i CI (Python och GitHub Actions) vid push, pull request och varje vecka

## [0.1.3] - 2026-12-07
### Tillagt
- Händelseentitet **Matchhändelser** per lag/hall (avspark, mål, assist, utvisning, periodpaus, periodstart, slutsignal, matchändring) – valbar som utlösare i automationsredigeraren
- `innebandy_match_event` och `innebandy_match_changed` innehåller `entry_id`, `name` och `object_type`, så en automation kan lyssna på alla lag och se vilket det gäller
- Exempel: `examples/notis_alla_lag.yaml` (alla lag via eventbussen) och `examples/notis_handelseentitet.yaml` (via händelseentiteterna)

### Fixat
- mypy: eventdata och postens uppgifter har samma typ (`dict[str, str | int | None]`) när de slås ihop
- Ruff: `homeassistant` och `pytest_homeassistant_custom_component` anges som externa paket, så importordningen blir densamma lokalt och i CI

## [0.1.2] - 2026-12-06
### Tillagt
- Sensor **Trupp** (lag): antal spelare; spelare (namn, nummer, position, kapten, matcher, mål, assist, poäng) och ledare (namn, roll) som attribut som inte sparas i historiken. Ålder, födelseår, bilder, personnummer och kontaktuppgifter läses aldrig in. Uppdateras vid start och efter slutsignal
- **Senaste resultat** visar lagnamnen runt målen, t.ex. "Testlag A 4 – 2 Testlag B" (tidigare bara "4 – 2")
- Debuglogg vid start visar integrationens version (`Innebandy 0.1.1 startar`); versionen finns även i diagnostiken
- Kalender: årskull/klass först i rubriken, t.ex. "P2015 · Testlag B – Testlag A", hämtad ur tävlingsnamnet (lagfälten innehåller ingen årskull). Även som attribut `team_class`
- Debuglogg för tabell visar antal rader i `StandingsRows` och fälten i första raden

### Fixat
- Lag- och tävlingsnamn utan avslutande mellanslag (API:et skickar t.ex. "Testlag A ")
- HA-tester med två poster: första `async_setup` laddar alla poster för domänen, så den andra startas inte separat

## [0.1.1] - 2026-12-04
### Tillagt
- Tjänsten `innebandy.refresh` (uppdatera direkt, en eller alla poster, valfritt med tabell och spelarstatistik); översatta fel vid okänd eller ej laddad post
- `examples/dashboard_kort.yaml`: Markdown-kort med nästa och pågående match, senaste resultat, tabell och knapp för uppdatering
- HA-tester för tjänsten (`tests_ha/test_services.py`)
- HA-tester (`tests_ha/test_platforms.py`): delad klient, kalenderhändelser via `calendar.get_events`, sensorattribut, schemaläggning för hallar, live-intervall från alternativ och omladdning vid ändrade alternativ
- Tabellsensorer läggs till automatiskt för tävlingar som tillkommer under säsongen (ingen omladdning)
- Testtäckningsrapport i CI-jobbet `pytest-ha`
- Kalender: lagbeteckning (t.ex. årskull) i rubriken via lagets kortnamn; det bevakade laget visas med namnet från sökträffen. Åldersklass läggs till i beskrivningen
- Debuglogg visar lagfälten i första matchen (namn, kortnamn, åldersklass, kategori)

### Färre anrop
- En API-klient delas mellan alla Innebandy-poster: ett token och en handshake för alla, och samma GET inom 20 sekunder (eller samtidigt) görs bara en gång
- Token-förnyelse skyddas med lås, så samtidiga poster inte hämtar var sitt token
- Hallar uppdateras glesare än lag: var 6:e timme (var 3:e om match inom ett dygn), live-intervall 2 min och matchhändelser av som standard, full hämtning under match var 30:e minut
- Uppdatering schemaläggs efter nästa match: var 3:e timme, varje timme om nästa match är inom ett dygn, och väckning när förfönstret före avspark börjar (tidigare var 15:e minut)
- Tabell och spelarstatistik hämtas bara vid start och efter slutsignal (reserv en gång per dygn; nytt försök efter en timme om ingen tabell kom)
- Matchdetaljer hämtas bara vid ändrad ställning eller status, och annars var 3:e uppdatering
- Nytt alternativ: uppdateringsintervall under match (30 s, 60 s, 2 min; standard 60 s)
- Nytt alternativ: matchhändelser på/av – av ger inga detaljanrop under match
- Hallar använder `livematches` (filtrerat på hall) kring och under match i stället för hela säsongens lista

### Ändrat (projektregler)
- Lagsökning: alla ord i söktexten ska finnas i namnet eller föreningen (i stället för hela texten i namnet); ger filtret inget visas API:ets träffar
- Listan över skickade händelser rensas till pågående matcher (växer inte över säsongen)
- mypy `strict`: hela paketet kontrolleras i `pytest-ha` (med Home Assistants typer), moduler utan HA i quality-jobbet
- **Senaste utfall** är avstängd som standard (finns även som attribut `outcome` på Senaste resultat)
- Inga beräkningar i properties: kalenderhändelser, live-värde, tabellplacering, spelarpoäng och spelarbild förberäknas i `IbisData`
- Pågående match utan mål visar `0 – 0` i stället för den oöversatta texten `live`
- Tabell- och spelarsensorer använder `entity_description`
- `Final` på alla modulkonstanter, `@callback` på synkrona coordinator-metoder, `PARALLEL_UPDATES = 0`
- `Any` borttaget där exakta typer finns (kvar endast för rå JSON och HA:s `user_input`)
- `quality_scale.yaml` med status per regel; avsnitt "Ta bort" i README

### Fixat
- Tabell tolkas även när svaret är en lista (rader eller grupper) – tidigare blev det 0 tabeller trots HTTP 200
- Debuglogg visar svarets form och antal tolkade rader för tabell och spelarstatistik
- Config flow: sökträffar med samma namn går att skilja åt – visar relaterat objekt, antal matcher i säsongen (hallar) och ID; hallar med flest matcher först
- Oväntat svar (inte en lista) från hallens matcher ger fel i stället för tyst 0 matcher
- Debuglogg visar svarets form (antal poster eller nycklar) för hall- och tävlingsmatcher

## [0.1.0] - 2026-12-03
### Fixat
- `MatchStatus` följer API-specen: 2 = pågår, 3 = periodpaus. Tidigare räknades bara 3 som live och pågående matcher (2) blev okända
- Aktuell säsong läses från `IsCurrentSeason` (enligt specen)
- Integrationen stänger inte längre HA:s aiohttp-session själv (HA förbjuder det; sessionen stängs av HA vid avstängning). Config flow använder en session per flöde
- Matchdetaljer och tabeller kastas inte bort om klassen laddats på nytt (kontroll mot undantag i stället för typ)
- mypy-fel i `summaries.py` (typ för tabellattributet)

### Tillagt
- Sensor **Senaste resultat** (slutresultat, periodresultat, utfall) och för lag **Senaste utfall** (vinst/oavgjort/förlust)
- Tabellsensor per tävling för lag (placering, poäng, målskillnad; hela tabellen som attribut som inte sparas i historiken)
- Spelarsensorer: följ spelare via spelar-ID i alternativen (poäng, mål, assist, matcher, utvisningsminuter, bild)
- Fler attribut: periodresultat, TV- och biljettlänk, domare, publik, hallens koordinater, lagets logga som bild
- Pågående match: skott, utvisningar per lag och senaste mål
- Fler event-typer i `innebandy_match_event`: `penalty`, `match_started`, `period_ended`, `period_started`, `match_ended`
- Nytt event `innebandy_match_changed` när en match får ny tid eller hall, ställs in eller skjuts upp
- Snabbpolling från 30 min före avspark; för lag via `livematches` för aktiva tävlingar
- Mål och utvisningar känns igen via `/matcheventtypes` (reserv: ställningen ökar)
- Tabell och spelarstatistik hämtas var 6:e timme och efter slutsignal
- Event `innebandy_match_event` för varje nytt mål och assist under pågående match, från `matches/{id}` (`Events`). Mål som fanns före start skickas inte
- Debugloggning per API-anrop (metod, sökväg, status, svarstid), token-förnyelse, retries och sammanfattning per uppdatering – utan token/hemligheter
- `diagnostics.py`: coordinator-status, autentiseringsstatus, API-räknare (`ApiStats`) och matchstatistik, utan namn/ID:n
- `exceptions.py`: `IbisError`, `IbisApiError`, `IbisConnectionError`, `IbisAuthError`
- `entity.py`: gemensam basklass (`has_entity_name`, `unique_id`, `DeviceInfo` som tjänst)
- Översatta felmeddelanden (`exceptions`) för `UpdateFailed`/`ConfigEntryError`, översatt typval (selector) och options-strängar
- `async_migrate_entry`-stub, update listener som laddar om vid ändrad säsong
- Automatisk säsong: options-värde 0 (standard) hämtar aktuell säsong från `/public/seasons`, fallback 44
- Reconfigure-flöde: byt hall/lag utan att ta bort integrationen (Repairs-texten pekar dit)
- Live-polling för lag hämtar bara tävlingar med pågående match och slår ihop med övriga
- HA-tester i `tests_ha/` (config flow, reconfigure, options, setup/unload, sensorer, retry, Repairs, diagnostik) och CI-jobb `pytest-ha`
- `examples/spelare_mal_assist/`: blueprint och automation för notis när en spelare gör mål eller assist
- Nya tester: saknat lag/hall ger 404-fel, cache av tävlingar, timeout → `IbisConnectionError`, startkit-fel → `IbisAuthError`, API-räknare
- Brand-ikon i `custom_components/innebandy/brand/` (`icon.png`, `icon@2x.png`) för HACS och Home Assistant
- `categories` i `manifest.json`

### Ändrat
- Sensorer: `entity_description`; **Nästa match** är `TIMESTAMP` (datetime), ingen `state_class`, `None` i stället för "none"
- Nätverksfel, timeouts och token-fel fångas och blir `UpdateFailed` (retry) i stället för ohanterade undantag; config flow visar `cannot_connect`
- Egen aiohttp-session per config entry (egen cookiejar för handshake), stängs vid unload; config flow använder kortlivade sessioner
- Lagets tävlingar cachas i 6 h och tävlingarnas matcher hämtas parallellt
- 404 för hall/lag ger fel (och Repairs-issue) i stället för tom lista
- Repairs-issue-ID baseras på entry-ID
- `strings.json` på engelska; `sv.json`/`en.json` kompletta
- Entity-attribut förberäknas i coordinatorn (`IbisData`), inga beräkningar i properties
- Inga `assert` eller `# type: ignore` kvar i integrationen; options flow utan egen `__init__`
- `hacs.json`: kräver Home Assistant 2025.2; `manifest.json`: `integration_type: service`
- Testdata använder påhittade namn och ID:n
- Alla exempel ligger direkt i `examples/` med egna filnamn
- HACS installerar från release-zippen `innebandy.zip` (`zip_release`) i stället för repots källkod
