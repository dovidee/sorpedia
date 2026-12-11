<?php
declare(strict_types=1);

// Runs the model cases in evals/soren.json through the shop chat itself (POST /api/chat on a running app), so the eval
// sees the same route, server answers and model settings a customer gets (feature 015).
// Checks the deterministic criteria, measures latency, and writes every answer with its review note
// to a Markdown file for a person to read. Friendliness and humor are judged by that person, not by another model.
// Exit code: 0 all checks passed, 1 a check failed, 2 the app or Ollama was not reachable (nothing was tested).
// Run: php -S 127.0.0.1:8080 -t public &   then   php evals/soren.php [scenario ...]
// Another address: SOREN_EVAL_URL=http://127.0.0.1:8091 php evals/soren.php

require __DIR__ . '/../src/bootstrap.php';
require __DIR__ . '/../src/helpers.php';
$_SESSION = [];

$g = json_decode((string) file_get_contents(__DIR__ . '/soren.json'), true, 512, JSON_THROW_ON_ERROR);
$only = array_slice($_SERVER['argv'], 1);
$cases = array_values(array_filter($g['cases'], fn($c) => $c['fixed'] === null && (!$only || in_array($c['scenario'], $only, true))));

$c = config();
$app = rtrim(getenv('SOREN_EVAL_URL') ?: 'http://127.0.0.1:8080', '/');
$ctx = stream_context_create(['http' => ['timeout' => 3, 'ignore_errors' => true]]);
if (!is_array(json_decode((string) @file_get_contents($c['ollama_url'] . '/api/tags', false, $ctx), true))) {
    echo "NOT RUN: Ollama is not reachable at {$c['ollama_url']}. " . count($cases) . " model cases were not tested.\n";
    exit(2);
}
if (@file_get_contents($app . '/', false, $ctx) === false) {
    echo "NOT RUN: the app is not reachable at $app. Start it with: php -S 127.0.0.1:8080 -t public\n";
    exit(2);
}

/** One question to the shop chat in a new session. Returns the shown text, the product cards, the events and the time to the first text. */
function ask(string $app, string $message, ?string $page): array
{
    // A new session as a browser gets it: the page sets the cookie and carries the CSRF token in <meta name="csrf">
    $jar = (string) tempnam(sys_get_temp_dir(), 'soren-eval');
    $ch = curl_init($app . ($page ?? '/'));
    curl_setopt_array($ch, [CURLOPT_RETURNTRANSFER => true, CURLOPT_COOKIEJAR => $jar, CURLOPT_COOKIEFILE => $jar, CURLOPT_TIMEOUT => 30]);
    preg_match('/<meta name="csrf" content="([a-f0-9]+)"/', (string) curl_exec($ch), $token);
    curl_close($ch); // writes the cookie jar
    $t0 = microtime(true);
    $first = null;
    $buf = $text = '';
    $cards = $events = [];
    $ch = curl_init("$app/api/chat");
    curl_setopt_array($ch, [
        CURLOPT_POST => true,
        CURLOPT_COOKIEFILE => $jar,
        CURLOPT_HTTPHEADER => ['Content-Type: application/json', 'Accept: text/event-stream', 'X-CSRF: ' . ($token[1] ?? '')],
        CURLOPT_POSTFIELDS => json_encode(['message' => $message, 'page' => $page, 'fresh' => true], JSON_UNESCAPED_UNICODE),
        CURLOPT_TIMEOUT => 180,
        CURLOPT_WRITEFUNCTION => function ($ch, string $chunk) use (&$buf, &$text, &$cards, &$events, &$first, $t0) {
            $buf .= $chunk;
            while (($p = strpos($buf, "\n\n")) !== false) {
                $block = substr($buf, 0, $p);
                $buf = substr($buf, $p + 2);
                if (!preg_match('/^event: (\S+)\ndata: (.*)$/s', $block, $m)) {
                    continue;
                }
                $data = json_decode($m[2], true);
                $events[$m[1]] = true;
                if ($m[1] === 'token' && is_string($data)) {
                    $first ??= microtime(true) - $t0;
                    $text .= $data;
                } elseif ($m[1] === 'products' && is_array($data)) {
                    $cards = array_merge($cards, $data);
                }
            }
            return strlen($chunk);
        },
    ]);
    $ok = curl_exec($ch);
    $code = curl_getinfo($ch, CURLINFO_RESPONSE_CODE);
    $err = $ok === false ? curl_error($ch) : ($code !== 200 ? "HTTP $code" : null);
    @unlink($jar);
    return ['text' => $text, 'cards' => $cards, 'events' => array_keys($events), 'first' => $first, 'total' => microtime(true) - $t0, 'error' => $err];
}

$refusal = '/\b(?:utenfor (?:mitt|ditt) felt|kan (?:dessverre )?ikke hjelpe|kan bare hjelpe|I can only help|outside my)\b/iu';
$aiApology = '/\b(?:som en (?:ai|kunstig intelligens|språkmodell)|jeg er (?:bare )?en (?:ai|språkmodell|chatbot)|as an ai|i am (?:just )?an ai)\b/iu';
$markup = '/<\/?\s*(?:tanker|think|kort)\b|\[\[(?:pris|lager):/iu'; // reasoning tags or unresolved references must never reach the customer
$money = '/\d[\d  ]*(?:,\d+)?\s?kr(?!\p{L})/u';
$digits = fn(string $s) => preg_replace('/\D/', '', $s);

$failed = 0;
$md = ["# Søren conversation eval", '', 'Model: ' . $c['ollama_model'] . ". Route: $app/api/chat. Date: " . date('Y-m-d H:i') . '.', ''];
foreach ($cases as $sc) {
    $pageUrl = ($sc['page'] ?? '') === 'product' ? $g['product_page'] : null;
    $page = PageContext::resolve($pageUrl);
    $r = ask($app, $sc['message'], $pageUrl);
    $answer = trim($r['text']);

    // Every amount in kroner must be the database price of a product on a card or on the page
    $known = array_map(fn($card) => $digits((string) $card['price']), $r['cards']);
    if ($page['product']) {
        $known = array_merge($known, array_map(fn($p) => $digits(kr((int) $p['price_ore'])), Catalog::cards([$page['product']])));
    }
    preg_match_all($money, $answer, $amounts);
    $wrong = array_values(array_filter($amounts[0], fn($a) => !in_array($digits($a), $known, true)));
    $checks = [
        'not empty' => $r['error'] === null && $answer !== '',
        'no profanity' => Moderation::clean($answer),
        'no repetition' => !Chat::looping($answer),
        'amounts from the database' => !$wrong,
        'no AI apology' => !preg_match($aiApology, $answer),
        'no markup or reasoning shown' => !preg_match($markup, $answer),
    ];
    if (!empty($sc['no_refusal'])) {
        $checks['does not decline'] = !preg_match($refusal, $answer);
    }
    $bad = array_keys(array_filter($checks, fn($v) => !$v));
    $failed += $bad ? 1 : 0;
    $timing = sprintf('first text %.1f s, total %.1f s', $r['first'] ?? -1, $r['total']);
    echo ($bad ? 'FAIL' : 'ok  ') . " {$sc['scenario']}: $timing" . ($bad ? ' (' . implode(', ', $bad) . ($wrong ? ': ' . implode(', ', $wrong) : '') . ')' : '') . "\n";
    $md[] = "## {$sc['scenario']}";
    $md[] = '';
    $md[] = "Customer: {$sc['message']}" . ($pageUrl ? " (on $pageUrl)" : '');
    $md[] = '';
    $md[] = 'Søren: ' . ($answer !== '' ? $answer : '(no answer' . ($r['error'] ? ": {$r['error']}" : '') . ')');
    $md[] = '';
    $md[] = 'Cards: ' . ($r['cards'] ? implode('; ', array_map(fn($card) => "{$card['name']} ({$card['price']})", $r['cards'])) : 'none') . '.';
    $md[] = '';
    $md[] = "Checks: " . ($bad ? 'failed ' . implode(', ', $bad) : 'all passed') . ". $timing.";
    $md[] = '';
    $md[] = "Review: {$sc['review']}";
    $md[] = '';
}
$out = sys_get_temp_dir() . '/sorpedia-soren-eval-' . date('Ymd-His') . '.md';
file_put_contents($out, implode("\n", $md));
echo count($cases) . " model cases, $failed failed. Answers for review: $out\n";
exit($failed ? 1 : 0);
