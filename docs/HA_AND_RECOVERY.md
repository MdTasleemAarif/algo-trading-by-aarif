# Replicated deployment and recovery — v5

These are implemented source/configuration paths. Docker/Kubernetes and real PostgreSQL restore/failover were not exercised on the build host. Test them using a disposable deployment before using financial credentials.

## Local PostgreSQL

Use a private .env, a URL-safe strong POSTGRES_PASSWORD and both Compose files:

```bash
docker compose -f docker-compose.yml -f docker-compose.postgres.yml build
docker compose -f docker-compose.yml -f docker-compose.postgres.yml run --rm trading-core python -m app.cli init-admin
docker compose -f docker-compose.yml -f docker-compose.postgres.yml up -d
```

No automatic migration of SQLite paper data is implied. A production remote PostgreSQL connection needs verified TLS/CA. PGSSLMODE=verify-full and PGSSLROOTCERT are supported; the CA file must exist inside the process/container. Restrict database networking and credentials.

Dedicated host tests: set POSTGRES_TEST_URL to a disposable database and run `python scripts/test_all.py --postgres`. They create/drop random test schemas, serialize concurrent writes, check rollback, DB-clock fencing, events/audit and concurrent initialization. CI provides an isolated PostgreSQL 16 service.

## Kubernetes template

infra/ha/platform.yaml requires CloudNativePG 1.28+ already installed, three distinct storage-capable nodes, working storage classes, an ingress controller and TLS/DNS. It defines:

- A three-instance PostgreSQL cluster with synchronous_commit=on and a required synchronous quorum of one standby.
- Two core/API/web replicas, services, disruption budgets and ingress.
- Separate venue supervisor deployments, initially **zero replicas**.
- PostgreSQL verify-full connections using the operator's platform-db-app URI secret and platform-db-ca CA secret.
- PAPER defaults. No source deployment enables real orders automatically.

Build and push your own images with tags/digests, then replace arixa/*:5.0.0 and trading.example.com. For example:

```bash
docker build -t YOUR_REGISTRY/trading-core:5.0.0 services/trading-core
docker build -t YOUR_REGISTRY/trading-api:5.0.0 apps/api
docker build --build-arg CORE_API_URL=http://api:3001 -t YOUR_REGISTRY/trading-web:5.0.0 apps/web
docker build -f services/trading-core/Dockerfile.backup -t YOUR_REGISTRY/trading-backup:5.0.0 services/trading-core
```

Supply private secrets before application rollout: trading-secrets for encryption/provider/broker-read configuration, upstox-secrets and coindcx-secrets for the corresponding independent supervisor, and trading-tls for ingress. Do not put secrets in committed YAML. API/web pods have no broker secret mounts. Broker read access and mutation credentials may share account authorization where a broker does not offer separate scopes; isolate networks/process access accordingly.

Initialize the owner against the selected PostgreSQL store using an interactive CLI pod/job before accepting traffic. Run with production origins/cookies. Validate readiness, audit integrity, feed recovery and exclusive account ownership.

Live rollout is a separate owner action after the live checklist: configure a supported live mode consistently in core and chosen supervisor, then scale that venue supervisor to two replicas. Database-clock monotonic leases elect one active writer. The standby does not intentionally submit orders; stale late acknowledgements cannot publish success after fencing. Unknown external outcomes retain stable IDs and are reconciled by the next leader. Leases cannot retract a request already received by a broker.

Test process/primary loss, DB partition, stalled old leaders, partial fills, native stop rejection and restore while entries remain disabled. A synchronous durability setting can reduce availability when the required standby is unavailable. This is single-cluster replication, not a multi-region certification.

## Encrypted native PostgreSQL snapshots

The dedicated backup image supplies pg_dump/pg_restore (PostgreSQL 18 client). The helper checks pg_dump major version is at least the server major. It creates a custom-format dump, bundles checksum/version/source-binding metadata, encrypts it with BACKUP_ENCRYPTION_KEY and writes with exclusive creation/private permissions. Passwords are passed in the native process environment, not command arguments or logs.

With a matching environment and PYTHONPATH=services/trading-core:

```bash
python -m app.cli pg-backup --destination backups/offline.pg.enc
```

Use a dedicated installed native client or the backup image; the ordinary application image does not contain pg_dump. The implementation bounds a native dump to 256 MiB and encrypted input to 400 MiB. Larger deployments need separately provisioned native/object-store backup infrastructure.

infra/ha/backup.yaml adds a PVC and daily 02:17 UTC CronJob, **suspended by default**. Replace the image, configure backup-secrets/BACKUP_ENCRYPTION_KEY, review storage ownership/space and complete a recovery drill before unsuspending. Backups have unique names; transfer them to durable off-host retention and manage capacity. CronJob history limits remove job records, not backup files. No WAL/PITR archive or off-host upload is implied.

Keep backup keys and APP_ENCRYPTION_KEY separately from snapshots. Encrypted data without keys is unrecoverable.

## Restore drill

1. Stop/isolate old application writers and live supervisors. Preserve broker IDs and actual account observations.
2. Provision a **different, empty dedicated database** with compatible PostgreSQL/native client versions. Do not point an application at it yet.
3. Set RESTORE_DATABASE_URL to that empty target and BACKUP_ENCRYPTION_KEY to the backup key. Maintain CA/TLS configuration.
4. Run:

```bash
python -m app.cli pg-restore --source backups/offline.pg.enc
```

5. The helper verifies encryption/checksum and rejects a nonempty/original target, then restores in a native single transaction. It disables live activations, deletes sessions, expires leases, latches entry locks and verifies the audit chain. Live activations are also database-bound, so source authorization cannot authorize a different recovery target.
6. Start only paper/read-only inspection. Check integrity, account state, executed IDs and protective orders against the broker. Resolve any snapshot lag and external changes.
7. Re-enter owner sessions/MFA and perform full reviewed reconciliation/readiness before any new explicit activation. Do not operate both source and restored stores as live writers.

Mocked tests exercise these controls; they do not substitute for an actual encrypted snapshot, restore and failover drill on your host.
