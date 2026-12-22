# Third-party notices

## Muse2API

- Project: https://github.com/czg86389-hub/muse2api
- Pinned in this project: **v1.6.18** (commit `82576f3c967d7fac06b0d92c693d6d31ea508748` at the time of vendoring)
- License: MIT
- Location: `vendor/muse2api/` (source build context for Docker Compose)
- License copy: `vendor/muse2api/LICENSE` and `licenses/muse2api-LICENSE`

Muse2API is included so `docker compose up -d --build` can start both the API
gateway and the Telegram bot from one repository. Its `README.md`, `LICENSE`
and other upstream files are preserved in `vendor/muse2api/`. Local build-only
changes are limited to Docker network robustness: an optional `PYTHON_BASE`
build argument, an optional `APT_MIRROR` build argument, and an apt retry/timeout
configuration file. Functional upstream Python code is unchanged.

## muse2api-tg-bot (original bot)

- Project: https://github.com/zam1238/muse2api-tg-bot
- License: MIT
- Copyright: 2026 zam1238
- License copy: `licenses/muse2api-tg-bot-LICENSE`
- This project reimplements the Telegram workflow and adds current API support,
  persistence, queueing and deployment. It is not a copy of the original bot,
  but its feature set and Chinese command conventions were used as references.

## Python dependencies

Runtime and test dependencies are pinned in `requirements.txt` and
`requirements-dev.txt`. Their own licenses apply.
