---
title: Write notes together
type: how-to
description: Find, read and write the Markdown notes of your projects, several people at once, in Odoo and in Obsidian.
lang: en
persona: everyone
app: Project
models:
  - usl.knowledge.canvas
  - project.project
source:
  - custom-addons/usl_knowledge
  - knowledge/editor
  - knowledge/obsidian
generated: false
---

# Write notes together

A note belongs to a project: everybody who can open the project can read it. It is
an ordinary Markdown file that Obsidian opens too. What you write on one side shows on
the other.

## Find a note

Open **Knowledge**, or a project and its **Notes and canvases** tab. The buttons at the
top right change the view:

- **Kanban** shows each note as a card, with its first lines.
- **Folders** shows the folders on the left and the note beside them.
- **Side by side** keeps every note you open, one next to the other.
- **List** sorts and groups notes by project or by date.

An open note has the same buttons. A click on **Folders** or **Side by side** keeps it open.

The search looks in titles and in text. In a title, it forgives one typing mistake per
word of five letters or more: "vison" finds "Vision". It then adds the notes near your words by their subject. The percentage says how close each result is.
The search of **Home** finds notes too.

## Keep many notes open

In **Side by side**, each note is a column:

- A note you choose in the list opens after the others.
- A link opens its note to the right of the one you are reading, and closes the ones that
  were there. The Back button of the browser opens them again.
- Scroll sideways to go from one to the other. With a mouse, hold **Shift** and turn the wheel.
- A note that leaves the screen keeps its name on the edge. Click the name to go back to it.
  With very many notes, only the nearest ones keep their name: scroll to see the others.
- **Alt+N** goes to the next note, **Alt+P** to the previous one. On a Mac, use **Ctrl**.

On a phone, one note fills the screen: swipe to see the next one. A search shows what it found
in place of the notes, and the Back button at the top returns to them.

The notes stay open when you go to another view and come back. When you reload the page, they
stay open in **Folders** and in **Side by side**.

## Write

Click **New note**, give it a name and write. There is nothing to save. The initials at the
top right show who else has the note open, and you see where they write.

| To | Do this |
| --- | --- |
| Add a heading, a list, a table, a callout, an image or an Odoo record | Type **/** |
| Link to a note or a canvas | Type **[[** and a few letters |
| Make text bold, italic, highlighted or a link | Select it, then use the bar above it |
| Move, copy or change a paragraph | Drag the handle on its left, or click it |
| Add an image | Paste it, or drop the file |

Markdown works as you type it: `#` and a space makes a heading, `- [ ]` makes a box to
tick. Only what you change is written in the file.

A click on a link opens the note. If it does not exist yet, Odoo offers to create it.
**Mentioned in** lists the notes and canvases that link to this one.

## Show an Odoo record

Paste the address of any Odoo record, or type **/** and choose **Odoo record**. Alone on its
line it is a card; in a sentence it is a name with its stage. Both show the record as it is
now. On the card of a task you can change who does it, its deadline and its priority.

The colour of a stage goes from violet to green as the task gets closer to the end of its
board. **Later** and the folded columns after it are grey. The icon in front of the stage is
the status of the task: in progress, changes requested, approved, waiting, done or cancelled.

Somebody who cannot open the record sees only its type and number. The task lists the notes
that show it: click **Notes and canvases** on its form.

## Rename, move, delete

- **Rename:** change the title. The links to this note follow, in every note and canvas
  whose readers can open it. Elsewhere, they keep its former name.
- **Move:** open **⋯**, then **Move**, and choose a folder or type a new one.
- **Delete:** open **⋯**, then **Delete**. Only a project manager can. If somebody
  was still writing in the note, it comes back with their text.

## Go back to an earlier version

Open **⋯**, then **Earlier versions**. Click one to read it: nothing changes for the
others. **Restore this version** puts its text back for everybody.

## Without a connection

Keep writing. Your text stays on this device, even if you close the page or the browser,
and goes to Odoo when it answers again. If you closed the page, open any page of Odoo in the
same browser to send it. The bottom of the page says when something is not sent yet.

If somebody wrote in the same paragraph meanwhile, both texts are kept.

## In Obsidian

The files of a shared folder open in Obsidian like any other. Once the **USL Canvas** plugin is
linked to Odoo, links to Odoo records show the same cards there. Without the plugin they stay
ordinary links.
