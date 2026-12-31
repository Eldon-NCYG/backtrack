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

# The dashboard (phase 4) is an Evidence site in dashboard/, built on Node packages at
# frozen versions (ADR 0030). Evidence is started from inside dashboard/, so its path is
# relative to that folder. The site is served on port 8000 unless DASHBOARD_PORT says
# otherwise.
NPM := npm
EVIDENCE := node_modules/.bin/evidence
DASHBOARD_PORT ?= 8000
# What Evidence prints when a page's query fails, on a line that names the query.
# `make dashboard-build` looks for it in the build's output (see that target).
QUERY_FAILED := Error in Query
# Evidence reads the warehouse's path as relative to the source's folder, and an absolute
# path fails there. This prints the first path as seen from the second.
RELATIVE_PATH := import os, sys; print(os.path.relpath(sys.argv[1], os.path.realpath(sys.argv[2])))
# This laptop's address on the home network: the one a message to another network would
# leave from. Nothing is sent, and the address it names is one set aside for examples.
LAN_ADDRESS := import socket; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(("192.0.2.1", 9)); print(s.getsockname()[0])

.PHONY: setup auth fake sync package upload enrich load build all compare detail-shape test lint dashboard dashboard-build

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
# that and loads the copy already here. One load builds the five raw tables: the API's
# three, the export's, raw.plays_export (ingestion/export/load_export.py is called from
# here), and the track lookups', raw.tracks (ingestion/lookups/load_tracks.py is too).
load:   ## rebuild the warehouse's raw tables from the raw zone (safe to re-run)
	$(PY) -m ingestion.load

# The same fake-or-real rule as `make load`, and `make build FAKE=1` works too. dbt is never
# run bare: the path printer asks the loader's own rule which warehouse file to use, so dbt
# can't open a different file than the one `make load` filled. The path is assigned on its
# own first, so if the printer fails the && stops make and dbt never starts.
# The last build's results file is removed just before dbt starts. dbt writes a new one when
# it has run, but not when it can't start, as with a model that doesn't compile. The old
# file would then speak for this build, and `make dashboard-build` would make a site that
# says it passed (ADR 0037). With no file that target stops. When the printer fails nothing
# is built, so the file stays: it still says how the warehouse's last build went.
build:  ## run and test the dbt models on the warehouse `make load` fills
	warehouse="$$($(PY) -m ingestion.warehouse_path)" && \
		rm -f transform/target/run_results.json && \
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

# The question that picked the detail pages' shape (dashboard/detail_pages_shape.py): would
# one built page for each artist, song and playlist be more pages than build in five
# minutes? It prints `yes` or `no` and nothing else, never the count. It reads the models
# `make build` built, in the warehouse the same rule picks (fake with no .env, and
# `make detail-shape FAKE=1` works too), opened read-only. This target is the way to run
# it: only make reads .env, so the file run by hand would answer for the fake warehouse.
detail-shape: ## print `yes` or `no`: does the warehouse need more detail pages than build in five minutes? (reads the warehouse, writes nothing)
	$(PY) -m dashboard.detail_pages_shape

# The dashboard's Node packages, exactly as the lock file lists them: about 840 packages
# and 690 MB under dashboard/node_modules/, which is never committed. `npm ci` installs
# what the lock file says and fails if package.json disagrees with it. It never rewrites
# the lock file. This is a file target, not a phony one: make runs it only when the
# install is missing or older than the two files it comes from. `make setup` leaves it
# out, so the tests need no Node. The first `make dashboard-build` runs it.
dashboard/node_modules/.package-lock.json: dashboard/package.json dashboard/package-lock.json
	@echo "Installing the dashboard's Node packages from the lock file. This takes about a minute."
	cd dashboard && $(NPM) ci && touch node_modules/.package-lock.json

# The static site, from the warehouse the same rule picks as `make build` (fake with no
# .env, and `make dashboard-build FAKE=1` works too). One chain, so each step runs only
# if the one before it worked:
# 1. the path printer, which stops here when there is no warehouse yet and says what to
#    run first. Evidence would otherwise open an empty database and build an empty site
# 2. that path as seen from the source's folder, and a look at dbt's results file,
#    transform/target/run_results.json, which one source query reads (ADR 0037). When it
#    is missing, empty, half written or not a whole `dbt build`'s, the script says to run
#    `make build` and the target stops here, with the last build's site removed: a site
#    must never say a build passed when nothing knows that. A build stopped with Ctrl-C
#    is caught too: it leaves a result for what had finished and none for the rest, and
#    the script wants one for every model and test in transform/target/manifest.json,
#    the list dbt wrote in the same run. So is a `make load` that no `make build`
#    followed: the script is handed the warehouse, reads when its raw tables were last
#    loaded, and stops when that is not before the time the results file was written.
#    The marts and the results are then of the rows before that load. A `make build` that
#    dbt could not start, such as one with a model that doesn't compile, leaves no file:
#    `make build` removes the old one first
# 3. the Node packages, if they aren't installed yet
# 4. the last build's site and the rows Evidence saved for it are removed, so a site only
#    ever holds the rows of the warehouse it was built from
# 5. `evidence sources --strict` runs each query in dashboard/sources/ on the warehouse
#    and saves its rows under dashboard/.evidence/. --strict makes a failed query stop it
# 6. `evidence build:strict` writes the site to dashboard/build/. Strict makes the build
#    stop when a component on a page shows an error: one handed no rows that has no
#    empty state, or a `<Value>` whose query failed. The plain `evidence build` would
#    write the site with the error on the page
# 7. the build's output is read for a failed page query. A query that fails behind a
#    table, a chart or an {#each} only draws an error box: Evidence prints a line with
#    "$(QUERY_FAILED)", exits 0 and writes the site all the same. So the output is shown
#    as it comes and copied to a scratch folder (`tee`), with an empty file beside it
#    when Evidence exited 0: a pipe keeps only its last command's exit status, and
#    make's shell has no `pipefail`. No such file fails the target, and so does the
#    marker in the output. Either way dashboard/build/ is removed first, so a build
#    that failed never leaves a site behind, whole or half written. The scratch folder
#    is removed on every path the recipe runs to its end, pass or fail. A build that is
#    interrupted (Ctrl-C) stops before that: once the build step has started, the folder
#    stays under TMPDIR, holding what the build had printed and no rows. It leaves no
#    site: the last one is removed before the source step, and Evidence copies the new
#    one into dashboard/build/ only when its build has finished. A build interrupted
#    during that copy would leave a site half written, which the next build removes
#    first. The folder is made under TMPDIR by a template that names the place:
#    `mktemp -d` with no template ignores TMPDIR on a Mac
# Both Evidence commands run with usage statistics off, and offline to npm: Evidence
# starts its build through npx, which may then run only what is installed.
dashboard-build: ## build the dashboard's static site in dashboard/build from the warehouse `make load` fills
	warehouse="$$($(PY) -m ingestion.warehouse_path)" && \
		relative="$$($(PY) -c '$(RELATIVE_PATH)' "$$warehouse" dashboard/sources/backtrack)" && \
		{ $(PY) dashboard/build_results_check.py "$$warehouse" || { rm -rf dashboard/build; exit 1; }; } && \
		$(MAKE) -s --no-print-directory dashboard/node_modules/.package-lock.json && \
		cd dashboard && \
		rm -rf build .evidence/template/static/data && \
		SEND_ANONYMOUS_USAGE_STATS=no npm_config_offline=true EVIDENCE_SOURCE__backtrack__filename="$$relative" $(EVIDENCE) sources --strict && \
		scratch="$$(mktemp -d "$${TMPDIR:-/tmp}/backtrack-dashboard-build.XXXXXX")" && \
		{ SEND_ANONYMOUS_USAGE_STATS=no npm_config_offline=true EVIDENCE_SOURCE__backtrack__filename="$$relative" $(EVIDENCE) build:strict && touch "$$scratch/exited-0"; } 2>&1 | tee "$$scratch/output" && \
		if [ ! -e "$$scratch/exited-0" ]; then rm -rf "$$scratch" build; exit 1; fi && \
		if grep -qF '$(QUERY_FAILED)' "$$scratch/output"; then rm -rf "$$scratch" build; echo 'Build stopped: a page query failed (its "$(QUERY_FAILED)" line above names it). No site was written.' >&2; exit 1; fi && \
		rm -rf "$$scratch"

# Builds the site from what is already loaded, then serves the built folder with Python's
# own web server until Ctrl-C. It listens on this laptop only (127.0.0.1).
# `make dashboard REFRESH=1` runs `make all` first, and stops there if it fails.
# `make dashboard PHONE=1` listens on every network this laptop is on (0.0.0.0) and prints
# the address to open on the phone. The site has no login, so that is for the home Wi-Fi.
# Three recipe lines: when one fails, make stops and the next never runs.
dashboard: ## build the dashboard and serve it on this laptop (REFRESH=1 runs `make all` first, PHONE=1 serves to the home network)
	@if [ "$(REFRESH)" = "1" ]; then $(MAKE) --no-print-directory all; fi
	@$(MAKE) --no-print-directory dashboard-build
	@if [ "$(PHONE)" = "1" ]; then \
		address="$$($(PY) -c '$(LAN_ADDRESS)')" || { echo "PHONE=1 needs a network, and this laptop is on none." >&2; exit 1; }; \
		bind=0.0.0.0; \
		echo "On the phone, on the same Wi-Fi, open http://$$address:$(DASHBOARD_PORT)"; \
		echo "Anyone on the same network can open it: the site has no login. Ctrl-C stops it."; \
	else \
		bind=127.0.0.1; \
		echo "Open http://127.0.0.1:$(DASHBOARD_PORT) on this laptop. Ctrl-C stops it."; \
	fi; \
	$(PY) -m http.server $(DASHBOARD_PORT) --bind "$$bind" --directory dashboard/build

# TESTS picks a part of the suite, in pytest's own words: `make test TESTS=tests/test_sync.py`.
# CI runs the suite in three parts that way. Left out, everything runs.
test:   ## run pytest
	$(PY) -m pytest -q $(TESTS)

lint:   ## run ruff
	.venv/bin/ruff check .
