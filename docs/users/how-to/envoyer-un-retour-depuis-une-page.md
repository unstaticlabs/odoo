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
screen: /odoo
journey: envoyer-un-retour-depuis-une-page
tour: usl_feedback_desktop_journey
source:
  - custom-addons/usl_feedback/tests/test_feedback_journeys.py
screenshot_01-open_drawer_png: f1d54e5d54db03bd3469e833f835ab8bf9f8e1f482dc49a0d968a36f77ebe73e
screenshot_02-conversation_png: 2866876599979ed937c01b34d63db2014e2148e4dcbebcac1a671e2ee895bd06
screenshot_03-context_off_png: bbad3614e74fff1813a8c3ccf53861379e2563b0bf60447441c65711fe5b37ad
screenshot_04-chatter_png: 167604e48a8e425694c46a642b5e3d818ac66affcebcc20583acb1218b438403
screenshot_05-team_received_png: 6f32a7641a603729933c851ae87a5c9ecc8fd44dee1ae50fd616fdb87b3d34e5
screenshot_06-recent_list_png: 9092b35fb283420d99834764a9f896151eebbb6f98707915ab91541c33c85b80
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

5. **Détails de la page** est désactivé. Décochez cette option si la page n’aide pas à comprendre le retour. Elle joint la page de travail, la fiche accessible, la société et la version lorsqu’elle est cochée. La case **Inclure l’aperçu de la page** règle séparément l’envoi de l’image.

   ![Détails de la page est désactivé](envoyer-un-retour-depuis-une-page/03-context_off.png)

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
