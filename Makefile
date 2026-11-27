# Load .env if it exists, and pass every variable on to the commands below.
-include .env
export

.PHONY: setup lint

setup:  ## create the virtualenv and install the locked dependencies
	uv sync

lint:   ## run ruff
	.venv/bin/ruff check .
