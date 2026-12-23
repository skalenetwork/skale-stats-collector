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

import os
import logging

import requests
from web3 import Web3, HTTPProvider
from web3.providers.rpc.utils import ExceptionRetryConfiguration

from src import ENDPOINT, ABI_FILEPATH, PROXY_DOMAIN_NAME, SCHAIN_NAMES
from src.utils.helper import read_json

logger = logging.getLogger(__name__)


SCHAIN_FIRST_INDEX = os.environ.get('FIRST_SCHAIN_ID')
SCHAIN_LAST_INDEX = os.environ.get('LAST_SCHAIN_ID')

PORTS_PER_SCHAIN = 64
# The place of the HTTPS JSON-RPC port among the chain's ports on a node
HTTPS_JSON_PORT = 8

# By default web3 retries the builtin ConnectionError, not the one requests raises when a
# connection drops
RETRY_CONFIG = ExceptionRetryConfiguration(
    errors=(requests.ConnectionError, requests.HTTPError, requests.Timeout)
)


def init_web3(endpoint):
    return Web3(HTTPProvider(endpoint, exception_retry_configuration=RETRY_CONFIG,
                             request_kwargs={'timeout': 10}))


def manager_contract(name):
    sm_abi = read_json(ABI_FILEPATH)
    return init_web3(ENDPOINT).eth.contract(address=sm_abi[f'{name}_address'],
                                            abi=sm_abi[f'{name}_abi'])


def get_all_names():
    if SCHAIN_NAMES:
        return SCHAIN_NAMES.split(',')

    schains_internal = manager_contract('schains_internal').functions
    schain_hashes = schains_internal.getSchains().call()
    first = int(SCHAIN_FIRST_INDEX) if SCHAIN_FIRST_INDEX else 0
    last = int(SCHAIN_LAST_INDEX) if SCHAIN_LAST_INDEX else len(schain_hashes)
    return [schains_internal.schains(schain_hash).call()[0]
            for schain_hash in schain_hashes[first:last]]


def is_dkg_passed(schain_name):
    dkg = manager_contract('skale_d_k_g').functions
    return dkg.isLastDKGSuccessful(Web3.keccak(text=schain_name)).call()


def check_endpoint(endpoint):
    try:
        init_web3(endpoint).eth.get_block_number()
        return True
    except Exception as e:
        logger.warning(f'Check {endpoint} endpoint fail with {e}')
        return False


def node_endpoints(schain_name):
    """The chain's HTTPS endpoint on each of its nodes, read from the contracts one by one"""
    schains_internal = manager_contract('schains_internal').functions
    nodes = manager_contract('nodes').functions
    schain_hash = Web3.keccak(text=schain_name)
    for node_id in schains_internal.getNodesInGroup(schain_hash).call():
        node_base_port = nodes.nodes(node_id).call()[3]
        domain = nodes.getNodeDomainName(node_id).call()
        schain_index = schains_internal.getSchainHashesForNode(node_id).call().index(schain_hash)
        port = node_base_port + schain_index * PORTS_PER_SCHAIN + HTTPS_JSON_PORT
        yield f'https://{domain}:{port}'


def get_schain_endpoint(schain_name):
    proxy = f'https://{PROXY_DOMAIN_NAME}/v1/{schain_name}'
    if check_endpoint(proxy):
        return proxy
    for endpoint in node_endpoints(schain_name):
        if check_endpoint(endpoint):
            return endpoint
