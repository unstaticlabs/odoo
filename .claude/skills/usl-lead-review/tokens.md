# Measuring the tokens spent on a card

`usl_feedback_tokens` holds **output tokens, measured from the agents' transcripts**.
No agent of the feedback burn sees a harness count: all nine lead reviews of 2026-12-09
and 2026-12-21 recorded in the ledger that the harness gave none. The transcripts
record the usage of every model call, so the lead and the merge train measure them.

## The unit

Output tokens: the `output_tokens` of every call, summed. The burn's budget counts the
same unit (`budget.spent()` in `workflow.mjs`). The other three counts measure how much
context an agent re-read, not the work it produced: on 2026-12-21 the run's agents wrote
1.30 M output tokens and read 301 M from cache. The ledger row keeps all four.

## Where the transcripts are

Each launch of a workflow writes one folder:

```
~/.claude/projects/-Users-valentin-Code-odoo/<conductor session>/subagents/workflows/<run>/
  agent-<id>.jsonl        one agent's transcript
  agent-<id>.meta.json    its label ("description") and phase ("workflowPhase")
```

`-Users-valentin-Code-odoo` is the conductor's checkout, `/Users/valentin/Code/odoo`,
with each `/` turned into `-`. Search only that folder: other projects run workflows
too, and their `fix:#12` is not ours. A workflow agent finds its conductor session in
`CLAUDE_CODE_SESSION_ID`.

On another machine, set `USL_TRANSCRIPTS` to that machine's folder and `USL_LEDGER`
to its ledger. Without them, the script finds nothing there and prints `unmeasured`:
leave the field as it is and write "unmeasured" in the chatter note.

The burn names an agent after the card's work: `deliver:<slug>`, `review:<slug>` (the
lead) and `fresh-review:<slug>` for a delivery; `fix:#<pr>`, `fresh-review:#<pr>` and
`fresh-review:#<pr> after fix` in the merge train. `queue` and `land queue` work for the
whole merge-train batch, and so does the Land phase's agent. That one has no label of its
own: like the catch-up and triage agents, it carries the first characters of its prompt
("Follow /Users/…"), so it is selected by its phase, `Land`.

## Measure

Claude Code writes one message on several lines that repeat its `message.id` and its
usage, so the script counts each id once: one review transcript had 91 usage lines for
49 messages. Each ledger row records, in `tokens_agents`, the counts every agent had
when it was measured, and the script adds only what each agent spent since. A
transcript is therefore never counted twice on a card, whoever measures it and in
whatever run, and an agent that kept working after a measurement (a resumed delivery,
the lead's own last calls) has the rest counted at the next one.

The script is [`tokens.py`](tokens.py), beside this file. Run it with the absolute
path of this folder, from any directory:

```bash
python3 -I <this folder>/tokens.py <card id> '#<pr>'
```

`scripts/tests/test_skill_token_measurement.py` runs that same file against a synthetic
transcript tree and ledger.

- `<card id>`: the script reads the ledger rows that name the card in `task`, `card` or
  `cards`. It takes every slug they record as `cluster`, and what their `tokens_agents`
  already took. Several cards of one pull request go together, as `3898,3983`: one of
  them alone misses the slugs only another one's rows record. With `-`, it takes no slug
  and applies every row's `tokens_agents`, which is how the train's shared agents are
  measured once for a batch.
- `#<pr>`: every transcript labelled `<step>:#<pr>`, with or without a suffix. It means
  a pull request on `unstaticlabs/odoo`; for a card whose pull request is on another
  repository, leave it out.
- `<slug>`: every transcript, in any run, labelled `<step>:<slug>`. The card's ledger
  rows already supply its slugs, so a card delivered under two slugs (3898) or on a
  branch named otherwise (3860: branch `chore/feedback-burn-skills-2026-12-09`, slug
  `feedback-burn-score-and-tokens`) is counted whole from its id. Pass a slug only when
  no row records it yet; passing one the ledger has changes nothing.
- `=<label or phase>`: the newest agent with that label or of that phase, from one run
  only: the run of the newest match in your conductor session. An agent absent from that
  run counts nothing. Name yourself among them, so that the newest match is you and the
  run is yours: the merge train passes `=queue`, `=land queue` and `=Land`, one of which
  is the agent measuring, and a delivery agent measures itself with `=deliver:<slug>`.
  Only a caller that is itself a workflow agent can do this. An agent the conductor
  launches directly carries the conductor's session id, so its `=` selectors match the
  workflow agents of another batch and print `measured` for them: it must not use `=`,
  and a delivery agent launched that way reports no figure for item 9. A selector that
  does not name the caller can resolve elsewhere. On 2026-12-21, `=Land` alone took the Land agent of the run before,
  and `=Triage` alone took a triage agent of the project 18 burn, which runs in the same
  conductor session.

It prints the selectors first, with the slugs it read from the ledger, then one line per
transcript, oldest first: time, agent, label, its output tokens now, what the ledger
already took, and what this measurement adds. Then it prints the token fields of the
ledger row. Read the lines before you write: drop a transcript of another card that
reused the slug.

## Write it down

- **The card:** add `tokens` to `usl_feedback_tokens`, in the same write as `stage_id`
  and `state`. The first measured write on a card, while no ledger row for it says
  `"tokens_source": "measured"`, **replaces** the field instead of adding to it: the
  value already there is an estimate or a harness total in another unit. Card 3860 held
  90,000 from 2026-12-09 (a 60,000 self-report plus about 30,000 guessed); the same pass
  measures 20,453.
- **A `partial` figure is not written to the card.** The script reads the workflow
  transcripts only (agents labelled `<step>:<slug>` or `<step>:#<pr>`). An agent the
  conductor launches itself, outside a workflow, is invisible to it, with a free-text
  label: the build and the reviews of a conductor-built pull request. When a card
  measurement finds no `deliver:` transcript, the build is missing, so it prints
  `"tokens_source": "partial"` and empty `tokens_agents`. Leave `usl_feedback_tokens`
  unchanged: no replace, no add. Say in the chatter note that the figure is partial and
  that the conductor-launched agents are not counted, and append the ledger row as
  printed. A `partial` row does not end the replace rule above (only `"measured"` does)
  and takes no checkpoints, so a later complete measurement still counts those agents.
- **Several cards on one cluster or pull request:** measure once, with all of them
  (`3898,3983`), add an even share to each, and name them all in the ledger row's
  `cards`. Measuring once per card would count the same transcripts on every card.
- **The chatter note:** the figure, "output tokens", the agents it covers, and the old
  value when the write replaced one.
- **The ledger row:** the cards in `card` or `cards`; `cluster`, the slug the pass
  worked under, when it has one (a lead review always does); `tokens`,
  `tokens_source`, `tokens_unit`, `tokens_detail` and `tokens_agents` as printed; and
  `tokens_replaced` with the old value when there was one. The next measurement of the
  card finds its slugs in these rows.

- **The train's shared agents** (`-` as the card) are measured once for a batch and never
  return `partial`. Their share goes only to a card whose own figure was written; the
  ledger row for the share names only those cards and records each card's share, so the
  shares add up to the batch total. A row that names a card as `measured`
  ends that card's replace rule above, so a share that was not written to a card must
  not name it.

**What the script cannot see:** every agent outside a workflow transcript. The `partial`
source above is the signal only while no `deliver:` transcript is found. When one is, a
`measured` figure can still leave out passes the conductor launched itself (a rework, a
fresh review), and nothing in the output flags them: the chatter note then names those
passes as not counted, each with its output tokens, written beside the figure and not
added to the field. They are in
`~/.claude/projects/-Users-valentin-Code-odoo/<conductor session>/subagents/agent-*.meta.json` (label) and the matching `.jsonl` (usage), outside `workflows/`. The script does not guess the missing work.

**Retention.** Transcripts older than Claude Code's retention period are deleted. A card
that waits longer than that before the train measures it prints `partial` for a build an
earlier row measured, because the `deliver:` transcript is gone; that undercount is
labelled, not hidden.

**When nothing is found** (another tool, a session outside the burn, a changed layout),
the script prints `"tokens": null` and `"tokens_source": "unmeasured"`. Leave
`usl_feedback_tokens` unchanged, write "unmeasured" in the chatter note, and append the
ledger row as printed. Never write an estimate into the field.
