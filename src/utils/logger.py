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
from logging import Formatter, StreamHandler
from urllib.parse import parse_qsl, urlsplit

from src import (AWS_SECRET_KEY, ENDPOINT, GECKOBOARD_API_KEY, UPTIME_KUMA_GECKO_URL,
                 UPTIME_KUMA_URL)

LOG_FORMAT = '[%(asctime)s %(levelname)s] %(name)s - %(threadName)s - %(message)s'
MASK = '***'
# URL parts at least this long may be keys; shorter ones (v2, api, push) are kept
MIN_URL_SECRET_LENGTH = 8


def url_secrets(url):
    """The parts of a URL that may hold a key: the password, the last path segment and long
    segments, long query values."""
    if not url:
        return []
    parts = urlsplit(url)
    segments = [s for s in parts.path.split('/') if s]
    found = [s for s in segments[-1:] + segments if len(s) >= MIN_URL_SECRET_LENGTH]
    found += [v for _, v in parse_qsl(parts.query) if len(v) >= MIN_URL_SECRET_LENGTH]
    if parts.password:
        found.append(parts.password)
    return found


def known_secrets():
    found = []
    for url in (ENDPOINT, UPTIME_KUMA_URL, UPTIME_KUMA_GECKO_URL):
        found += url_secrets(url)
    found += [s for s in (GECKOBOARD_API_KEY, AWS_SECRET_KEY) if s]
    return sorted(set(found), key=len, reverse=True)


def mask(text, secrets=None):
    for secret in known_secrets() if secrets is None else secrets:
        text = text.replace(secret, MASK)
    return text


class MaskingFormatter(Formatter):
    """Replaces known secrets in the whole formatted record, traceback included: an exception
    message can carry a URL with its key, in full or as a bare path."""

    def __init__(self, fmt, secrets):
        super().__init__(fmt)
        self.secrets = secrets

    def format(self, record):
        return mask(super().format(record), self.secrets)


def init_logger():
    handlers = []

    formatter = MaskingFormatter(LOG_FORMAT, known_secrets())
    f_handler = StreamHandler()

    f_handler.setFormatter(formatter)
    f_handler.setLevel(logging.INFO)
    handlers.append(f_handler)

    logging.basicConfig(level=logging.DEBUG, handlers=handlers)
