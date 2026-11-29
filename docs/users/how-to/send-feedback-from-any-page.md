---
title: Send feedback from any page
type: how-to
description: Report a problem, suggest an improvement or ask a question without leaving the screen you are on, then follow the answer in My feedback.
lang: en
persona: everyone
app: Feedback
models:
  - project.task
screen: /odoo/action-base.action_partner_form
journey: send-feedback-from-any-page
tour: usl_feedback_desktop_journey
source:
  - custom-addons/usl_feedback/tests/test_feedback_journeys.py
screenshot_01-open_drawer_png: 06a7184e9d26f2b0a74035c199cf77cd8d8a66c4e28229ff8282c3434a3c8027
screenshot_02-conversation_png: 10bc9804a9b6dccae284446bd9efd77f51d4fbec372ef264155e8b69074ce431
screenshot_03-context_off_png: d4843ba33c76c623355ec86462bb265ae841607de59acb669785172c7814e206
screenshot_04-chatter_png: d66459795fec56a6f7eadba1886ba283d678f833271e50701b6a90a6633aef05
screenshot_05-team_received_png: c2ec928c0b1900b1f70afc19cdf3d285218f7a9e12b0d585665a54ae8ae093d5
screenshot_06-recent_list_png: 2f57a4995a5a4bb87aebfc815a00f21eb8365a15819ce07d9f67fdfbc951c30c
generated: true
---

<!-- Generated from the journey named in the front matter. Change the test, then run `make docs`. -->

# Send feedback from any page

Report a problem, suggest an improvement or ask a question without leaving the screen you are on, then follow the answer in My feedback.

1. Open the **Messages** drawer from the top bar. **Feedback** sits beside **New Message** in every tab.

   ![Open the Messages drawer from the top bar](send-feedback-from-any-page/01-open_drawer.png)

2. Choose **Feedback**.

3. The drawer closes and a floating conversation opens, like a chat. Odoo prepares a preview of the page you are on; it stays on your computer until you decide to send it.

   ![The drawer closes and a floating conversation opens, like a chat](send-feedback-from-any-page/02-conversation.png)

4. Describe what you saw and what you expected, in your own words. One message is enough; the product team asks if it needs more.

5. Switch off **Page details** if the screen does not help explain your feedback. When it is on, Odoo shares the screen you are on, the record you are viewing, the settings section, up to five recent navigation steps and your window size. It never shares the address, form values or passwords. **Include page preview** controls the image separately.

   ![Switch off Page details if the screen does not help explain your feedback](send-feedback-from-any-page/03-context_off.png)

6. Choose **Send feedback** to start the conversation. The assistant prepares a draft for your review.

7. Read the draft in the conversation. You can add a clarification or edit it before sharing it with the product team.

   ![Read the draft in the conversation](send-feedback-from-any-page/04-chatter.png)

8. When the draft describes what you meant, choose **Send feedback** on the draft.

9. The conversation confirms that the product team has received your feedback. Further replies appear here.

   ![The conversation confirms that the product team has received your feedback](send-feedback-from-any-page/05-team_received.png)

10. **New** starts another conversation. The card you just sent is kept.

11. **My feedback** lists every card you sent with its current status.

12. Choose a card to reopen its conversation and reply.

13. Come back to **My feedback** at any time from the same drawer to see where each report stands.

   ![Come back to My feedback at any time from the same drawer to see where each report stands](send-feedback-from-any-page/06-recent_list.png)
