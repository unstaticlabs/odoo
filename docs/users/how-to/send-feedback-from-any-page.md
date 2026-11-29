---
title: Send feedback from any page
type: how-to
description: Report a problem, suggest an improvement or ask a question without leaving the screen you are on, then follow the answer in My feedback.
lang: en
persona: everyone
app: Feedback
models:
  - project.task
screen: /odoo
journey: send-feedback-from-any-page
tour: usl_feedback_desktop_journey
source:
  - custom-addons/usl_feedback/tests/test_feedback_journeys.py
screenshot_01-open_drawer_png: 2a7f8bdf6e2c1b7ea6400922f59b4b4e03b5abf5455ed1b9682839b4bf9ec6bc
screenshot_02-conversation_png: d1406b34f1c65e10f6a86aa177f04d9c9d32638702a1e7015fb49410b9932c16
screenshot_03-chatter_png: e252f4a733cbf70b2f0a260480097c165f41e8e39c96b5d02eee0d5a8d6b1159
screenshot_04-team_received_png: dc97db2dbb62d757ab0f2c2560dbb62f8f6f742a2041472f1ea34f8534487723
screenshot_05-recent_list_png: 5cc30a085516079a31c3adbe3993376af0fc744405cdb46502b1f3abcef972f2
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

5. **Page details** is ticked when the screen you are on gives useful context: the action, the record you can read, the company and the release, never the address, form values or passwords. Untick it when the page does not matter.

6. Choose **Send feedback** to start the conversation. The assistant prepares a draft for your review.

7. Read the draft in the conversation. You can add a clarification or edit it before sharing it with the product team.

   ![Read the draft in the conversation](send-feedback-from-any-page/03-chatter.png)

8. When the draft describes what you meant, choose **Send feedback** on the draft.

9. The conversation confirms that the product team has received your feedback. Further replies appear here.

   ![The conversation confirms that the product team has received your feedback](send-feedback-from-any-page/04-team_received.png)

10. **New** starts another conversation. The card you just sent is kept.

11. **My feedback** lists every card you sent with its current status.

12. Choose a card to reopen its conversation and reply.

13. Come back to **My feedback** at any time from the same drawer to see where each report stands.

   ![Come back to My feedback at any time from the same drawer to see where each report stands](send-feedback-from-any-page/05-recent_list.png)
