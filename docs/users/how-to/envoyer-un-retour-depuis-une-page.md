---
title: Envoyer un retour depuis une page Odoo
type: how-to
description: Signalez une difficulté, proposez une amélioration ou posez une question depuis la page concernée, puis retrouvez les réponses de l’équipe produit.
lang: fr
persona: everyone
translation_of: how-to/send-feedback-from-any-page.md
app: Retours
models:
  - project.task
screen: /odoo/action-base.action_partner_form
journey: envoyer-un-retour-depuis-une-page
tour: usl_feedback_desktop_journey
source:
  - custom-addons/usl_feedback/tests/test_feedback_journeys.py
screenshot_01-open_drawer_png: d87af5436caa3722badb8648f8443f3601ad732724f9b9b8107d98140bce0be2
screenshot_02-conversation_png: 448b767f5cc4d4b3afd126aa5e5837363f801b5322f74d13cf68e72d07f851ec
screenshot_03-context_off_png: dc5a3a70dbfe4728bccf7316e2e9203d220196275fb5e1acda8c0515d66f3ba4
screenshot_04-chatter_png: 95f7cbc3a85790ba5c79e40f862aa5c007bd9e765e3b36aa54c5e97d44864858
screenshot_05-team_received_png: 908d573c7c1831456cea5d57d5d5ce4af6d42e84c5cd744895afe4b7ebfba3d0
screenshot_06-recent_list_png: 9f494e7d65f3c27642f0e692bb451e761d4ba2a436cf70deabb26d3009fb78d4
generated: true
---

<!-- Generated from the journey named in the front matter. Change the test, then run `make docs`. -->

# Envoyer un retour depuis une page Odoo

Signalez une difficulté, proposez une amélioration ou posez une question depuis la page concernée, puis retrouvez les réponses de l’équipe produit.

1. Ouvrez **Messages** dans la barre du haut. Le bouton de retour se trouve à côté de **Nouveau message**, dans chaque onglet.

   ![Ouvrez Messages dans la barre du haut](envoyer-un-retour-depuis-une-page/01-open_drawer.png)

2. Cliquez sur le bouton de retour.

3. Une conversation s’ouvre. Odoo prépare un aperçu de la page. Il reste sur votre appareil jusqu’à ce que vous choisissiez de l’envoyer.

   ![Une conversation s’ouvre](envoyer-un-retour-depuis-une-page/02-conversation.png)

4. Décrivez ce que vous vouliez faire, puis ce que vous avez observé.

5. Désactivez **Détails de la page** si l’écran n’aide pas à comprendre le retour. Lorsqu’elle est activée, cette option partage l’écran affiché, la fiche consultée, la section des paramètres, jusqu’à cinq étapes de navigation récentes et la taille de la fenêtre. Elle ne partage jamais l’adresse, les valeurs de formulaire ni les mots de passe. La case **Inclure l’aperçu de la page** règle séparément l’envoi de l’image.

   ![Désactivez Détails de la page si l’écran n’aide pas à comprendre le retour](envoyer-un-retour-depuis-une-page/03-context_off.png)

6. Cliquez sur **Envoyer un retour** pour démarrer la conversation. L’assistant prépare un brouillon à relire.

7. Relisez le brouillon dans la conversation. Vous pouvez ajouter une précision ou modifier le texte avant de le transmettre à l’équipe produit.

   ![Relisez le brouillon dans la conversation](envoyer-un-retour-depuis-une-page/04-chatter.png)

8. Lorsque le brouillon exprime bien votre demande, cliquez sur **Envoyer un retour** sur la fiche du brouillon.

9. Le bandeau confirme la transmission à l’équipe produit. Retrouvez ses réponses dans cette conversation.

   ![Le bandeau confirme la transmission à l’équipe produit](envoyer-un-retour-depuis-une-page/05-team_received.png)

10. Cliquez sur **Nouveau** pour préparer un autre retour. Le premier reste accessible.

11. Dans **Mes retours**, retrouvez vos demandes et leur statut.

12. Choisissez une demande pour reprendre la conversation ou ajouter une précision.

13. Revenez dans **Mes retours** pour consulter l’avancement depuis n’importe quelle page.

   ![Revenez dans Mes retours pour consulter l’avancement depuis n’importe quelle page](envoyer-un-retour-depuis-une-page/06-recent_list.png)
