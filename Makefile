# Load .env if it exists, and pass every variable on to the commands below.
-include .env
export

PY := .venv/bin/python
DBT := .venv/bin/dbt

# What the Lambda function's zip is built for and from (ADR 0016). The function runs
# Python 3.12 on arm64 Linux, so its packages are fetched for that, not for this machine.
LAMBDA_PYTHON := 3.12
LAMBDA_PLATFORM := aarch64-manylinux2014
# The files of ingestion/ the function runs: the sync's four files in api/, and the two
# files of the root it needs. The API's loader and its fake are in api/ too and stay out:
# only my laptop runs them.
LAMBDA_SOURCES := ingestion/__init__.py ingestion/raw_zone.py ingestion/api/__init__.py \
	ingestion/api/auth.py ingestion/api/lambda_handler.py ingestion/api/sync_recently_played.py

.PHONY: setup auth fake sync package upload enrich load build all compare test lint

setup:  ## create the virtualenv and install the locked dependencies
	uv sync

auth:   ## one-off: authorise the Spotify app and save a refresh token to .env
	$(PY) -m ingestion.api.auth

fake:   ## generate fake API responses, a fake export and fake track answers under data/fake/ (never touches real plays)
	$(PY) -m ingestion.fake

sync:   ## pull my last 50 plays from Spotify into the raw zone (needs .env)
	$(PY) -m ingestion.api.sync_recently_played

# On one machine the same inputs give the same bytes, so the zip's hash only changes when
# the code or uv.lock does. (Another machine's zip may compress differently: checked on
# my laptop only.) What goes in:
# 1. the lambda group's packages, at the versions and hashes in uv.lock, as ready-built
#    wheels for the function's platform
# 2. minus what the installer leaves behind that names this machine (bin/, RECORD)
# 3. plus the sync's own files, each in the folder it has here
# 4. zipped in sorted order, with one fixed time on every file and no extra fields
package: ## build build/sync.zip, the code the Lambda function runs (needs the network)
	rm -rf build
	mkdir -p build/package/ingestion
	uv export --quiet --frozen --only-group lambda --no-emit-project \
		--output-file build/requirements.txt
	uv pip install --requirements build/requirements.txt --target build/package --no-deps \
		--python-platform $(LAMBDA_PLATFORM) --python-version $(LAMBDA_PYTHON) \
		--only-binary :all: --no-installer-metadata
	rm -rf build/package/bin build/package/.lock
	find build/package -name RECORD -delete
	for file in $(LAMBDA_SOURCES); do \
		mkdir -p build/package/$$(dirname $$file) && \
		cp $$file build/package/$$file || exit 1; \
	done
	chmod -R u=rwX,go=rX build/package
	TZ=UTC find build/package -exec touch -t 200001010000 {} +
	cd build/package && find . -type f | LC_ALL=C sort | TZ=UTC zip -X -q ../sync.zip -@
	shasum -a 256 build/sync.zip

# The export's audio files into the raw zone, with ip_addr dropped (phase 3). Never part of
# the Lambda zip. A dry run unless told otherwise: it cleans every file, proves the
# cleaning, prints the counts, size and cost, and sends nothing. `make upload CONFIRM=1`
# uploads, with UPLOAD_PROFILE's sign-in. `make upload CHECK=1` reads the delivery's folder
# back and compares it, with the read sign-in. A real run needs EXPORT_DELIVERED, the day
# Spotify delivered the export. With FAKE=1 each of the three works on the fake export and
# the fake raw zone, and never reaches AWS.
upload: ## dry run of the export's upload: what would go up, its size and cost (CONFIRM=1 uploads, CHECK=1 checks)
	$(PY) -m ingestion.export.upload_export

# The track lookups (phase 3): one Spotify request for each track only the export has, its
# answer saved in the raw zone on this laptop and never in the bucket (ADR 0031). Never
# part of the sync or the Lambda zip. A dry run unless told otherwise: it reads the
# warehouse `make load` built, prints how many tracks have no answer yet and an estimate
# of the time, and makes no request. `make enrich CONFIRM=1` looks them up, slowly, and
# stops itself on a 429. Run again, it carries on: a saved answer is never asked for
# twice. `make load` then reads the answers into raw.tracks.
enrich: ## dry run of the track lookups: how many tracks have no answer yet (CONFIRM=1 looks them up)
	$(PY) -m ingestion.lookups.enrich_tracks

# Fake data with no .env (no RAW_ROOT), or with `make load FAKE=1`. Real plays otherwise.
# A real load first tops up RAW_ROOT from the bucket when RAW_BUCKET is set: it downloads
# the files that aren't here yet (needs the AWS sign-in). `make load OFFLINE=1` skips
# that and loads the copy already here. One load builds the four raw tables: the API's
# two, the export's, raw.plays_export (ingestion/export/load_export.py is called from
# here), and the track lookups', raw.tracks (ingestion/lookups/load_tracks.py is too).
load:   ## rebuild the warehouse's raw tables from the raw zone (safe to re-run)
	$(PY) -m ingestion.load

# The same fake-or-real rule as `make load`, and `make build FAKE=1` works too. dbt is never
# run bare: the path printer asks the loader's own rule which warehouse file to use, so dbt
# can't open a different file than the one `make load` filled. The path is assigned on its
# own first, so if the printer fails the && stops make and dbt never starts.
build:  ## run and test the dbt models on the warehouse `make load` fills
	warehouse="$$($(PY) -m ingestion.warehouse_path)" && \
		DBT_DUCKDB_PATH="$$warehouse" $(DBT) build --project-dir transform --profiles-dir transform

# Two recipe lines, not prerequisites, so `make -j` can't run the build before the load.
all:    ## load the raw zone, then build the models
	$(MAKE) --no-print-directory load
	$(MAKE) --no-print-directory build

# How the API's plays and the export's compare in the window both cover, from the first
# play the API has to the last play the export has: how many plays both have, how many
# only the API has, and how many only the export has, counted and not counted apart. It
# reads the models `make build` built, in the warehouse the same rule picks (fake with no
# .env, and `make compare FAKE=1` works too), opened read-only. It prints counts and
# shares only: no track, no ID and no date. After a `make load` with no `make build` the
# marts lack the new plays: it then stops with no numbers and says to run `make build`.
compare: ## print how the two sources compare where they overlap, in counts only (reads the warehouse, writes nothing)
	$(PY) -m ingestion.compare_sources

test:   ## run pytest
	$(PY) -m pytest -q

lint:   ## run ruff
	.venv/bin/ruff check .
