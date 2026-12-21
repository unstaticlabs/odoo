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

The burn names an agent after the card's work: `deliver:<slug>`, `review:<slug>` (the
lead) and `fresh-review:<slug>` for a delivery; `fix:#<pr>`, `fresh-review:#<pr>` and
`fresh-review:#<pr> after fix` in the merge train. `queue` and `land queue` work for the
whole merge-train batch, and so does the Land phase's agent, which has no label.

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
python3 -I <this folder>/tokens.py <card id> <slug> '#<pr>'
```

`scripts/tests/test_skill_token_measurement.py` runs that same file against a synthetic
transcript tree and ledger.

- `<slug>`: every transcript, in any run, labelled `<step>:<slug>`.
- `#<pr>`: every transcript labelled `<step>:#<pr>`, with or without a suffix. It means
  a pull request on `unstaticlabs/odoo`; for a card whose pull request is on another
  repository, pass the slug alone.
- `=<label or phase>`: the newest agent with that label or of that phase, from one run
  only: the run of the newest match in your conductor session, which is your own run
  while you work in it. An agent absent from that run counts nothing, and outside a
  workflow nothing matches. The merge train passes its shared agents, `=queue`,
  `=land queue` and `=Land`; a delivery agent measures itself with `=deliver:<slug>`.
- `<card id>`: what the ledger already took is read from that card's rows. With `-`,
  from every row, which is how the train's shared agents are measured once for a batch.

It prints one line per transcript, oldest first: time, agent, label, its output tokens
now, what the ledger already took, and what this measurement adds. Then it prints the
token fields of the ledger row. Read the lines before you write: drop a transcript of
another card that reused the slug.

## Write it down

- **The card:** add `tokens` to `usl_feedback_tokens`, in the same write as `stage_id`
  and `state`. The first measured write on a card, while no ledger row for it says
  `"tokens_source": "measured"`, **replaces** the field instead of adding to it: the
  value already there is an estimate or a harness total in another unit. Card 3860 held
  90,000 from 2026-12-09 (a 60,000 self-report plus about 30,000 guessed); the same pass
  measures 20,453.
- **Several cards on one cluster or pull request:** measure once, with any of them,
  add an even share to each, and name them all in the ledger row's `cards`.
  Measuring once per card would count the same transcripts on every card.
- **The chatter note:** the figure, "output tokens", the agents it covers, and the old
  value when the write replaced one.
- **The ledger row:** `tokens`, `tokens_source`, `tokens_unit`, `tokens_detail` and
  `tokens_agents` as printed, plus `tokens_replaced` with the old value when there was
  one.

**When nothing is found** (another tool, a session outside the burn, a changed layout),
the script prints `"tokens": null` and `"tokens_source": "unmeasured"`. Leave
`usl_feedback_tokens` unchanged, write "unmeasured" in the chatter note, and append the
ledger row as printed. Never write an estimate into the field.
