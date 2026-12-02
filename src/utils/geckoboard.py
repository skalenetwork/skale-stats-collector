#   -*- coding: utf-8 -*-
#
#   This file is part of skale-stats-collector
#
#   Copyright (C) 2026 SKALE Labs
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

import logging
import time
from datetime import datetime

import requests

from src import GECKOBOARD_API_KEY, UPTIME_KUMA_GECKO_URL
from src.api.ops import get_legacy_stats

logger = logging.getLogger(__name__)

GECKOBOARD_URL = 'https://api.geckoboard.com'
MAX_RECORDS_PER_PUT = 500
DEADLINE = 45  # seconds for all the Geckoboard requests of one push
TIMEOUT = (5, 15)  # connect, read
RETRY_DELAY = 3
RETRY_STATUSES = {429, 500, 502, 503, 504}
KUMA_TIMEOUT = 10

# The datasets already exist: their ids, fields and unique_by must stay as they are, since
# Geckoboard rejects a dataset definition that differs from the existing one.
GROUP_SCHEMA = {
    'fields': {
        'tx_count': {'type': 'number', 'name': 'Transaction Count'},
        'unique_tx': {'type': 'number', 'name': 'Unique Transaction Count'},
        'user_count': {'type': 'number', 'name': 'User Count'},
        'gas_total_used': {'type': 'number', 'name': 'Total Gas Used'},
        'gas_fees_total_gwei': {'type': 'number', 'name': 'Gas Total GWEI'},
        'gas_fees_total_usd': {'type': 'number', 'name': 'Gas Total USD'},
        'gas_fees_total_eth': {'type': 'number', 'name': 'Gas Total ETH'},
        'tx_date': {'type': 'date', 'name': 'Tx Time'},
        'data_by_days': {'type': 'string', 'name': 'Date by Day'},
    },
    'unique_by': ['tx_date'],
}
NETWORK_SCHEMA = {
    'fields': {
        'schains_number': {'type': 'number', 'name': 'Number of SKALE Chains'},
        'inserted_at': {'type': 'datetime', 'name': 'Inserted Time'},
        'tx_count_total': {'type': 'number', 'name': 'Total Transaction Count'},
        'unique_tx_count_total': {'type': 'number', 'name': 'Total Unique Transaction Count'},
        'user_count_total': {'type': 'number', 'name': 'Total User Count'},
        'block_count_total': {'type': 'number', 'name': 'Total Block Count'},
        'gas_total_used': {'type': 'number', 'name': 'Gas Fees Saved'},
        'gas_fees_total_gwei': {'type': 'number', 'name': 'Gas Fees Saved (GWEI)'},
        'gas_fees_total_eth': {'type': 'number', 'name': 'Gas Fees Saved (ETH)'},
        'gas_fees_total_usd': {'type': 'number', 'name': 'Gas Fees Saved (USD)'},

        'tx_count_7_days': {'type': 'number', 'name': '7 Day Transaction Count'},
        'user_count_7_days': {'type': 'number', 'name': '7 Day User Count'},
        'block_count_7_days': {'type': 'number', 'name': '7 Day Block Count'},
        'gas_total_used_7_days': {'type': 'number', 'name': '7 Day Gas Total Used'},
        'gas_fees_total_7_days_gwei': {'type': 'number', 'name': '7 Day Gas Total GWEI'},
        'gas_fees_total_7_days_eth': {'type': 'number', 'name': '7 Day Gas Total ETH'},
        'gas_fees_total_7_days_usd': {'type': 'number', 'name': '7 Day Gas Total USD'},
        'max_tps_last_7_days': {'type': 'number', 'name': '7 Day Max TPS'},
        'unique_tx_count_7_days': {'type': 'number', 'name': '7 Day Unique Transaction Count'},

        'tx_count_30_days': {'type': 'number', 'name': '30 Day Transaction Count'},
        'user_count_30_days': {'type': 'number', 'name': '30 Day User Count'},
        'block_count_30_days': {'type': 'number', 'name': '30 Day Block Count'},
        'gas_total_used_30_days': {'type': 'number', 'name': 'Gas Fees Saved Last 30 Days'},
        'gas_fees_total_30_days_gwei': {'type': 'number',
                                        'name': 'Gas Fees Saved Last 30 Days (GWEI)'},
        'gas_fees_total_30_days_eth': {'type': 'number',
                                       'name': 'Gas Fees Saved Last 30 Days (ETH)'},
        'gas_fees_total_30_days_usd': {'type': 'number',
                                       'name': 'Gas Fees Saved Last 30 Days (USD)'},
        'max_tps_last_30_days': {'type': 'number', 'name': '30 Day Max TPS'},
        'unique_tx_count_30_days': {'type': 'number', 'name': '30 Day Unique Transaction Count'},
    },
    'unique_by': ['inserted_at'],
}


class PushError(Exception):
    pass


def push_network_stats():
    """Push the network stats served at /v1/stats/ to the Geckoboard datasets. Never raises."""
    if not GECKOBOARD_API_KEY:
        logger.info('GECKOBOARD_API_KEY is not set, Geckoboard push skipped')
        return
    try:
        if push_datasets(build_datasets(get_legacy_stats())) and UPTIME_KUMA_GECKO_URL:
            send_heartbeat()
    except Exception as e:
        # The type only: a requests error message carries the URL
        logger.error(f'Geckoboard push failed: {type(e).__name__}')


def build_datasets(payload):
    """Shape /v1/stats/ the way the Geckoboard datasets were filled so far."""
    payload = dict(payload)
    payload['inserted_at'] = to_iso(payload['inserted_at'])
    days = [{**row, 'data_by_days': 'true'} for row in payload.pop('group_by_days')]
    months = [{**row, 'tx_date': f"{row['tx_date']}-01", 'data_by_days': 'false'}
              for row in payload.pop('group_by_months')]
    return [
        ('group_by_days', GROUP_SCHEMA, days),
        ('group_by_months', GROUP_SCHEMA, months),
        ('skale_network_stats', NETWORK_SCHEMA, [payload]),
    ]


def to_iso(inserted_at):
    """'2026-12-02 14:43:02' (UTC) -> '2026-12-02T14:43:02.000Z'."""
    return datetime.strptime(inserted_at, '%Y-%m-%d %H:%M:%S').strftime('%Y-%m-%dT%H:%M:%S.000Z')


def push_datasets(datasets):
    """Find or create each dataset, then replace its data. True if every dataset was updated."""
    deadline = time.monotonic() + DEADLINE
    updated = True
    with requests.Session() as session:
        session.auth = (GECKOBOARD_API_KEY, '')
        for dataset_id, schema, rows in datasets:
            if len(rows) > MAX_RECORDS_PER_PUT:
                logger.error(f'Geckoboard {dataset_id}: {len(rows)} records, a PUT takes at most '
                             f'{MAX_RECORDS_PER_PUT}')
                updated = False
                continue
            try:
                put(session, f'/datasets/{dataset_id}', schema, deadline)
                put(session, f'/datasets/{dataset_id}/data', {'data': rows}, deadline)
            except PushError as e:
                logger.error(f'Geckoboard {dataset_id}: {e}')
                updated = False
    if updated:
        logger.info('Geckoboard datasets updated')
    return updated


def put(session, path, body, deadline):
    """PUT with one retry on a requests error, 429 or 5xx, within the push deadline."""
    for attempt in (1, 2):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PushError(f'PUT {path} skipped: the push took over {DEADLINE} s')
        try:
            response = session.put(f'{GECKOBOARD_URL}{path}', json=body,
                                   timeout=(TIMEOUT[0], min(TIMEOUT[1], remaining)))
        except requests.RequestException as e:
            # Also a connection dropped while reading the body (ChunkedEncodingError)
            error = type(e).__name__
        else:
            if response.ok:
                return
            error = f'HTTP {response.status_code} {error_message(response)}'.strip()
            if response.status_code not in RETRY_STATUSES:
                break
        if attempt == 1 and deadline - time.monotonic() > RETRY_DELAY:
            time.sleep(RETRY_DELAY)
    raise PushError(f'PUT {path} failed: {error}')


def error_message(response):
    """Geckoboard's reason for an error, e.g. a schema conflict."""
    try:
        return str(response.json()['error']['message'])[:200]
    except Exception:
        return ''


def send_heartbeat():
    try:
        response = requests.get(UPTIME_KUMA_GECKO_URL, timeout=KUMA_TIMEOUT)
    except requests.RequestException as e:
        # The type only: the push URL holds the monitor's token
        logger.error(f'Geckoboard heartbeat failed: {type(e).__name__}')
        return
    if response.ok:
        logger.info('Geckoboard heartbeat sent')
    else:
        logger.error(f'Geckoboard heartbeat failed: HTTP {response.status_code}')
