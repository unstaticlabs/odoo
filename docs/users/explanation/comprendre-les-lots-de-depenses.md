---
title: Comprendre les lots de dépenses
type: explanation
description: Ce qu’un lot de dépenses regroupe, quelle valeur l’emporte, ce qui bloque ou n’empêche rien, et comment suivre une écriture jusqu’au justificatif.
lang: fr
translation_of: explanation/understand-expense-batches.md
persona: employee
app: Dépenses
models:
  - usl.expense.batch
  - hr.expense
source:
  - custom-addons/usl_expense_batch/models/expense_batch.py
  - custom-addons/usl_expense_batch/models/hr_expense.py
  - docs/product/expense-batches.md
generated: false
---

# Comprendre les lots de dépenses

Un **lot de dépenses** regroupe des dépenses liées et leur applique un contexte
commun : un voyage, une production, un événement, un projet ou une période. Une
dépense isolée suit toujours le circuit Odoo normal, sans lot.

La **catégorie** décrit ce qui a été acheté : repas, transport, cadeau,
kilométrage. Le **lot** décrit pourquoi les dépenses vont ensemble. Pour un
voyage SBFH, le lot porte l’activité `SBFH prod` et l’Epic du voyage ; il n’y a
plus de catégorie propre au voyage. Les anciennes catégories de voyage restent
visibles dans l’historique, mais sont archivées pour les nouvelles dépenses.

Pour les étapes, voir [Préparer le contexte d’un lot avant de le soumettre](../how-to/expense-batches.md).

## Quelle valeur l’emporte

Quand plusieurs sources proposent un compte ou une analytique, l’ordre de
priorité est le suivant :

1. le choix explicite sur la dépense ;
2. le contexte configuré sur le lot ;
3. la valeur par défaut de la catégorie ;
4. une suggestion non confirmée.

Une valeur identique à celle du lot n’est pas une exception. Une vraie
différence est signalée par un petit triangle ; survolez-le, ou placez-y le
focus au clavier, pour voir le compte, l’analytique ou l’information qui
diffère.

Un **cadenas** indique qu’une dépense approuvée ou comptabilisée reste
volontairement inchangée : appliquer un contexte ne réécrit jamais une dépense
qui a passé ce stade.

Changer le contexte ne réécrit pas les lignes aussitôt. Elles sont signalées
comme à actualiser jusqu’à ce que vous prévisualisiez et appliquiez le
changement. Réappliquer le même contexte est sans effet supplémentaire. Retirer
un brouillon du lot ne supprime ni la dépense ni une correction explicite.

## Ce qui bloque, ce qui avertit

Une information requise manquante **bloque la soumission avant toute
modification partielle** : aucune dépense du lot n’est soumise tant que
l’ensemble n’est pas complet.

Une date en dehors de la période prévue du lot, un justificatif manquant ou un
doublon possible apparaissent dans l’aide de la ligne. La date hors période est
un **avertissement non bloquant** : elle n’empêche ni l’ajout, ni la
soumission, ni l’approbation, ni la comptabilisation.

## Payeurs mélangés

Un lot concerne un employé et une société, mais peut mélanger les dépenses
payées par l’employé et celles payées par la société. Les deux côtés suivent des
chemins différents :

- les dépenses personnelles suivent le **remboursement** ;
- les dépenses société suivent la comptabilisation puis le **rapprochement
  bancaire**.

La fin d’un côté ne masque pas le travail restant de l’autre. L’indicateur
**Progression des dépenses** les résume sans fermer le lot, qui reste ouvert
jusqu’à ce que vous l’archiviez.

## De l’écriture au justificatif

Dans le journal **Notes de frais**, la référence d’une écriture reprend le nom
du lot. Les liens permettent de parcourir :

**écriture → lot de dépenses → dépense → justificatif**.

Les écritures et les lignes analytiques restent analysables par lot, Epic,
catégorie, compte, employé, payeur et période.
