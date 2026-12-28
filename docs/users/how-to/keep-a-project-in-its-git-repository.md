---
title: Keep the canvases in a Git repository
type: how-to
description: Keep the canvases and notes of all projects, or of one, in a Git repository that follows Odoo and Obsidian in both directions.
lang: en
persona: administrator
app: Project
models:
  - usl.knowledge.repository
actions:
  - usl_knowledge.action_repositories
source:
  - custom-addons/usl_knowledge
  - services/usl-knowledge-live
  - knowledge/obsidian
generated: false
---

# Keep the canvases in a Git repository

A repository holds the canvases, their images and the notes: those of all projects,
with a folder for each one, or those of one project. Odoo and the repository follow
each other in both directions, every minute. A canvas made in Git shows in Odoo
within ten minutes. You need the right to change the settings of Odoo.

Whoever can open the repository can read everything in it, whatever their rights in
Odoo. Give a project its own repository when other people work on it. A repository
for all projects cannot be used together with another one.

## Add a repository

1. Create the repository on GitHub or GitLab. It can be empty.
2. In Odoo, open **Knowledge > Configuration > Git repositories** and click
   **New**.
3. Leave **All projects**, or pick one. Paste the address of the repository, and
   save.
4. Copy the **Key** that appears. Click **Keys of this repository**, add the key
   there, and tick the right to write.
5. Back in Odoo, click **Synchronise**. The yellow message goes away.

The canvases of Odoo go to the repository, except the ones you deleted before. Those
already in the repository appear in the project. In a repository for all projects,
that is the project that has the same name as their folder. A canvas in another
folder stays in Git and does not show in Odoo, until a project has this name. When
two projects have it, create a canvas in the right one first.

## Open it in your Obsidian vault

Copy the **Command** shown on the same page and run it at the top of your vault. It
adds the repository as a submodule. You can put it anywhere in the vault. Keep the
name of the folder of one project, and the names of the folders in a repository for
all projects.

If GitSync also brings this vault to a phone, do not use a submodule: GitSync erases
what you wrote there and did not send yet. Clone the repository in a folder of the
vault, list this folder in the `.gitignore` of the vault, and add the clone to GitSync
as a repository of its own.

With the USL Canvas plugin linked to Odoo, the canvases of this folder open live.
Other files, such as notes, travel with Git: pull and push them as usual, or let an
Obsidian Git plugin do it.

## What happens when both sides change

- **A canvas** merges card by card. People who have it open see the change without
  doing anything.
- **A canvas deleted in Git** comes back: Odoo still has it. Delete it from Odoo, and
  it leaves Git and the vaults too. The versions that Git already had stay there.
- **A canvas renamed in Git** is there twice, under both names. Delete the old one
  from Odoo.
- **A canvas that nobody can open any more**, often after a merge made by hand, takes
  the version of Odoo again. The commit says so, and Git keeps the other version.
- **A note** merges word by word, also while people write in it. When nobody changed it
  in Odoo, it is what Git says.
- **A note deleted in Git** leaves Odoo too, unless somebody changed it in Odoo in the
  meantime.
- **A note renamed in Git** takes its new name in Odoo when nearly all its text is the same.
- **A password to take out of the history of Git**: delete it from Odoo first. What a
  canvas still says comes back, and so does a note changed in Odoo.

## When something is to settle

The list shows what blocks each repository. Work in Odoo goes on in the meantime,
and leaves as soon as the repository answers.

| Message | What to do |
| --- | --- |
| Key to add | Add the key on the Git server, then click **Synchronise** |
| Read only | Tick the right to write for this key |
| Address not found | Check the address of the repository |
| Branch not found | Check the name of the branch |
| File left out | Nobody can open this canvas as Git holds it, or the name of the file is too long. Repair or rename the file and push it again. The rest is up to date |
| Git does not answer | Nothing: Odoo tries again by itself |
| Too large | Take the large files out of the repository, for example videos, then click **Synchronise** |
| Git server changed | Ask whoever runs the Git server why it shows another identity, then remove the repository in Odoo and add it again |

You can change the address of a repository. The canvases go to the
new one, with the notes written or changed in Odoo. The other notes leave
Odoo, and stay in the previous repository with the history. To keep them in Odoo, copy
them to the new one first. On GitHub a key opens
one repository: remove it from the previous one before you add it to the new one.

To go from one repository for each project to one for all, remove the first ones in
Odoo, then add the new one. The canvases and all the notes go to it, with
the images they show: whoever can open the new repository reads them. Copy the other
files yourself, and take the old submodules out of your vault. The earlier versions of the canvases and notes stay in
the previous repositories.
