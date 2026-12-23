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

Ouvrez **Connaissances**, ou un projet puis son onglet **Canvas**. Cliquez sur un canvas
pour l'ouvrir, ou sur **Nouveau** pour en commencer un. Le même canvas s'ouvre
depuis Obsidian une fois votre coffre relié à Odoo.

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

Vous pouvez aussi coller un texte, un lien ou l'adresse d'une fiche Odoo. Un lien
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
verrou, copie en PNG, duplication, suppression.

- Les cartes s'alignent sur leurs voisines quand vous les déplacez. Gardez **Ctrl**
  enfoncée pour les poser librement, ou **Alt** pour laisser l'original en place.
- Une carte verrouillée ne bouge plus tant que vous ne la déverrouillez pas.
- **Ctrl+Z** annule vos propres changements, jamais ceux des autres.
- **Ctrl+Maj+C** copie la sélection en PNG net, pour un message ou une diapositive.

Tapez **?** pour voir tous les raccourcis.

## Relier le canvas au travail

- **Transformer en tâche** crée une tâche du projet à partir de chaque note
  sélectionnée.
- Sélectionnez une zone et reliez-la à une étape. Une tâche posée dedans passe à
  cette étape, et une tâche dont l'étape change dans Odoo rejoint sa zone.
- Une tâche dit où elle figure : le bouton **Canvas** de sa fiche ouvre le canvas
  au bon endroit.

## S'y retrouver

**Ctrl+F** trouve une carte par ses mots ; sans rien taper, il liste les zones.
Cliquez sur l'initiale d'une personne pour suivre ce qu'elle regarde.

## Sans connexion

Continuez à travailler. Vos changements restent sur cet appareil, même si vous
fermez la page, et partent quand Odoo répond de nouveau. L'état en haut à gauche
indique quand tout est enregistré.
