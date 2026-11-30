# Load .env if it exists, and pass every variable on to the commands below.
-include .env
export

PY := .venv/bin/python

.PHONY: setup auth fake sync test lint

setup:  ## create the virtualenv and install the locked dependencies
	uv sync

auth:   ## one-off: authorise the Spotify app and save a refresh token to .env
	$(PY) -m ingestion.auth

fake:   ## generate fake API responses under data/fake/ (never touches real plays)
	$(PY) -m ingestion.fake_api

sync:   ## pull my last 50 plays from Spotify into the raw zone (needs .env)
	$(PY) -m ingestion.sync_recently_played

test:   ## run pytest
	$(PY) -m pytest -q

lint:   ## run ruff
	.venv/bin/ruff check .
