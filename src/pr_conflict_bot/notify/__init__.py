"""People-notification units folded in from the retired pr-review-notifier.

The automerge pipeline sends a veto "please review" ping to the eligible reviewer
pool (repo push-collaborators that are roster members, minus the author), via
``resolve.resolve_reviewers`` — so a human is pinged even when no reviewer was
formally requested.

Immediate delivery is Slack-only: reviewers are tagged in the ops channel and
receive a DM via the Assist bot. GitHub owns normal email notifications. A durable,
one-shot email reminder fires only when a handoff remains open for 48 hours.
Delivery is best-effort; a failure is logged, never fatal. Every notified person
resolves through the roster, so a login with no roster entry (bot, outside
contributor) is dropped rather than guessed.
"""
