# Load .env if it exists, and pass every variable on to the commands below.
-include .env
export

PY := .venv/bin/python

.PHONY: setup auth test lint

setup:  ## create the virtualenv and install the locked dependencies
	uv sync

auth:   ## one-off: authorise the Spotify app and save a refresh token to .env
	$(PY) -m ingestion.auth

test:   ## run pytest
	$(PY) -m pytest -q

lint:   ## run ruff
	.venv/bin/ruff check .
