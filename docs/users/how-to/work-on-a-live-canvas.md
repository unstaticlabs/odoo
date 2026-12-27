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

Open **Knowledge**, or a project and its **Notes and canvases** tab. Click a canvas to
open it, or **New canvas** to start one. An empty canvas offers starting points: the stages or
the milestones of the project, a brainstorm, an impact and effort matrix, a
retrospective.
The same canvas opens from Obsidian once your vault is
linked to Odoo.

To see and change all the canvases of a project side by side, open its
[plan](work-on-the-plan-of-a-project.md).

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
| Comment | C | On a card, it follows the card |

You can also paste text, a link, the address of an Odoo record, or a link to a
[note](write-notes-together.md) such as `[[Meeting]]`. A link shows a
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
A bar shows next to them: color, shape, alignment, arrow style, emojis, duplicate,
delete, and in **⋯** pictures, order and lock.

- Cards line up with their neighbours as you drag them. Hold **Ctrl** to place
  them freely, or **Alt** to leave a copy behind.
- Select a zone and click **Tidy up**: its cards go in rows, clear of each other. If
  they need more room, the zone gets longer and pushes down what lies below it.
- A locked card does not move until you unlock it.
- **Ctrl+Z** undoes your own changes, never those of others.
- **⋯** makes a sharp PNG of the selection, for a message or a slide: **Copy as PNG**
  or **Download as PNG**. **Ctrl+Shift+C** copies it at once.

Press **?** for every shortcut.

## Link the canvas to the work

- **Turn into a task** makes a task of the project from each selected note.
- Select one or several tasks to change who does them, their deadline and their
  priority from the bar.
- Select a zone and link it to a stage or a milestone. A task dropped in it takes this
  stage or this milestone, and a task that gets another one in Odoo moves to its zone.
- Zones of stages may cross zones of milestones: a task dropped where two of them cross
  takes both.
- A task shows where it appears: the **Notes and canvases** button on its form opens the
  canvas at its place.

## Talk and decide

A comment opens a discussion of Odoo next to the canvas. Type **@** to tell somebody:
the notification brings them to the same place. **Resolve** takes the comment off
the canvas; the button at the top right lists them all, resolved ones included. On a
task, **Comment** opens the discussion of this task, as an internal note.

To vote, everybody selects a card and gives it an emoji. The card shows how many
people chose each one; point at it to read their names.

## Present

When the canvas has zones, the screen button at the bottom left shows them one after
the other on the whole screen, from left to right, then the row below. Press the
arrows to move on and **Esc** to stop. People who follow you see the same thing.

## Find your way

**Ctrl+F** finds a card by its words; with nothing typed, it lists the zones.
Click the initial of somebody to follow what they look at.

## Go back to an earlier version

The clock at the top right lists the earlier versions, with their time and who made
them. Click one to see it: nobody else notices, and nothing changes. **Restore this
version** makes the canvas say it again for everybody; **Ctrl+Z** takes that back.

To bring back a single card, open the version that has it, copy the card, close the
version and paste.

## Without a connection

Keep working. Your changes stay on this device, even if you close the page, and
are sent when Odoo answers again. If you closed the page, open any page of Odoo in
the same browser to send them. The status at the top left says when everything is
saved.

If somebody changed the same thing on a task before your change could be sent, what
they chose stays. A message gives the name of the task and what you had chosen.
