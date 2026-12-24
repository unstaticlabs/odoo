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

## Open the projects

Open each project and add the person to its followers. Remove them from the followers
to close it. Do this before you assign them a task: the message about a task goes to
them even when they cannot open its project.

## What they can do

| In their projects | Elsewhere |
| --- | --- |
| Create and change tasks, stages, milestones, updates, notes and canvases | No orders, products, invoices, bank, expenses, documents or signatures |
| Send messages and files, plan activities, assign a colleague | Chat with a colleague, but no company channel |
| See the clients who follow the project or a task | No other contact |

They also see the name and the email address of every colleague. They cannot create a
project or change its settings, and have no Agent or API key.

Do not give them the Git repository that holds the notes and canvases of all projects:
whoever opens it reads everything in it.
