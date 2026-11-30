# Free cloud backend: beginner setup

Updated 30 November 2026. The application runs on a cloud VM; the owner's computer is used only for configuration and viewing the dashboard. The deployed system runs in PAPER mode.

## Current deployment: AWS

The current server is one Ubuntu 24.04 x86 instance, `t3.small`, in `ap-southeast-2` (Sydney). Its instance ID is `i-0f1af56cb9f2ced68`. Elastic IP `16.178.65.68` is associated with its primary private address, `172.31.46.176`. The previous auto-assigned public address is no longer the connection target.

Docker Engine 29.10.1, Compose 5.8.1 and Buildx are installed on the AWS server. Docker is running and configured to start at boot. Docker Desktop is not required on the owner's Windows computer. Connect from PowerShell with:

```powershell
ssh -i "$env:USERPROFILE\Downloads\algo-trading-backend-key.pem" ubuntu@16.178.65.68
```

The source repository is [algo-trading-by-aarif](https://github.com/MdTasleemAarif/algo-trading-by-aarif). Active releases are under `/home/ubuntu/arixa-deploy/releases`, with the current release linked from `/home/ubuntu/arixa-deploy/current`. Private configuration, certificates and encrypted migration backups stay under `/home/ubuntu/arixa-deploy/shared` and are excluded from GitHub. Docker containers restart after a host reboot.

Cloud acceptance passed 177 Python tests and ten PostgreSQL integration contracts using disposable test data. GitHub verification passed both application builds and dependency audits. The deployed dashboard passed HTTPS, owner login, secure session, authentication, trading-history and logout checks. Production Supabase connectivity from AWS passed with encrypted transport. These checks validate PAPER deployment; broker acceptance and live workload capacity require separate validation.

A read-only Supabase probe from Windows passed with TLS after correcting URL encoding in memory. The saved local `.env` was not edited: an `@` inside its database password still needs to become `%40`; keep the final separator `@` before the database hostname. This encoding change preserves the actual password. Do not paste the connection string or credentials into chat.

The deployed dashboard is [algo-trading-by-aarif.vercel.app](https://algo-trading-by-aarif.vercel.app), on Vercel's Hobby plan. The backend is [algo-trading-by-aarif-api.16-178-65-68.sslip.io](https://algo-trading-by-aarif-api.16-178-65-68.sslip.io/health), with automatic HTTPS. Vercel has this production environment value:

```dotenv
CORE_API_URL=https://algo-trading-by-aarif-api.16-178-65-68.sslip.io
```

Server configuration uses that backend hostname and the exact Vercel origin. A systemd timer checks the CI-approved Git branch every minute, so updates do not require the owner's computer to remain on or GitHub to access SSH. See [GITHUB_DEPLOYMENT.md](GITHUB_DEPLOYMENT.md) for the update sequence. If the owner's internet address changes, SSH's My IP rule must be updated to that new address before manual server access works again.

The Oracle signup steps below are an alternative provider guide. The active deployment uses AWS credits, Vercel and Supabase.

## 1. Create your Oracle account

Open [Oracle Cloud Free Tier](https://www.oracle.com/cloud/free/) and choose its free signup. Verify your email and complete the identity/payment-card checks privately. Oracle may place a temporary card authorization hold; read the details shown during signup. Do not share the card, login, OTP or SSH private key in chat.

Choose an available home region carefully, then sign in to the OCI console. Stop at the console initially and report only that signup is complete. The next steps can be performed one at a time with assistance.

Keep the account on its free tier. Temporary trial credits are different from Always Free resources: a VM paid for with trial credit can stop when the trial ends. [Oracle FAQ](https://www.oracle.com/cloud/free/faq/).

## 2. Create the VM and stable network address

In **Compute → Instances → Create instance**, select Ubuntu 24.04 and check that the image and resources are free eligible. The first candidate is `VM.Standard.A1.Flex` (ARM): current Always Free limits are a combined 2 OCPUs and 12 GB RAM, with monthly hour limits, in the home region. A single instance with 2 OCPUs, 12 GB RAM and a 50 GB boot volume fits those published limits when the tenancy has no other allocations. Verify the console's estimate before creating anything. If free capacity is unavailable, stop rather than selecting a paid shape.

Save the generated SSH private key securely on your own computer. The application containers must build and pass acceptance on the actual ARM host before that host is accepted. The AMD micro shape has much less memory and is not an equivalent substitute for the full stack.

Reserve and attach a public IP following [Oracle public IP instructions](https://docs.oracle.com/en-us/iaas/Content/Network/Tasks/managingpublicIPs.htm). Verify its current charge/eligibility in your console. The address used for outbound broker traffic must remain stable and later be registered with Upstox. Do not purchase a NAT gateway or load balancer for this single-server layout.

Allow SSH port 22 only from your administrative IP where practical. Allow public TCP 80/443 for Caddy HTTPS. Keep Python port 8000 and Nest port 3001 private; the Compose file does not publish them. Check both OCI network rules and the Ubuntu firewall.

Oracle documents capacity shortages, reclamation of idle free VMs, and no free-tier SLA. Free hosting is not guaranteed uninterrupted service. Do not generate artificial load to evade reclamation policies. [Always Free resources](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm).

## 3. Prepare the server

Connect using SSH with your private key and the VM's public IP. Install Docker Engine plus the Compose plugin using the [official Ubuntu instructions](https://docs.docker.com/engine/install/ubuntu/). Then, on the server:

```bash
sudo systemctl enable --now docker
sudo docker version
sudo docker compose version
```

Docker must start on boot so container restart policies take effect after reboot. This is not a guarantee against provider outages or a reclaimed VM.

## 4. Transfer clean source

The supplied `scripts/package_cloud.py` creates `evidence/arixa-cloud-source.tar.gz`. It includes source and lockfiles, and excludes the private `.env`, installed dependencies, caches, certificates, databases and backups. It refuses source with encoding/syntax damage. An already prepared bundle can be uploaded directly.

For example, use PowerShell on your computer to transfer the bundle:

```powershell
scp -i "C:\path\to\your-ssh-private.key" "D:\Arixa Tech Works\ai-trading-platform\evidence\arixa-cloud-source.tar.gz" ubuntu@YOUR_SERVER_IP:/home/ubuntu/
```

On a new server, extract into a new application directory:

```bash
mkdir -p /home/ubuntu/arixa
tar -xzf /home/ubuntu/arixa-cloud-source.tar.gz -C /home/ubuntu/arixa
cd /home/ubuntu/arixa
mkdir -p certs
```

Do not overwrite an existing server installation or database without a separate update plan.

## 5. Prepare DNS, dashboard and private configuration

Use an existing domain or a suitable free DNS subdomain for the backend. Point it to the stable public IP. The hostname is required for the supplied HTTPS setup; it will be chosen after the server IP is known.

Deploy the web dashboard to Vercel (subject to the chosen plan's eligibility), root directory `apps/web`, with only:

```dotenv
CORE_API_URL=https://YOUR_BACKEND_HOSTNAME
```

The web build records this endpoint. Rebuild/redeploy Vercel after changing it.

On the backend server, create a private `.env` using `.env.example` as a template. Transfer your already generated encryption key securely and preserve it; do not generate a replacement for an existing database. Configure:

```dotenv
APP_ENV=production
TRADING_MODE=PAPER
DATABASE_URL='YOUR_SUPABASE_SESSION_POOLER_URI'
BACKUP_DATABASE_URL=
PGSSLMODE=require
PGSSLROOTCERT=
ADMIN_USERNAME=admin
ADMIN_PASSWORD='YOUR_PRIVATE_INITIAL_DASHBOARD_PASSWORD'
APP_ENCRYPTION_KEY='YOUR_EXISTING_FERNET_KEY'
BACKUP_ENCRYPTION_KEY=
ALLOWED_ORIGINS=https://YOUR_DASHBOARD_HOSTNAME
BACKEND_DOMAIN=YOUR_BACKEND_HOSTNAME
```

Replace every placeholder. Copy the actual session pooler URI from Supabase Connect, using port 5432. Percent-encode reserved characters in the database password: for example, an `@` inside the password becomes `%40`, while the separator `@` before the hostname remains unchanged. The database password is different from your Supabase website login and from your dashboard password.

For Compose `.env` files, single quotes preserve a literal `$` in a secret. Do not put database/broker keys on Vercel or in frontend variables.

For certificate verification, download the correct Supabase CA, place it at `certs/supabase-ca.crt` on this server, and use:

```dotenv
PGSSLMODE=verify-full
PGSSLROOTCERT=/app/certs/supabase-ca.crt
```

`/app/certs` is the path inside each container; Compose mounts the server's `./certs` directory there read-only. A Windows `D:/...` path does not work in these Linux containers. Verify the TLS connection before live acceptance.

## 6. Start in the background

On the server, from `/home/ubuntu/arixa`:

```bash
sudo bash scripts/cloud_backend.sh start
sudo bash scripts/cloud_backend.sh status
```

The launcher builds both backend images, checks production configuration, performs a read-only PostgreSQL/TLS probe, then starts the core, API and HTTPS proxy with `up -d --wait`. It rejects non-PAPER mode. Optional backup credentials are not required for this initial startup.

If `ADMIN_PASSWORD` is set and the database has no users, the core creates the owner automatically. That setting does not reset an existing owner's password. Do not run `init-admin` again after a user already exists.

Confirm `https://YOUR_BACKEND_HOSTNAME/health` and `https://YOUR_DASHBOARD_HOSTNAME/api/health`, then sign in and inspect the PAPER label. Close SSH and confirm the same addresses still respond from your phone. During PAPER acceptance, perform a controlled reboot and verify recovery and database persistence.

Containers use `restart: unless-stopped`, and Docker starts at boot. A manually stopped container stays stopped. Health checks expose failures; an unhealthy but still-running process is not automatically restarted by this policy. Logs rotate so they do not grow without bound.

Inspect recent logs on the server:

```bash
sudo bash scripts/cloud_backend.sh logs
```

Logs can contain account activity; do not publish them unredacted. Do not run `docker compose config` without `--quiet`, because rendered output contains secrets.

## 7. Backups and later real trading

Native backups require a persistent backup encryption key and a direct or session-pooler connection to the same Supabase project. The AWS deployment uses the IPv4 session pooler on port 5432. The backup directory belongs to container UID 10001. Preserve the backup key separately when exporting encrypted backups.

Real trading still needs broker permissions, the registered outbound IP, supported native protection, account reconciliation, MFA, validated strategy evidence, independent supervisors and explicit owner activation. Review [LIVE_TRADING_CHECKLIST.md](LIVE_TRADING_CHECKLIST.md). CoinDCX spot protection remains blocked until its exact account/product contract is verified. Activation and broker tokens expire; an always-on server does not remove required owner renewals.

The active AWS deployment has passed Docker startup, PostgreSQL connectivity and public PAPER acceptance. The alternative ARM/Oracle setup and real broker execution have not been accepted by those tests.
