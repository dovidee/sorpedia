# 047 Verification

## Tested

1. `Byggelab::accessories` against the database for Ledlenser H7R Core, H5R Core, HF8R Core, the H/HF and P Core cable and Dykkerlykt Lux LED 3W (no relation). H7R Core: the 21700 battery documented, the 21700×2 battery by rule, the H/HF and P Core cable and the MH charging box unknown, the H7R2 battery pack and the MH cable as «passer ikke» (acceptance 1). H5R Core: the H/HF and P Core cable documented, the MH cable as «passer ikke» (acceptance 2). Dykkerlykt: no rows, the page shows the unknown sentence (acceptance 3).
2. The product page through `php -S` and headless Chromium at 1440 and 390 px, light and dark: three groups with icon and heading, no horizontal scroll, rows stack under the image on the phone (acceptance 4 and 5).
3. English through the `lang` cookie: headings, notes, the summary line and the reasons are translated.
4. `php tests/run.php`, PHPStan level 3, `.claude/hooks/check_code.py` and `.claude/hooks/check_docs.py`.

5. Independent design review after the first build. Applied: the card's preorder and regular price branches in the rows, a status chip on every row so a row reads without its heading or colour, accessible names that start with the visible label, the whole summary line as one link, misfit price and stock muted, a «Ingen bilde» fallback, plainer empty state copy. Not applied: renaming «Bruk og tilbehør», which is outside this feature.

## Rejected

1. Every battery and charger in Lys og lykter as an unknown candidate: for H7R Core that listed eight GP alkaline cells as unknown, which is noise. Candidates are limited to the same brand.
2. Cards (`templates/_card.php`) for the accessories: three groups of cards push the specifications far down. Compact rows keep name, price, stock and the cart action.

## Known weaknesses

1. Unknown candidates exist only for light sources in Lys og lykter. Other categories show what the relations hold, and the unknown sentence when there is none.
2. The Byggelab light rule matches by cell type only, so the 21700×2 pack for H15R and H19R Core shows as rule fit for H7R Core. That is the engine's rule, shared with Byggelab, and is labelled «Regel» with its reason.
3. `src/I18nEn.php` has entries that are not in `scripts/i18n_en.py`, so regenerating it drops them. The new strings were added to both files.
