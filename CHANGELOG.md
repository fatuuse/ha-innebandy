# Changelog

## [0.3.13] - 2026-12-31
- Kalenderhändelser för matcher är en timme långa (tidigare två timmar)
- Nästa match-sensorn har tröjfärgerna för båda lagen: `home_team_shirt_color`, `home_team_alt_shirt_color`, `away_team_shirt_color` och `away_team_alt_shirt_color` (tomma utelämnas)

## [0.3.12] - 2026-12-29
- Påminnelsen om laguppställning har länken till matchen (`url`) och lagets namn (`team`); två bevakade lag som möts får var sin påminnelse
- Ogiltig JSON räknas som tillfälligt fel (nytt försök inom 5 minuter, inte en timme)
- Token kontrolleras före varje försök, så ett anrop som väntat i kön eller på backoff inte får en onödig 401
- Uppskjutna och inställda matcher väcker inte längre uppdateringen för laguppställningen

## [0.3.11] - 2026-12-28
- README: märken för Home Assistant-version, release, HACS, stats.innebandy.se, tester och installationer, samt knappen "Lägg till i HACS"
- CI: kodkvalitet kör bara Ruff (mypy strict körs redan på hela paketet i testerna)

## [0.3.10] - 2026-12-27
- Kräver Python 3.13 (som Home Assistant 2025.2 och senare)
- Högst 4 samtidiga anrop mot förbundets API (2 mot Play) för alla lag, hallar och spelare tillsammans; 30 s timeout per anrop
- Tillfälliga fel (nätverk, 408/429/5xx) försöks igen inom 5 minuter, permanenta (t.ex. 403) tidigast efter en timme; 429/503 följer `Retry-After` (högst 30 s)
- Avbrutna uppdateringar räknas inte längre som API-fel
- Ett avbrutet anrop startar inte ett dubbelt anrop; svaret cachas av den uppgift som gjorde det
- Tokenförnyelse delas: samtidiga 401:or ger en förnyelse, och ett avbrutet anrop avbryter inte förnyelsen för de andra
- Påminnelse om laguppställning: eventet `lineup_missing` tre dygn före lagets match om inga spelare är inlagda (kontroll var 6:e timme), attributen `lineup_players`/`lineup_registered` på Nästa match, och en sista hämtning när matchen startat (visas på Pågående match)
- Nya exempel `notis_laguppstallning.yaml` och testskriptet `test_notis_laguppstallning.yaml`

## [0.3.9] - 2026-12-25
- `match_ended` skickas även när hela matchen missats (status okänd eller planerad → avslutad)
- Mål valideras vid parsing: sträng ("4") eller heltal som float blir int, annat blir okänt i stället för krasch
- Förnyelse vid 401 tar inte längre ett av omförsöken vid tillfälliga fel (502/503/504)
- 401 förnyar token oavsett felets formulering i svaret (en gång per anrop)
- 404 cachas inte, så ett nyss skapat lag eller en hall hittas direkt
- Reparation när handshake mot API:et misslyckas tre gånger i följd

## [0.3.8] - 2026-12-24
- Release notes hämtas automatiskt från CHANGELOG när en release publiceras

## [0.3.7] - 2026-12-24
- Hallar visar årskull i lagnamnen, t.ex. "Testlag A P2013"
- Innebandy Play-sensorn visar bara repriser från den här säsongen
- Hallar har ingen truppsensor (befintlig tas bort); Innebandy Play-sensorn tas bort när kontrollen stängs av

## [0.3.6] - 2026-12-22
- Innebandy Play (valfritt, lag): sensor med repriser och höjdpunkter, länkar på matchsensorerna och eventen `broadcast_started` och `highlight`
- Knappen Uppdatera på varje lag, hall och spelare (hämtar allt direkt, även tabell och trupp)
- Senaste resultat visar matchen när resultatet inte publiceras (ungdomsserier); nytt attribut `result_published`

## [0.3.5] - 2026-12-20
- Matchsensorerna visar motståndarens logga (egen i `own_logo`); truppsensorn visar lagets egen
- Länk till matchsidan på stats.innebandy.se: attributet `url` på matchsensorerna och i kalenderns händelser
- Robustare mot API-ändringar: ogiltig JSON försöks igen, trasiga matcher hoppas över, tokenets utgångstid läses ur JWT:et
- CI: månatlig kontroll mot det riktiga API:et; hassfest och HACS en gång i månaden

## [0.3.4] - 2026-12-19
- Periodnummer i periodstart, periodpaus och slutsignal
- Målets event har `assist` och `assist_id`
- `/matcheventtypes` anropas inte längre (gav 404)
- Exempel: uppläsning i högtalare

## [0.3.3] - 2026-12-19
- Eventen har `url` till matchsidan; exemplen har knappen Öppna match
- Lag har företräde framför hall, så eventen får lagets namn
- Färre anrop: tomma tabeller kontrolleras en gång i veckan, lagets tävlingar och trupp sparas i 24 timmar
- Namn utan avslutande mellanslag; `hacs.json` med `hide_default_branch` och `country`

## [0.3.2] - 2026-12-18
- Nytt repo: fatuuse/ha-innebandy
- Tydligare debuglogg (anrop per post, säsongen loggas en gång)

## [0.3.1] - 2026-12-13
- Spelare att följa i lagets alternativ kan anges med namn eller länk
- Tabellsensorer från förra säsongen tas bort vid säsongsbyte
- Spelarsensorerna använder `total_increasing`

## [0.3.0] - 2026-12-13
- Ny posttyp Spelare (sök på namn, ID eller länk) med säsongs- och karriärstatistik
- Enheten länkar till lagets, hallens eller spelarens sida på stats.innebandy.se
- Ny säsong tas upp utan omstart (kontroll en gång i månaden)

## [0.2.0] - 2026-12-12
- Betydligt färre anrop: lag uppdateras en gång per dygn utan match nära, varannan timme dagen före och varannan minut under match; hallar en gång per dygn
- Snabbuppdatering under match fungerar (ersätter `livematches`, som gav 404)
- Inga dubbla notiser när flera poster bevakar samma match
- Rättat "Session is closed" efter omladdning av en post
- Mål får rätt lag även när API:et inte anger det; hela klassnamnet i kalendern

## [0.1.3] - 2026-12-07
- Händelseentitet Matchhändelser per lag och hall
- Eventen innehåller `entry_id`, `name` och `object_type`

## [0.1.2] - 2026-12-06
- Sensor Trupp med spelare och ledare (utan personuppgifter)
- Senaste resultat visar lagnamnen; årskull i kalenderns rubrik

## [0.1.1] - 2026-12-04
- Tjänsten `innebandy.refresh` och exempel på dashboardkort
- Delad API-klient och glesare uppdateringar för färre anrop
- Nya alternativ: uppdateringsintervall under match och matchhändelser på/av

## [0.1.0] - 2026-12-03
- Sensorer för senaste resultat, tabell och spelare; fler matchattribut
- Event för mål, assist, utvisning, periodstatus och matchändringar
- Automatisk säsong, reconfigure, Repairs, diagnostik och översättningar
