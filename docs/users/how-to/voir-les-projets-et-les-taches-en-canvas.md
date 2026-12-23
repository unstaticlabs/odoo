---
title: Voir les projets et les tâches en canvas
type: how-to
description: Zoomez depuis tous vos projets jusqu'à un projet, ses étapes ou ses jalons et ses cartes de tâches, et déplacez une tâche d'une colonne à l'autre.
lang: fr
persona: everyone
app: Project
models:
  - project.project
  - project.task
translation_of: how-to/see-projects-and-tasks-as-a-canvas.md
source:
  - custom-addons/usl_knowledge
  - knowledge/editor
generated: false
---

# Voir les projets et les tâches en canvas

**Canvas** est une vue à côté de Kanban et de Liste. Elle dessine ce que la barre
de recherche trouve : filtres et favoris fonctionnent comme dans les autres
vues. Rien n'y est enregistré : elle montre toujours ce que contient Odoo.

## L'ouvrir

Ouvrez la liste des projets, les tâches d'un projet, **Mes tâches** ou **Toutes
les tâches**, puis choisissez **Canvas** dans le sélecteur de vues. Sur un
téléphone, le sélecteur est un seul bouton à côté de la recherche.

## Regarder de plus près

Cliquez sur un projet, ou sur l'une de ses colonnes, pour zoomer dessus. La
molette déplace le canvas, et un pincement ou **Ctrl** avec la molette zoome,
**⌘** sur un Mac. De loin on lit les noms des projets, puis les colonnes et leurs
nombres, puis les cartes de tâches. Une sous-tâche compte avec sa tâche parente,
comme dans les tâches du projet ; les cartes de projet du Kanban la comptent aussi.

Le chemin en haut à gauche dit où vous êtes. Cliquez sur un nom, ou appuyez sur
**Échap**, pour remonter. **Tout voir**, en bas, montre tout à la fois.

Sur tous les projets, choisissez **Étapes** ou **Jalons** pour les colonnes.
L'adresse de la page les garde, avec le projet ouvert : copiez-la pour partager
cet endroit. Sur des tâches, les colonnes suivent le premier **Regrouper par** de
la barre de recherche.

## Travailler sur une tâche

- Cliquez sur une carte pour la sélectionner, double-cliquez pour ouvrir la
  tâche.
- Faites glisser une carte vers une autre colonne de son groupe pour changer
  ce que disent les colonnes : étape, jalon, assigné ou projet. Si Odoo refuse,
  la carte revient et Odoo dit pourquoi. Les colonnes de dates, d'étiquettes ou de
  sociétés ne reçoivent pas de carte.
- Sans réseau, la carte reste où vous l'avez mise. Elle est déplacée dans Odoo au
  retour du réseau, même si vous avez quitté le canvas ou fermé Odoo : ouvrez
  n'importe quelle page d'Odoo dans le même navigateur. Si quelqu'un d'autre a
  déplacé la tâche entre-temps, elle reste où il l'a mise. Un message donne son nom
  et la colonne que vous aviez choisie.
- Sur un téléphone, touchez la carte avant de la faire glisser.

## En faire un tableau

Sur les tâches d'un projet, **Créer un canvas** crée un
[canvas partagé](travailler-a-plusieurs-sur-un-canvas.md) avec une zone par
colonne et ses tâches. Le bouton est là quand les colonnes sont des étapes, des
jalons, des priorités ou des dates. Les canvas partagés d'un projet sont aussi des cartes sur
cette vue : cliquez sur l'une d'elles pour l'ouvrir.

**⋯**, en haut à droite, copie ou télécharge ce que vous voyez en PNG.
