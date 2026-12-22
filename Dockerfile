FROM python:3.10-trixie

COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /bin/

RUN apt-get update
COPY pyproject.toml uv.lock /skale-stats-collector/
WORKDIR /skale-stats-collector

# Into the image's own Python, not a venv; --inexact keeps its setuptools, which web3 6 imports
RUN UV_PROJECT_ENVIRONMENT=/usr/local uv sync --locked --inexact --no-cache
COPY . /skale-stats-collector
ENV PYTHONPATH="/skale-stats-collector"
