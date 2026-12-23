---
title: Garder un projet dans son dépôt Git
type: how-to
description: Donner aux canvas et aux notes d’un projet leur propre dépôt Git, tenu à jour dans les deux sens avec Odoo et Obsidian.
lang: fr
translation_of: how-to/keep-a-project-in-its-git-repository.md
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

# Garder un projet dans son dépôt Git

Un dépôt contient le dossier d’un projet : ses canvas, leurs images et ses notes.
Odoo et le dépôt se suivent dans les deux sens, chaque minute. Un canvas créé dans
Git apparaît dans Odoo en dix minutes au plus. Il faut le droit de modifier les
paramètres d’Odoo.

## Ajouter un dépôt

1. Créez le dépôt sur GitHub ou GitLab. Il peut être vide.
2. Dans Odoo, ouvrez **Connaissances > Configuration > Dépôts Git** et cliquez sur
   **Nouveau**.
3. Choisissez le projet, collez l’adresse du dépôt et enregistrez.
4. Copiez la **Clé** qui apparaît. Cliquez sur **Clés de ce dépôt**, ajoutez-y la
   clé et cochez le droit d’écrire.
5. Dans Odoo, cliquez sur **Synchroniser**. Le message jaune disparaît.

Les canvas déjà dans le dépôt apparaissent dans le projet. Ceux du projet partent
dans le dépôt, sauf ceux que vous avez supprimés avant.

## L’ouvrir dans votre coffre Obsidian

Copiez la **Commande** affichée sur la même page et lancez-la à la racine de votre
coffre. Elle ajoute le dépôt comme sous-module. Vous pouvez le placer où vous voulez
dans le coffre : gardez le nom de son dossier.

Avec le plugin USL Canvas lié à Odoo, les canvas de ce dossier s’ouvrent en direct.
Les autres fichiers, comme les notes, voyagent avec Git : récupérez-les et
envoyez-les comme d’habitude, ou laissez un plugin Git d’Obsidian le faire.

## Quand les deux côtés changent

- **Un canvas** fusionne carte par carte. Ceux qui l’ont ouvert voient le changement
  sans rien faire.
- **Un canvas supprimé dans Git** revient : Odoo l’a encore. Supprimez-le depuis
  Odoo, et il quitte aussi Git et les coffres. Les versions que Git avait déjà y
  restent.
- **Un canvas renommé dans Git** s’y trouve deux fois, sous les deux noms. Supprimez
  l’ancien depuis Odoo.
- **Un canvas que personne ne peut plus ouvrir**, souvent après une fusion faite à la
  main, reprend la version d’Odoo. Le commit le dit, et Git garde l’autre version.
- **Une note** est toujours celle de Git.
- **Un mot de passe à retirer de l’historique de Git** : supprimez-le d’abord dans
  Odoo. Ce qu’un canvas dit encore revient.

## Quand il y a quelque chose à régler

La liste montre ce qui bloque chaque dépôt. Le travail continue dans Odoo pendant ce
temps, et part dès que le dépôt répond.

| Message | Que faire |
| --- | --- |
| Clé à ajouter | Ajoutez la clé sur le serveur Git, puis cliquez sur **Synchroniser** |
| Lecture seule | Cochez le droit d’écrire pour cette clé |
| Adresse introuvable | Vérifiez l’adresse du dépôt |
| Branche introuvable | Vérifiez le nom de la branche |
| Fichier mis de côté | Personne ne peut ouvrir ce canvas tel que Git le contient, ou le nom du fichier est trop long. Réparez ou renommez le fichier et renvoyez-le. Le reste est à jour |
| Git ne répond pas | Rien : Odoo réessaie tout seul |
| Trop volumineux | Retirez du dépôt les gros fichiers, par exemple les vidéos, puis cliquez sur **Synchroniser** |
| Serveur Git changé | Demandez à la personne qui gère le serveur Git pourquoi il montre une autre identité, puis retirez le dépôt dans Odoo et ajoutez-le à nouveau |

Vous pouvez changer l’adresse d’un dépôt. Les canvas du projet partent vers la
nouvelle ; les notes et l’historique de la précédente n’y vont pas. Sur GitHub, une
clé n’ouvre qu’un dépôt : retirez-la du précédent avant de l’ajouter au nouveau.
