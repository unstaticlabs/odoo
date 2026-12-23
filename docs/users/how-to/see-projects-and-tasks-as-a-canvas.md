---
title: See projects and tasks as a canvas
type: how-to
description: Zoom from all your projects into one project, its stages or milestones and its task cards, and move a task from a column to another.
lang: en
persona: everyone
app: Project
models:
  - project.project
  - project.task
source:
  - custom-addons/usl_knowledge
  - knowledge/editor
generated: false
---

# See projects and tasks as a canvas

**Canvas** is a view beside Kanban and List. It draws what the search bar finds:
filters and favourites work as in the other views. Nothing on it is saved: it is
always what Odoo holds.

## Open it

Open the list of projects, the tasks of a project, **My Tasks** or **All Tasks**,
then pick **Canvas** in the view switcher. On a phone, the switcher is one button
beside the search.

## Look closer

Click a project, or one of its columns, to zoom into it. The wheel moves the
canvas, and a pinch or **Ctrl** with the wheel zooms, **⌘** on a Mac. From far
away you read project names, then columns and their counts, then task cards. A
sub-task counts with its parent, as in the tasks of the project; the project
cards of Kanban count it too.

The path at the top left says where you are. Click a name in it, or press
**Esc**, to go back up. **Fit**, at the bottom, shows everything at once.

On all projects, choose **Stages** or **Milestones** for the columns. The address
of the page keeps them, with the project you opened: copy it to share that place.
On tasks, the columns follow the first **Group By** of the search bar.

## Work on a task

- Click a card to select it, and double click it to open the task.
- Drag a card to another column of its group to change its stage, milestone,
  assignee or project, as the columns say. If Odoo refuses, the card goes back
  and Odoo says why. Columns of dates, tags or companies take no
  card.
- Without a network, the card stays where you put it. It moves in Odoo once the
  network is back, even if you left the canvas or closed Odoo: open any page of
  Odoo in the same browser. If somebody else moved the task meanwhile, it stays
  where they put it. A message gives its name and the column you had chosen.
- On a phone, tap a card before you drag it.

## Make a board from it

On the tasks of one project, **Create a canvas** makes a
[shared canvas](work-on-a-live-canvas.md) with a zone for each column and the
tasks in it. The button is there when the columns are stages, milestones,
priorities or dates. The shared canvases of a project are also cards on this view: click
one to open it.

**⋯**, at the top right, copies or downloads what you see as a PNG.
