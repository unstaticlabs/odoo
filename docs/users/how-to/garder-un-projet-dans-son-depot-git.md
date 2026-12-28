---
title: Garder les canvas dans un dépôt Git
type: how-to
description: Garder les canvas et les notes de tous les projets, ou d’un seul, dans un dépôt Git qui suit Odoo et Obsidian dans les deux sens.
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

# Garder les canvas dans un dépôt Git

Un dépôt contient les canvas, leurs images et les notes : ceux de tous les projets,
avec un dossier pour chacun, ou ceux d’un seul projet. Odoo et le dépôt se suivent
dans les deux sens, chaque minute. Un canvas créé dans Git apparaît dans Odoo en dix
minutes au plus. Il faut le droit de modifier les paramètres d’Odoo.

Qui peut ouvrir le dépôt peut tout y lire, quels que soient ses droits dans Odoo.
Donnez à un projet son propre dépôt quand d’autres personnes y travaillent. Un dépôt
pour tous les projets ne peut pas être utilisé avec un autre dépôt.

## Ajouter un dépôt

1. Créez le dépôt sur GitHub ou GitLab. Il peut être vide.
2. Dans Odoo, ouvrez **Connaissances > Configuration > Dépôts Git** et cliquez sur
   **Nouveau**.
3. Laissez **Tous les projets**, ou choisissez-en un. Collez l’adresse du dépôt et
   enregistrez.
4. Copiez la **Clé** qui apparaît. Cliquez sur **Clés de ce dépôt**, ajoutez-y la
   clé et cochez le droit d’écrire.
5. Dans Odoo, cliquez sur **Synchroniser**. Le message jaune disparaît.

Les canvas d’Odoo partent dans le dépôt, sauf ceux que vous avez supprimés avant.
Ceux déjà dans le dépôt apparaissent dans le projet. Dans un dépôt pour tous les
projets, c’est le projet qui porte le nom de leur dossier. Un canvas d’un autre
dossier reste dans Git et n’apparaît pas dans Odoo, tant qu’aucun projet n’a ce nom.
Quand deux projets le portent, créez d’abord un canvas dans le bon.

## L’ouvrir dans votre coffre Obsidian

Copiez la **Commande** affichée sur la même page et lancez-la à la racine de votre
coffre. Elle ajoute le dépôt comme sous-module. Vous pouvez le placer où vous voulez
dans le coffre. Gardez le nom du dossier d’un projet, et ceux des dossiers dans un
dépôt pour tous les projets.

Si GitSync apporte aussi ce coffre sur un téléphone, n’utilisez pas de sous-module :
GitSync y efface ce que vous avez écrit et pas encore envoyé. Clonez le dépôt dans un
dossier du coffre, notez ce dossier dans le `.gitignore` du coffre, et ajoutez le
clone à GitSync comme un dépôt à part.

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
- **Une note** fusionne mot par mot, même pendant que des personnes y écrivent. Si
  personne ne l’a changée dans Odoo, elle est celle de Git.
- **Une note supprimée dans Git** quitte aussi Odoo, sauf si quelqu’un l’a changée dans
  Odoo entre-temps.
- **Une note renommée dans Git** prend son nouveau nom dans Odoo quand presque tout son
  texte est le même.
- **Un mot de passe à retirer de l’historique de Git** : supprimez-le d’abord dans
  Odoo. Ce qu’un canvas dit encore revient, comme une note changée dans Odoo.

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

Vous pouvez changer l’adresse d’un dépôt. Les canvas partent vers la
nouvelle, avec les notes écrites ou changées dans Odoo. Les autres notes quittent
Odoo, et restent dans le précédent dépôt avec l’historique. Pour les garder dans Odoo,
copiez-les d’abord dans le nouveau. Sur GitHub, une
clé n’ouvre qu’un dépôt : retirez-la du précédent avant de l’ajouter au nouveau.

Pour passer d’un dépôt par projet à un seul pour tous, retirez les premiers dans
Odoo, puis ajoutez le nouveau. Les canvas et toutes les notes y partent, avec les images
qu’ils montrent : qui peut ouvrir le nouveau dépôt les lit. Copiez les autres fichiers
vous-même, et retirez les anciens sous-modules de votre coffre. Les versions précédentes des canvas et
des notes restent dans les anciens dépôts.
