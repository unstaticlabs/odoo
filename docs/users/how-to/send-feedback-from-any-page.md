---
title: Send feedback from any page
type: how-to
description: Report a problem, suggest an improvement or ask a question without leaving the screen you are on, then follow the answer in My feedback.
lang: en
persona: everyone
app: Feedback
models:
  - project.task
screen: /odoo/action-contacts.action_contacts
journey: send-feedback-from-any-page
tour: usl_feedback_desktop_journey
source:
  - custom-addons/usl_feedback/tests/test_feedback_journeys.py
screenshot_01-open_drawer_png: ae518f2863d470995f03f7007a08044e62d443347f450938e6ec1677b256f286
screenshot_02-conversation_png: 7d33ff49e1b93b335563686c64a734f894673c6a115268e2ce629d563567a034
screenshot_03-context_off_png: d88323f3f783d43e4b12c40442eafb42ec35b4f4bda8a87d51dbfeb47a0c1da1
screenshot_04-chatter_png: 226b8c57a4c8ca3e75fa6021e65675cad00dfdf0e1e4347350e6dec85044f25c
screenshot_05-team_received_png: ee5628cb9b397869c068ef777d23d5226bf64577d0965c2f651803077aab8801
screenshot_06-recent_list_png: 3da309ccddfef34c541b83dafe39faa788d000f2e0a680ba0f178b486e9931e5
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

5. **Page details** is switched off. Untick it when the page does not help explain your feedback. When selected, it includes the action, a record you can read, the company and the release, while excluding the address, form values and passwords. **Include page preview** controls the image separately.

   ![Page details is switched off](send-feedback-from-any-page/03-context_off.png)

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
