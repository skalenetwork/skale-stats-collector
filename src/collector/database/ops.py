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

import logging
import os
import sqlite3
import time
from datetime import datetime, timedelta

from peewee import JOIN, chunked, fn, IntegrityError

from src import DB_DUMP_PATH, DB_FILE_PATH, META_DATA_PATH, META_DUMP_PATH
from src.collector.database.models import (DailyStatsRecord, UserStats,
                                           DailyPrices, LastPulledData, db)
from src.utils.helper import to_gwei, to_eth, read_json, write_json

logger = logging.getLogger(__name__)
MAX_ROWS_TO_INSERT = 1000


def insert_new_block_data(schain_name, number, date, txs, gas):
    try:
        with db.atomic():
            last_pulled_data, block_created = LastPulledData.get_or_create(
                schain_name=schain_name,
                defaults={'block_number': number}
            )
            if not block_created and last_pulled_data.block_number != number - 1:
                raise IntegrityError(f'Block sequence mismatch, last block in db'
                                     f' - {last_pulled_data.block_number}')
            daily_record, created = DailyStatsRecord.get_or_create(
                date=date,
                schain_name=schain_name
            )
            daily_record.block_count_total += 1
            daily_record.tx_count_total += txs
            daily_record.gas_total_used += gas
            daily_record.save()

            if not block_created:
                last_pulled_data.block_number = number
                last_pulled_data.save()
    except IntegrityError as e:
        logger.warning(f'Could not write block {number} for {schain_name}: {e}')


def insert_new_daily_users(schain_name, date, users):
    _users = [{'address': user, 'date': date, 'schain_name': schain_name} for user in users]
    for i in range(0, len(_users), MAX_ROWS_TO_INSERT):
        UserStats.insert_many(_users[i:i + MAX_ROWS_TO_INSERT]).on_conflict_ignore().execute()
    daily_record, created = DailyStatsRecord.get_or_create(date=date, schain_name=schain_name)
    day_users = UserStats.select().where(
        (UserStats.date == date) &
        (UserStats.schain_name == schain_name)).count()
    daily_record.user_count_total = day_users
    daily_record.save()


def insert_new_daily_prices(prices):
    _prices = [{'date': k, 'eth_price': prices[k][0], 'gas_price': prices[k][1]} for k in prices]
    DailyPrices.insert_many(_prices).on_conflict_ignore().execute()


def get_unpriced_dates(last_day):
    """Days up to last_day with SKALE gas that has no value and no price yet, newest first."""
    query = (DailyStatsRecord
             .select(DailyStatsRecord.date)
             .join(DailyPrices, JOIN.LEFT_OUTER, on=(DailyPrices.date == DailyStatsRecord.date))
             .where((DailyStatsRecord.gas_fees_total_gwei == 0) &
                    (DailyStatsRecord.gas_total_used != 0) &
                    (DailyStatsRecord.date <= last_day) &
                    (DailyPrices.id.is_null()))
             .distinct()
             .order_by(DailyStatsRecord.date.desc()))
    return [datetime.strptime(str(row.date), '%Y-%m-%d').date() for row in query]


# Days valued again on every pass: blocks of a day can arrive after the day got its value, days
# later when a chain's endpoint was down
REVALUED_DAYS = 31


def update_daily_price_stats(schain_name):
    revalue_from = datetime.utcnow().date() - timedelta(days=REVALUED_DAYS)
    unfetched_days = DailyStatsRecord.select().where(
        (DailyStatsRecord.schain_name == schain_name) &
        (DailyStatsRecord.gas_total_used != 0) &
        ((DailyStatsRecord.gas_fees_total_gwei == 0) | (DailyStatsRecord.date >= revalue_from))
    )
    for day in unfetched_days:
        logger.debug(f'Updating {schain_name} gas fees saved for {day}')
        prices = DailyPrices.select().where(DailyPrices.date == day.date).get_or_none()
        if prices:
            gas_fees_wei = day.gas_total_used * prices.gas_price
            gas_fees_gwei = to_gwei(gas_fees_wei)
            if gas_fees_gwei == day.gas_fees_total_gwei:
                continue
            day.gas_fees_total_gwei = gas_fees_gwei
            day.gas_fees_total_eth = to_eth(gas_fees_wei)
            day.gas_fees_total_usd = day.gas_fees_total_eth * prices.eth_price
            day.save()


def get_total_data(schain_name, days_before=None, group_by_month=False):
    tx_total = fn.SUM(DailyStatsRecord.tx_count_total)
    gas_total = fn.SUM(DailyStatsRecord.gas_total_used)
    gas_fees_total_gwei = fn.SUM(DailyStatsRecord.gas_fees_total_gwei)
    gas_fees_total_eth = fn.SUM(DailyStatsRecord.gas_fees_total_eth)
    gas_fees_total_usd = fn.SUM(DailyStatsRecord.gas_fees_total_usd)
    blocks_total = fn.SUM(DailyStatsRecord.block_count_total)
    users_total = fn.COUNT(UserStats.address.distinct()).alias('users_count_total')

    metrics_stats = run_stats_query(schain_name, DailyStatsRecord,
                                    [tx_total, blocks_total, gas_total, gas_fees_total_gwei,
                                     gas_fees_total_eth, gas_fees_total_usd],
                                    days_before, group_by_month)
    users_stats = run_stats_query(schain_name, UserStats, [users_total],
                                  days_before, group_by_month)
    if group_by_month:
        for date in users_stats:
            metrics_stats[date].update(users_stats[date])
    else:
        metrics_stats.update(users_stats)
    return metrics_stats


def last_pulled_block(schain_name):
    record = LastPulledData.get_or_none(
        LastPulledData.schain_name == schain_name)
    if not record:
        return -1
    return record.block_number


def run_stats_query(schain_name, model, stats_fields, days_before=None,
                    group_by_month=False):
    condition = model.schain_name == schain_name
    if days_before:
        condition = condition & (model.date.between(
            datetime.utcnow().today() - timedelta(days=days_before),
            datetime.utcnow().today()
        ))
    if group_by_month:
        stats_month = fn.strftime('%Y-%m', model.date)
        stats_fields.append(stats_month)
        query = model.select(*stats_fields).where(condition).group_by(stats_month)
    else:
        query = model.select(*stats_fields).where(condition)
    raw_result = query.dicts()
    if not group_by_month:
        result = raw_result.get()
        for field in result:
            if not result[field]:
                result[field] = 0
        return result
    result_dict = {}
    for item in raw_result:
        date = item.pop('date')
        result_dict[date] = item
    return result_dict


def remove_file(path):
    if os.path.exists(path):
        os.remove(path)


def backup_to_new_file(source, path):
    """Write a copy of the source connection's DB to path through SQLite's backup API.

    A failed copy is removed, so no partial file is left behind.
    """
    remove_file(path)
    try:
        target = sqlite3.connect(path)
        try:
            source.backup(target)
        finally:
            target.close()
    except Exception:
        remove_file(path)
        raise


def create_db_snapshot():
    """Copy the live DB into DB_DUMP_PATH.

    The copy is read through the writer's own connection, so it includes the pages still in the
    WAL. It is written to a temp file and moved into place, so a failed snapshot leaves the
    previous one intact.
    """
    logger.info('Creating snapshot')
    started = time.monotonic()
    tmp_path = f'{DB_DUMP_PATH}.tmp'
    backup_to_new_file(db.connection(), tmp_path)
    os.replace(tmp_path, DB_DUMP_PATH)
    write_json(META_DUMP_PATH, read_json(META_DATA_PATH))
    logger.info(f'Snapshot created in {time.monotonic() - started:.0f} s')


def reload_db_from_snapshot():
    """Replace the live DB with DB_DUMP_PATH.

    The snapshot is copied into a temp file next to the DB, so a failed copy leaves the live DB
    as it was. Then the connection is closed and the temp file is moved over the DB. On the last
    close SQLite checkpoints the WAL and deletes the -wal and -shm files; if they are still there,
    another connection holds the DB and its file cannot be swapped.
    """
    logger.info('Reloading base from snapshot')
    started = time.monotonic()
    # Prices do not depend on the reloaded stats, and a day costs ~7,200 requests: keep them
    prices = list(DailyPrices.select(DailyPrices.date, DailyPrices.gas_price,
                                     DailyPrices.eth_price).dicts())
    tmp_path = f'{DB_FILE_PATH}.tmp'
    # mode=ro: a missing snapshot is an error, not a new empty DB
    source = sqlite3.connect(f'file:{DB_DUMP_PATH}?mode=ro', uri=True)
    try:
        backup_to_new_file(source, tmp_path)
    finally:
        source.close()
    db.close()
    wal_files = [p for p in (f'{DB_FILE_PATH}-wal', f'{DB_FILE_PATH}-shm') if os.path.exists(p)]
    if wal_files:
        remove_file(tmp_path)
        raise RuntimeError(f'DB not reloaded: another connection holds it, {wal_files} exist')
    os.replace(tmp_path, DB_FILE_PATH)
    db.connect()
    # meta.json first: should the insert fail, meta and DB still match
    write_json(META_DATA_PATH, read_json(META_DUMP_PATH))
    with db.atomic():
        for batch in chunked(prices, 500):
            DailyPrices.insert_many(batch).on_conflict_ignore().execute()
    logger.info(f'Base reloaded from snapshot in {time.monotonic() - started:.0f} s')


def checkpoint_wal():
    busy, wal_frames, checkpointed = db.execute_sql('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
    if busy:
        logger.warning(f'WAL checkpoint blocked: {checkpointed} of {wal_frames} frames copied')
    else:
        logger.info('WAL checkpointed and truncated')


def create_tables():
    if not DailyStatsRecord.table_exists():
        logger.info('Creating DailyStatsRecord table...')
        DailyStatsRecord.create_table()

    if not UserStats.table_exists():
        logger.info('Creating UserStats table...')
        UserStats.create_table()

    if not LastPulledData.table_exists():
        logger.info('Creating LastPulledData table...')
        LastPulledData.create_table()

    if not DailyPrices.table_exists():
        logger.info('Creating DailyPrices table...')
        DailyPrices.create_table()
