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
from peewee import (Model, SqliteDatabase, PrimaryKeyField, IntegerField, FloatField,
                    DateField, CharField, SQL)
from src import DB_FILE_PATH

logger = logging.getLogger(__name__)

# journal_size_limit is per connection: without it a WAL keeps its high-water size forever
db = SqliteDatabase(DB_FILE_PATH, pragmas={'journal_size_limit': 64 * 1024 * 1024})


class BaseModel(Model):
    class Meta:
        database = db


class LastPulledData(BaseModel):
    schain_name = CharField(unique=True)
    block_number = IntegerField()


class DailyPrices(BaseModel):
    date = DateField(unique=True)
    gas_price = IntegerField(default=0)
    eth_price = FloatField(default=0)


class UserStats(BaseModel):
    address = CharField()
    date = DateField()
    schain_name = CharField()

    class Meta:
        # A table constraint, as migration 001 creates it: a separate unique index on the same
        # columns would duplicate it (dropped by migration 002)
        constraints = [SQL('UNIQUE (schain_name, date, address)')]


class DailyStatsRecord(BaseModel):
    id = PrimaryKeyField()
    date = DateField()
    schain_name = CharField()

    user_count_total = IntegerField(default=0)
    tx_count_total = IntegerField(default=0)
    block_count_total = IntegerField(default=0)
    gas_total_used = FloatField(default=0)
    gas_fees_total_gwei = FloatField(default=0)
    gas_fees_total_eth = FloatField(default=0)
    gas_fees_total_usd = FloatField(default=0)
