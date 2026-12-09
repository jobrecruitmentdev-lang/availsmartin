# AvailSmart Production Deployment & Hostinger-to-VPS Migration Runbook

This guide deploys **AvailSmart** (`availsmart.in`) on a clean Linux VPS (**Ubuntu 22.04/24.04 LTS**, recommended **2 vCPU / 2–4 GB RAM**, e.g. Hostinger KVM 1 or KVM 2) using **Nginx**, **Gunicorn (`gthread`)**, **systemd**, **MariaDB**, and **Let's Encrypt SSL**, and migrates your existing live data from Hostinger shared hosting.

> **Why VPS instead of Shared Hosting?**  
> On shared hosting, CloudLinux `enforce_symlinksifowner` blocks venv Python symlink execution, cron `timeout -s 9 1800` kills long-running processes every 30 minutes, and shared MySQL enforces a 20 connections/sec limit. On a VPS, `systemd` supervises Gunicorn natively with `Restart=always`, Nginx proxies directly to `/run/availsmart/availsmart.sock` with zero PHP bridge overhead, and MariaDB has dedicated connections.

---

## 1. Provision & Prepare the Ubuntu VPS

Connect to your VPS via SSH and install core dependencies:

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y python3 python3-pip python3-venv python3-dev build-essential \
    libssl-dev libffi-dev default-libmysqlclient-dev pkg-config \
    mariadb-server nginx git curl ufw certbot python3-certbot-nginx
```

Configure the firewall:

```bash
sudo ufw allow OpenSSH
sudo ufw allow 'Nginx Full'
sudo ufw enable
```

---

## 2. Export Live Database & Media from Hostinger Shared Hosting

On your **existing Hostinger shared server** (`ssh myserver`), run the read-only export script (or copy `deploy/export_from_hostinger.sh` up):

```bash
bash ~/availsmart/deploy/export_from_hostinger.sh
```

This creates a timestamped directory (`~/availsmart_migration_YYYYMMDD_HHMMSS/`) containing:
- `availsmart_db.sql.gz` (exported with `--single-transaction --no-tablespaces`)
- `availsmart_media.tar.gz` (all product and banner images)

Transfer both files from Hostinger (or via your local machine) onto the new VPS `/tmp/`:

```bash
scp -P 65002 u390470426@217.21.74.188:~/availsmart_migration_*/availsmart_* ./
scp availsmart_db.sql.gz availsmart_media.tar.gz root@YOUR_VPS_IP:/tmp/
```

---

## 3. Set Up MariaDB & Import Existing Store Data on the VPS

Secure MariaDB and create the production database & user:

```bash
sudo mysql_secure_installation
sudo mysql -u root
```

```sql
CREATE DATABASE availsmart_prod_db CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER 'availsmart_user'@'127.0.0.1' IDENTIFIED BY 'REPLACE_WITH_STRONG_PASSWORD';
GRANT ALL PRIVILEGES ON availsmart_prod_db.* TO 'availsmart_user'@'127.0.0.1';
FLUSH PRIVILEGES;
EXIT;
```

Import the exported Hostinger database:

```bash
gunzip -c /tmp/availsmart_db.sql.gz | mysql -u availsmart_user -p availsmart_prod_db
```

Verify row counts match your live store (for example `catalog_product` = 16+):

```bash
mysql -u availsmart_user -p availsmart_prod_db -e "SELECT COUNT(*) AS products FROM catalog_product; SELECT COUNT(*) AS orders FROM orders_order; SELECT COUNT(*) AS users FROM accounts_user;"
```

---

## 4. Deploy Application Code, Media & Virtual Environment

```bash
sudo mkdir -p /var/www/availsmart
sudo chown -R $USER:$USER /var/www/availsmart
cd /var/www/availsmart

git clone <YOUR_GIT_REPO_URL> .

python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

Restore the exported `media/` uploads:

```bash
tar -xzf /tmp/availsmart_media.tar.gz -C /var/www/availsmart
```

Create `/var/www/availsmart/.env` from `.env.production.example` and fill in your `SECRET_KEY`, `DB_PASSWORD`, and `EMAIL_HOST_PASSWORD` (for `support@availsmart.in` on `smtp.hostinger.com:465`):

```bash
cp .env.production.example .env
nano .env
```

Apply any pending migrations, collect static files, and set ownership for `www-data`:

```bash
source .venv/bin/activate
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py check --deploy

sudo chown -R www-data:www-data /var/www/availsmart
sudo chmod 600 /var/www/availsmart/.env
```

---

## 5. Enable Systemd Service (Gunicorn) & Nginx

Install the unit file and Nginx server block from `deploy/`:

```bash
sudo cp /var/www/availsmart/deploy/availsmart.service /etc/systemd/system/availsmart.service
sudo systemctl daemon-reload
sudo systemctl enable --now availsmart
sudo systemctl status availsmart
```

Verify Gunicorn and the `/healthz/` readiness probe over the Unix socket before exposing Nginx:

```bash
curl --unix-socket /run/availsmart/availsmart.sock http://localhost/healthz/
# Expected: {"status": "ok", "database": "ok"}
```

Configure Nginx:

```bash
sudo cp /var/www/availsmart/deploy/nginx-availsmart.conf /etc/nginx/sites-available/availsmart
sudo ln -sf /etc/nginx/sites-available/availsmart /etc/nginx/sites-enabled/availsmart
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t
sudo systemctl reload nginx
```

Test Nginx locally via `Host` header before switching DNS:

```bash
curl -i -H "Host: availsmart.in" http://127.0.0.1/healthz/
```

---

## 6. DNS Cutover & SSL Certificate (Certbot)

1. In your domain DNS (Hostinger DNS / Cloudflare), point the `A` records for `@` (`availsmart.in`) and `www` (`www.availsmart.in`) to **`YOUR_VPS_IP`** (keep Hostinger MX/SPF/DKIM records untouched so `support@availsmart.in` email keeps working).
2. Wait until `dig +short availsmart.in` returns `YOUR_VPS_IP`.
3. Provision Let's Encrypt HTTPS certificates:

```bash
sudo certbot --nginx -d availsmart.in -d www.availsmart.in
```

Certbot updates `/etc/nginx/sites-available/availsmart` to enforce HTTPS and configures automatic renewal.

---

## 7. Automated Daily Backups

Install the backup script (reads DB credentials from `/var/www/availsmart/.env` and rotates backups after 14 days):

```bash
sudo chmod +x /var/www/availsmart/deploy/backup-availsmart.sh
(sudo crontab -l 2>/dev/null; echo "0 2 * * * /var/www/availsmart/deploy/backup-availsmart.sh") | sudo crontab -
```

---

## 8. Post-Cutover Verification Checklist

1. `curl -i https://availsmart.in/healthz/` returns `HTTP/2 200` and `{"status": "ok", "database": "ok"}` (confirm no redirect loop).
2. `https://availsmart.in/` renders homepage with product images under `/media/` and assets under `/static/`.
3. `https://availsmart.in/robots.txt` and `https://availsmart.in/sitemap.xml` list `https://availsmart.in/...` URLs (not `http://`).
4. Test guest cart -> OTP email (`support@availsmart.in`) -> checkout flow.
5. Check logs cleanly via `sudo journalctl -u availsmart -n 50 --no-pager`.
6. After confirming 24h stability on the VPS, disable the legacy cron job (`CRONJOBID:Pa3OrE4OPq`) in Hostinger hPanel.
