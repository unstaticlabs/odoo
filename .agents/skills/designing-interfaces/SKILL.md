---
name: designing-interfaces
description: "Holds the owner's numbered rules for any interface: the text on a screen, how little to show, layout, behavior, consistency, and how a redesign is chosen, with the limits the owner set on them. Use when designing, building or restyling a screen, page, component, form, dialog, chart or user-facing string, in any product, or when writing a task contract for such work. Read the repository's own design rules with it. Do not use for a change no person can see, for prose outside a product, or for walking a shipped journey to audit it, which reviewing-ui-ux owns."
metadata:
  usl-owner: unstatic-labs
  usl-version: "0.1.0"
  usl-status: experimental
  usl-risk: low
---

# Designing Interfaces

Show less, say less, and make what stays exact. Cite a rule by its number.

## Which rule wins

1. What the owner says in the chat.
2. The product's own written design decisions: its `DESIGN.md`, design rules, brand and design system. They are the exceptions to this page, and only for what they settle.
3. This page.
4. Framework defaults and general design skills. A skill that asks for bold or decorative work does not override this page.

Odoo's own screens keep their controls and patterns, such as the dialogs a relational field stacks. These rules cover everything our add-ons put on a screen.

## Text

- **T1.** Delete all text the person can act without. Do not over-explain, sublabels above all.
- **T2.** Use words customers understand, and one term per concept on every surface. No codebase detail or technical jargon.
- **T3.** Put a helpful but secondary explanation in a tooltip, not on the page as a sublabel or a paragraph.
- **T4.** Show each fact once per page.
- **T5.** An input has one label. Add a line under it only to show an error.
- **T6.** Write plain, literal copy. No slogans, cute headings or "X, not Y" phrasing.
- **T7.** A button names the exact action: "Create invoice", not "Submit".
- **T8.** No eyebrow labels, zero-padded numbering ("01", "02") or all caps.
- **T9.** Never join words with a separator character (`word · word`, `a | b`). Use a layout that fits the content.

## Less interface

- **U1.** Be as minimal as reasonably possible. A page should not feel busy, or overwhelm the person with text or controls.
- **U2.** Delete low-value data, such as unnecessary counts or timestamps, KPI tiles and share bars, unless the person can act on it.
- **U3.** Use the fewest borders possible, and never nest them.
- **U4.** Never use a colored left border as an accent.
- **U5.** A badge marks an exception the person must notice, never the default case or plain metadata.
- **U6.** Use color only for meaning.
- **U7.** No glows, gradients, pulsing dots or decorative icons.
- **U8.** Never use `IconSparkles`, or the same icon from another library. Pick an icon that matches the meaning.
- **U9.** Hide a section that does not apply. Show an empty state with its action only when the person can add the missing data.

## Layout

- **L1.** Related items sit close together. Larger gaps separate groups and give the page its breaks.
- **L2.** Put each control next to the thing it changes.
- **L3.** Keep the main content above the fold on a 14-inch laptop, and check narrow widths.
- **L4.** Give each view one dominant element.
- **L5.** Use the shared page container. Inside it, use the available width before wrapping or truncating, and add no extra maximum width to text.
- **L6.** Align items exactly, and give sibling controls the same size.
- **L7.** Nothing shifts. Reserve space for loading, hover and selected states, and never change the font weight on selection.

## Behavior

- **B1.** Make the full row clickable, with a cue visible before hover.
- **B2.** Show a summary first, and cap a long list with "Show more".
- **B3.** Use one skeleton that matches the final layout. Never chain skeletons or flash an empty state while loading.
- **B4.** Use one filled primary button per view.
- **B5.** Never nest modals. Find or propose another mechanism.
- **B6.** Keep tabs and filters in the URL, so a view can be shared and survives a refresh.

## Consistency

- **C1.** Reuse the existing component, and apply each change to all sibling pages.
- **C2.** Keep pages simple but not bland, with one strong visual anchor.
- **C3.** Show a logo instead of a word whenever possible for a brand, a dependency or an integration.
- **C4.** Use monospace only for literal machine text (code, commands, IDs) and in existing button and badge themes. Menu and dropdown options use the body font.
- **C5.** Draw charts with straight lines and square marks. Always show isolated points.

## Process

- **P1.** For a large redesign, draw about three structurally different options in the design tool (Paper, Figma, Subframe), then wait for a choice before coding.
- **P2.** Study Mobbin or an alternative for inspiration and established practice.
- **P3.** Critique your own screen, then delete more, before showing it.
- **P4.** When you remove interface, clean up the obsolete plumbing and dead code it leaves, wherever necessary.

## Limits

- **Meaning a person needs before acting** stays visible: who will see something, what it costs, what cannot be undone, what failed. T1 and T3 never hide it.
- **Accessibility.** A tooltip opens by touch and keyboard. A logo or an icon alone has an accessible name. Color never carries a meaning alone.
- **Privacy.** B6 does not cover a sensitive value: intimate or health data, a search for a named person or a token never goes in a URL.

## Workflow

1. Read the repository's design rules, then open the screen and its siblings as they are.
2. Build with the existing components.
3. Look at the rendered screen, at laptop and phone widths, and go through T, U, L, B and C. Then apply P3.
4. Fix each break. Report one you keep, with its rule number and the reason.

## Output contract

A screen that follows the rules, checked on its rendering. The report names the sibling pages changed, the interface removed, and each rule knowingly not followed.
