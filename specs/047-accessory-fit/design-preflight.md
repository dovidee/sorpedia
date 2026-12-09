# Design pre-flight: accessory fit on the product page

## Task and scope

The product page gets one section, «Tilbehør», placed directly under the photo and buy area. It lists the accessories the catalogue knows about for the product in three fixed groups: «Passer», «Ukjent» and «Passer ikke». It replaces the «Passer ikke» box in the buy column and the «Passer sammen med» card grid further down. The buy column keeps a one line summary that links to the section. Nothing else on the page changes: gallery, price, stock, cart form, «Bruk og tilbehør», manuals, specifications, reviews and history stay as they are.

## Skills selected and read

impeccable (its SKILL.md and the product register reference): mandatory for UI work in this project; the product register fits a shop page where the customer is in a task. `docs/PRODUCT.md` loaded through its context loader. impeccable clarify (its clarify reference): the change is mostly about wording that separates «not checked» from «documented misfit». Considered and rejected: layout, polish and colorize (the page layout and colours are already fixed by the project), the bold or high end visual skills (they would bring a new design language to a restrained product page).

## Conflicts and decisions

impeccable warns against card grids, while the project shows related products as `templates/_card.php` cards. Decision (project design system over skill advice): accessories become compact rows with a small image, not cards, because three groups of cards would be a wall of identical cards and push the specifications far down; the row still carries name, price, stock and the add to cart form from the card. PRODUCT.md reserves red for the forward action and status; «Passer ikke» uses the existing status colour `--no`, never the brand red of the buttons. Unknown uses `--muted` with a dashed outline, the same visual code Byggelab uses for unknown links, so the two places read alike.

## Direction

Restrained, structure over decoration. One `section.block` with an h2, a one sentence key that explains the three states in plain words, then one list per group with a heading that carries an icon and a count: `check` for «Passer», `circle-help` for «Ukjent», `ban` for «Passer ikke». Rows reuse `.lvl` chips (Dokumentert, Regel), `.stock-line` dots, `.btn.small` and `.price`. Unknown rows offer «Spør Søren om denne passer» (the existing `data-open-soren` link) instead of a cart button; misfit rows have no cart button. A product with no known accessory still shows the section with one sentence that says unknown is not the same as «passer ikke».

## Preserve

The cart form and its `via` tracking (`passer_sammen`), compare checkboxes elsewhere, light and dark theme tokens, reduced motion (no new motion), keyboard focus on every link and button, the English toggle (every new string in `scripts/i18n_en.py`), no horizontal scroll at 390 px, and the rule that assumed («Kjøpt sammen») is never shown as fit.

## Review focus

Whether «Ukjent» and «Passer ikke» can be told apart at a glance without colour (icon, heading and wording), whether the section is found from the buy column on a phone, row density and alignment at 390 and 1440 px, contrast of the muted unknown rows in dark mode, and that the copy has no dashes and stays plain.
