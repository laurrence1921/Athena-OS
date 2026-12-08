# Athena design requirements for Junction Zero

**User decision:** Junction Zero follows Athena-OS's existing visual design. The shared junction defaults to an isometric view. These requirements apply to every implementation phase.

## Reuse the existing interface

The [Athena design contract](../../design/DESIGN.md) is the baseline. Extend [app_base.html](../../../web/projects/templates/projects/app_base.html), the existing sidebar, and existing page/header/card/button/table/dialog conventions. Use [tokens.css](../../../web/projects/static/projects/tokens.css) and [app.css](../../../web/projects/static/projects/app.css) for typography, spacing, colour, surfaces, focus and responsive layout. Keep feature-specific styles local.

Retain Athena branding, self-hosted fonts, one primary action per context, and the dark navigation rail in both themes. Add a feature-local navigation entry when its route exists. Do not reorganize unrelated workflows to accommodate the new view.

## Junction workspace

The proposed desktop layout contains a junction header with recording/time/status controls, an isometric scene as the main panel, and an incident/evidence panel. The source footage remains accessible from a selected vehicle or incident. On narrow screens, stack the panels and keep the primary review action reachable.

Use Athena's established wording and component roles. Name source state plainly: illustrative example, recorded observation, unknown, stale, or unavailable. Keep implementation details in diagnostics rather than ordinary operator decisions.

## Isometric projection

- Use orthographic projection with a 45-degree azimuth and approximately 35.264-degree elevation as the initial and reset view.
- Place the prepared road layout on a common ground plane. Projection is a display choice; it does not perform camera calibration or infer physical vehicle dimensions.
- Provide zoom, pan where useful, and Reset view with keyboard-accessible controls. Free orbit is optional and must not change the reset default.
- Fit the scene to the available panel while preserving aspect ratio. Do not stretch or crop essential controls at small widths.
- Resolve scene colours from semantic tokens and update the renderer when the theme changes. Use shape, labels, outlines or line patterns as well as colour.
- Keep observed positions visually distinct from projected paths. A generic vehicle marker represents a tracked object; its dimensions are illustrative unless measured.

## UI validation in every phase

Check light and dark themes; desktop and narrow layouts; visible focus and keyboard access; empty, loading, populated, error, unknown and stale states as applicable. Preserve readable labels and accessible alternatives for information inside the canvas. A text list must support incident selection and review without requiring 3D interaction.

Handle WebGL failure with an explanation and usable text/evidence panels. Respect reduced-motion preferences. Never label illustrative or recorded playback as a live camera feed.
