#   -*- coding: utf-8 -*-
#
#   This file is part of skale-stats-collector
#
#   Copyright (C) 2024 SKALE Labs
#
#   This program is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as published by
#   the Free Software Foundation, either version 3 of the License, or
#   (at your option) any later version.
#
#   This program is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#   GNU Affero General Public License for more details.
#
#   You should have received a copy of the GNU Affero General Public License
#   along with this program.  If not, see <https://www.gnu.org/licenses/>.

import boto3
import logging
import os
import requests
import time
import zstandard

from boto3.s3.transfer import TransferConfig
from botocore.config import Config
from datetime import datetime
from src import (
    AWS_S3_BUCKET_NAME, AWS_REGION, AWS_ACCESS_KEY, AWS_SECRET_KEY, DB_DUMP_PATH, META_DUMP_PATH,
    NETWORK_STATS_FILE_PATH, UPTIME_KUMA_URL, RETRY_DELAY, RETRY_ATTEMPTS_COUNT
)
from src.utils.meta import get_last_backup_date, update_last_backup_date
from tenacity import RetryError, retry, stop_after_attempt, wait_fixed

logger = logging.getLogger(__name__)

MiB = 1024 * 1024
GiB = 1024 * MiB
# Fixed keys: the bucket keeps the history as versions of each key
BACKUP_PREFIX = 'backup'
ZSTD_LEVEL = 3
# S3 allows 10 000 parts, so 32 MiB parts cap the compressed dump at 312 GiB.
# A stream's parts are buffered in memory: at most 4 at a time, ~128 MiB.
TRANSFER_CONFIG = TransferConfig(multipart_chunksize=32 * MiB, max_concurrency=4)
# Not a boto3 TransferConfig argument, but s3transfer reads it from the config (default 10)
TRANSFER_CONFIG.max_in_memory_upload_chunks = 4
# One part out of retries aborts the whole upload. The default 'standard' mode gives up within
# seconds, and its retry quota is shared by all parts, so more attempts alone do not help.
S3_CONFIG = Config(retries={'mode': 'legacy', 'total_max_attempts': 10})
JSON_FILES = [META_DUMP_PATH, NETWORK_STATS_FILE_PATH]


def get_s3_client():
    return boto3.client(
        service_name='s3',
        region_name=AWS_REGION,
        aws_access_key_id=AWS_ACCESS_KEY,
        aws_secret_access_key=AWS_SECRET_KEY,
        config=S3_CONFIG
    )


def upload_db_dump(s3_client, key):
    """Stream the DB dump through zstd into a multipart upload, with no archive on disk."""
    started = time.monotonic()
    size = os.path.getsize(DB_DUMP_PATH)
    compressor = zstandard.ZstdCompressor(level=ZSTD_LEVEL, write_checksum=True)
    with open(DB_DUMP_PATH, 'rb') as dump, compressor.stream_reader(dump, size=size) as stream:
        s3_client.upload_fileobj(stream, AWS_S3_BUCKET_NAME, key, Config=TRANSFER_CONFIG)
        compressed = stream.tell()
    logger.info(f'Uploaded {key}: {size / GiB:.1f} GiB -> {compressed / GiB:.1f} GiB '
                f'in {time.monotonic() - started:.0f} s')


def send_to_s3():
    s3_client = get_s3_client()
    upload_db_dump(s3_client, f'{BACKUP_PREFIX}/{os.path.basename(DB_DUMP_PATH)}.zst')
    # The JSONs go last: once they are there, the dump upload has completed
    for path in JSON_FILES:
        s3_client.upload_file(path, AWS_S3_BUCKET_NAME,
                              f'{BACKUP_PREFIX}/{os.path.basename(path)}')
    logger.info(f'Backup uploaded to s3://{AWS_S3_BUCKET_NAME}/{BACKUP_PREFIX}/')


@retry(stop=stop_after_attempt(RETRY_ATTEMPTS_COUNT), wait=wait_fixed(RETRY_DELAY))
def heartbeat(url=UPTIME_KUMA_URL):
    response = requests.get(url)
    if response.status_code == 200:
        logger.info('Heartbeat signal is successfully sent')


def backup_data():
    current_date = str(datetime.utcnow().date())
    if current_date == get_last_backup_date():
        logger.info('Skipping backup - already uploaded today')
        return
    try:
        send_to_s3()
    except Exception:
        logger.exception('Backup failed, it will be retried in the next cycle')
        return
    update_last_backup_date(current_date)
    try:
        heartbeat()
    except RetryError as e:
        # No traceback: the requests error carries the push URL, and the URL holds the token
        error = e.last_attempt.exception()
        logger.error(f'Heartbeat failed: {type(error).__name__}')
