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
screenshot_01-open_drawer_png: 0826d13f6e82e7708adae34086e464de0c7524b97fb441c7f4a0bd166a014483
screenshot_02-conversation_png: 723fd498d2e2e4fe51ad88627a59f098128c0b7b2ad643c098bcf5e155fef070
screenshot_03-context_off_png: 6b4fdc8ab836194ded39e07d26769658998a45e150fb228f0904033f5f039fe5
screenshot_04-chatter_png: 563fc2e93acdebb26d0d28bc47c6a1720a8bfbc7423d2ae5546e7607ccc7c7a8
screenshot_05-team_received_png: 00b8df943a6640d7f71a2d09a0352bb606960d1fd149bc9ebb4926ad2d1f005e
screenshot_06-recent_list_png: 5118d671b9aa7ff14168721ad466a4306e27db0258f2d7909265a15a14cd52cc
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

5. **Page details** is ticked when the screen you are on gives useful context: the action, the record you can read, the company and the release, never the address, form values or passwords. Untick it when the page does not matter. **Include page preview** controls the image separately.

   ![Page details is ticked when the screen you are on gives useful context: the action, the record you can read, the company](send-feedback-from-any-page/03-context_off.png)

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
