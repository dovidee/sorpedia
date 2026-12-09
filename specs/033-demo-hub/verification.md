# 033 Verification

Run in the app as admin on the development server with Playwright (Chromium).

At 1440×900 `/presentasjon` returned 200 with no console errors. The overview showed 496 products, 465 categories, 1 749 verified values, 3 067 relations, 7 builders, 94 routes, 18 features with a verification and 161 unit tests. Key 2 scrolled to the inventory and the navigation marked Funksjoner as current; the inventory listed 48 features (21 Verifisert, 22 Implementert, 5 Demodata) and the Demodata chip left 5 visible. Key 3 showed the diagram; clicking the line from Verifisert kjøper to Kontrolltårnet highlighted both boxes and filled the side panel with «Kjøperbidrag» and the mechanism. At 390×844 the navigation folded into a top bar with a sideways list of sections and the page had no horizontal scroll. Without a session the route answered 303 to `/logg-inn?back=/presentasjon`.

Every file named in the inventory was checked to exist, and every table it names was queried. The journey's Byggelab step was checked against the stored check (analytics_events 255: lys builder, products 291385, 291482, 291483, 291485, verdict mangler, four unknown links, the charging cable message). The Søren response time in the roadmap comes from specs/015 verification.

Rejected in testing: the first diagram was too small to read on a projector and lines crossed boxes; it was laid out again with larger boxes and the buyer below Kontrolltårnet. The criteria heading repeated the three column titles and the longest title overflowed its column; the heading was reworded and the column titles made smaller.

## Known weaknesses

The test gate figures (tests, evals, PHPStan level) are a constant with a date, not run on the request. Statuses are set by hand in `Presentation::features()`; a new verification does not update them. The diagram positions are fixed for these twelve parts. The page was not tested on a real projector.

## Section 6 Søren (added 2026-11-22)

A section showing Søren's product retrieval before and after feature 034, read from `specs/034-product-retrieval/after.json` (both implementations in one run of `evals/retrieval.php`), with the held-out questions counted from the cases, and a short list of what the server enforces in the answer (features 035 and 036). The sections and keys are now 1 to 8. Checked in headless Chromium at 1366 px in light and dark and at 390 px: the table fits, the comparison bars are hidden on phones, and a missing file shows how to make it instead of figures.

## Section 7 Tillit (added 2026-12-09)

A section on how the coding agent is kept in check by the scope guard (`.claude/guard/guard.py`). An inline SVG flow shows the hook events for one task (prompt, before a tool call, the call, after it, after a batch, the stop) with the refusals, the task state and `provenance.jsonl`; number badges tie each box to the eight mechanisms in `Presentation::TRUST`. A table places the six zero trust principles in `Presentation::ZERO_TRUST` on the hook stages, with a filled dot where a principle is enforced and a ring where it holds only in part, plus text for screen readers. Spørsmål is now section 8 and the keys are 1 to 8.

Every claim was checked against `.claude/guard/guard.py` and `.claude/guard/policy.json` before it was written, and the guard's own tests ran (`python3 -I -m unittest discover -s .claude/guard/tests`, 45 tests, OK). Two mechanisms and two principles are marked Delvis with the limit shown: the guard recognises categories of expansion but not a new feature inside an approved file; tools are not narrowed per task; the stop gate sends a report back once and then marks it not verified.

Checked in headless Chromium against a copy of the app with the same database, at 1366 px in light and dark and at 390 px. Rejected in testing: labels that overflowed their boxes (shortened), number badges in reverse order, refusal icons drawn filled, a label on top of a dashed line, and an unreadable diagram on phones (it now scrolls sideways in its own focusable region at the width it is readable).

An independent design review then found 14 points, all fixed and checked again at the same widths: the dashed contract lines and their legend use the muted text colour at 2.5 px (they were below 3:1 against the background); notes, badges and subtitles in the diagram are larger for a projector; refusal arrows are dotted as well as red, the arrow to Stoppet has the label "utenfor", and the write to the log is a data line instead of a step; "Delvis" uses the amber partial colour (ring and outlined chip) so red keeps meaning Gjenstår; each mechanism names its boxes in the diagram and the diagram description names the numbers per box; the matrix key sits above the table, the principle column stays in view while the matrix scrolls on phones and the scroll region takes keyboard focus; screen reader text in the matrix is ja, delvis or nei.

Known weaknesses: the claims are text in `src/Presentation.php` and do not follow changes to the guard by themselves. The diagram positions are fixed. Not tested with a screen reader or on a projector.
