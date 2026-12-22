# skale-stats-collector
Agent that collects statistics from SKALE network

## Install and run

1. Create `.env` file from `template.env`
2. Put skale-manager contracts ABI into `data/abi.json`
3. Run `./run.sh`

## Environment variables

Variable| Description | Required?
-|-|-
ETH_ENDPOINT | Ethereum mainnet endpoint with archive state; it also serves the daily gas and ETH prices (see below) | +
PROXY_DOMAIN | Domain of sChains Proxy | +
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
GECKOBOARD_API_KEY | Geckoboard API key; without it the Geckoboard push is skipped | -
UPTIME_KUMA_GECKO_URL | URL to post a heartbeat to Uptime Kuma after each successful Geckoboard push | -

## Daily prices

The gas saved by SKALE chains is valued at Ethereum's daily prices, which the collector computes from
`ETH_ENDPOINT` for every finished UTC day, 15 minutes after the day ends:

- gas price: the mean `gasPrice` of all transactions in the day's blocks, the way Etherscan computes its daily
  average gas price;
- ETH price: the Chainlink ETH/USD feed (`0x5f4eC3Df9cbd43714FE2740f5E3616155c5b8419`) at the day's last block.

A day costs about 7,200 `eth_getBlockByNumber` requests with full transactions plus ~50 more. Only the days whose
SKALE gas has no value and no price yet are computed, newest first, at most 10 in one cycle. The ETH price is read
first, so an endpoint without archive state fails a day after a few requests. After a failed day no new attempt is
made for 6 hours, or for 30 minutes when the day failed before its block downloads; the failed day then goes to the
end of the queue. Until a day has its price, the gas saved of that day stays 0. The values of the last 31 days are
recomputed on every pass, for blocks that arrive late. A reload from the snapshot keeps the prices.

Known secrets (the key in `ETH_ENDPOINT`, the Uptime Kuma push tokens, `GECKOBOARD_API_KEY`, `AWS_SECRET_KEY`) are
replaced with `***` in the logs, tracebacks included.

## Geckoboard

After every cycle with valid stats, before the snapshot, the collector pushes the stats served at `/v1/stats/` to
three Geckoboard datasets: `group_by_days`, `group_by_months` and `skale_network_stats`. Each push replaces the
data of a dataset. The dataset definitions in `src/utils/geckoboard.py` must match the existing datasets, or
Geckoboard rejects them.

A failed push is logged and never stops the cycle: each request has a timeout and one retry, and the whole push
gives up after 45 s. `UPTIME_KUMA_GECKO_URL` is called only when all three datasets were updated.

## Backups

After every cycle with valid stats the collector copies `stats.db` to `stats-dump.db` (SQLite backup API).
Once a day it uploads that copy to `AWS_S3_BUCKET_NAME`, compressed with zstd on the fly, and then the two JSONs:

```
backup/stats-dump.db.zst
backup/meta-dump.json
backup/network-stats.json
```

The Uptime Kuma heartbeat is sent only after a successful upload. A failed upload is logged and retried in the
next cycle.

The keys are fixed: the history is kept as versions of these objects, so the bucket needs versioning enabled. The
app never deletes objects. A lifecycle rule on `backup/` keeps the current copy and the two before it, and removes
the incomplete multipart uploads that an interrupted upload leaves behind. It does not expire current versions, so
the last copies stay however long the uploads fail. `backup-rule.json`:

```json
{
  "ID": "keep-3-backup-copies",
  "Filter": {"Prefix": "backup/"},
  "Status": "Enabled",
  "NoncurrentVersionExpiration": {"NoncurrentDays": 1, "NewerNoncurrentVersions": 2},
  "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 1}
}
```

Add it in the S3 console, or merge it into the bucket's rules with an account allowed to change the bucket.
`put-bucket-lifecycle-configuration` replaces every rule of the bucket, so never put this rule alone:

```bash
aws s3api get-bucket-lifecycle-configuration --bucket <bucket> --query '{Rules: Rules}' > lifecycle.json
jq --slurpfile rule backup-rule.json '.Rules += $rule' lifecycle.json > lifecycle-new.json
aws s3api put-bucket-lifecycle-configuration --bucket <bucket> --lifecycle-configuration file://lifecycle-new.json
```

If the bucket has no rules yet, the first command fails with `NoSuchLifecycleConfiguration`; then start from
`echo '{"Rules": []}' > lifecycle.json`.

Restore, with the collector stopped and no `stats.db-wal`/`stats.db-shm` left in the data directory. List the
versions, newest first:

```bash
aws s3api list-object-versions --bucket <bucket> --prefix backup/ --query 'Versions[].[LastModified, Key, VersionId]' --output text | sort -r
```

A complete copy is a version of `stats-dump.db.zst` and the versions of the two JSONs uploaded after it (the same
or a later `LastModified`, before the next dump version). A dump version with no JSONs after it is an interrupted
run; take an earlier one.

```bash
aws s3api get-object --bucket <bucket> --key backup/stats-dump.db.zst --version-id <dump version> stats-dump.db.zst
zstd -d stats-dump.db.zst -o data/stats.db
aws s3api get-object --bucket <bucket> --key backup/meta-dump.json --version-id <meta-dump version> data/meta.json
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

