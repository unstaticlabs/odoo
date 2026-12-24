---
title: Donner à un employé l’accès à certains projets seulement
type: how-to
description: Donner à un collègue un compte d’employé qui ouvre les projets choisis, et rien d’autre de la société.
lang: fr
translation_of: how-to/give-access-to-chosen-projects.md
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

# Donner à un employé l’accès à certains projets seulement

Le rôle **Contributeur de projet** est pour un collègue qui travaille sur quelques
projets et n’a besoin de rien d’autre dans la société. Il ouvre les projets où il est
invité, avec leurs tâches, leurs notes et leurs canvas. Le rôle l’emporte sur les
autres groupes de l’utilisateur.

## Créer le compte

1. Ouvrez **Paramètres > Utilisateurs et sociétés > Utilisateurs** et cliquez sur
   **Nouveau**.
2. Saisissez le nom et l’adresse e-mail, et ne gardez que les sociétés de ces projets.
3. Dans **Droits d’accès**, choisissez **Contributeur de projet** comme **Rôle de la
   Distribution**.

## Ouvrir les projets

Ouvrez chaque projet et ajoutez la personne à ses abonnés. Retirez-la des abonnés pour
le refermer. Faites-le avant de lui assigner une tâche : le message sur une tâche lui
parvient même quand elle ne peut pas ouvrir le projet.

## Ce qu’il peut faire

| Dans ses projets | Ailleurs |
| --- | --- |
| Créer et modifier les tâches, étapes, jalons, points d’avancement, notes et canvas | Ni commandes, produits, factures, banque, dépenses, documents ou signatures |
| Envoyer des messages et des fichiers, planifier des activités, assigner un collègue | Discuter avec un collègue, mais aucun canal de la société |
| Voir les clients abonnés au projet ou à une tâche | Aucun autre contact |

Il voit aussi le nom et l’adresse e-mail de tous ses collègues. Il ne peut ni créer un
projet ni changer ses réglages, et n’a ni agent ni clé API.

Ne lui donnez pas le dépôt Git qui contient les notes et les canvas de tous les
projets : qui l’ouvre peut tout y lire.
