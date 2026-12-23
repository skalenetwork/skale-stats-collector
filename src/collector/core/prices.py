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

# Daily Ethereum prices computed from ETH_ENDPOINT, one finished UTC day at a time:
# - gas price: the mean gasPrice of every transaction in the day's blocks (Etherscan's daily
#   average gas price is computed the same way);
# - ETH price: the Chainlink ETH/USD feed at the day's last block (the day's close).
# A day costs about 7,200 full-block requests plus ~50 more. The ETH price is read at a past block,
# so the endpoint must serve archive state.

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from tenacity import retry, stop_after_attempt, wait_exponential
from web3 import Web3, HTTPProvider

from src import ENDPOINT

logger = logging.getLogger(__name__)

CHAINLINK_ETH_USD = '0x5f4eC3Df9cbd43714FE2740f5E3616155c5b8419'
LATEST_ROUND_DATA = '0xfeaf968c'
CHAINLINK_DECIMALS = 8
DAY_SECONDS = 86400
BLOCK_TIME = 12
SEARCH_SPAN = 3000
SEARCH_STEP = 20000
WORKERS = 8


class DayNotFinished(Exception):
    pass


class PriceSource:
    def __init__(self, endpoint=ENDPOINT):
        # No retries inside web3: rpc() has its own, and the two would multiply
        self.web3 = Web3(HTTPProvider(endpoint, exception_retry_configuration=None,
                                      request_kwargs={'timeout': 60}))
        self._timestamps = {}
        # Whether the last day_prices call got to the block downloads, the costly part
        self.blocks_started = False

    @retry(stop=stop_after_attempt(5), wait=wait_exponential(min=2, max=30), reraise=True)
    def rpc(self, method, params):
        response = self.web3.provider.make_request(method, params)
        if response.get('result') is None:
            raise RuntimeError(f'{method}: {response.get("error")}')
        return response['result']

    def timestamp(self, number):
        if number not in self._timestamps:
            block = self.rpc('eth_getBlockByNumber', [hex(number), False])
            self._timestamps[number] = int(block['timestamp'], 16)
        return self._timestamps[number]

    def first_block_at(self, ts, latest):
        """Lowest block number with a timestamp >= ts; the latest block must be at or past ts."""
        guess = latest - (self.timestamp(latest) - ts) // BLOCK_TIME
        lo, hi = max(guess - SEARCH_SPAN, 0), min(max(guess + SEARCH_SPAN, 0), latest)
        while lo > 0 and self.timestamp(lo) >= ts:
            lo = max(lo - SEARCH_STEP, 0)
        while self.timestamp(hi) < ts:
            hi = min(hi + SEARCH_STEP, latest)
        while lo < hi:
            mid = (lo + hi) // 2
            if self.timestamp(mid) >= ts:
                hi = mid
            else:
                lo = mid + 1
        return lo

    def block_gas_prices(self, number):
        block = self.rpc('eth_getBlockByNumber', [hex(number), True])
        return [int(tx['gasPrice'], 16) for tx in block['transactions'] if tx.get('gasPrice')]

    def eth_usd_at(self, number):
        call = {'to': CHAINLINK_ETH_USD, 'data': LATEST_ROUND_DATA}
        data = self.rpc('eth_call', [call, hex(number)])
        answer = int(data[2 + 64:2 + 128], 16)  # latestRoundData: (roundId, answer, ...)
        return answer / 10 ** CHAINLINK_DECIMALS

    def day_prices(self, day):
        """(mean gas price in wei, ETH price in USD) of a UTC day, a datetime.date.
        Raises DayNotFinished before the chain has passed the day's end; any failed request
        raises too, so a partial day is never returned."""
        self.blocks_started = False
        start = int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp())
        end = start + DAY_SECONDS
        latest = int(self.rpc('eth_blockNumber', []), 16)
        if self.timestamp(latest) < end:
            raise DayNotFinished(str(day))
        first_block = self.first_block_at(start, latest)
        next_day_block = self.first_block_at(end, latest)
        # Read first: an endpoint without archive state fails here, before ~7,200 block requests
        eth_price = self.eth_usd_at(next_day_block - 1)
        self.blocks_started = True
        pool = ThreadPoolExecutor(WORKERS)
        try:
            per_block = list(pool.map(self.block_gas_prices, range(first_block, next_day_block)))
        finally:
            pool.shutdown(cancel_futures=True)
        gas_prices = [price for block in per_block for price in block]
        if not gas_prices:
            raise RuntimeError(f'no transactions in blocks {first_block}..{next_day_block - 1}')
        gas_price = sum(gas_prices) // len(gas_prices)
        logger.info(f'Prices for {day}: {gas_price / 10 ** 9:.3f} gwei, ETH {eth_price:.2f} USD; '
                    f'{len(gas_prices)} txs in blocks {first_block}..{next_day_block - 1}')
        return gas_price, eth_price
