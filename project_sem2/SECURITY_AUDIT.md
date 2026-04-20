# Security Audit — `app.py` and `utils/security.py`

This audit covers the Flask backend (`app.py`) and the password / identifier
hashing helpers (`utils/security.py`), with incidental references to
`config.py`, `database/init_db.py`, `utils/hash_generator.py`, and templates
where they interact with the two audited files. Scope: educational Indian
EVM-style voting prototype, SQLite + Flask.

Severity is informal: **High** = exploitable in the current threat model,
**Medium** = meaningful weakening of a stated control, **Low** = hardening
or defense-in-depth.

Findings marked **Fixed** are implemented in this same PR. Findings marked
**Noted** are deliberate trade-offs for an educational prototype and are
recorded here so you can defend the choice (or fix later).

---

## Summary

| # | Finding | Severity | Status |
|---|---------|----------|--------|
| 1 | Aadhaar stored as unsalted/unpeppered SHA-256 | High | Fixed |
| 2 | `Votes.timestamp` + `VoterElectionStatus.voted_at` are identical per-second → deanonymization | High | Fixed |
| 3 | Audit endpoint echoes stored timestamp → deanonymization primitive | High | Fixed |
| 4 | Vote hash (receipt) transmitted in GET redirect URL → leaks via history, referer, and server logs | High | Fixed |
| 5 | Voter login allows user-enumeration via timing side channel | Medium | Fixed |
| 6 | CSRF failure redirects to `request.referrer` (user-controlled) | Medium | Fixed |
| 7 | Lockout key scoped per-(identifier, IP) → trivially bypassed by distributed stuffing | Medium | Fixed |
| 8 | Strong-default guard does not enforce `DEBUG=False`, `SESSION_COOKIE_SECURE=True`, or an Aadhaar pepper | Medium | Fixed |
| 9 | No HSTS header even when running behind TLS | Low | Fixed |
| 10 | Audit endpoint returned timestamp and did not validate hash shape (probing, SQL-wildcard-free but noisy logs) | Medium | Fixed |
| 11 | Admin credentials compared against env strings; no session rotation on privilege change | Low | Noted (partial) |
| 12 | `sqlite3.connect(DB_PATH)` per-request + long transactions; no `ProxyFix` wrapper even though `TRUST_PROXY_HEADERS` exists | Low | Noted |
| 13 | `Voters.has_voted` is a global boolean but the system supports multiple elections per voter — it only tracks the *first* election voted | Low | Noted |
| 14 | Demo seed data uses default password `password123` for 100 accounts | Medium | Noted (demo-only; gated behind `SEED_DEMO_VOTERS`) |

---

## 1. Aadhaar stored as unsalted SHA-256 — **High, Fixed**

`utils/security.py` shipped:

```1:17:utils/security.py
import bcrypt
import hashlib


def hash_password(plain_password: str) -> str:
    """Hash a password using bcrypt."""
    return bcrypt.hashpw(plain_password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
```

The `hash_identifier` helper used unpeppered `SHA-256` of a 12-digit Aadhaar.
The full Aadhaar keyspace is 10¹² ≈ 2⁴⁰. SHA-256 is a fast hash; a commodity
GPU computes ~10¹⁰ SHA-256/s. The entire keyspace is exhausted in
**well under a minute** if the `Voters` table ever leaks, reversing every
Aadhaar hash to the original 12-digit number.

**Fix.** Replaced with HMAC-SHA256 using a server-side pepper
(`IDENTIFIER_PEPPER` env, falls back to `AADHAAR_PEPPER`, then
`FLASK_SECRET_KEY`). The pepper never touches the DB, so a DB-only leak
no longer enables brute-force reversal. Strong-default mode now *requires*
`IDENTIFIER_PEPPER` to be set. A `hash_identifier_legacy` helper preserves
backwards compatibility for rows hashed before this change so duplicate
detection in `/register` still works across old+new rows.

**Residual risk.** Storing Aadhaar in any form in an educational prototype
is questionable. A stronger posture is not to store it at all — verify
format on registration and discard. The project's stated requirement
(uniqueness across voter accounts) can be met with a deterministic MAC
against an external HSM or server-side key; the HMAC here is the minimum
defensible form.

---

## 2. Vote-anonymity break via correlated timestamps — **High, Fixed**

Pre-fix, `vote()` wrote both rows with the same per-second timestamp and
inside the same transaction:

```882:900:app.py (pre-fix)
timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
...
conn.execute("INSERT INTO VoterElectionStatus (voter_id, election_id, voted_at) VALUES (?, ?, ?)",
             (voter["id"], election_id_int, vote_timestamp))
conn.execute("INSERT INTO Votes (candidate_id, vote_hash, timestamp) VALUES (?, ?, ?)",
             (candidate_id_int, generated_hash, vote_timestamp))
```

`Votes` is supposed to be anonymous — the schema deliberately omits
`voter_id`. But `Votes.timestamp` and `VoterElectionStatus.voted_at` are
byte-for-byte identical at 1-second resolution. Anyone with database read
access (backup dump, admin, DB-injection, misconfigured log shipping) can
join the two tables by timestamp and, for any second with exactly one vote
inserted, immediately recover the `(voter_id, candidate_id)` pair.

For low-traffic elections (common in this educational scenario) *almost
every* second has at most one vote, so this effectively recovers the
complete voter-to-ballot mapping.

**Fix.**

- `Votes.timestamp` is coarsened to **UTC date only** (e.g. `2026-04-20`),
  so many votes share the same value and the primary-key insertion order
  is the only remaining correlation signal.
- `VoterElectionStatus.voted_at` keeps per-second resolution for
  operational auditing (it's a private table tracking *that* a voter
  participated, not *how*).
- The write is wrapped in `BEGIN IMMEDIATE` so concurrent inserts are
  serialised by SQLite (stronger than the default deferred transaction).

**Residual risk.** Insert order in `Votes` still correlates with the
order of `VoterElectionStatus` writes. In a production system this would
be addressed by batching / randomising vote row ordering, or by splitting
the tables across trust domains. It is documented but not fixed here to
keep the educational data model readable.

---

## 3. Audit endpoint echoed the stored timestamp — **High, Fixed**

```38:41:templates/audit.html (pre-fix)
<strong>Verified:</strong> Vote hash exists.<br>
<strong>Timestamp:</strong> {{ result['timestamp'] }}
```

Anyone who obtains or guesses a vote hash (e.g. an attacker who saw a
voter's browser history / screen / leaked log containing the old
`?vote_hash=…` redirect URL — finding #4) could submit it to `/audit` and
read back the exact second the vote was cast. Combined with finding #2
this becomes a one-step deanonymization: take hash → get timestamp →
join to `VoterElectionStatus`.

**Fix.** Audit endpoint now returns only a boolean "exists / not found"
and validates that the submitted value is a 64-char lowercase hex string
before running the DB query. No timestamp, no other fields are revealed.

---

## 4. Vote receipt (hash) leaked in redirect URL — **High, Fixed**

After casting a vote the app redirected to:

```
/vote?election_type=Lok%20Sabha&constituency=…&vote_hash=<SHA256>
```

That URL:

- is stored in the browser history,
- is sent in the `Referer` header to any third-party asset the page loads
  (Bootstrap CSS, Chart.js in the admin flow, party-symbol SVGs),
- is recorded verbatim in reverse-proxy / access logs,
- is auto-completed by browsers in the address bar.

The audit page's "Verify" link additionally embedded the hash into a
second GET URL (`/audit?hash=…`), compounding the leak.

**Fix.**

- Removed the `vote_hash` query parameter. The hash is now placed in the
  voter's server-side session as `last_vote_hash` and displayed once on
  the next GET of `/vote`, then popped.
- The "Open Audit Page" button uses `rel="noreferrer"` and no longer
  carries the hash.
- `/audit` no longer accepts the hash via GET (query string → history /
  referer / logs) — it is POST-only. The submitted hash is also not
  re-rendered into the form's `value=` attribute to keep it out of the
  back-button / autocomplete cache.
- `Cache-Control: no-store` was already set for authenticated responses,
  which prevents `/vote` HTML containing the receipt from being cached
  by intermediaries.

---

## 5. Voter login user-enumeration via timing — **Medium, Fixed**

Pre-fix:

```628:638:app.py (pre-fix)
if voter and verify_password(password, voter["password_hash"]):
    ...
_record_failed_login(attempt_key)
flash("Invalid voter ID or password.", "danger")
```

When `voter is None` the bcrypt `checkpw` was skipped entirely, so the
"unknown EPIC" response returned in a handful of ms while "known EPIC +
wrong password" took ~100 ms (bcrypt with cost 12). An attacker can
enumerate which 12-character EPIC IDs exist in the database by measuring
response time — no lockout is triggered since the user doesn't exist.

**Fix.** `dummy_verify_password()` performs a bcrypt compare against a
fixed dummy hash when the lookup misses, so both branches take
comparable time. The lockout tracker still records the failure.

**Residual risk.** bcrypt timing is itself variable by a few ms; this
equalises the dominant component but is not a cryptographic guarantee.
For the stated threat model it is adequate.

---

## 6. CSRF failure redirect honored `request.referrer` — **Medium, Fixed**

```211:212:app.py (pre-fix)
return redirect(request.referrer or request.path or url_for("login"))
```

`request.referrer` is fully attacker-controlled. While Flask's `redirect`
emits a `Location:` header and same-origin restrictions on redirects are
advisory, this made it trivial to craft phishing flows:

1. Attacker hosts `attacker.example/look-like-evm`.
2. Sends user a link to that page, which auto-submits a cross-site form
   with a missing CSRF token to the legitimate EVM app.
3. The app flashes "invalid token" and redirects the browser right back
   to `attacker.example/look-like-evm`, preserving the illusion.

It also meant the CSRF-failure page varied by `Referer`, which is
user-controlled and therefore an open-redirect primitive from the user's
point of view.

**Fix.** Always redirect to `url_for("login")` on CSRF failure.

---

## 7. Lockout key scoped (role, identifier, IP) — **Medium, Fixed**

The in-memory lockout dictionary keys by `role:identifier:client_ip`. A
distributed attacker with 50 source IPs gets `50 × LOGIN_MAX_ATTEMPTS`
attempts per window against a single account before anything triggers.

**Fix.** A second parallel key `id:{role}:{identifier}` (IP-independent)
is checked and incremented on every failure. A single account is locked
after `LOGIN_MAX_ATTEMPTS` failures total, regardless of source. The
IP-scoped key stays as-is to catch horizontal enumeration across
accounts from one IP.

**Residual risk.** Both counters are process-local dicts. Behind any
multi-worker deployment (gunicorn, uwsgi, multi-pod) lockouts are
partitioned per worker. For production, move this to Redis or the
database. Documented; not fixed here.

---

## 8. Strong-default mode didn't cover `DEBUG`, `SESSION_COOKIE_SECURE`, or a pepper — **Medium, Fixed**

`ENFORCE_STRONG_DEFAULTS` only rejected the default `SECRET_KEY` and
default admin creds. Nothing stopped an operator from deploying with
`FLASK_DEBUG=1` (Werkzeug debugger / PIN-bypass RCE historically) or with
an HTTP-only session cookie.

**Fix.** Strong-default mode now additionally requires:

- `FLASK_DEBUG=0`,
- `SESSION_COOKIE_SECURE=1`,
- `IDENTIFIER_PEPPER` set to a non-empty value.

Each emits an explanatory `RuntimeError` at startup.

---

## 9. No HSTS — **Low, Fixed**

The security-headers block set X-Frame-Options / nosniff / Referrer-Policy
/ Permissions-Policy / CSP, but no `Strict-Transport-Security`. For a
public deployment behind TLS this leaves a TLS-stripping window on first
visit.

**Fix.** Added `HSTS_ENABLED` (default off; must be enabled explicitly
because this project may be served over plain HTTP in a classroom) and
`HSTS_MAX_AGE` (default 1 year) config. When enabled, emits
`Strict-Transport-Security: max-age=…; includeSubDomains`. Also added
`Cross-Origin-Opener-Policy: same-origin` and
`Cross-Origin-Resource-Policy: same-origin` as defense-in-depth.

---

## 10. `/audit` didn't validate hash shape — **Medium, Fixed**

While the query was parameterised (no SQLi), accepting arbitrary form
input meant an attacker could spam the endpoint with long strings,
non-hex values, etc., landing in access logs. More importantly, the old
code happily returned the stored timestamp for *any* existing hash — see
finding #3.

**Fix.** `/audit` now enforces `^[0-9a-f]{64}$` before running the
SELECT, returns only a boolean, and shows a "malformed value" message
for anything that doesn't match. Turns a one-shot per request, hash-shape
query into a cheap, structurally-valid lookup.

---

## 11. Admin credentials + session rotation — **Low, Noted**

`ADMIN_USERNAME` / `ADMIN_PASSWORD` are compared against env vars using
`secrets.compare_digest` — that part is fine. Not fixed:

- Admin identity is a single static string; no per-admin accounts,
  no password rotation, no audit log of admin actions.
- On login we call `session.clear()` before setting the new role, which
  does rotate the session dictionary, but Flask's default cookie-based
  session doesn't change the secret, so if an attacker somehow obtained
  the pre-login cookie of a different user they could replay it. Using
  `session.regenerate()` (via Flask-Session or a signed-cookie rotation)
  is the production pattern.

Both are acceptable for an educational prototype given the stated scope;
they are documented here so the limitation is explicit.

---

## 12. Proxy trust + connection handling — **Low, Noted**

`_client_ip()` reads `X-Forwarded-For` only when the direct remote IP is
in `TRUSTED_PROXY_IPS`. Good. However:

- There is no `werkzeug.middleware.proxy_fix.ProxyFix` wrapper. Flask's
  `request.scheme`, `request.host`, and `url_for(_external=True)` will
  return the wrong values behind a reverse proxy, which in turn affects
  `SESSION_COOKIE_SECURE` auto-detection on some proxy setups.
- Each view opens a fresh `sqlite3` connection and relies on `conn.close()`
  scattered across every branch. A missed branch leaks a connection and
  a transaction. Moving to a per-request connection in `@app.before_request`
  / `@app.teardown_request` is the idiomatic fix.

Neither is exploitable on its own — documented for follow-up.

---

## 13. `Voters.has_voted` is misleading — **Low, Noted**

The `Voters` table has a single `has_voted` boolean, but a voter can
legitimately vote once per election (Lok Sabha, Vidhan Sabha, and their
municipal ward — all three). Post-first-vote the flag is set to 1 and
never cleared. Double-voting is correctly prevented by the `UNIQUE(voter_id,
election_id)` on `VoterElectionStatus`; the `has_voted` column is
therefore redundant and also factually wrong for voters who have cast
ballots in *some but not all* of the elections they are eligible for.

Recommended follow-up: drop `Voters.has_voted` and compute participation
status on read from `VoterElectionStatus`. Not touched here to avoid a
schema migration in the audit PR.

---

## 14. Demo seed credentials — **Medium, Noted**

`database/init_db.py` seeds 100 demo voters with a single shared
`password123` bcrypt hash. This is only enabled when `SEED_DEMO_VOTERS=1`
(which defaults to `DEMO_MODE`, which defaults to `False`), and the
`ENFORCE_STRONG_DEFAULTS` path will refuse to boot with default admin
creds, so this is gated — but it's worth flagging because any production
operator who flips `DEMO_MODE=1` for local testing inherits 100 accounts
sharing one weak password.

No code change; recommend adding a conspicuous banner in the README /
startup log when demo seeding is active. (Out of scope for this PR.)

---

## Non-findings / things that are already correct

- All SQL is parameterised; no string formatting into queries. The
  dynamic `where_sql` in `fetch_dashboard_data` builds an SQL fragment
  from a fixed list of column references only — parameters always go
  through `?` placeholders.
- CSRF enforcement is on all state-changing methods (POST/PUT/PATCH/DELETE)
  in a `before_request` handler and uses `secrets.compare_digest`.
- Password comparison uses bcrypt with library-generated salts and
  `secrets.compare_digest` for the admin credential compare.
- `session.clear()` is called on login and logout; logout is POST + CSRF.
- CSP is set with `object-src 'none'`, `frame-ancestors 'none'`,
  `base-uri 'self'`, `form-action 'self'`, and no `unsafe-eval`.
  (`'unsafe-inline'` is only allowed for styles, which is acceptable for
  Bootstrap utility classes.)
- The vote hash generator in `utils/hash_generator.py` includes a 16-byte
  random nonce, so two votes for the same candidate in the same
  constituency on the same day do not collide.
- Flask's Jinja autoescape is on (default) for all rendered templates;
  no `| safe` is used on DB-sourced fields. The dashboard's initial data
  is passed through `| tojson` which correctly escapes for a
  `<script type="application/json">` context.

---

## Recommended follow-up work (out of scope of this PR)

1. Move login lockout state to Redis or SQLite so it survives worker
   restarts and multi-process deployments.
2. Remove `Voters.has_voted` and recompute from `VoterElectionStatus`.
3. Add `ProxyFix` when `TRUST_PROXY_HEADERS=1`.
4. Add `pytest` coverage for: double-vote prevention, lockout counters,
   CSRF enforcement, strong-default startup assertions, and the
   registration duplicate-Aadhaar legacy-hash path.
5. Consider removing Aadhaar storage entirely — validate format, then
   discard.
6. Add a `pip-audit` / dependabot workflow. `requirements.txt` currently
   pins only two packages and transitive pins are floating.
