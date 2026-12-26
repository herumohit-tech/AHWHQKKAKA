# XNF CRAFTS - Full Documentation (all processes)

Craftland match console + paid bot plans + shared ID pool + Telegram backup bot.
Stack: Flask + SQLite (WAL), async bot engine, durable job queue, Cloudflare tunnel friendly.

---

## 1. Users & login

1. **Register** (`/register`): username + optional email + password (min 8). Account is created
   **approved immediately** - no admin approval. `registration_open` setting can close signup.
2. **Login** (`/login`): username or email + password. 5 failed tries per IP+username =
   1 minute lockout. Pending/rejected/banned accounts can never sign in.
3. **Roles**: `user` and `admin`. Admin sees the admin panel (`/admin`).
4. **Account page** (`/account`): change password.
5. Admin can: create admins (`/admin/admins`), promote/demote, ban/unban, reject,
   delete a user (all their records are purged), reset a password.

---

## 2. Plans & payments

### Plans
| Plan | Default price | What it gives |
|---|---|---|
| Green Name | ₹500 | 1800 IDs, rotation, 60k task, no map likes |
| Green Name with Likes | ₹700 | Same + map likes |
| Likes Upgrade | ₹200 | Turns a running Green Name plan into a Likes plan |

Prices, IDs per plan, rotation hours, point target are all editable in Admin -> Settings.

### Buy flow (what actually happens)
1. User presses **Buy** on `/plans`.
2. `POST /plans/buy` creates an `orders` row (status `pending`, 10-minute window).
3. A FamPay/FamGateway payment order is created and the user is taken to the payment page
   (`/pay/<id>`), where the QR is shown.
4. The QR is **the gateway's QR** when available (downloaded and cached on our server).
   If the gateway image endpoint is down, the same UPI intent is rendered locally
   (`segno`) so a QR is always visible. Each payment gets its own QR.
5. **Verification happens on the order, not the image** - 3 layers:
   - `verify-order.php` (authoritative, server-to-server)
   - public `checkout-status.php` (same state as the gateway page)
   - **webhook** `POST /webhook/famgateway` with HMAC-SHA256 (`X-FamGateway-Signature`,
     key = FamPay API key) - catches late payments too
6. On success the order becomes `paid`, the entitlement (`entitlements` row) is created and
   1800 IDs are assigned from the pool.
7. QR is valid 10 minutes; after that the page shows **FAILED**. A late payment still
   activates the plan through the webhook.
8. Admin can resolve a pending order manually: Orders -> pending table -> enter UTR -> **Paid**.

### Upgrade / extension
- **Upgrade to Likes** (₹200): if a plan is active, `has_like` becomes 1 - likes start on the
  running bots within 30 seconds, no stop/start. If the plan finished meanwhile, a new likes
  plan is started so the payment is never lost.
- Admin -> user detail -> **Extend plan**: active plan gets +60k points, or a new plan starts
  from the last plan.

---

## 3. IDs & the shared pool

### Adding IDs (pool)
- Admin uploads IDs at `/admin/pool` (JSON or TXT: `uid password` per line).
- IDs are **not added immediately**: they go to `pending_ids` and are JWT-checked first
  (50 threads by default, `id_check_workers` setting). Only IDs whose JWT works enter the pool.
- IDs without a JWT are deleted and written to the **`dead_ids` blocklist** - if the same ID is
  uploaded again it is skipped automatically. Admin can Unblock a UID from the pool page.
- Upload size limit: 200 MB.

### Assignment
- A plan user holds **1800 IDs** (`pool_user_total`), pulled from `id_pool` into `bot_accounts`.
- The pool is reconciled first: a pool row whose UID already exists in any bot account is
  marked assigned (this prevents "pool has IDs but no IDs available").
- Refill tops up to the full 1800: on purchase, on Start, from the Refill button, and by the
  background monitor every 60 seconds.

### Rotation (why 600 at a time)
- Every 8 hours (`rotation_hours`) a new group of 600 plays: group 1 -> 2 -> 3 -> 1 ...
- 1800 / 600 = 3 groups, 3 rotations a day, one ID plays ~6-8 hours a day - this keeps Garena
  auth rate limits away.
- Before a group starts it is JWT-verified; dead IDs are replaced from the pool.
- While a group plays, the next group is verified in slices so the switch is instant.

### Points & completion
- **3 successful bot matches = 1 point** (global rule). `matches_joined` is still counted atomically per match (`+1` per match), and points are calculated as `total_matches / 3`.
- Points = (sum(matches) - baseline + carried) / 3. They never reset on Stop/Start/Map change/upgrade.
- At **60,000 points**: CONGRATULATIONS, run stops, log `THE 60K POINTS DONE`, IDs go back to
  the pool, the page locks again and a new plan is needed.
- Example: 600 bots × 3 matches each = 1800 matches = **600 points**. With replacements/rotation, bots continue across rounds so progress keeps accumulating toward the target.

### JWT checking (automatic everywhere)
| Where | When |
|---|---|
| Upload verification | immediately, before an ID is added |
| User's 1800 IDs | continuously; each ID at most 1 hour apart |
| Pool IDs | every 3 hours (auto check) |
| Rotation | next group before it plays |
| Runner | on a login failure, verified instantly |

Delete policy: an ID is deleted only on a clear invalid answer
(`INVALID_INPUT`, `invalid_client`, `account not exist`, 401/403, banned, or
`JWT not found` when not throttled). `429`/timeout/connection never deletes.

---

## 4. Bot engine

- Login (OAuth + MajorLogin) -> TCP match server -> UDP handshake -> join (`cmd=176`).
- One MajorLogin session is reused for many matches (30 min TTL).
- Parallel login cap `XNF_LOGIN_CONCURRENCY` (25), handshake cap `XNF_JOIN_CONCURRENCY` (45);
  the handshake slot is released the moment `cmd=176` confirms, so 1000+ bots can be in
  matches at once.
- Login pacing 0.02s min / 0.04s start / 0.50s max, 429 backoff 4-30s (2s dedup).
- Retries: at least 5 per ID with 2s-25s progressive backoff; 429s retry practically forever.
- A login circuit only opens on upstream outages (5xx/timeouts), never on one account.
- Likes: sent after a successful join for Likes plans (or admin). Likes counter is stored in
  the DB (`likes_total`) and never resets.
- Every match increments points atomically in the DB.

---

## 5. Queue & workers

- Every run is a durable job (`match_runs` + `job_payloads` + `job_tasks`).
- Embedded worker capacity: 50 jobs (`XNF_EMBEDDED_CAPACITY`) -> up to 50 x 600 bots.
- Jobs are leased with heartbeats. If a process dies, the lease expires and the job is
  retried (max attempts `XNF_JOB_MAX_ATTEMPTS`, default 5).
- Admins can run many maps at once (`/bots/start-multi`), each map = its own job with its own
  60k task and its own Likes yes/no.
- Members have one active job; admins many.

---

## 6. Admin panel

- **Overview**: members, IDs, bots in match/online/banned, live sessions (only currently
  running maps), latest bot logs (clearable), recent activity.
- **Users**: one list, plan buyers first, badges (Green Name User / Green Name + Like User).
- **User detail**: plan card (points, likes sent, map, group, extend/upgrade), session
  start/stop, JWT check, refill, live logs, ban/unban/reject/delete/promote.
- **Map codes**: plan users' map tasks - Pending / Running / Completed.
- **ID Pool**: bulk upload (JWT verified), stats, check buttons with live timer/progress,
  re-check available, purge invalid/banned, active plan users with likes, dead-ID unblock.
- **Orders**: confirmed payments, pending/expired QR (with manual UTR resolve), plans table.
- **Backup**: send backup now, restore from file, last backup only.
- **Support tickets**, **Settings**, **Activity log**.

---

## 7. Telegram backup bot

- Sends the database backup (zip: DB + summary JSON) to the admin DM, a second admin and the
  group every 6 hours (`backup_interval_hours`).
- Buttons (blue): **Backup User Data** / **Upload User Backup** - the second accepts a
  .db/.zip document and restores it.
- Only the configured admin chat IDs get answers; the group only receives backups.
  Messages are bold+italic.

---

## 8. Support tickets

- User submits subject + UTR + problem (`/support`).
- 3 tickets per day per user, day resets at 04:00.
- Admin resolves / closes / re-opens and writes a reply (`/admin/tickets`).

---

## 9. Maintenance mode

- Admin Settings -> Maintenance mode checkbox + editable message.
- Non-admin visitors get the animated maintenance page (auto refresh every 20s).
- Open pages reload themselves within 15s (`/api/site-state` poll) - live switch.
- Admins can still browse and sign in.

---

## 10. Automation schedule (what runs by itself)

| Every | What |
|---|---|
| 2-3s | dashboard stats/logs polling |
| 30s | likes refresh for upgraded plans |
| 60s | pool monitor: refill, rotation, plan completion, order expiry |
| 60s | JWT sweep: 80 IDs of the user with the oldest check |
| 3h | full pool JWT check |
| 6h | Telegram backup |
| 8h | 600-ID group rotation |

---

## 11. Deployment

- Pterodactyl: upload `XNF_CRAFTS_DEPLOY.zip` to `/home/container`, unarchive,
  Startup Command `bash start.sh` (or `python main.py`), Python egg.
- `.env` in the deploy root (see `.env.example`): FamPay key/base URL, public URL,
  Like API, login/join concurrency, intervals, worker capacity.
- Public site URL setting is needed for the payment webhook
  (`https://your-domain/webhook/famgateway`).

## 12. Security

- Sessions signed with `instance/secret_key`; CSRF token on every form; webhook exempt with
  HMAC verification.
- Admin-only routes, owner-scoped DB updates, dead-ID blocklist, login throttling.
- Secrets (FamPay key, bot token) are only stored in the DB / .env, never rendered.

## 13. Troubleshooting

- **429 / JWT not found everywhere**: Garena throttling - not the IDs. Lower login
  concurrency, wait, the engine retries automatically.
- **Playing 0 right after Start**: bots are still logging in; the first joins take a minute.
- **QR not showing**: gateway image endpoint down -> local QR is used automatically.
- **"No IDs available"**: pool empty or all IDs already in accounts -> upload fresh IDs.
- **Exit 128 on the panel**: container/egg problem, not the app.
