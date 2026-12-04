# Phase 8: Security (customers, the vendor side and the shop site)

Status: planned 2 December 2026 and re-cut the same day into nine bigger slices (D100). Place this file at
`docs/security_plan.md`. It is the single list of Phase 8 slices; `docs/STATUS.md` says which one is current.

**Why now.** The shop will hold real customer names, phones, addresses and order history, and the staff
screens move money (refunds, cash, credit). Phase 7 proved the server runs; Phase 8 proves it can be trusted
with real data. Phase 8 runs first, in order. Brand, catalogue and design slices need no live data, so they
may be interleaved **after Slice 61**; the production build, the live Razorpay account and the soft launch
wait for **Slice 65 (the gate)**: **no live customer data enters the site before the gate is passed**. The
old "Phase 8 (later)" of the build plan (pan-India shipping, subscriptions, loyalty, AI) is **Phase 9**.

Everything here about money, stock, security or login is **REVIEW CAREFULLY**. This is a technical map, not
legal advice: the DPDP texts and the tax retention periods go to the CA or a lawyer.

**How the slices are cut.** One slice is one coherent piece of work that is easy to follow in git: one prompt,
two at most when it truly cannot fit (`docs/working_rules.md` rule 3). Each slice ends with its own mutation
file on the exact security lines it touched (rule 12).

## 1. What is already in place (read from the repo on 2 December 2026)

- OTP codes stored as an HMAC, 5 wrong attempts and 5 requests per phone per hour counted in the database
  (`apps/accounts/otp.py`); per-IP limits of 20 OTP requests, 20 signups and 30 password failures an hour in
  the cache, failing open (`apps/core/ratelimit.py`); a per-account password throttle.
- Razorpay webhook: HMAC-SHA256 over the raw body with `hmac.compare_digest`; money is recorded only from a
  verified webhook or a server-to-server fetch (D77).
- A Content-Security-Policy with a fresh nonce per request and a Permissions-Policy (D93); HSTS at one hour
  (raised after the soft launch); secure session and CSRF cookies; production settings refuse DEBUG and a
  placeholder `SECRET_KEY`.
- Staff and shop sessions are separate cookies (D99); staff rights come from an owner-editable capability
  matrix (D75); an `AuditLog` writes one row per change (D44); the stock ledger is append-only.
- Product photo uploads check extension, size and content; Sentry runs with `send_default_pii=False`; backups
  are encrypted with `age` and a restore test exists (D96, D97); CI runs ruff, mypy and pytest.

## 2. Gaps and risks found by a first read (Slice 57 confirms or removes each one)

1. `/admin/` is at the default path and staff have a password only, no second factor.
2. No per-phone daily SMS cap and no shop-wide SMS budget guard: the per-IP limit does not stop a spread of
   many addresses, and every SMS costs money.
3. No security event trail: failed logins, lockouts, staff sign-ins and permission denials are not collected in
   one place, so an attack would be invisible.
4. No proof that every route checks who may open it, and no proof that each customer object route checks
   ownership (orders, addresses, invoices, payment returns, credit, notifications).
5. CI has no dependency audit, secret scan or code scanning, and the repo is public.
6. Privacy duties are not built: policy and notice pages, recorded consent, data export, deletion that keeps
   tax invoices, retention jobs, a grievance contact.
7. The server backup token can delete backups (D98 known limit).
8. CSV exports and staff screens print customer-typed text: spreadsheet formula injection and stored XSS need a
   deliberate check. The invoice PDF is built from HTML: it must never fetch a URL or a local file.
9. Alpine needs `'unsafe-eval'` in the CSP (open item).
10. Business-logic abuse: unpaid orders hold stock for the reservation window (an attacker can hold the
    shelves), coupon and COD abuse, order floods by bots.
11. Pages with personal data must never be cached by Cloudflare or a browser shared cache.
12. Denial of service by cheap requests: search, pagination size, upload and request size, long-running
    queries.

## 3. The slices

### Slice 57: Route inventory, security audit and customer data access (customers)

The base for everything else. Delivers: `apps/core/route_access.py` (every URL route with its access class:
public, customer, customer-owned object, staff with a named capability, admin, webhook, health; whether it
changes state; its rate-limit scope; whether it is CSRF-exempt), a test that walks Django's URL resolver and
**fails when a route is not in the inventory** or an entry is stale, an anonymous-access matrix (protected
routes never answer 200 to a guest and never 500), a customer-on-staff-route matrix, a staff-without-capability
matrix, a check that the only CSRF-exempt views are the allowed ones, a check that state-changing routes refuse
GET, one cross-customer test per customer-owned object route (customer B gets a plain 404 for customer A's
order, order group, address, invoice PDF, payment return, credit page and notification, and A still gets 200),
fixes for every route that fails, and `docs/security_audit.md` (the table, the findings, the status of each gap
in section 2). Findings too large for this slice are named with the slice that fixes them.

### Slice 58: Customer login, OTP, sessions and account protection (customers)

Per-phone daily SMS cap and a shop-wide daily SMS ceiling with a stop switch and an owner alert; back-off
after repeated failed attempts; identical answers whether a phone exists or not (no account enumeration on
login, signup, reset and OTP); reset and OTP tokens single-use, short-lived and constant-time compared; a
password rule that also refuses the phone digits and the shop's own name; session rotation at login, logout
and password change; customer idle timeout and absolute lifetime; "sign out everywhere"; OTP re-verification
before changing the phone, email, password or default address; a notice (SMS or email) after each such
change; a guard against recycled phone numbers; open-redirect check on every `next` parameter.

### Slice 59: The vendor side: staff and owner accounts

TOTP two-factor for every account that can open `/admin/` or `/staff/` with ten one-time recovery codes (the
owner adds the library before the slice); the admin path from `ADMIN_URL_PATH` instead of `admin/` (and no
mention in `robots.txt` or the sitemap); staff idle timeout (30 minutes) and absolute lifetime (12 hours);
per-account and per-IP limits on the staff login; forced password change for a new staff account; a sign-in
and lockout trail; every permission denial, role and capability change, export and cost-price upload written
to the audit trail; the capability matrix reviewed against the real jobs (packer, delivery, cashier, manager,
owner) and the unused rights removed; separation of duties: a refund, cash adjustment or credit-limit change above a threshold needs a second person (with the owner alone it is allowed but emails the owner), and a staff-placed order cannot be refunded or cash-reconciled by the same account.

Delivered as Slice 59 (D103) and Slice 59b (D104): the capability matrix, the admin lockdown, owner protection and separation of duties are the 59b half.

### Slice 60: Orders, payments and abuse protection (shop)

Webhook replay, duplicate and out-of-order events re-proved; an alert when the paid amount differs from the
order total; refund limits; a COD cap for a customer with no delivered order (a number in `ShopSettings`); a
velocity limit on orders per phone and per address per day; a cap on how much stock one customer can hold
unpaid and a shorter hold for new customers (the shelf-hoarding attack); coupon abuse limits; race tests on
the last unit and the last coupon use; a bot-check hook (Cloudflare Turnstile) at OTP request and checkout
that is **off** until production sits behind Cloudflare; a review that no amount, price, discount or GST value
is ever read from the browser.

### Slice 61: Web application hardening (site)

The full header set (Referrer-Policy, Cross-Origin-Opener-Policy, `frame-ancestors`, `X-Content-Type-Options`),
`Cache-Control: private, no-store` on every page with personal data (account, checkout, orders, staff) so no
cache can hold it, cookie flags re-checked, a CSRF review of every POST, a test that runs Django's deployment
check against the production settings, safe CSV exports (a cell starting with `=`, `+`, `-` or `@` is
neutralised) and safe CSV imports (size, row and encoding limits), output-escaping tests for every place
customer text is printed (staff screens, invoice, notices, emails), the invoice PDF renderer given no network
or file access, re-encoding of uploaded photos with metadata stripped, bounded pagination and search cost,
a plain error page with no detail, the host header and `ALLOWED_HOSTS` behaviour, and the Alpine CSP build
instead of `'unsafe-eval'` when it can be done safely (otherwise it stays an open item with its reason).

### Slice 62: Privacy by design (DPDP)

Privacy policy, terms and cancellation pages from the owner's answers; a `ConsentRecord` (purpose, text
version, time, channel, withdrawn at) so consent can be proved; marketing messages need their own unticked,
withdrawable consent; a grievance officer page; the notice linked from signup and checkout; a customer
downloads their own data; a customer asks for deletion and the account is anonymised while GST invoices and
payments keep what the tax law requires (years confirmed by the CA); nightly retention jobs (OTP rows, send
logs, search words, old carts, inactive accounts) with the periods stored as data; log and Sentry scrubbing so
no phone, address, OTP or token ever leaves the server; a data map (what is stored, why, how long, which
processor sees it, in which country). The texts go past the CA or a lawyer before launch.

### Slice 63: Secrets, supply chain, detection and incident response (shop)

A written rotation procedure for every key (Django secret, Razorpay, MSG91, Brevo, R2, Sentry, age); a
write-only backup token or a bucket lock so a stolen server token cannot erase history (checked against what R2
offers at that time); invoices and any customer file only in a private bucket with short-lived links; an ADR
on field-level encryption of phone and address (default: no, with reasons); CI steps for `pip-audit`, a secret
scan and CodeQL, Dependabot configuration, ruff security rules (`S`) switched on with a reviewed ignore list,
Docker base images pinned; one security event log (failed-login spikes, OTP spikes, SMS ceiling reached,
webhook failures, 403 spikes, refund and export events) with owner email and Sentry alerts;
`docs/incident_runbook.md` (take offline, rotate, preserve logs, who to tell, the DPDP breach timeline, a
breach register) and one key-rotation drill.

### Slice 64: Production infrastructure hardening (repo half)

nginx `limit_req` and `limit_conn` on login, OTP, search and checkout, request-size and timeout limits, no
server version in headers; containers run as a non-root user with a read-only root file system where possible;
`unattended-upgrades`, fail2ban for nginx and the firewall by Cloudflare ranges written as a runbook checklist;
the SSH route (fixed address or VPN); Cloudflare settings (Full strict, WAF rules, Turnstile, cache rules that
bypass personal pages) written as a checklist; a disaster-recovery page (what to do if the server is lost).
The server and Cloudflare actions themselves are owner tasks.

### Slice 65: Verification and the Phase 8 gate

OWASP ZAP baseline against staging, a headers and TLS scan, a manual walk through the inventory, a
second-person code review of authentication, payments and permissions (a friend developer or a paid test,
the owner's choice), fixes, the gate checklist below signed in `docs/security_audit.md`, and the plan to raise
HSTS in steps after the soft launch.

## 4. The Phase 8 gate (what "done" means)

1. Every route is in the inventory and the inventory test passes.
2. Every customer-owned route has a passing cross-customer test.
3. Staff and admin need two-factor; the admin path is not `/admin/`.
4. An SMS ceiling exists and a mutation proves it.
5. Privacy notice, consent records, data export, deletion and the retention jobs work and the CA has seen the
   texts.
6. No secret, phone, address or OTP appears in Sentry or the logs (test plus a manual check on staging).
7. CI fails on a known-vulnerable dependency or a leaked secret.
8. The incident runbook exists and its key-rotation drill was done once.
9. The ZAP baseline and the headers scan show no high finding that is not recorded with a reason.
10. The owner tasks in section 5 are ticked.

## 5. Owner-only tasks (not code)

- Two-factor on every account that can reach the project: GitHub, Google (it is behind most logins),
  Cloudflare, Oracle, DigitalOcean, Razorpay, Sentry, Brevo, MSG91 and Bitwarden.
- GitHub: branch protection with required checks, and a one-time scan of the git history for leaked secrets.
- Add the Slice 59 two-factor library before that slice (the prompt names it).
- Rotate every staging secret before production; never reuse a staging key.
- Choose the SSH route for production (fixed address or VPN) and the Cloudflare and firewall settings written
  in Slice 64.
- Ask the CA and a lawyer to review the policy texts and the retention periods.
- Keep the Bitwarden recovery codes and the `age` private key in two places.

## 6. Due questions (defaults in use until answered)

Recorded in `docs/open_questions.md` under "Added at the start of Phase 8 (D100)". "Ask again before" is the
slice in the last column.

| # | Question | Default | Ask again before |
|---|---|---|---|
| 1 | Phase numbering: security is Phase 8, the old Phase 8 becomes Phase 9 | yes (closed by D100) | none |
| 2 | Second factor for staff | authenticator app (TOTP) plus recovery codes, for every account that can open `/admin/` or `/staff/` | 59 |
| 3 | Move the admin path | yes, by environment variable | 59 |
| 4 | Staff session limits | 30 minutes idle, 12 hours absolute | 59 |
| 5 | Customer session limits | 30 days, with OTP re-verification for sensitive changes | 58 |
| 6 | COD cap for a customer with no delivered order | an owner-set value in `ShopSettings`; start at Rs 2,000 | 60 |
| 7 | Second approver for a large refund or cash adjustment | Rs 2,000 once a second staff account exists; until then an owner email alert only | 59 |
| 8 | Bot check | build the Turnstile hook now, switch it on at production | 60 |
| 9 | Field-level encryption of phone and address | no (ADR with reasons); rely on access control, disk and encrypted backups | 63 |
| 10 | Retention periods | OTP rows 1 day, send log 90 days, search words 180 days, saved carts 30 days (exists), inactive customers 24 months with a notice first, tax invoices as the CA says | 62 |
| 11 | Grievance officer | the owner, with the shop email and phone on one page | 62 |
| 12 | Independent review before the soft launch | ZAP plus one friend developer; a paid test is optional | 65 |

## 7. Out of scope for Phase 8

A paid managed WAF beyond Cloudflare's free rules, a SOC 2 style audit, hardware security keys for every staff
member, and any pan-India or app-store work (Phase 9).
