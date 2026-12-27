# Changelog

## Unreleased

- Add duplicate cookie detection and button-confirmed deduplication via
  `/cookies dup` and the `/cookies` keyboard. Upstream `/admin/accounts` now
  exposes a one-way `sess_hash` (SHA-256 prefix of `hatch_sess`) instead of raw
  cookies so accounts imported from any channel can be matched safely. Only
  identical session tokens are grouped (device-cookie-only matches are never
  auto-merged); each group keeps the longest session expiry (tie-break: tested
  healthy and enabled). Confirmation cards list both the kept and to-be-removed
  accounts (labels, full IDs, expiries), and confirmed removals use the same
  tombstone guard against folder re-import.

- Add button-confirmed cookie account deletion: `/cookies clear` (only confirmed
  invalid accounts, never unconfirmed ones), `/cookies del <label|id>` (specific
  accounts), per-account/cleanup buttons under `/cookies`, and a cleanup button on
  `/cookies test` results. Confirmation cards name each target account's label,
  full account ID and cookie count. Tokens are single-use with a 10-minute TTL,
  restricted to the Cookie admin in private chat. Deleted folder imports leave a
  hash tombstone so unchanged source files are not auto-reimported by periodic
  scans. Registered the cookie router before the menu catch-all so buttons work.

- Add real cookie session validation: imported or updated cookies are tested in
  the background against muse.ai via Muse2API's browser check (non-blocking for
  bot startup and Telegram replies), plus manual `/cookies test [标签]` with live
  progress. Results distinguish `valid`, auth `invalid` (auto-disabled from
  scheduling; auto re-enabled on fresh cookie import), and `unconfirmed`
  (network/timeout errors never disable accounts). Periodic folder scans only
  test added/updated cookies, never `unchanged` ones. Controlled by
  `COOKIE_TEST_ON_IMPORT` and `COOKIE_DISABLE_INVALID`.

- Update bundled Muse2API from official **v1.6.19** to **v1.6.20** (official tag
  only, not unreleased `main` commits). Includes multi-reference viewer image
  isolation (#100), single-image `[图1]`/`@Image1` legend and direct-output rules,
  fair video account rotation and real `weekly_reset` cooldowns (#101/#102),
  `video_daily_budget_exhausted` error recognition, duration-tiered video
  timeouts and `MUSE2API_FIRST_NAV_WAIT` (default 12s). Re-applied all local
  patches (port parameterisation, video acknowledgement/bubble disappearance
  guards, multi-stage chat/search/preface waiting, snapshot replacement, link &
  numbered-list extraction) via 3-way merge; verified 171 Bot tests plus upstream
  regression scripts including real-browser viewer tests.
- Rewrite `scripts/update-upstream.sh` to perform a non-destructive 3-way merge
  that preserves local patches and aborts without touching `vendor/` on
  conflicts (previously it replaced `vendor/muse2api` wholesale and erased local
  fixes).

- Clean up Telegram formatting for Muse answers: unwrap Muse redirect wrappers
  (`https://muse.ai/...?u=…`) to the real target URL, restore `1. 2. 3.` numbers
  and bullets dropped from `<ol>/<ul>` markers, and put a blank line between
  numbered items (verified against real Chromium `<ol><li><p>` markup).

- Wait through Muse's post-tool thinking gap: after a Browser/tool card reports
  completion, the model often stays silent for 10-40s before emitting the answer
  bubble. Idle completion limit after tool use is now 30s (was 8s), and
  '我正在查… / 查到就发你' style progress notices are recognised as prefaces.

- Fix link extraction mutating non-link bubble layout (`BrowserWorking` without
  spaces bypassed tool-card filters). Bubbles without `<a href>` now use native
  `innerText` unchanged, and tool-card matching strips whitespace before
  matching so both `Browser Working` and `BrowserWorking` are recognised.

- Preserve hyperlinks from Muse answer bubbles: inline `<a href>` URLs and
  numeric citation links are extracted into `label (https://…)` / `[n](https://…)`
  in plain text (Telegram renders the URLs clickable; link previews stay off).
- Message splitting avoids breaking URLs across Telegram message boundaries.

- Isolate conversation history, settings and pending locks by Telegram forum
  topic (`message_thread_id`) in addition to `(chat_id, member_id)`. New topics
  start with empty context instead of sharing prior questions from other topics.
- `/ask` is now a standalone one-shot question: it carries no history or system
  wrapper (Muse receives the bare question text) and is not stored in history.
  Plain text / reply messages remain multi-turn with `/clear` to reset.
- Database schema v4 migrates existing `chat_settings` and `messages` in place.

- Generalize tool-card detection beyond fixed labels: any Browser/Search/Shell
  card with step labels such as `Switching… / Open browser` is filtered out of
  prose and tracked as active turn state. Once a tool card is involved, a turn
  never ends while only a preface is visible and uses a longer idle grace period.

- Filter active tool-run cards such as `Browser\nWorking` out of answer prose and
  treat them as busy turn state, so a Browser card followed by slow searching
  cannot end the reply early or leak card labels into Telegram.
- Share `MUSE2API_CHAT_TIMEOUT` (now default 600s) between the bundled Muse2API
  chat deadline and the bot's HTTP read timeout.

- Fix two multi-stage chat bugs: agent search/tool pauses after an opening
  preface no longer end the turn after 0.6s of silence, and revised/re-rendered
  answer bubbles now emit a snapshot replacement (`"snapshot": true` in the SSE
  chunk) so Telegram delivers and stores the answer once instead of twice.
- Chat turns start on a fresh Muse thread so page-side history is not combined
  with the full history already included in the prompt.
- A lone opening preface never counts as a finished answer: if no substantive
  reply follows during an extended idle wait, the bot reports an incomplete
  response instead of pretending the preface is the result.

- Updated bundled Muse2API from v1.6.18 to **v1.6.19**, including 8 MiB inline
  reference-image pre-compression, fast composer rejection detection, weekly
  video quota failover, proxy-diverse delivery retries, completion-claim grace
  handling, and GitHub acceleration settings for update checks.
- Re-applied our video acknowledgement / disappearing-bubble / debugging
  patches on top of v1.6.19 so familiar and arbitrary short replies continue
  waiting for the real video while explicit failures still surface.
- Exposed `MUSE2API_DELIVERY_RETRIES`, `GITHUB_PROXY_PREFIX`,
  `GITHUB_UPDATE_PROXY` and `MUSE2API_GITHUB_TIMEOUT` in Compose and `.env.example`.
- Added upstream v1.6.19 regression scripts to CI.

## 2.1.0

- Restricted Telegram account management to private `COOKIE_ADMIN_USER_IDS`.
  Without this setting, only a one-person private allowlist grants access.
- `ALLOW_GROUP_CHATS=true` and `ALLOW_GROUP_IDS` open selected groups to members
  without opening private chats or group settings. SQLite now separates each
  group member's conversation; existing private history is preserved.
- Chat, vision, images and video share `MAX_CONCURRENT_TASKS` slots (default 2).
  Questions wait up to `CHAT_QUEUE_TIMEOUT_SECONDS` (45 by default). Media stays
  queued in SQLite until a slot opens. `/status` reports shared capacity.
- Fixed premature video failure on Muse progress messages such as “已经开始生成了”.
  Offline tests cover delayed delivery, timeout, refusal, overload and quota errors.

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
