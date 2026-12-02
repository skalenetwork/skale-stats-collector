# skale-stats-collector
Agent that collects statistics from SKALE network

## Install and run

1. Create `.env` file from `template.env`
2. Put skale-manager contracts ABI into `data/abi.json`
3. Run `./run.sh`

## Environment variables

Variable| Description | Required?
-|-|-
ETH_ENDPOINT | Geth Endpoint for network | +
PROXY_DOMAIN | Domain of sChains Proxy | +
ETH_API_KEY | Key to interact with etherscan API | +
MAIN_DATA_DIR | Path to Data directory on host | -
SCHAIN_NAMES | Names of the specific chains to collect statistics from | -
FLASK_APP_HOST | `0.0.0.0` by default | -
FLASK_APP_PORT | `5000` by default | -
FLASK_HOST_PORT | Port to run stats API (`3009` by default) | -
AWS_S3_BUCKET_NAME | Name of AWS S3 bucket | -
AWS_REGION | AWS region of S3 bucket | -
AWS_ACCESS_KEY | AWS access key ID | -
AWS_SECRET_KEY | AWS secret key | - 
UPTIME_KUMA_URL | URL to post a monitoring heartbeat to Uptime Kuma | -

## Backups

After every cycle with valid stats the collector copies `stats.db` to `stats-dump.db` (SQLite backup API).
Once a day it uploads that copy to `AWS_S3_BUCKET_NAME`, compressed with zstd on the fly, and then the two JSONs:

```
daily/<YYYY-MM-DD>/stats-dump.db.zst
daily/<YYYY-MM-DD>/meta-dump.json
daily/<YYYY-MM-DD>/network-stats.json
```

The Uptime Kuma heartbeat is sent only after a successful upload. A failed upload is logged and retried in the
next cycle.

The app never deletes objects, so the bucket needs a lifecycle rule; without one it grows by a full dump every
day. The rule expires `daily/` (7 days here) and aborts incomplete multipart uploads, which an interrupted upload
leaves behind. Set it once, with an account allowed to change the bucket:

```bash
aws s3api put-bucket-lifecycle-configuration --bucket <bucket> --lifecycle-configuration '{"Rules": [{"ID": "expire-daily", "Filter": {"Prefix": "daily/"}, "Status": "Enabled", "Expiration": {"Days": 7}, "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 1}}]}'
```

Restore, with the collector stopped and no `stats.db-wal`/`stats.db-shm` left in the data directory:

```bash
aws s3 cp s3://<bucket>/daily/<date>/stats-dump.db.zst - | zstd -d -o data/stats.db
aws s3 cp s3://<bucket>/daily/<date>/meta-dump.json data/meta.json
```

## Migrations

Run a migration with the collector stopped:

```bash
docker compose stop explorer-admin
docker compose run --rm explorer-admin python migrations/002_drop_duplicate_userstats_index.py
docker compose start explorer-admin
```

`002` drops a unique index that duplicates the `userstats` table constraint. The freed pages stay in the file until a
`VACUUM`, which rewrites the whole DB: it needs the collector stopped and free space of the DB's size.

