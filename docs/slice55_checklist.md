# Slice 55 checklist (v2): staging on Oracle, as it really ran

Staging ran on an Oracle Always Free Ampere VM (ARM, `aarch64`, Ubuntu 24.04, 2 OCPU,
12 GB) behind a free DuckDNS name with a Let's Encrypt certificate and no Cloudflare in
front. This v2 replaces v1 with what the first real run taught. Commands for the PC are
Windows Command Prompt; commands for the VM are Ubuntu bash and start with "On the
server". Never paste a secret into a chat, a prompt file or the repository. `NAME` is the
DuckDNS name (`badshahstores`) and `VM-IP` the VM's public address.

## 0. Before you start

- Oracle account active (Free Tier, no payment method needed), DuckDNS name reserved.
- In Bitwarden: Sentry DSN, healthchecks.io ping URL, `age1...` public key, R2 values
  (account ID, media host, two token pairs), Razorpay TEST key pair and webhook secret.
- Stay inside Always Free: shape VM.Standard.A1.Flex, at most 4 OCPU and 24 GB in total.
  Never click Upgrade.
- `docker/Dockerfile.prod` must build on ARM (Slice 55f1). Production (x64) uses the same file.

## 1. The VM and the network

1. Compute, Instances, Create. Name `badshah-staging`, image Ubuntu 24.04 (stay on 24.04,
   do not run `do-release-upgrade`), shape A1.Flex 2 OCPU and 12 GB. Leave Shielded
   instance and Confidential computing OFF.
2. Networking: create a new VCN and a new public subnet. If the form greys out the public
   IP switch, create the instance anyway and add the address afterwards: instance, the
   primary VNIC, IP administration, the three dots on the private address, Edit,
   Ephemeral public IP.
3. SSH key: generate a pair, download BOTH files at once, and put the private key in
   Bitwarden. Save them as `%USERPROFILE%\.ssh\badshah-staging.key` and `.key.pub`.
4. Boot volume and everything else: defaults.
5. Ingress rules (subnet, Default Security List): TCP 80 and 443 from `0.0.0.0/0`, and TCP 22.
   **Port 22 stays open to `0.0.0.0/0` on staging**, because a home provider can change the
   outgoing address from one connection to the next (88.x, 92.x and 178.x all appeared for one
   PC). That is acceptable only because the image takes SSH keys only: check
   `sudo sshd -T | grep -i -E "passwordauthentication|permitrootlogin"` shows
   `passwordauthentication no`, and install fail2ban. Production must NOT leave port 22 open:
   use a fixed address or a VPN.

## 2. First login (Command Prompt, VPN and WARP off)

    icacls "%USERPROFILE%\.ssh\badshah-staging.key" /inheritance:r
    icacls "%USERPROFILE%\.ssh\badshah-staging.key" /grant:r "%USERNAME%:R"
    ssh -i "%USERPROFILE%\.ssh\badshah-staging.key" ubuntu@VM-IP

In PowerShell write `$env:USERPROFILE` instead of `%USERPROFILE%`. A second window is the
safe way to test any change to the port 22 rule.

## 3. Prepare the server (On the server)

    sudo apt-get update && sudo apt-get -y upgrade
    sudo apt-get install -y git curl age certbot fail2ban
    curl -fsSL https://get.docker.com | sudo sh
    sudo usermod -aG docker $USER

Log out and in, then check `uname -m` says `aarch64` and that `docker --version`,
`docker compose version` and `age --version` work. No swap file is needed with 12 GB.
Oracle's Ubuntu image blocks 80 and 443 on the VM itself:

    sudo iptables -I INPUT 1 -p tcp --dport 80 -j ACCEPT
    sudo iptables -I INPUT 1 -p tcp --dport 443 -j ACCEPT
    sudo netfilter-persistent save

## 4. DuckDNS, the code and the certificate

1. duckdns.org: put `VM-IP` next to `NAME`, update, and check `nslookup NAME.duckdns.org`.
2. Clone INTO the folder name the scripts expect:

        git clone https://github.com/mohammedsafdari/projectbadshahstores.git badshahstore
        cd badshahstore

3. The certificate (port 80 must be free, so do it before the first deploy):

        sudo certbot certonly --standalone -d NAME.duckdns.org -m YOUR@EMAIL --agree-tos --no-eff-email
        sudo mkdir -p /etc/badshahstore/certs
        sudo cp /etc/letsencrypt/live/NAME.duckdns.org/fullchain.pem /etc/badshahstore/certs/origin.pem
        sudo cp /etc/letsencrypt/live/NAME.duckdns.org/privkey.pem /etc/badshahstore/certs/origin.key
        sudo chmod 644 /etc/badshahstore/certs/origin.pem
        sudo chmod 600 /etc/badshahstore/certs/origin.key

   It lasts 90 days. Certbot's own renewal cannot work while nginx holds port 80, so renew by
   hand around day 60: `docker compose -f docker-compose.prod.yml stop nginx`,
   `sudo certbot renew`, copy both files again, `docker compose -f docker-compose.prod.yml start nginx`.

## 5. The `.env` (On the server, in `~/badshahstore`)

    cp deploy/production.env.example .env
    chmod 600 .env
    python3 -c "import secrets; print(secrets.token_urlsafe(50))"
    openssl rand -hex 24

Use one `openssl` value for `POSTGRES_PASSWORD` and a second, different one for
`REDIS_PASSWORD` (the first is applied only when Postgres first creates its volume; changing it
later in `.env` does not change the real database password). Leave `DATABASE_URL` and
`REDIS_URL` empty: Compose builds them. Staging values:

| Variable | Value |
|---|---|
| `ALLOWED_HOSTS` | `NAME.duckdns.org` (no quotes) |
| `CSRF_TRUSTED_ORIGINS`, `SITE_BASE_URL` | `https://NAME.duckdns.org` |
| `CLIENT_IP_HEADER` | `HTTP_X_REAL_IP` (no Cloudflare in front) |
| `SENTRY_ENVIRONMENT` | `staging`; `SENTRY_TRACES_SAMPLE_RATE=0` for errors only |
| `SMS_BACKEND` | `apps.notifications.msg91.Msg91SmsBackend` (the old example path was wrong) |
| `R2_BUCKET_NAME`, `R2_MEDIA_HOST` | `badshah-media-staging`, `pub-<id>.r2.dev` (no `https://`) |
| `R2_BACKUP_BUCKET` | `badshah-backups-staging` (the name is `R2_BACKUP_BUCKET`) |
| Media token / backup token | each pair only on its own lines; never mixed |
| `AGE_RECIPIENT`, `BACKUP_PING_URL` | the `age1...` public key, the healthchecks.io URL |
| `PAYMENT_PROVIDER` and Razorpay lines | see section 8 |

Check: `grep -n CHANGE_ME .env` lists only the three `RAZORPAY_*` lines until section 8, and
`docker compose -f docker-compose.prod.yml config > /dev/null && echo config-ok` prints config-ok.

## 6. Deploy

    bash deploy/deploy.sh 2>&1 | tee ~/deploy-first.log

Do NOT run `git pull` first: `deploy.sh` fetches and checks out the commit itself and leaves
the repository on a detached HEAD, so `git pull` then fails. A rollback is
`bash deploy/deploy.sh "$(cat .deploy-previous)"`. Run `docker compose` commands only inside
`~/badshahstore`. Then create the first staff user and the real catalogue rows:

    docker compose -f docker-compose.prod.yml run --rm web python manage.py createsuperuser
    docker compose -f docker-compose.prod.yml run --rm web python manage.py seed_catalog

`seed_catalog --demo` and `--demo-stock` refuse to run without DEBUG; never switch DEBUG on
for a server. Add stock by hand: /admin/, Stock, Receive.

## 7. Phone numbers and OTP on staging

No SMS provider exists yet, so a code is never sent. Mark a TEST customer's phone as verified:

    docker compose -f docker-compose.prod.yml run --rm web python manage.py shell -c "from django.contrib.auth import get_user_model; print(list(get_user_model().objects.values_list('phone', 'phone_verified_at')))"
    docker compose -f docker-compose.prod.yml run --rm web python manage.py shell -c "from django.utils import timezone; from django.contrib.auth import get_user_model; print(get_user_model().objects.filter(phone='+91XXXXXXXXXX').update(phone_verified_at=timezone.now()))"

The real OTP path is tested only when MSG91 and its DLT templates exist.

## 8. Razorpay TEST payment

In `.env`: `PAYMENT_PROVIDER=razorpay` and the three `RAZORPAY_*` values from Bitwarden
(`rzp_test_` key, secret, and the webhook secret you invented), then `bash deploy/deploy.sh`.
In the dashboard (Test Mode), Settings, Webhooks: URL
`https://NAME.duckdns.org/payments/webhook/razorpay/`, the same secret, events `order.paid`,
`payment.captured`, `payment.failed`, `refund.processed`, `refund.failed`. Pay with a Razorpay
TEST card (Mastercard 5267 3181 8797 5449, any future expiry and CVV), press Success on the mock
bank page. Razorpay's own window may show a phone number saved in the browser: the shop sends no
customer details. `PAYMENT_ENABLED_METHODS` is not read by the checkout; the methods shown are
whatever the Razorpay account has enabled (UPI was not available on the test account). Check
/admin/, Payments, Webhook events: `order.paid` is stored as `payment.captured`, so one payment
gives two such rows with different event IDs, and the payment is counted once.

## 9. Backup, restore test, uptime

1. `bash deploy/backup.sh` ends with `backup ok`; a `.age` file is in the backup bucket; the
   healthchecks.io check turns green; this prints a Sentry issue within a minute:
   `docker compose -f docker-compose.prod.yml exec -T web python manage.py shell -c "import sentry_sdk; sentry_sdk.capture_message('badshahstore runbook test'); sentry_sdk.flush(timeout=5)"`
2. Nightly: `crontab -e` and add
   `30 2 * * * cd /home/ubuntu/badshahstore && /usr/bin/bash deploy/backup.sh 2>&1 | /usr/bin/logger -t badshahstore-backup`
   (the example cron file uses `/srv/...`, which is not this path). Next day:
   `journalctl -t badshahstore-backup --since today | tail`.
3. Restore test: from the PC copy the AGE key (`key.txt`, NOT the SSH key) to the server memory
   folder with `scp -i "%USERPROFILE%\.ssh\badshah-staging.key" "PATH\key.txt" ubuntu@VM-IP:/dev/shm/key.txt`,
   run `AGE_IDENTITY_FILE=/dev/shm/key.txt bash deploy/restore_test.sh`, then
   `shred -u /dev/shm/key.txt` and check it is gone. Do the same monthly and once before launch.
4. UptimeRobot: HTTP monitor, `https://NAME.duckdns.org/health/` (the scheme once), 5 minutes.

## 10. Verification results (30 November 2026)

1 nginx test and config: pass. 2 redeploy, quoted `ALLOWED_HOSTS`, rollback: pass. 3 CSP:
clean on seven pages (the `webextension.js` console error came from a browser extension).
4 R2 photo upload and display from the media host: pass. 5 backup, ping, Sentry, restore: pass.
6 80 and 443 reachable, 80 redirects to 443; port 22 open by choice (section 1). 7 `.env`: done.
8 Lighthouse (mobile): home 100/96/100/100, category 99/96/100/100, product 99/96/100/100, cart
100/96/100/58, search 100/96/100/69. The two low SEO scores are the deliberate noindex pages.
After the contrast fix (Slice 55f3a) the home page scored 100 on all four.

## 11. Known gaps carried forward

Real OTP via MSG91, Razorpay `prefill` for the customer, UPI at live activation, staff and shop
sessions (Slice 56), other white-on-orange buttons (22 templates use `bg-brand-500`), Cloudflare
specifics (CSP through Cloudflare, `CF-Connecting-IP`, origin certificate, firewall by Cloudflare
ranges) which can only be proved on production, and an SSH route that does not depend on port 22
being open to everyone.
