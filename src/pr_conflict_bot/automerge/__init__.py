"""Autonomous review → QA → test → conflict-resolve → merge → notify pipeline.

Active for non-excluded repos in `automerge_enabled_orgs`. A single ordered flow
where any step can veto, and every veto is a safe no-merge that hands the PR to a
human with the reason. Composes the existing hardened building blocks
(git_ops / verify / llm / the QA review) and adds the genuinely-new pieces:
approve+merge (github_api), the merge bar (policy), and people-notification
(the notify unit).
"""
