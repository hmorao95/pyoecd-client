# CLAUDE.md

This project's agent instructions live in [AGENTS.md](AGENTS.md). Read and follow
them.

@AGENTS.md

Key reminders for this repo:

- Run the full quality gate before committing (see AGENTS.md).
- Branch, open a PR, squash-merge when CI is green.
- Commit as the repository owner.
- The OECD allows 60 downloads an hour per address and blocks an address that
  sends more; the client counts every request. Keep live exploration to a
  handful of requests; the test suite never touches the network.
- Never try to get past a bot challenge; the client raises
  `BotChallengeError`.
- A wrong number of key dimensions comes back as HTTP 403 with a plain-text
  reason; it is not a ban.
- Releases bump the version in `pyproject.toml`, `CITATION.cff`, the README
  citation and `uv.lock` together; publishing a GitHub release uploads to
  PyPI (`publish.yml`).
- Citation and data terms: keep `CITATION.cff`, the README citation and the README
  "Data and terms" section up to date; commit or ship nothing that the OECD's terms forbid redistributing.
