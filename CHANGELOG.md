# Changelog

## 2.0.0

- Initial public version targeting Muse2API v1.6.18.
- Added async image tasks with idempotency-key retry, video create/poll/content flow,
  4–30 second durations, six video aspect ratios, reference video edit/extend modes,
  and multi-reference image/video/audio/document support.
- Added SQLite-backed per-chat settings/history and a persistent media job queue
  that survives restarts and avoids unsafe video resubmission.
- Added per-user rate/concurrency limits, streamed chat replies, vision chat,
  group chat opt-in, menus, settings, job history and status diagnostics.
- Added streaming response edits, long-message splitting, media album batching,
  and Telegram upload fallback/document fallback.
- Added Docker Compose bundle with pinned Muse2API source, shared auto-generated
  API key bridge, health check, persistent volumes and local Bot API/proxy options.
- Added Docker registry/APT mirror build arguments, offline unit tests and CI.
- Changed the bundled Muse2API default port from 18610 to 10625 (default
  `10625:10625`). `MUSE2API_HOST_PORT` and `MUSE2API_PORT` are now separately
  configurable; the Muse2API uvicorn command, bot API base and healthcheck follow
  `MUSE2API_PORT`.
- Added automatic Muse cookie import: a read-only `cookie-inbox/` folder is
  scanned at startup and periodically, and private-chat `.txt`/`.json` files or
  pasted cookie strings are imported via the Muse2API admin API. Imports are
  idempotent by label (add or update), tracked by cookie hash in SQLite, exposed
  through `/cookies` and `/cookies scan`, and can delete the Telegram message
  after a successful import.
- Added an image-prompt output guard so Muse returns one image attachment instead
  of avatar candidate choices. Image text-only/refusal failures now write
  `debug-text-only.json` / `debug-refusal.json` to the Muse2API data volume for
  DOM diagnosis.
