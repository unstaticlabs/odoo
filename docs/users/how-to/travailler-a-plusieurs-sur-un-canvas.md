---
title: Travailler à plusieurs sur un canvas
type: how-to
description: Disposez notes, flèches, images et tâches Odoo sur un canvas que toute l'équipe du projet voit en direct, dans Odoo et dans Obsidian.
lang: fr
persona: everyone
app: Project
models:
  - usl.knowledge.canvas
  - project.project
translation_of: how-to/work-on-a-live-canvas.md
source:
  - custom-addons/usl_knowledge
  - knowledge/editor
generated: false
---

# Travailler à plusieurs sur un canvas

Un canvas est un tableau sans bords, propre à un projet. Toutes les personnes qui
peuvent ouvrir le projet le voient en direct. Les tâches qui s'y trouvent sont les
vraies : ce que vous changez d'un côté se voit de l'autre.

## Ouvrir un canvas

Ouvrez **Connaissances**, ou un projet puis son onglet **Notes et canvas**. Cliquez
sur un canvas pour l'ouvrir, ou sur **Nouveau canvas** pour en commencer un. Un canvas vide propose des
points de départ : les étapes ou les jalons du projet, un remue-méninges, une matrice
impact et effort, une rétrospective. Le même canvas s'ouvre depuis Obsidian une fois votre
coffre relié à Odoo.

Pour voir et modifier tous les canvas d'un projet côte à côte, ouvrez son
[plan](travailler-sur-le-plan-d-un-projet.md).

## Y poser quelque chose

Choisissez un outil en bas, ou tapez sa lettre, puis cliquez ou tirez sur le
canvas.

| Outil | Touche | |
| --- | --- | --- |
| Post-it | S | Un double clic à un endroit vide fait la même chose |
| Texte | T | Sans carte autour |
| Carte, ellipse, losange | R, O, D | Pour un schéma |
| Flèche | L | D'une carte à une autre, ou n'importe où |
| Crayon | P | Reste choisi jusqu'à la touche Échap |
| Zone | Z | Contient des cartes : elles se déplacent avec elle |
| Tâche | K | Trouve une tâche du projet, ou la crée |
| Image | I | Vous pouvez aussi déposer ou coller des fichiers |
| Commentaire | C | Sur une carte, il la suit |

Vous pouvez aussi coller un texte, un lien, l'adresse d'une fiche Odoo, ou un lien vers une
[note](ecrire-des-notes-a-plusieurs.md) comme `[[Réunion]]`. Un lien
montre un aperçu ; une fiche montre sa carte.

Pour aller plus vite :

- Cliquez sur un point au bord d'une carte sélectionnée pour créer une autre carte
  reliée à la première. Tirez ce point pour faire une flèche.
- Dans une note, **Ctrl+Entrée** écrit la suivante juste à côté (**⌘Entrée** sur
  Mac).
- Un texte accepte le **gras** (**Ctrl+B**), l'*italique* (**Ctrl+I**), les listes
  et les cases à cocher `- [ ]`.

## Changer ce qui s'y trouve

Sélectionnez des cartes en tirant un cadre autour, ou en cliquant avec **Maj**
enfoncée. Une barre apparaît à côté : couleur, forme, alignement, style de flèche,
émojis, duplication, suppression et, dans **⋯**, image, ordre et verrou.

- Les cartes s'alignent sur leurs voisines quand vous les déplacez. Gardez **Ctrl**
  enfoncée pour les poser librement, ou **Alt** pour laisser l'original en place.
- Sélectionnez une zone et cliquez sur **Ranger** : ses cartes se mettent en lignes sans
  se couvrir. S'il leur faut plus de place, la zone s'allonge et pousse vers le bas ce
  qui se trouve dessous.
- Une carte verrouillée ne bouge plus tant que vous ne la déverrouillez pas.
- **Ctrl+Z** annule vos propres changements, jamais ceux des autres.
- **⋯** fait de la sélection un PNG net, pour un message ou une diapositive : **Copier en
  PNG** ou **Télécharger en PNG**. **Ctrl+Maj+C** la copie tout de suite.

Tapez **?** pour voir tous les raccourcis.

## Relier le canvas au travail

- **Transformer en tâche** crée une tâche du projet à partir de chaque note
  sélectionnée.
- Sélectionnez une ou plusieurs tâches pour changer leurs responsables, leur échéance
  et leur priorité depuis la barre.
- Sélectionnez une zone et reliez-la à une étape ou à un jalon. Une tâche posée dedans
  prend cette étape ou ce jalon, et une tâche qui en change dans Odoo rejoint sa zone.
- Des zones d'étapes peuvent croiser des zones de jalons : une tâche posée là où deux
  zones se croisent prend les deux.
- Une tâche dit où elle figure : le bouton **Notes et canvas** de sa fiche ouvre le canvas
  au bon endroit.

## Discuter et décider

Un commentaire ouvre une discussion d'Odoo à côté du canvas. Tapez **@** pour
prévenir quelqu'un : la notification l'amène au même endroit. **Résoudre** retire le
commentaire du canvas ; le bouton en haut à droite les liste tous, résolus compris.
Sur une tâche, **Commentaire** ouvre la discussion de cette tâche, en note interne.

Pour voter, chacun sélectionne une carte et lui donne un émoji. La carte montre
combien de personnes ont choisi chacun ; survolez-le pour lire leurs noms.

## Présenter

Quand le canvas a des zones, le bouton en forme d'écran, en bas à gauche, les montre
l'une après l'autre en plein écran, de gauche à droite puis rangée par rangée. Les
flèches du clavier font avancer et **Échap** arrête. Les personnes qui vous suivent
voient la même chose.

## S'y retrouver

**Ctrl+F** trouve une carte par ses mots ; sans rien taper, il liste les zones.
Cliquez sur l'initiale d'une personne pour suivre ce qu'elle regarde.

## Revenir à une version précédente

L'horloge en haut à droite liste les versions précédentes, avec leur heure et leurs
auteurs. Cliquez sur l'une d'elles pour la voir : personne d'autre ne le remarque et
rien ne change. **Restaurer cette version** la remet sur le canvas pour tout le
monde ; **Ctrl+Z** annule la restauration.

Pour ne reprendre qu'une carte, ouvrez la version où elle se trouve, copiez la carte,
fermez la version, puis collez.

## Sans connexion

Continuez à travailler. Vos changements restent sur cet appareil, même si vous
fermez la page, et partent quand Odoo répond de nouveau. Si vous avez fermé la page,
ouvrez n'importe quelle page d'Odoo dans le même navigateur pour les envoyer. L'état
en haut à gauche indique quand tout est enregistré.

Si quelqu'un a changé la même chose sur une tâche avant que votre changement ait pu
partir, son choix reste. Un message donne le nom de la tâche et ce que vous aviez choisi.
