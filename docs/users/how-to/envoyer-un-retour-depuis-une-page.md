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
screen: /odoo/action-contacts.action_contacts
journey: envoyer-un-retour-depuis-une-page
tour: usl_feedback_desktop_journey
source:
  - custom-addons/usl_feedback/tests/test_feedback_journeys.py
screenshot_01-open_drawer_png: 8146801997e913cf1426aaf954ed151d1653b03efd728738c29cf3797c4c094a
screenshot_02-conversation_png: db02b14aedecb7dcbcc3d9a320c0b270099189daa61001d7331b682be24b0a28
screenshot_03-context_off_png: d13369a47a838972988f6268a6ed89780a7ba26b2a2160ba963a9a37edb233a4
screenshot_04-chatter_png: b08e99bb4bc7591aa9d9987e8aef6a609b3930d7cb9b3cd518407406dbed6e3c
screenshot_05-team_received_png: f1cc9fc8b17ca988e62cfa2b51a96e8f846a3a38eb031cd5d8277c76d0e3d7ca
screenshot_06-recent_list_png: e025debcc676c7e0fd7b81a883be9a6b7329b3100dc194a2a07ee09d839830b8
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
