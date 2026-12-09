# 048 Plain language for customers

## Goal

Customers who are not technical understand the store without learning internal words. Every source and level stays visible (CLAUDE.md rules 2 and 3); only the words change.

## Scope

Customer pages only. The staff Control Tower and the Demo Hub keep their words.

| Before | After | Where |
|---|---|---|
| Utledet (source badge) | Tolket fra teksten | `src/helpers.php` SOURCE_LABEL, footer in `templates/layout.php`, terms in `templates/legal.php` |
| Regel (fit level badge) | Vår vurdering | `src/helpers.php` LEVEL_LABEL |
| Regelutledet, Regelutledet kompatibel | Vår vurdering, Passer etter vår vurdering | `templates/byggelab.php` |
| Dokumentert kompatibel, Dokumentert ikke kompatibel | Passer, dokumentert; Passer ikke, dokumentert | `templates/byggelab.php` |
| Åpen (Sørpedia) | Åpen (alt vi vet) | `templates/product.php`, `templates/order.php` |
| Utledet fra produkttekst | Tolket fra produktteksten | `templates/theme.php` |
| Utledet eller kjøper, regelutledet, Regel over lagrede spesifikasjoner (Byggelab check and data basis) | Tolket eller fra kjøper, etter vår vurdering, Vår vurdering ut fra produkttype og verdier | `templates/byggelab.php`, `src/Byggelab.php` |
| Utledet on «Bruk og tilbehør», whose rule reads the product type | Ut fra produkttypen | `templates/product.php` |
| Blir en ny rad, ingen migrering | Kommer i den verifiserte versjonen når en ansatt har godkjent den | `templates/product.php` |
| Specification names under each task on the home page | Removed; the category page explains how to choose | `templates/home.php` |

The stored values (`utledet`, `regelutledet`, `verifisert`, `apen`) and the badge colours and tooltips do not change. English follows in `src/I18nEn.php` and `scripts/i18n_en.py`.

## Acceptance criteria

No customer page shows «Utledet», «Regel», «Regelutledet» or «Åpen (Sørpedia)». A derived or rule based value still has its own badge and a tooltip that says it is not checked by Sør-Tre. Norwegian and English say the same. No horizontal scroll at 390 px.
