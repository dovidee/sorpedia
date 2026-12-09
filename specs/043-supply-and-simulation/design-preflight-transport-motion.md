# Design pre-flight: smooth vehicles on the Transport map (feature 043)

## 1. Task and scope

Changes: how the demo vehicles move and look on the Transport map. Motion is the first priority. Vehicles move every animation frame from the simulation's own plan (the same pure function as `DemoSim::at`), so nothing waits for the next one second tick and nothing jumps. Road legs follow the drawn road network (`norway.json` roads) instead of a straight line between towns. The fleet shrinks to one vehicle per store, and every second vehicle (V-01, V-03 and so on) starts on a trip. Vehicles never draw over each other: vehicles closer than a marker's width on screen become one group marker with a count, which splits again when they drive apart. Zoomed in past a set scale, each vehicle is a small 3D model (Three.js, already in `public/assets/vendor`) driving along the road; zoomed out it stays the flat icon. The white plate that grew over the map while zooming is removed at its cause: markers are rescaled on every zoom step, not only after the wheel rests. The extra shipment markers that duplicated demo vehicles, the ferry wake and wait ring when not selected, and labels on vehicles that are not selected are dropped while the clock plays.

Does not change: the simulation clock, the plan, ETA, delays, notifications, ordering, the vehicle panel, the map projection, the land, roads, weather and ferry layers, the routes, permissions or the copy.

## 2. Skills selected and read

impeccable (`.claude/skills/impeccable/SKILL.md`, `.claude/skills/impeccable/reference/animate.md`, `.claude/skills/impeccable/reference/operate.md`, `.claude/skills/impeccable/reference/craft-floor.md` before the edits): mandatory on UI work in this project. The Control Tower is an Operate surface, and an in-world change keeps its existing look. animate is part of it and covers the motion choices. Rejected: emil-design-eng, transitions-dev and transitions-polish (they tune CSS transitions on interface elements, while this task replaces a CSS transition with per-frame motion along a path); overdrive (spectacle, banned on an Operate surface); every style skill (each brings its own visual language).

## 3. Conflicts and decisions

The user asks for 3D cars. The Operate register says structure over decoration. Rule 1 (explicit user requirement) decides: 3D models, but only from a zoom where a vehicle is large enough to read, and drawn in the tower's own tokens (panel colour body, accent for the selected vehicle, red for delayed) instead of photographic textures. The existing code glides markers with a 1 s CSS transition between server ticks. animate.md asks for the smallest motion that shows the state. Rule 1 (smooth first) and rule 4 decide: per-frame position from the plan, no CSS transition on vehicles, no easing (a vehicle drives at the plan's speed). Grouping versus fanning out: the current code fans close vehicles round a circle, which makes them jump sideways when they pass. The user's rule wins: a group marker with a count, and the group's members in its tooltip and accessible name.

## 4. Direction

Restrained product UI on the `tower.css` tokens (`--panel`, `--plate`, `--birch`, `--accent`, `--red`, `--ink`, `--map-halo`). One WebGL canvas over the SVG map, the same size and the same view box, drawn only while the map is visible, zoomed in and something moves. Vehicles keep their keyboard focus, `role="button"` and accessible names as SVG nodes underneath, so selecting with mouse and keyboard works the same at every zoom.

## 5. Preserve

Keyboard access and focus on every vehicle, the selected vehicle drawn on top, `prefers-reduced-motion` (vehicles then move once per tick without in-between frames), light and dark themes, English through the language toggle, DEMO markers, the presenter owns the camera unless Følg kjøretøy is on, pick mode for a demo trip, batch ordering marks, the no-WebGL fallback (flat icons at every zoom).

## 6. Review focus

Smoothness at every speed (x60 to x1800) while panning and zooming; that no vehicle overlaps another and a group splits cleanly; that 3D vehicles sit on the road and turn with it; contrast of group counts and labels in both themes; keyboard selection at both zoom levels; reduced motion.
