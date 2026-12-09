# 048 Design pre-flight: plain language for customers

## Task and scope

Make the customer pages easier for people who are not technical, without removing any source or level. Changed: the visible labels for derived values and rule based fits, the label of the open version tab, the filter note for derived values, the footer and terms sentence that names those labels, and the list of specification names on the home task cards. Unchanged: layout, colours, type, banners (specs/021), the mascot, data, the stored source and level values, the staff Control Tower and the Demo Hub.

## Skills selected and read

impeccable (`.claude/skills/impeccable/SKILL.md`, the project rule says it runs first on UI work; its context loader confirmed an undocumented incumbent world, so this is an in-world refinement). impeccable `.claude/skills/impeccable/reference/clarify.md`, because the main barrier is internal words such as «Regel», «Utledet» and «Åpen (Sørpedia)». impeccable `.claude/skills/impeccable/reference/distill.md`, for removing the specification name list that repeats what the category page explains. Considered and rejected: layout, typeset, colorize, bolder and quieter (nothing visual is wrong), adapt (no responsive change), and the agency style skills such as high-end-visual-design and gpt-taste, which would bring a new design language.

## Conflicts and decisions

Distill says to remove what does not earn its place; CLAUDE.md rules 2 and 3 say every source and level stays visible. Project constraints win: no badge is removed, only renamed into plain words with the same colours and tooltips. Clarify says to keep one term per concept; the data model and docs use «verifisert» and «åpen». Decision: keep both words and add who the open version comes from, «Åpen (alt vi vet)», so docs and the visible label still match. Derived values must never read as confirmed (rule 2): the new label «Tolket fra teksten» says where the value was read, and the tooltip still says it is not checked.

## Direction

Same visual world, plainer words. Glossary: «Utledet» becomes «Tolket fra teksten»; «Regel» and «Regelutledet» become «Vår vurdering»; «Regelutledet kompatibel» becomes «Passer etter vår vurdering»; «Dokumentert kompatibel» becomes «Passer, dokumentert»; «Dokumentert ikke kompatibel» becomes «Passer ikke, dokumentert»; «Åpen (Sørpedia)» becomes «Åpen (alt vi vet)»; «Utledet fra produkttekst» becomes «Tolket fra produktteksten». English follows through `scripts/i18n_en.py`. Reuse the existing `.src`, `.lvl` and tab classes.

## Preserve

Badge colours and tooltips, the `?versjon=` links, keyboard focus, dark and light themes, English toggle, reduced motion, the Byggelab status keys and CSV, and the staff wording «Regelbasert» in the Control Tower.

## Review focus

That no derived or rule based value now reads as confirmed, that Norwegian and English labels match, that badges do not wrap or overflow at 390 px, and that the home cards still read well without the name list.
