---
title: Work together on a canvas
type: how-to
description: Lay out notes, arrows, images and Odoo tasks on a canvas that everybody on the project sees live, in Odoo and in Obsidian.
lang: en
persona: everyone
app: Project
models:
  - usl.knowledge.canvas
  - project.project
source:
  - custom-addons/usl_knowledge
  - knowledge/editor
generated: false
---

# Work together on a canvas

A canvas is a board without edges for one project. Everybody who can open the
project sees it live. Tasks on it are the real ones: what you change on one side
shows on the other.

## Open a canvas

Open **Knowledge**, or a project and its **Canvas** tab. Click a canvas to open it,
or **New** to start one. The same canvas opens from Obsidian once your vault is
linked to Odoo.

## Put something on it

Pick a tool at the bottom, or press its key, then click or drag on the canvas.

| Tool | Key | |
| --- | --- | --- |
| Sticky note | S | A double click on an empty place does the same |
| Text | T | Without a card around it |
| Card, ellipse, diamond | R, O, D | For a diagram |
| Arrow | L | From a card to another one, or anywhere |
| Pen | P | Stays picked until you press Esc |
| Zone | Z | Holds cards: moving the zone moves them |
| Task | K | Finds a task of the project, or creates it |
| Image | I | Or drop files, or paste them |

You can also paste text, a link, or the address of an Odoo record. A link shows a
preview; a record shows its card.

To go faster:

- Click a dot on the side of a selected card for a second card tied to the first
  one. Drag the dot for an arrow.
- Press **Ctrl+Enter** in a note to write the next one beside it (**⌘Enter** on
  a Mac).
- A text can have **bold** (**Ctrl+B**), *italic* (**Ctrl+I**), lists and
  `- [ ]` boxes to tick.

## Change what is there

Select cards by dragging around them, or with **Shift** held while you click.
A bar shows next to them: color, shape, alignment, arrow style, lock, copy as
PNG, duplicate, delete.

- Cards line up with their neighbours as you drag them. Hold **Ctrl** to place
  them freely, or **Alt** to leave a copy behind.
- A locked card does not move until you unlock it.
- **Ctrl+Z** undoes your own changes, never those of others.
- **Ctrl+Shift+C** copies the selection as a sharp PNG, for a message or a slide.

Press **?** for every shortcut.

## Link the canvas to the work

- **Turn into a task** makes a task of the project from each selected note.
- Select a zone and link it to a stage. A task dropped in it moves to this stage,
  and a task whose stage changes in Odoo moves to its zone.
- A task shows where it appears: the **Canvas** button on its form opens the
  canvas at its place.

## Find your way

**Ctrl+F** finds a card by its words; with nothing typed, it lists the zones.
Click the initial of somebody to follow what they look at.

## Without a connection

Keep working. Your changes stay on this device, even if you close the page, and
are sent when Odoo answers again. The status at the top left says when everything
is saved.
