---
title: Écrire des notes à plusieurs
type: how-to
description: Trouvez, lisez et écrivez les notes Markdown de vos projets, à plusieurs en même temps, dans Odoo et dans Obsidian.
lang: fr
persona: everyone
app: Project
models:
  - usl.knowledge.canvas
  - project.project
translation_of: how-to/write-notes-together.md
source:
  - custom-addons/usl_knowledge
  - knowledge/editor
  - knowledge/obsidian
generated: false
---

# Écrire des notes à plusieurs

Une note appartient à un projet : toutes les personnes qui peuvent ouvrir le projet
peuvent la lire. C'est un fichier Markdown ordinaire, qu'Obsidian ouvre aussi. Ce que vous
écrivez d'un côté se voit de l'autre.

## Trouver une note

Ouvrez **Connaissances**, ou un projet puis son onglet **Notes et canvas**. Les boutons en
haut à droite changent la vue :

- **Kanban** montre chaque note en carte, avec ses premières lignes.
- **Dossiers** montre les dossiers à gauche et la note à côté.
- **Côte à côte** garde toutes les notes que vous ouvrez, l'une à côté de l'autre.
- **Liste** trie et regroupe les notes par projet ou par date.

Une note ouverte a les mêmes boutons. Un clic sur **Dossiers** ou **Côte à côte** la garde ouverte.

La recherche porte sur les titres et sur le texte. Dans un titre, elle pardonne une faute de
frappe par mot d'au moins cinq lettres : « vison » trouve « Vision ». Elle ajoute ensuite les notes dont le sujet est proche de vos mots. Le pourcentage dit
à quel point chaque résultat correspond. La recherche de l'**Accueil** trouve aussi les notes.

## Garder beaucoup de notes ouvertes

Dans **Côte à côte**, chaque note est une colonne :

- Une note choisie dans la liste s'ouvre après les autres.
- Un lien ouvre sa note à droite de celle que vous lisez, et ferme celles qui s'y trouvaient.
  Le bouton Précédent du navigateur les rouvre.
- Faites défiler sur le côté pour aller de l'une à l'autre. Avec une souris, tenez **Maj** et
  tournez la molette.
- Une note qui sort de l'écran garde son nom au bord. Cliquez sur ce nom pour y revenir.
  Avec un très grand nombre de notes, seules les plus proches gardent leur nom : faites défiler
  pour voir les autres.
- **Alt+N** va à la note suivante, **Alt+P** à la précédente. Sur un Mac, utilisez **Ctrl**.

Sur un téléphone, une note remplit l'écran : balayez pour voir la suivante. Une recherche montre
ses résultats à la place des notes, et le bouton Retour en haut ramène à elles.

Les notes restent ouvertes quand vous passez à une autre vue puis revenez. Quand vous rechargez
la page, elles restent ouvertes dans **Dossiers** et dans **Côte à côte**.

## Écrire

Cliquez sur **Nouvelle note**, donnez-lui un nom et écrivez. Il n'y a rien à enregistrer. Les
initiales en haut à droite montrent qui d'autre a ouvert la note, et vous voyez où chacun
écrit.

| Pour | Faites ceci |
| --- | --- |
| Ajouter un titre, une liste, un tableau, un encadré, une image ou une fiche Odoo | Tapez **/** |
| Faire un lien vers une note ou un canvas | Tapez **[[** et quelques lettres |
| Mettre en gras, en italique, surligner ou faire un lien | Sélectionnez le texte, puis utilisez la barre au-dessus |
| Déplacer, copier ou transformer un paragraphe | Tirez la poignée à sa gauche, ou cliquez dessus |
| Ajouter une image | Collez-la, ou déposez le fichier |

Le Markdown fonctionne pendant que vous tapez : `#` et une espace font un titre, `- [ ]`
fait une case à cocher. Seul ce que vous changez est écrit dans le fichier.

Un clic sur un lien ouvre la note. Si elle n'existe pas encore, Odoo propose de la créer.
**Mentionnée dans** liste les notes et les canvas qui mènent à celle-ci.

## Montrer une fiche Odoo

Collez l'adresse de n'importe quelle fiche Odoo, ou tapez **/** et choisissez **Fiche Odoo**.
Seule sur sa ligne, c'est une carte ; dans une phrase, c'est un nom avec son étape. Les deux
montrent la fiche telle qu'elle est maintenant. Sur la carte d'une tâche, vous pouvez changer
ses responsables, son échéance et sa priorité.

La couleur d'une étape va du violet au vert à mesure que la tâche approche de la fin de son
tableau. **Plus tard** et les colonnes repliées qui la suivent sont grises. L'icône devant
l'étape est le statut de la tâche : en cours, modifications demandées, approuvée, en attente,
faite ou annulée.

Une personne qui ne peut pas ouvrir la fiche ne voit que son type et son numéro. La tâche liste
les notes qui la montrent : cliquez sur **Notes et canvas** dans sa fiche.

## Renommer, déplacer, supprimer

- **Renommer :** changez le titre. Les liens vers cette note suivent, dans les notes et les
  canvas dont les lecteurs peuvent l'ouvrir. Ailleurs, ils gardent son ancien nom.
- **Déplacer :** ouvrez **⋯**, puis **Déplacer**, et choisissez un dossier ou tapez-en un
  nouveau.
- **Supprimer :** ouvrez **⋯**, puis **Supprimer**. Seul un responsable de projet le peut.
  Si quelqu'un écrivait encore dans la note, elle revient avec son texte.

## Revenir à une version précédente

Ouvrez **⋯**, puis **Versions précédentes**. Cliquez sur l'une d'elles pour la lire : rien ne
change pour les autres. **Restaurer cette version** remet son texte pour tout le monde.

## Sans connexion

Continuez à écrire. Votre texte reste sur cet appareil, même si vous fermez la page ou le
navigateur, et part dès qu'Odoo répond de nouveau. Si vous avez fermé la page, ouvrez
n'importe quelle page d'Odoo dans le même navigateur pour l'envoyer. Le bas de la page indique
quand quelque chose n'est pas encore parti.

Si quelqu'un a écrit dans le même paragraphe entre-temps, les deux textes sont gardés.

## Dans Obsidian

Les fichiers d'un dossier partagé s'ouvrent dans Obsidian comme les autres. Une fois le
plugin **USL Canvas** relié à Odoo, les liens vers des fiches Odoo y montrent les mêmes
cartes. Sans le plugin, ils restent des liens ordinaires.
