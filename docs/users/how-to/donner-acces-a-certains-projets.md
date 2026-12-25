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
4. Dans **Pocket ID**, choisissez **Utilisateur actif géré par Pocket ID**, activez
   **Connexion Pocket ID activée** et ajoutez une identité : le fournisseur, son
   émetteur, et dans **Sujet** l’identifiant de la personne dans Pocket ID. Sans elle, la
   personne ne peut pas
   [se connecter](sign-in-with-pocket-id.md).

Dans Pocket ID, ne lui donnez que le groupe qui ouvre Odoo.

## Ouvrir les projets

Ouvrez chaque projet et ajoutez la personne à ses abonnés avant de lui assigner une
tâche ou de la mentionner : Odoo ne lui dit rien d’un projet qu’elle ne peut pas ouvrir.
Retirez-la des abonnés pour le refermer.

Quand la personne quitte l’entreprise, retirez-la des abonnés avant d’archiver son
compte. Sinon, elle continue de recevoir les e-mails.

## Ce qu’il peut faire

| Dans ses projets | Ailleurs |
| --- | --- |
| Créer et modifier les tâches, jalons, points d’avancement, notes et canvas | Ni commandes, produits, factures, banque, dépenses, documents ou signatures |
| Envoyer des messages et des fichiers, planifier des activités, assigner un collègue | Discuter avec un collègue, mais aucun canal de la société |
| Voir les clients et les abonnés du projet et de ses tâches | Aucun autre contact |

Il voit aussi le nom, l’adresse e-mail et le numéro de téléphone de tous ses collègues, et
le nom de toutes les étiquettes de projet. L’adresse, le numéro de TVA et les notes d’un
contact lui restent cachés. Il ne peut ni créer un projet, ni changer ses réglages ou ses
étapes. Il n’a ni agent ni clé API, et ne peut pas relier Obsidian.

Ne lui donnez pas le dépôt Git qui contient les notes et les canvas de tous les
projets : qui l’ouvre peut tout y lire.

Quand un collègue relie quelque chose à l’une de ses tâches, Odoo écrit son nom dans les
messages de la tâche. La personne peut l’y lire, même si elle ne peut pas l’ouvrir.

Si un projet est vendu par jalons, un vendeur doit relier à la commande chaque jalon que
cette personne crée.
