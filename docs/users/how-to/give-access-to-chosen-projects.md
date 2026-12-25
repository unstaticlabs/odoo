---
title: Give an employee access to chosen projects only
type: how-to
description: Give a colleague an employee account that opens the projects you choose and nothing else of the company.
lang: en
persona: administrator
app: Access & identity
models:
  - res.users
  - project.project
actions:
  - base.action_res_users
source:
  - custom-addons/usl_access_control
generated: false
---

# Give an employee access to chosen projects only

The **Project Contributor** role is for a colleague who works on some projects and
needs nothing else of the company. They open the projects they are invited to, with
their tasks, notes and canvases. The role wins over the other groups of the user.

## Create the account

1. Open **Settings > Users & Companies > Users** and click **New**.
2. Enter the name and the email address, and keep only the companies of these projects.
3. In **Access Rights**, choose **Project Contributor** as **Distribution Role**.
4. In **Pocket ID**, choose **Active Pocket ID-managed user**, turn on **Pocket ID login
   enabled**, and add an identity: the provider, its issuer, and in **Subject** the user
   ID of the person in Pocket ID. Without it they cannot [sign in](sign-in-with-pocket-id.md).

In Pocket ID, give them only the group that opens Odoo.

## Open the projects

Open each project and add the person to its followers before you assign them a task or
mention them there: Odoo tells them nothing about a project they cannot open. Remove
them from the followers to close it.

When the person leaves the company, remove them from the followers before you archive
their account. Otherwise they keep receiving the emails.

## What they can do

| In their projects | Elsewhere |
| --- | --- |
| Create and change tasks, milestones, updates, notes and canvases | No orders, products, invoices, bank, expenses, documents or signatures |
| Send messages and files, plan activities, assign a colleague | Chat with a colleague, but no company channel |
| See the customers and followers of the project and its tasks | No other contact |

They also see the name, the email address and the phone number of every colleague, and
the name of every project tag. The address, the VAT number and the notes of a contact stay
hidden from them. They cannot create a project or change its settings or its stages. They
have no Agent or API key, and cannot link Obsidian.

Do not give them the Git repository that holds the notes and canvases of all projects:
whoever opens it reads everything in it.

When a colleague links something to one of their tasks, Odoo writes its name in the
messages of the task. They can read it there, even if they cannot open it.

If a project is sold by milestones, a salesperson must link each milestone this person
creates to the order.
