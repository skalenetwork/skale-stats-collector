#   -*- coding: utf-8 -*-
#
#   This file is part of skale-stats-collector
#
#   Copyright (C) 2023 SKALE Labs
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

import concurrent
import logging
from datetime import date, datetime, timedelta

import requests

from src.collector.core.endpoints import init_web3
from src.collector.core.prices import DayNotFinished, PriceSource
from src.collector.database.ops import (insert_new_daily_prices, insert_new_block_data,
                                        insert_new_daily_users, update_daily_price_stats,
                                        get_unpriced_dates)
from src.utils.logger import mask
from src.utils.meta import (get_schain_endpoint, update_last_block, get_last_block,
                            get_last_price_date, update_last_price_date)

logger = logging.getLogger(__name__)
logging.getLogger("urllib3").setLevel(logging.ERROR)


class Collector:
    BLOCKS_BATCH_SIZE = 10000

    def __init__(self, schain_name, from_block=None, to_block=None):
        self.schain_name = schain_name
        self.endpoint = get_schain_endpoint(schain_name)
        self.web3 = init_web3(self.endpoint)
        self.from_block = from_block if from_block else get_last_block(self.schain_name) + 1
        self.to_block = to_block
        self.stats = {}

    def catchup_blocks(self):
        try:
            latest_block = self.to_block if self.to_block else self.web3.eth.get_block_number()
            first_batch_block = self.from_block
            last_batch_block = min(first_batch_block + self.BLOCKS_BATCH_SIZE, latest_block)
            logger.info(f'Catching up blocks from {first_batch_block} to {latest_block}')
            while first_batch_block < latest_block:
                self.catchup_batch_blocks(first_batch_block, last_batch_block)
                first_batch_block = last_batch_block
                last_batch_block = min(first_batch_block + self.BLOCKS_BATCH_SIZE, latest_block)
        except Exception as error:
            logger.info(error)
            pass

    def catchup_batch_blocks(self, first_batch_block, last_batch_block):
        logger.info(f'Collecting blocks from {first_batch_block} to {last_batch_block}')
        with concurrent.futures.ThreadPoolExecutor(max_workers=50) as e:
            results = []
            futures = [e.submit(self.download, block_num) for block_num in
                       range(first_batch_block, last_batch_block)]
            try:
                for thread in concurrent.futures.as_completed(futures):
                    results.append(thread.result())
            finally:
                # One failed block loses the whole batch: do not download the rest of it
                e.shutdown(cancel_futures=True)
        results.sort(key=lambda block: block['number'])
        logger.info(f'Writing {len(results)} blocks to DB')
        self.insert_block_batch(results)
        update_last_block(self.schain_name, last_batch_block - 1)

    def download(self, block_number):
        return self.web3.eth.get_block(block_number, True)

    def insert_block_batch(self, batch):
        users_daily = {}
        for block in batch:
            date = str(datetime.fromtimestamp(block['timestamp']).date())
            users_daily[date] = (users_daily.get(date, []) +
                                 [tx['from'] for tx in block['transactions']])
            gas = block['gasUsed']
            insert_new_block_data(self.schain_name, block['number'], date,
                                  len(block['transactions']), gas)
        for date in users_daily:
            if len(users_daily[date]) > 0:
                insert_new_daily_users(self.schain_name, date, users_daily[date])


# A cap on the days computed in one cycle (~7,200 requests each)
MAX_PRICE_DAYS_PER_CYCLE = 10
# A day's prices are computed only this long after the day ended
DAY_SETTLE_TIME = timedelta(minutes=15)
# After a day fails, no new attempt for this long: each attempt can cost up to ~7,200 requests.
# Kept in memory: the daemon restarts a failed cycle within the same process.
RETRY_AFTER_FAILURE = timedelta(hours=6)
# A day that failed before its block downloads cost a few requests: the next attempt comes sooner
RETRY_AFTER_EARLY_FAILURE = timedelta(minutes=30)
_retry_after = None
# The days that failed, with the time of their last failure. They go to the end of the queue, the
# one that failed longest ago first, so that they cannot hold back the other days
_failed_days = {}


class PricesCollector:
    def __init__(self):
        self.last_updated = get_last_price_date()

    def update_gas_saved_stats(self, schain_names):
        global _retry_after
        now = datetime.utcnow()
        last_day = (now - DAY_SETTLE_TIME).date() - timedelta(days=1)
        if date.fromisoformat(self.last_updated) > last_day:
            return
        if _retry_after and now < _retry_after:
            logger.info(f'Daily prices: the last attempt failed, next one after '
                        f'{_retry_after:%Y-%m-%d %H:%M} UTC')
            return
        # Only the days whose SKALE gas has no value yet, newest first
        missing = get_unpriced_dates(last_day)
        for day in [d for d in _failed_days if d not in missing]:
            del _failed_days[day]
        missing = ([d for d in missing if d not in _failed_days] +
                   sorted((d for d in missing if d in _failed_days), key=_failed_days.get))
        if missing:
            logger.info(f'Computing daily prices for {len(missing)} day(s), '
                        f'from {max(missing)} back to {min(missing)}')
        # Set before the run: any exception in it, a failed DB write too, leaves the pause in place
        _retry_after = now + RETRY_AFTER_FAILURE
        stored, failure = self.fetch_daily_prices(missing[:MAX_PRICE_DAYS_PER_CYCLE])
        for day in stored:
            _failed_days.pop(day, None)
        fetched = len(stored)
        if failure:
            failed_day, blocks_started = failure
            _failed_days[failed_day] = now
            if not blocks_started:
                _retry_after = now + RETRY_AFTER_EARLY_FAILURE
        else:
            _retry_after = None
        if fetched:
            for name in schain_names:
                update_daily_price_stats(name)
                logger.info(f'Gas saved stats updated for {name}')
        remaining = len(missing) - fetched
        if remaining:
            logger.warning(f'Daily prices stored for {fetched} of {len(missing)} day(s); '
                           f'{remaining} left for the next cycles')
        else:
            update_last_price_date(str(last_day + timedelta(days=1)))

    @staticmethod
    def fetch_daily_prices(days):
        """Computes and stores the prices of the days in order and stops at the first failed day.
        Returns the days stored and, on a failure, (the failed day, whether its block downloads
        had started)."""
        if not days:
            return [], None
        source = PriceSource()
        stored = []
        for day in days:
            try:
                gas_price, eth_price = source.day_prices(day)
            except DayNotFinished:
                continue  # the endpoint is behind; the older days can still be computed
            except Exception as e:
                # The endpoint URL holds the provider key: a requests error's message carries it
                if isinstance(e, requests.RequestException):
                    status = getattr(e.response, 'status_code', None)
                    detail = f'HTTP {status}' if status else 'no response'
                else:
                    detail = mask(str(e))[:200]
                logger.warning(f'Could not compute prices for {day}: {type(e).__name__}: {detail}')
                return stored, (day, source.blocks_started)
            insert_new_daily_prices({str(day): (eth_price, gas_price)})
            stored.append(day)
        return stored, None
