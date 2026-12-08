# Athena design requirements

Junction Zero uses the existing Athena-OS design.
The shared junction defaults to an isometric view.
These decisions apply to every implementation phase.

## Existing design

The [Athena design contract](../../design/DESIGN.md) is the reference.
Use [app_base.html](../../../web/projects/templates/projects/app_base.html) for the page layout.
Keep the existing sidebar, headers, cards, buttons, tables, and dialogs.
Use [tokens.css](../../../web/projects/static/projects/tokens.css) and [app.css](../../../web/projects/static/projects/app.css) for fonts, spacing, colors, surfaces, and focus indicators.
Keep feature styles local to Junction Zero.

Keep the Athena name, mark, and locally served fonts.
Use one primary action in each context.
Keep the dark navigation rail in both themes.
Add a navigation entry when the new page is available.
Keep unrelated navigation and processes unchanged.

## Junction workspace

The proposed desktop page has three areas:

- A header with recording, time, and source-status controls.
- The isometric junction in the main panel.
- An incident panel with evidence and response controls.

A selected vehicle or incident provides access to its source footage.
On narrow screens, place the panels in a vertical sequence.
Keep the primary review action accessible.

Use Athena's existing terms and control styles.
Show source states with clear words: example data, recorded observation, unknown, stale, or unavailable.
Keep technical diagnostics separate from ordinary operator decisions.

## Isometric view

1. Use orthographic projection for the initial view.
2. Set the azimuth to 45 degrees.
3. Set the elevation to approximately 35.264 degrees.
4. Use the same orientation for **Reset view**.
5. Place the prepared road layout on a common ground plane.
6. Provide keyboard-accessible zoom and reset controls.
7. Add pan controls where useful.
8. Preserve the aspect ratio when the panel size changes.
9. Keep essential controls visible on narrow screens.
10. Read scene colors from Athena's semantic tokens.
11. Update the scene colors when the theme changes.
12. Use labels, shapes, outlines, or line patterns with color.
13. Use different styles for observed positions and estimated paths.

Free rotation is optional.
It must not change the reset orientation.
Display projection does not calibrate a camera or measure vehicle dimensions.
A generic vehicle marker has example dimensions unless measurements are available.

## Interface checks

Check these conditions in each phase:

- Light and dark themes.
- Desktop and narrow screens.
- Keyboard access and visible focus.
- Readable labels and accessible text alternatives.
- Empty, loading, populated, error, unknown, and stale states where applicable.

A text list must support incident selection and review without 3D interaction.
If WebGL fails, keep the text and evidence panels usable.
Provide an explanation for the unavailable 3D view.
Respect reduced-motion settings.
Identify example data and recorded playback correctly.
Do not describe them as a live camera feed.
