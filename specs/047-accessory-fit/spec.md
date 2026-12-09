# 047 Accessory fit on the product page

A customer looking at a lamp should find the right spare battery and charger without leaving the product page, and should be able to tell «nobody has checked this» apart from «this does not fit». Design pre-flight: `specs/047-accessory-fit/design-preflight.md`.

## Scope

1. One section «Tilbehør» (`#tilbehor`) directly after the photo and buy area, before «Bruk og tilbehør». It replaces the «Passer ikke» box in the buy column and the «Passer sammen med» grid.
2. Three groups in fixed order, each with an icon, a heading and a count: «Passer», «Ukjent», «Passer ikke». A short key above the groups says what each means.
3. Each row: small image, name (link), level chip for fitting rows (Dokumentert or Regel), the reason, price, stock in the chosen store, and an action. Fitting rows have «Legg i kurv» (tracked as `passer_sammen`). Unknown rows ask Søren whether the accessory fits. Misfit rows have no cart action.
4. The buy column shows one line with the counts that links to the section.
5. A product with no known accessory shows the section with one sentence: no link is known, which means unknown, not «passer ikke».

## Status engine

The statuses come from `Byggelab::report`, the same engine as Byggelab (`specs/023-byggelab`), so the product page and Byggelab never disagree. `Byggelab::accessories($id, $theme, $brand)` builds the candidate list and returns the rows grouped by status.

| Group | From |
|---|---|
| Passer | `relations` passer_sammen at level dokumentert or regelutledet, or a Byggelab category rule over stored values |
| Ukjent | a candidate with no relation and no rule that decides the pair, or a relation that is only assumed |
| Passer ikke | `relations` passer_ikke at level dokumentert |

Candidates: the products `Catalog::relations` already picks for the product (fitting and misfit), and for a light source in Lys og lykter the batteries and chargers of the same brand. Bought together (`kjopt_sammen`, assumed) is never a candidate. At most four unknown rows are shown.

## Rules

1. Name, price and stock come from the database; nothing is filled in.
2. Unknown is never shown as fitting and never as «passer ikke».
3. No new tables or columns.

## Acceptance

1. Ledlenser H7R Core shows the 21700 battery as documented, the H/HF and P Core cable as unknown, and the H7R2 battery pack and the MH cable as «passer ikke».
2. Ledlenser H5R Core shows the H/HF and P Core cable as documented and the MH cable as «passer ikke».
3. A product without any relation shows the section with the unknown sentence.
4. The three groups can be told apart without colour (icon and heading text).
5. No horizontal scroll at 390, 820 and 1440 px, in light and dark mode, Norwegian and English.
