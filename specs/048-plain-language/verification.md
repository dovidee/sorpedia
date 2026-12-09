# 048 Verification

## What was tested

Rendered in the app (PHP built-in server, headless Chromium): the front page at 1366 px, the H7R Core product page at 390 px, and the Demo Hub roadmap in light and dark view at 1366 and 390 px. The task cards on the front page read without the list of specification names, and the badges on the product page do not wrap or overflow at 390 px.

Fetched in Norwegian and English (cookie `lang=en`), logged in as the verified buyer: `/`, `/tema/lys`, the H7R Core page in both versions, `/byggelab/lys`, `/vilkar` and a product with type rules (barkespade). None shows «Utledet», «Regelutledet», «Regel», «Åpen (Sørpedia)», «ingen migrering» or their English forms as text; the remaining matches are the CSS class `lvl-regelutledet` and the JSON key `verDerived`.

Gates: `.claude/hooks/check_code.py` and `.claude/hooks/check_docs.py` 0 findings, `php tests/run.php` 239 tests and 0 failed, `php evals/run.php` 131 cases and 0 failed, PHPStan level 3 no errors.

## Rejected

The first glossary said «Fra teksten» for derived values and «Ut fra målene» for rule based fits. A design review rejected both: «Sør-Tre» values also come from the product text, so «Fra teksten» did not tell a stated value from an interpreted one, and most rules read the product type, not measurements, so «Ut fra målene» claimed more than the data. The final words are «Tolket fra teksten» and «Vår vurdering», and the «Bruk og tilbehør» badge says «Ut fra produkttypen». «Åpen (fra kjøpere)» was replaced by «Åpen (alt vi vet)», because the open version shows every value, not only those from buyers.

Regenerating `src/I18nEn.php` from `scripts/i18n_en.py` was not done: the generated file at the last commit held 180 more translation lines than a fresh run of the script gives, and a run would drop them. Both files were edited with the same pairs.

## Known weaknesses

Not tested with customers. Keyboard focus and reduced motion were not checked again, since no control or animation changed. The Byggelab result panel was checked in the source and the page payload, not after adding products in the browser.
