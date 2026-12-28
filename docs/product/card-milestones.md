# Deliver a card as a milestone of another project

A card can plan an outcome on a planning board and be delivered on another
project as one of its milestones.

- **Create.** On the card, open the **Milestone** tab and choose **Create
  milestone**. Pick the project; the milestone takes the card's name and
  deadline. Nothing is created otherwise.
- **Link.** Or pick a milestone that already exists. A milestone delivers one
  card at most.
- **Work.** The tab lists the milestone's tasks. Add a task, attach tasks of the
  milestone's project, or detach one. Attaching a task moves it from its former
  milestone; the selection list shows that milestone first.
- **Unlink.** **Unlink milestone** keeps the milestone and its tasks.
- **Return.** The milestone form names the card it delivers. In milestone
  lists, turn on the **Delivers** column.

The tab appears on cards of projects that do not use milestones, and on cards
that already have one. It follows the **Milestones** feature setting.

The name and deadline are copied once and do not stay in step. Copying a card or
a project does not copy the link. Deleting the milestone clears it; deleting the
card keeps the milestone.

The link is a field of the card (`usl_milestone_id`), and every change in the tab
runs with the person's own rights. Someone who cannot read the other project
opens the card without the tab. Someone who can only read it cannot change its
tasks. Portal users read neither side.
