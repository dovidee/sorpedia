<?php
declare(strict_types=1);

/**
 * The Demo Hub (feature 033): a presentation layer over the running Sørpedia.
 * Every figure is counted from the database on the request. Every feature names where it lives in the code and its
 * status: verifisert (a specs/NNN/verification.md records a run), implementert (the code exists and runs in the app),
 * demodata (works, on demo data) or gjenstår (needed before production). Nothing here is a projection unless it says so.
 */
final class Presentation
{
    /** Results of the last full run of the gates, written down when they were run (specs/032 verification). */
    public const GATES = ['date' => '2026-12-09', 'tests' => 239, 'evals' => 131, 'phpstan' => 3];

    /**
     * Søren before and after feature 034, from the saved run of evals/retrieval.php (both implementations, same questions,
     * same database, one run). Null when the file is missing. Each row: label, what it means, before, after, the bar scale,
     * the format and whether lower is better.
     */
    public static function soren(): ?array
    {
        $file = __DIR__ . '/../specs/034-product-retrieval/after.json';
        $d = is_file($file) ? json_decode((string) file_get_contents($file), true) : null;
        if (!isset($d['report']['legacy']['summary'], $d['report']['retriever']['summary'])) {
            return null;
        }
        [$b, $a] = [$d['report']['legacy'], $d['report']['retriever']];
        $frac = fn(string $x) => array_map('intval', explode('/', $x));
        // Questions written after the first tuning round, and never used to tune: passed when everything expected is found
        // with nothing irrelevant and the right product first
        $held = fn(array $r) => [count(array_filter($r['cases'], fn($c) => str_starts_with($c['id'], 'holdout') && $c['recall'] >= 1 && !$c['irrelevant'] && $c['first'] !== false)),
            count(array_filter($r['cases'], fn($c) => str_starts_with($c['id'], 'holdout')))];
        $row = fn(string $label, string $hint, float $before, float $after, float $max, string $fmt, bool $lower = false) =>
            compact('label', 'hint', 'before', 'after', 'max', 'fmt', 'lower');
        $f = fn(string $k) => [$frac($b['summary'][$k]), $frac($a['summary'][$k])];
        $rows = [
            $row('Treff blant de fem', 'Andel av riktige varer som kom med (Recall@5)', $b['summary']['recall_at_5'], $a['summary']['recall_at_5'], 1, 'pct'),
            $row('Presisjon', 'Andel av varene Søren fikk som hørte til spørsmålet (Precision@5)', $b['summary']['precision_at_5'], $a['summary']['precision_at_5'], 1, 'pct'),
            $row('Irrelevante varer', 'Andel varer uten noe med spørsmålet å gjøre', $b['summary']['irrelevant_hit_rate'], $a['summary']['irrelevant_hit_rate'], 1, 'pct', true),
        ];
        foreach ([['exact_match', 'Riktig vare først', 'Modellnavn og varenummer gir riktig vare øverst'], ['followup_resolution', 'Oppfølgingsspørsmål', '«Hva koster de to sammen?» gjelder de samme varene'],
            ['compatibility', 'Tilbehør som passer', 'Dokumentert tilbehør kommer med når kunden spør'], ['card_consistency', 'Kort og modell enige', 'Produktkortene er de samme varene modellen fikk']] as [$k, $label, $hint]) {
            [$x, $y] = $f($k);
            $rows[] = $row($label, $hint, $x[0], $y[0], max(1, $y[1]), 'of');
        }
        [$hb, $ha] = [$held($b), $held($a)];
        $rows[] = $row('Nye spørsmål', 'Skrevet etter første justering og aldri brukt til å justere', $hb[0], $ha[0], max(1, $ha[1]), 'of');
        $rows[] = $row('Tid per spørsmål', 'Henting av varer, uten språkmodellen', $b['summary']['ms_per_question'], $a['summary']['ms_per_question'],
            max($b['summary']['ms_per_question'], $a['summary']['ms_per_question']), 'ms', true);
        return ['date' => (string) $d['date'], 'cases' => (int) $a['summary']['cases'], 'held' => $ha[1], 'rows' => $rows];
    }

    /** Counted from the database now. */
    public static function stats(): array
    {
        $pdo = db();
        $one = fn(string $sql) => (int) $pdo->query($sql)->fetchColumn();
        $rel = $pdo->query('SELECT level, COUNT(*) n FROM relations GROUP BY level')->fetchAll(PDO::FETCH_KEY_PAIR);
        $src = $pdo->query("SELECT source, COUNT(*) n FROM spec_values WHERE version = 'verifisert' GROUP BY source")->fetchAll(PDO::FETCH_KEY_PAIR);
        $index = (string) file_get_contents(__DIR__ . '/../public/index.php');
        return [
            'products' => $one('SELECT COUNT(*) FROM products'),
            'themes' => $one('SELECT COUNT(DISTINCT theme) FROM products'),
            'categories' => $one('SELECT COUNT(*) FROM categories'),
            'images' => $one('SELECT COUNT(*) FROM product_images'),
            'specKeys' => $one('SELECT COUNT(*) FROM spec_keys'),
            'specValues' => array_sum($src),
            'specSources' => $src,
            'relations' => array_sum($rel),
            'relLevels' => $rel,
            'manuals' => $one('SELECT COUNT(*) FROM manuals'),
            'warehouses' => $one('SELECT COUNT(*) FROM warehouses'),
            'synonyms' => $one('SELECT COUNT(*) FROM search_synonyms'),
            'builders' => count(Byggelab::BUILDERS),
            'routes' => preg_match_all("/route\\('(GET|POST|PUT|PATCH|DELETE)'/", $index),
            'apiRoutes' => preg_match_all("/route\\('(GET|POST|PUT|PATCH|DELETE)', '\\/api\\//", $index),
            'classes' => count(glob(__DIR__ . '/*.php') ?: []),
            'specs' => count(glob(__DIR__ . '/../specs/[0-9][0-9][0-9]-*', GLOB_ONLYDIR) ?: []),
            'verified' => count(glob(__DIR__ . '/../specs/[0-9][0-9][0-9]-*/verification.md') ?: []),
            'english' => count(I18nEn::T),
            'tables' => $one('SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE()'),
        ];
    }

    /**
     * The feature inventory by area. Each feature: name, what it does, where it is, status and whether it can be shown live.
     */
    public static function features(array $s): array
    {
        $b = implode(', ', array_map(fn($x) => $x[0], Byggelab::BUILDERS));
        return [
            'handel' => ['Netthandel', [
                ['Produktkatalog', "{$s['products']} produkter fra sor-tre.no i {$s['themes']} temaer og {$s['categories']} kategorier, {$s['images']} bilder lagret lokalt. Importen kan kjøres på nytt uten duplikater.", 'scripts/scrape.php, scripts/import.php, src/Catalog.php', 'implementert', true],
                ['Søk som forstår kunden', "Autoforslag, skrivefeil («hammmer»), bruksområder («henge opp bilde») og {$s['synonyms']} synonymer. Søk uten treff logges for de ansatte.", 'src/Search.php, tests/SearchTest.php', 'implementert', true],
                ['Filtrering', 'Pris, materiale, størrelse og temaets tekniske egenskaper. Utledede verdier er merket.', 'src/Catalog.php', 'implementert', true],
                ['Varehus og lager', "{$s['warehouses']} varehus. Fysisk lager, nettlager eller restordre med dato, for varehuset kunden har valgt.", 'stock, warehouses', 'demodata', true],
                ['Sammenligning', 'Opptil fire produkter side om side, forskjeller uthevet og kilde på hver verdi.', '/sammenlign', 'implementert', true],
                ['Kasse og ordre', 'Handlekurv, kasse med Vipps og Klarna simulert, ordreside med mva og angrerett.', '/kasse, orders', 'demodata', true],
                ['Temasider og bannere', 'Hvert tema har egen fargepalett og banner; tallene i banneret kommer fra databasen.', 'specs/018, specs/021', 'verifisert', true],
            ]],
            'innsikt' => ['Produktintelligens', [
                ['To versjoner av produktdata', 'Verifisert (Sør-Tre og godkjent av ansatt) og Åpen (verifiserte kjøpere) side om side. Historikk, fletting, avvisning og tilbakerulling, som på Wikipedia.', 'spec_values, spec_revisions', 'implementert', true],
                ['Kilde og nivå på hver verdi', 'Hver spesifikasjon har kilde: sortre, utledet, bruker eller ansatt. Ukjent er et gyldig svar.', "{$s['specValues']} verifiserte verdier, {$s['specKeys']} spesifikasjonstyper", 'implementert', true],
                ['Nye spesifikasjoner uten migrering', 'En ny spesifikasjonstype er en ny rad i spec_keys, aldri en ny kolonne.', 'spec_keys', 'implementert', false],
                ['Utledede spesifikasjoner', 'Regler leser produktteksten og lagrer verdien med bevis og kilden utledet, aldri som bekreftet.', 'src/Extract.php, tests/UsageTest.php', 'implementert', true],
                ['Passer sammen', "{$s['relations']} koblinger med nivå (dokumentert, regelbasert, antatt) og grunn. Antatt vises aldri som sikkert.", 'relations', 'implementert', true],
                ['Produktguide', 'Tre til fem spørsmål gir høyst tre forslag og et komplett sett, med grunner. Går videre til sammenligning, Byggelab eller Søren.', 'src/Guide.php', 'implementert', true],
                ['Anmeldelser og bilder fra kjøpere', 'Bare verifiserte kjøpere av akkurat det produktet. Bilder av ferdig resultat, EXIF fjernet.', 'reviews, product_images', 'demodata', true],
                ['Monteringsveiledninger', "{$s['manuals']} veiledninger som redaksjonelle sider med verktøyliste og nummererte steg, og PDF.", '/veiledning, specs/020', 'demodata', true],
                ['Feilmeldinger fra kunder', 'Alle kan melde feil i den åpne versjonen; kvittering i innboksen og status i Innstillinger.', 'specs/017', 'verifisert', true],
            ]],
            'lab' => ['Byggelab', [
                ['Sju byggere', "$b. Produktene sjekkes mot hverandre før kjøp.", 'src/Byggelab.php, /byggelab', 'verifisert', true],
                ['Fire kompatibilitetsstatuser', 'Dokumentert, regelbasert, ukjent eller passer ikke, alltid med grunn og grunnlag. Aldri gjettet som verifisert.', 'Byggelab::report', 'verifisert', true],
                ['3D-arbeidsbenk', 'Three.js-benk med produktene, angre og gjør om, hele oppsettet i kurven og CSV-eksport.', 'public/assets/byggelab.js', 'verifisert', true],
                ['Testkjøring', 'Rapport som bare leser katalogdata, for eksempel svakeste ledd i et løfteoppsett.', 'Byggelab::report', 'verifisert', true],
            ]],
            'ai' => ['Søren (KI)', [
                ['Lokal språkmodell', 'Qwen2.5 7B Instruct kjører i Ollama på egen maskin. Den leser spørsmålet inn i faste felt (hensikt, produkttype, krav og budsjett), som sjekkes mot kundens egne ord, og skriver svaret med egne ord ut fra katalogens fakta. Ingen kundedata sendes til en skytjeneste.', 'OLLAMA_URL, OLLAMA_MODEL, src/Understand.php, src/Chat.php, specs/041', 'verifisert', true],
                ['Svar bygget på katalogen', 'Serveren finner varene og skriver et faktasvar fra katalogen, med spesifikasjoner og kilde. Modellen forklarer det med egne ord, og hver setning sjekkes mot fakta: pris, lager, produkter og passform. Feiler sjekken eller modellen, vises serverens svar. Handlekurv og ordre svarer serveren alene.', 'src/ProductRetriever.php, src/ShopAnswer.php, src/AnswerGuard.php, specs/040', 'verifisert', true],
                ['Pris og lager fra databasen', 'Pris, lager, spesifikasjoner og sammenligninger kommer fra databasen, aldri fra modellen. Modellen kan ikke finne på en pris.', 'src/ShopAnswer.php, specs/039', 'verifisert', true],
                ['Faste svar uten modell', 'Hilsener, takk, hjelp, regnestykker og spørsmål om vær eller ferje får et fast svar fra serveren uten modellkall. Annen småprat besvares av modellen.', 'src/QuickReply.php, specs/042, specs/044', 'verifisert', true],
                ['Sikkerhetsvern', 'Hver melding sjekkes før modellen: forsøk på å overstyre instruksene, trusler og personopplysninger. Serveren eier samtalehistorikken.', 'src/Guard.php, src/Moderation.php, src/Violence.php', 'verifisert', true],
                ['Virker uten modellen', 'Er Ollama nede eller treg, svarer Søren med produkter fra katalogsøket i stedet.', 'src/Chat.php', 'verifisert', true],
                ['Videre til et menneske', 'Kunden kan be om et menneske; saken får samtalen og produktet og dukker opp live i Kundeservice.', '/api/support, support_tickets', 'implementert', true],
                ['Søren for ansatte', 'I Kontrolltårnet svarer Søren på spørsmål om tallene og skriver utkast til kundesvar som en ansatt leser før sending.', 'src/StaffBrief.php, src/Drafts.php', 'implementert', true],
            ]],
            'tarn' => ['Kontrolltårnet', [
                ['Oversikt', 'Nøkkeltall, varehus og siste aktivitet, talt opp fra databasen. Hvert tall åpner postene bak det.', '/ansatt/tarn, src/Overview.php', 'verifisert', true],
                ['Gulv i 3D', 'Ekte produkter og sendinger på stasjoner etter tilstand, med Varemottak, bestillingslisten og forbedringsoppgaver ved siden av.', 'src/Gulv.php, public/assets/tower.js', 'verifisert', true],
                ['Bestilling og varemottak', 'Varer som mangler i butikken legges i en bestillingsliste. En bil henter dem fra butikker innen 60 km, én om gangen eller alle på én gang, og ved ankomst kvitteres de inn på lageret.', 'src/Supply.php, specs/043', 'verifisert', true],
                ['Forbedringsoppgaver', 'Seks tydelige tilstander. Fletting av et kjøperbidrag avslutter oppgavene for samme verdi.', 'improvement_tasks', 'verifisert', true],
                ['Tallene bak tallet', 'De nøyaktige søkeordene uten treff, de lagrede samtalene med Søren og Byggelab-oppsettene, som åpnes nøyaktig slik kunden satte dem opp.', 'src/Drill.php', 'verifisert', true],
                ['Vurder før oppgave', 'Et funn er ikke en oppgave. Den ansatte markerer det som vurdert eller ignorert, og først da kan en forbedringsoppgave opprettes.', 'src/EventDesk.php, specs/043', 'verifisert', true],
                ['Transport', 'Alle bilene på kartet. Hver værmelding, veimelding og ferjeavgang viser kilden og når den ble hentet: MET Norway, Statens vegvesen og Entur.', 'src/Transport.php, scripts/conditions.php', 'verifisert', true],
                ['Simulert levering', 'Velg hvilken som helst bil og spill av turen. Ruten følger veinettet og tar ferje bare der geografien krever det. Ekte forhold eller simulert storm, på én klokke med pause og fart.', 'src/Roads.php, src/DemoSim.php, tests/DemoSimTest.php', 'demodata', true],
                ['Kundeservice', 'Saker med samtalen fra Søren, ordre med bilder og refusjon per linje med bekreftelse.', 'src/Refund.php, tests/RefundTest.php', 'implementert', true],
                ['Innsikt', 'Seks hovedtall der hver andel viser teller og nevner, deretter det som trenger oppmerksomhet (varer som mangler i butikken, søk uten treff) og utviklingen over tid.', 'src/Insight.php, src/Stats.php', 'verifisert', true],
                ['Guidet omvisning', 'Første besøk viser en omvisning som går videre når den ansatte gjør handlingen.', 'public/assets/tour.js, specs/027', 'verifisert', true],
            ]],
            'integrasjon' => ['Integrasjoner', [
                ['Offentlig REST API', 'Read-only /api/v1 med produkter, spesifikasjoner med kilde, koblinger med nivå og anmeldelser. ETag, paginering og OpenAPI 3.1.', 'src/PublicApi.php, docs/api/openapi.json', 'verifisert', false],
                ['WooCommerce-kobling', 'Signerte webhooks holder katalogen i takt; en WordPress-utvidelse viser spesifikasjoner og Søren på butikkens egne produktsider.', 'integrations/woocommerce, docs/integration/woocommerce.md', 'implementert', false],
                ['Vær, vei og ferjer', 'Planlagt jobb henter MET Norway, Statens vegvesen og Entur og skriver til databasen. Faller tilbake til rader merket demo.', 'scripts/conditions.php', 'implementert', true],
            ]],
            'drift' => ['Sikkerhet og drift', [
                ['Innlogging', 'Argon2id-passord, låsing etter fem feil i 15 minutter, samme svar for ukjent e-post.', 'src/Auth.php, tests/AuthTest.php', 'verifisert', false],
                ['Roller og verifisering', 'Fire roller. Verifisert kjøper krever bekreftet e-post og minst ett betalt kjøp.', 'users, roles', 'implementert', true],
                ['Personvern', 'Alias i stedet for navn, data som JSON og sletting av konto.', 'src/Privacy.php', 'implementert', true],
                ['Tilbakestilling av passord', 'Engangslenke med hashet token som varer i 30 minutter.', 'specs/028', 'verifisert', true],
                ['Sikkerhetskopi', 'Konsistent gzip-dump hver natt i Docker, de 14 nyeste beholdes, synlig i Innsikt og på admin-siden.', 'scripts/backup.php', 'verifisert', false],
                ['Admin-side', 'Tegn på passordgjetting, sikkerhetslogg, ansattes handlinger, feillogg og sikkerhetskopier, med daglig hash i stedet for IP-adresse.', '/admin, audit_log', 'verifisert', false],
                ['Norsk og engelsk', "Bokmål som standard og engelsk med språkvelgeren: {$s['english']} oversatte tekster.", 'src/I18nEn.php, scripts/i18n_en.py', 'implementert', true],
                ['Kvalitetsporter', self::GATES['tests'] . ' enhetstester, ' . self::GATES['evals'] . ' eval-tilfeller for Søren, PHPStan nivå ' . self::GATES['phpstan'] . ' og kroker som stopper udokumenterte påstander.', 'tests/, evals/, .claude/hooks', 'verifisert', false],
            ]],
        ];
    }

    /**
     * The connections between the parts, each grounded in the code: what moves, how, and where. a and b are node keys
     * in the diagram.
     */
    public static function links(): array
    {
        return [
            ['kunde', 'butikk', 'Sider og søk', 'HTTP til public/index.php; maler i templates/, katalog og søk i src/Catalog.php og src/Search.php.'],
            ['kunde', 'soren', 'Spørsmål og strømmet svar', 'POST til /api/chat svarer med Server-Sent Events. Nettleseren sender bare den nye meldingen og sideadressen.'],
            ['soren', 'ollama', 'Prompt med fakta', 'Det eneste eksterne kallet under en sideforespørsel: HTTP-strøm til OLLAMA_URL (qwen2.5:7b-instruct).'],
            ['soren', 'db', 'Produktfakta og historikk', 'Chat::facts leser spesifikasjoner med kilde; chat_messages lagrer samtalen; ProductRef fyller inn pris og lager.'],
            ['butikk', 'db', 'Katalog, lager, ordre', 'products, spec_values, relations, stock og orders. Endringer skriver også en rad i events.'],
            ['lab', 'db', 'Kompatibilitet', 'Byggelab::report leser spec_values og relations; hver sjekk lagres som lab_check i analytics_events.'],
            ['lab', 'soren', 'Oppsettet som spørsmål', '«Spør Søren» fra Byggelab sender de valgte produktene som første melding.'],
            ['butikk', 'tarn', 'Kundeatferd', 'Søk, null treff, guide, kurv og kjøp lagres i analytics_events og vises i Oversikt, Innsikt og tallene bak tallet.'],
            ['soren', 'tarn', 'Saker til et menneske', 'POST /api/support lager support_tickets med samtalen og produktet; events gjør at Kundeservice ser saken live.'],
            ['kjoper', 'tarn', 'Kjøperbidrag', 'En verifisert kjøper endrer den åpne versjonen (spec_revisions). Produktet havner i Produktkontroll på Gulv.'],
            ['tarn', 'db', 'Fletting og oppgaver', 'Flett inn gjør verdien verifisert med kilden ansatt og avslutter oppgavene i improvement_tasks for samme verdi.'],
            ['tarn', 'butikk', 'Lager etter levering', 'En bestilling trekker antallet fra butikken bilen henter i; ved ankomst legges det til i mottakende butikk, én gang (supply_list, shipment_plans).'],
            ['cron', 'db', 'Vær, vei og ferjer', 'scripts/conditions.php henter MET Norway, Statens vegvesen og Entur etter plan og skriver til databasen; Transport leser bare databasen.'],
            ['woo', 'db', 'Produktendringer', 'Signert webhook til /api/integrations/woocommerce/webhook oppdaterer katalogen (src/WooSync.php).'],
            ['db', 'api', 'Åpne produktdata', '/api/v1 gir produkter, spesifikasjoner med kilde og koblinger med nivå til andre systemer (src/PublicApi.php).'],
            ['db', 'backup', 'Sikkerhetskopi', 'scripts/backup.php lager en konsistent dump hver natt til data/backups og beholder 14.'],
        ];
    }

    /** What still has to be in place before Sørpedia can run as a commercial service. */
    public const REMAINING = [
        ['Ekte betaling', 'Vipps og Klarna er simulert i kassen.'],
        ['Ekte lager per butikk', 'Lager per varehus er demodata; en kobling mot Sør-Tres lagersystem mangler.'],
        ['WooCommerce mot en ekte butikk', 'Koblingen og utvidelsen finnes, men er ikke testet mot Sør-Tres egen nettbutikk.'],
        ['Søren i drift', 'Svartiden ble målt med den mindre Qwen2.5 3B: lesingen av et spørsmål tok 0,9 til 3,5 sekunder med varm modell. Standardmodellen er nå Qwen2.5 7B Instruct, og den er ikke målt på samme måte. Første lesing etter oppstart kan nå grensen på 10 sekunder; da leser reglene spørsmålet.'],
        ['E-post', 'E-post går til en demo-innboks i appen, ikke til en ekte e-posttjeneste.'],
        ['Drift og overvåking', 'Kjører lokalt i Docker. Hosting, overvåking og varsling er ikke satt opp.'],
        ['Ruter på kartet', 'Ruten følger hovedveiene mellom byer og ferjekaier, med rett linje mellom knutepunktene. Den er et anslag langs riktige veier, ikke veigeometri.'],
    ];

    /**
     * Next steps after the demo: what to test, what to simplify and what has to be clarified with Sør-Tre. Each row: the step,
     * where it stands now and whether it is open (needs answers from Sør-Tre before it can be done).
     */
    public const NEXT = [
        ['Test med kunder og ansatte', 'Brukertesten viste at deltakerne fant produktet, men ikke riktig lader og batteri. Tilbehør på produktsiden er laget for det; neste test er med kunder i butikk og ansatte i kundeservice.', false],
        ['Prioriter funksjonene', 'Kjernen er produktsiden: kilde på hver verdi og tilbehør som passer. Byggelab, Søren og Kontrolltårnet bygger på de samme dataene og prioriteres etter hva testene viser.', false],
        ['Enklere for mindre tekniske brukere', 'Merkene er skrevet om til vanlige ord: «Tolket fra teksten», «Vår vurdering» og «Åpen (alt vi vet)». Forsiden viser ikke lenger lister med spesifikasjonsnavn, og skjemaet for nye egenskaper sier hva som skjer videre.', false],
        ['Kvalitetssikring av produktdata', 'I dag: hver verdi har kilde, kjøpere skriver i den åpne versjonen og en ansatt fletter. Må avklares: hvem hos Sør-Tre som godkjenner, og hvor mye tid det tar for alle produktene.', true],
        ['Hva løsningen koster', 'Må avklares: drift, et skjermkort for Søren og tiden ansatte bruker på godkjenning. Vi har ingen tall fra Sør-Tre ennå.', true],
        ['Om den blir lønnsom', 'Må avklares med Sør-Tres egne tall: salg av tilbehør, returer for pakkekjøp og henvendelser til kundeservice før og etter.', true],
    ];

    /**
     * How the coding agent that builds Sørpedia is kept in check, numbered as in the flow diagram of section Tillit.
     * Each row: the mechanism, how the scope guard does it, 'ja' or 'delvis', the limit (empty when there is none) and an icon.
     * Checked against .claude/guard/guard.py and policy.json (installed root-owned in /etc/claude-code/guard) and its tests.
     * prov: actor=User; date=2026-12-09; from=chat request, each claim checked by Claude against .claude/guard/guard.py
     */
    public const TRUST = [
        ['Ny kontrakt for hver melding', 'Hver melding fra brukeren gir en ny oppgavekontrakt med egen ID, ingen godkjente stier og et nytt utgangspunkt i git.', 'ja', 'Unntak: meldingen sier guard-continue, da fortsetter kontrakten.', 'message-circle'],
        ['Gammel godkjenning gjelder ikke', 'Godkjenninger lagres bare i kontrakten for meldingen de ble gitt i, og den erstattes av neste melding. Et verktøykall fra en melding kontrakten ikke kjenner, stoppes før det kjører.', 'ja', '', 'key-round'],
        ['Dokumenter og sletting krever godkjenning', 'Kode kan skrives uten å spørre. Et dokument (.md, .txt, .docx, .pdf og lignende) utenfor godkjente stier, en fil som slettes eller tømmes, og en endring som fjerner 30 linjer eller mer, spør brukeren før det kjører. Skrivemålene i en Bash-kommando leses ut og sjekkes på samme måte, og etter hver runde sammenlignes git-statusen med utgangspunktet.', 'delvis', 'Kodefiler har ingen grense for sti. Linjer som slettes med sed i en kommando, telles ikke. En skriving vakten ikke kan lese ut av kommandoen, spør brukeren. Ingenting rulles tilbake av seg selv.', 'scan'],
        ['Verifisering må faktisk ha kjørt', 'Bare kommandoer på en fast liste teller (php tests/run.php, PHPStan, php -l, check_code.py og lignende), med bestått eller feilet fra selve kjøringen. Etter to feilede forsøk nektes flere.', 'ja', 'Listen sier hvilken kommando som kjørte, ikke at den tester det som ble endret.', 'clipboard-check'],
        ['Påståtte endringer avstemmes mot git', 'Linjen Changed i sluttrapporten sammenlignes med git begge veier: en fil som nevnes uten å være endret, og en endret fil som ikke nevnes, avvises.', 'ja', '', 'git-merge'],
        ['Det som ikke skjedde, lagres også', 'Kall vakten nektet og kall brukeren sa nei til, lagres som blokkert. Kommandoer som feilet, lagres med resultatet feilet. Alt skrives til provenance.jsonl for økten.', 'ja', '', 'ban'],
        ['Sluttrapporten sjekkes mot bevis', 'Når Claude vil avslutte, kreves fire linjer: Changed, Verification, Scope og Status. COMPLETE avvises uten en bestått verifisering etter siste endring, og når endringer eller blokkerte skrivinger ikke er nevnt.', 'ja', 'Svaret sendes tilbake en gang. Er det fortsatt feil, slippes det gjennom og merkes NOT verified i loggen.', 'badge-check'],
        ['Ingen utvidelser ingen ba om', 'Nye avhengigheter, endringer i databaseskjemaet, nye API-ruter, Docker- og CI-filer, underagenter, commit og push krever egen godkjenning fra brukeren.', 'delvis', 'Vakten kjenner igjen disse kategoriene, ikke en ny funksjon inne i en fil som allerede er godkjent. Det står bare som tekst i kontrakten.', 'blocks'],
    ];

    /** The hook events in the order they run for one task, as columns of the zero trust matrix. */
    public const STAGES = ['melding' => 'Melding', 'for' => 'Før kall', 'etter' => 'Etter kall', 'runde' => 'Etter runden', 'slutt' => 'Avslutning'];

    /**
     * Zero trust applied to the coding agent: the principle, how the guard applies it, 'ja' or 'delvis', the limit, and per
     * stage of STAGES whether the principle is enforced there ('ja') or only in part ('delvis').
     * prov: actor=User; date=2026-12-09; from=chat request, each claim checked by Claude against .claude/guard/guard.py
     */
    public const ZERO_TRUST = [
        ['Stol aldri, verifiser alltid', 'At Claude sier at noe er ferdig, godtas ikke. Rapporten sjekkes mot git og loggen over verifiseringer.', 'ja', '', ['etter' => 'ja', 'slutt' => 'ja']],
        ['Minst mulig tilgang', 'En oppgave starter uten godkjente stier for dokumenter, og sletting spør brukeren. Commit og push er nektet.', 'delvis', 'Kodefiler kan skrives uten godkjenning, og verktøyene er de samme for alle oppgaver; lesing og søk er alltid tillatt.', ['melding' => 'ja', 'for' => 'delvis']],
        ['Kontinuerlig kontroll', 'Før hvert verktøykall sjekkes vaktens egne filer mot en SHA-256-manifest, og kallet mot kontrakten. Etter hver runde sjekkes git.', 'ja', '', ['for' => 'ja', 'etter' => 'ja', 'runde' => 'ja']],
        ['Uttrykkelig godkjenning', 'Hver melding får en ny kontrakt. Mer tilgang gis bare når brukeren skriver guard-scope eller guard-allow.', 'ja', '', ['melding' => 'ja', 'for' => 'ja']],
        ['Sporbarhet', 'provenance.jsonl lagrer forespørsel, handlinger, blokkerte handlinger, svar, status og vaktens dom. Hvert verktøykall skrives også til en logg som bare kan legges til (chattr +a).', 'ja', '', ['for' => 'ja', 'etter' => 'ja', 'slutt' => 'ja']],
        ['Feil lukker', 'Krasjer vakten før et verktøykall, stoppes kallet. Mangler beviset, avvises COMPLETE.', 'delvis', 'Ved avslutning sendes svaret tilbake en gang; deretter merkes det som ikke verifisert i stedet for å stoppes.', ['for' => 'ja', 'runde' => 'ja', 'slutt' => 'delvis']],
    ];

    /** Likely questions and where the answer is in the hub. */
    public const QA = [
        ['Hvordan holdes dataene i takt?', 'Importen fra sor-tre.no kan kjøres på nytt uten duplikater, og WooCommerce-webhooks oppdaterer katalogen. Live-endringer går via events-tabellen og Server-Sent Events.', 'arkitektur'],
        ['Hvordan virker KI-en?', 'En lokal Qwen2.5 7B i Ollama leser spørsmålet inn i faste felt. Serveren finner varene og skriver et faktasvar med pris og lager fra databasen. Modellen forklarer det med egne ord, og hver setning sjekkes mot fakta før kunden ser den.', 'teknikk'],
        ['Hva skjer hvis KI-en går ned?', 'Søren svarer med produkter fra katalogsøket, og kunden kan alltid be om et menneske.', 'funksjoner'],
        ['Hvordan unngår dere tap av data?', 'Sikkerhetskopi hver natt, de 14 nyeste beholdes, og den nyeste vises i Innsikt og på admin-siden.', 'teknikk'],
        ['Hvordan er løsningen sikret?', 'Argon2id-passord, låsing ved gjetting, CSRF-vern, roller, revisjonslogg uten IP-adresser og vern mot instruksjonsangrep i chatten.', 'teknikk'],
        ['Hva er ferdig, og hva gjenstår?', 'Hver funksjon har status i oversikten; listen over hva som gjenstår før produksjon står under Veikart.', 'veikart'],
        ['Hvordan kan dette tjene penger?', 'Mer komplette produktsider gir tryggere kjøp, og kompatibilitetssjekk før betaling gir færre returer. Begge kan måles i tall Sør-Tre allerede har.', 'veikart'],
        ['Hvordan virker logistikken?', 'Transport leser sendinger fra databasen, med vær, vei og ferjer hentet etter plan og vist med kilde. Bilene og klokken er en simulering merket som demo; varene de henter trekkes fra og legges til lageret.', 'arkitektur'],
    ];
}
