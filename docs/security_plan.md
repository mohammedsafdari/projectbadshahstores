# Phase 8: Security (customers, the vendor side and the shop site)

Status: planned, 2 December 2026 (D100). Place this file at `docs/security_plan.md`. It is the single
list of Phase 8 slices; `docs/STATUS.md` says which one is current.

**Why now.** The shop will hold real customer names, phones, addresses and order history, and the staff
screens move money (refunds, cash, credit). Phase 7 proved the server runs; Phase 8 proves it can be
trusted with real data. Phase 8 sits **between** the Phase 7 server work and the production build: the
remaining Phase 7 items (brand and home page, real catalogue, MSG91, Brevo, production VPS, live
Razorpay, soft launch) continue afterwards, and **no live customer data enters the site before the
Phase 8 gate (Slice 71) is passed**. The old "Phase 8 (later)" of the build plan (pan-India shipping,
subscriptions, loyalty, AI) is renumbered **Phase 9**.

Everything here about money, stock, security or login is **REVIEW CAREFULLY**. This plan is a
technical map, not legal advice: the DPDP and tax retention points go to the CA or a lawyer.

## 1. What is already in place (read from the repo on 2 December 2026)

- OTP codes are stored as an HMAC, with 5 wrong attempts and 5 requests per phone per hour counted in
  the database (`apps/accounts/otp.py`); per-IP limits of 20 OTP requests, 20 signups and 30 password
  failures an hour in the cache, failing open (`apps/core/ratelimit.py`); a per-account password throttle.
- Razorpay webhook: HMAC-SHA256 over the raw body with `hmac.compare_digest`; money is recorded only from
  a verified webhook or a server-to-server fetch (D77).
- A Content-Security-Policy with a fresh nonce per request and a Permissions-Policy (D93); HSTS at one hour
  (raised after the soft launch); secure session and CSRF cookies; production settings refuse DEBUG and a
  placeholder `SECRET_KEY`.
- Staff and shop sessions are separate cookies (D99); staff rights come from an owner-editable capability
  matrix (D75); an `AuditLog` writes one row per change (D44); the stock ledger is append-only.
- Product photo uploads check extension, size and content; Sentry runs with `send_default_pii=False`;
  backups are encrypted with `age` and a restore test exists (D96, D97); CI runs ruff, mypy and pytest.

## 2. Gaps found by a first read (Slice 57 confirms or removes each one)

1. `/admin/` is at the default path and staff have a password only, no second factor.
2. No per-phone daily SMS cap and no shop-wide SMS budget guard: the per-IP limit does not stop a spread
   of many addresses, and every SMS costs money.
3. No security event trail: failed logins, lockouts, staff sign-ins and permission denials are not
   collected in one place, so an attack would be invisible.
4. No proof that every customer URL checks ownership (orders, addresses, invoices, payment returns,
   credit). One cross-customer test per route is the cheapest protection against the most common
   e-commerce leak.
5. CI has no dependency audit, secret scan or code scanning; the repo is public.
6. Privacy duties are not built yet: policy and notice pages, recorded consent, data export, account
   deletion that keeps tax invoices, retention jobs, a grievance contact.
7. The server backup token can delete backups (D98 known limit).
8. CSV exports and the staff screens print customer-typed text: spreadsheet formula injection and
   stored XSS in staff views need a deliberate check.
9. Alpine needs `'unsafe-eval'` in the CSP (open item).

## 3. The slices

Each slice follows `docs/working_rules.md` and `docs/slice_stages.md` (one prompt, mutation seeds,
report, blocks A and B). Slice numbers continue from 56. The order below is the default order.

### Part A: look before building

| Slice | Name | What it delivers |
|---|---|---|
| 57 | Route inventory and security audit | `docs/security_audit.md`: every URL with its view, who may open it (public, customer, staff capability), ownership check, rate limit and CSRF status. A test that lists all URL patterns and **fails when a new route is not in the inventory**, so no future slice can add an open door by accident. Confirms or removes the gaps in section 2 and re-orders slices 58 to 70 if needed. Product code changes only for a trivial finding. |

### Part B: customers

| Slice | Name | What it delivers |
|---|---|---|
| 58 | Customer data access | One cross-customer test per customer route generated from the inventory (a customer may not read or change another customer's order, address, invoice PDF, payment return, credit page or notification). Fixes for every route that fails. Uniform 404 instead of 403 for another person's object, so ids do not confirm existence. |
| 59 | Login, OTP and SMS cost guard | Per-phone daily cap, a shop-wide daily SMS ceiling with a switch that stops sending and alerts the owner, back-off after failed attempts, identical answers whether a phone exists or not, a minimum password rule that also refuses the shop's own name and the phone digits, session rotation at login and at password change. |
| 60 | Sessions and account change protection | Customer idle timeout and absolute lifetime, "sign out everywhere", re-verification by OTP before changing the phone, email, password or default address, a notice (SMS or email) after each such change, and a phone-number recycling guard (a changed phone needs the old session and a new OTP). |

### Part C: the vendor side (owner and staff)

| Slice | Name | What it delivers |
|---|---|---|
| 61 | Staff two-factor, admin path and staff login limits | TOTP two-factor for every account that can open `/admin/` or `/staff/` (the owner adds the library before the slice), ten one-time recovery codes, the admin path taken from `ADMIN_URL_PATH` instead of `admin/`, staff idle timeout (30 minutes) and absolute lifetime (12 hours), per-account and per-IP limits on the staff login, forced password change for a new staff account. |
| 62 | Staff audit trail, least privilege and separation of duties | Sign-ins, failed sign-ins, lockouts, 403 denials, role and capability changes, exports and cost-price uploads all written to the audit trail; a review of the capability matrix against the real jobs (packer, delivery, cashier, manager, owner); a refund, a cash adjustment or a credit-limit change above a threshold needs a second person, or when the owner is alone is allowed but triggers an owner email; a staff-placed order cannot be refunded or cash-reconciled by the same account. |

### Part D: the shop and the website

| Slice | Name | What it delivers |
|---|---|---|
| 63 | Payments, COD and bot-order protection | Webhook replay and duplicate tests re-proved, an alert when the paid amount differs from the order, refund limits, a COD cap for customers with no delivered order (a number in `ShopSettings`), a velocity limit on orders per phone and per address per day, coupon abuse limits, and a bot-check hook (Cloudflare Turnstile) at OTP request and checkout that is **off** until production sits behind Cloudflare. |
| 64 | Web application hardening | Full security header set (Referrer-Policy, Cross-Origin-Opener-Policy, `frame-ancestors`, `X-Content-Type-Options`), cookie flags re-checked, CSRF review of every POST, a test that runs Django's deployment check against the production settings, safe CSV exports (a cell that starts with `=`, `+`, `-` or `@` is neutralised), output-escaping tests for every place customer text is printed in staff screens, re-encoding of uploaded photos with the metadata stripped, a plain error page with no detail, and the Alpine CSP build instead of `'unsafe-eval'` when it can be done safely (otherwise it stays an open item with its reason). |

### Part E: privacy by design (DPDP)

| Slice | Name | What it delivers |
|---|---|---|
| 65 | Privacy notice, consent and grievance | Privacy policy, terms and cancellation pages written from the owner's answers; a `ConsentRecord` (purpose, text version, time, channel, withdrawn at) so consent can be proved; marketing messages need their own unticked consent that can be withdrawn; a grievance officer page; the checkout and signup screens link the notice. Law text goes past the CA or a lawyer before launch. |
| 66 | Data rights and retention | A customer downloads their own data; a customer asks for deletion and the account is anonymised while GST invoices and payments keep what the tax law requires (retention years confirmed by the CA); nightly retention jobs (OTP rows, send logs, search words, old carts, inactive accounts) with the periods stored as data; Sentry and log scrubbing so no phone, address or OTP ever leaves the server; a data map of what is stored, why and for how long. |

### Part F: secrets, supply chain, detection, infrastructure and proof

| Slice | Name | What it delivers |
|---|---|---|
| 67 | Secrets, backups and data at rest | A written rotation procedure for every key (Django secret, Razorpay, MSG91, Brevo, R2, Sentry, age); a write-only backup token or a bucket lock so a stolen server token cannot erase history (checked against what R2 offers at that time); invoices and any customer file only in a private bucket with short-lived links; an ADR on field-level encryption of phone and address (default: no, with the reasons). |
| 68 | Supply chain and CI security | CI steps for `pip-audit`, a secret scan and CodeQL; Dependabot configuration; ruff security rules (`S`) switched on with a reviewed ignore list; the Docker base images pinned. Owner tasks: GitHub two-factor, branch protection and required checks, a one-time scan of the git history for leaked secrets. |
| 69 | Detection and incident response | One security event log (failed-login spikes, OTP spikes, SMS ceiling reached, webhook failures, 403 spikes, refund and export events) with owner email and Sentry alerts; `docs/incident_runbook.md` (take offline, rotate, preserve logs, who to tell, the DPDP breach timeline and a breach register); a key-rotation drill. |
| 70 | Production infrastructure hardening (repo half) | nginx `limit_req` and `limit_conn` on login, OTP, search and checkout; request-size and timeout limits; containers run as a non-root user with a read-only root file system where possible; `unattended-upgrades` and fail2ban steps in the runbook; the firewall by Cloudflare ranges and the SSH route (fixed address or VPN) written as a checklist. The server and Cloudflare actions themselves are owner tasks. |
| 71 | Verification and the Phase 8 gate | OWASP ZAP baseline against staging, a headers and TLS scan, a manual walk through the inventory, a second-person code review of authentication, payments and permissions (a friend developer or a paid test, the owner's choice), fixes, the gate checklist signed in `docs/security_audit.md`, and the plan to raise HSTS in steps after the soft launch. |

## 4. The Phase 8 gate (what "done" means)

1. Every route is in the inventory and the inventory test passes.
2. Every customer route has a passing cross-customer test.
3. Staff and admin need two-factor; the admin path is not `/admin/`.
4. An SMS ceiling exists and was tested by a mutation.
5. Privacy notice, consent records, data export, deletion and the retention jobs work and the CA has seen
   the texts.
6. No secret, phone, address or OTP appears in Sentry or the logs (test plus a manual check on staging).
7. CI fails on a known-vulnerable dependency or a leaked secret.
8. The incident runbook exists and its key-rotation drill was done once.
9. The ZAP baseline and the headers scan show no high finding that is not recorded with a reason.
10. The owner tasks in section 5 are ticked.

## 5. Owner-only tasks (not code)

- Two-factor on every account that can reach the project: GitHub, Google (it is behind most logins),
  Cloudflare, Oracle, DigitalOcean, Razorpay, Sentry, Brevo, MSG91 and Bitwarden.
- GitHub: branch protection with required checks, and the one-time history scan from Slice 68.
- Add the Slice 61 two-factor library before that slice (the prompt names it).
- Rotate every staging secret before production; never reuse a staging key.
- Choose the SSH route for production (fixed address or VPN) and the Cloudflare and firewall settings
  written in Slice 70.
- Ask the CA and a lawyer to review the policy texts and the retention periods.
- Keep Bitwarden recovery codes and the `age` private key in two places.

## 6. Due questions at the start of Phase 8 (defaults in use until answered)

Recorded in `docs/open_questions.md` under "Added at the start of Phase 8 (D100)".

| # | Question | Default |
|---|---|---|
| 1 | Phase numbering: security is Phase 8, the old Phase 8 becomes Phase 9 | yes |
| 2 | Second factor for staff | authenticator app (TOTP) plus recovery codes, for every account that can open `/admin/` or `/staff/` |
| 3 | Move the admin path | yes, by environment variable |
| 4 | Staff session limits | 30 minutes idle, 12 hours absolute |
| 5 | Customer session limits | 30 days, with OTP re-verification for sensitive changes |
| 6 | COD cap for a customer with no delivered order | an owner-set value in `ShopSettings`; start at Rs 2,000 |
| 7 | Second approver for a large refund or cash adjustment | threshold Rs 2,000 once a second staff account exists; until then an owner email alert only |
| 8 | Bot check | build the Turnstile hook now, switch it on at production |
| 9 | Field-level encryption of phone and address | no (ADR with reasons); rely on access control, disk and encrypted backups |
| 10 | Retention periods | OTP rows 1 day, send log 90 days, search words 180 days, saved carts 30 days (exists), inactive customers 24 months with a notice first, tax invoices as the CA says |
| 11 | Grievance officer | the owner, with the shop email and phone on one page |
| 12 | Independent review before the soft launch | ZAP plus one friend developer; a paid test is optional |

## 7. Out of scope for Phase 8

A paid managed WAF beyond Cloudflare's free rules, a SOC 2 style audit, hardware security keys for
every staff member, and any pan-India or app-store work (Phase 9).
