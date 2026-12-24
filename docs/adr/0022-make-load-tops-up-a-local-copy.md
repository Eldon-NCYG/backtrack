# 0022: `make load` tops up a local copy of the bucket, then loads it

- **Status:** accepted
- **Date:** 2026-12-17
- **Changes:** [ADR 0005](0005-cloud-sync-in-phase-1.md). `make load` builds the warehouse from a local copy of the bucket that it tops up first, not from the bucket itself. Its read-only access for `make load` stands, and is now used. The rest stands.
- **Note:** the export's top-up leaves a mark of its own on a delivery it is still copying, a file named `incomplete.mark`, and takes it away once the copy is whole. The mark is the top-up's own file and the only one it ever deletes: it still never deletes a file it copied from the bucket, or one that is only on my laptop.

## Context

`make load` rebuilds `raw.plays_api` and `raw.playlists_api` from one folder ([ADR 0021](0021-staging-removes-the-repeats.md)). The real plays are in the S3 bucket, where the sync lands a file on every run, and nothing copies them down. So the real warehouse can't be built yet. The phase 2 spec kept the question open: does `make load` read S3 directly, or copy the bucket to a local folder first?

[ADR 0005](0005-cloud-sync-in-phase-1.md) gave my laptop read-only access to the bucket for `make load`. As built it is a role, reached through the `backtrack-read` profile, which uses the `backtrack-admin` sign-in ([runbook](../runbooks/aws-setup.md)). That sign-in comes from `aws login`. boto3, AWS's Python library, can only read that kind of session with the AWS Common Runtime package, `awscrt`, and the project didn't have it.

The bucket is write-once ([ADR 0012](0012-uploads-are-as-delivered-and-write-once.md)): the sync adds a file and never changes one.

## Decision

`RAW_ROOT` (`data/raw`) is a local copy of the bucket's API files. For a real raw zone with `RAW_BUCKET` set, `make load` tops the copy up first, then loads the folder as before.

- **The top-up.** It lists the keys under `raw/spotify_api/` in the bucket and downloads each `.json` file that isn't in `RAW_ROOT` yet, or is there with a different size. A file's place under `RAW_ROOT` is its key without `raw/`.
- **It only adds.** It never deletes a file and never writes to the bucket. A file that is only on my laptop, from a `make sync` run by hand, stays and loads too.
- **Two S3 calls.** ListObjectsV2 and GetObject, the two the read-only role allows.
- **No broken files.** Each download is written under a `.partial` name and then renamed, so a download that stops never leaves a broken `.json`. The loader ignores `.partial` files.
- **One line.** Before the report it prints `Top-up: N files in the bucket, N already here, N fetched.`
- **Offline.** `make load OFFLINE=1` skips the top-up and loads the copy as it is, and says so on its first line. With no `RAW_BUCKET` in `.env`, a real load also loads the copy only, and says so. A fake load never touches AWS.
- **A failed top-up** (an expired sign-in, no network, a key it refuses) is one line and a non-zero exit, before the warehouse is opened, so the tables are unchanged. An expired sign-in says to run `aws login --profile backtrack-admin`.
- **Sign-in.** `.env` sets `AWS_PROFILE=backtrack-read`, `AWS_REGION` and `RAW_BUCKET`, and make exports them. boto3 reads the `backtrack-read` profile, which switches into the read-only role using the `backtrack-admin` session. The project now depends on `botocore[crt]`, which brings `awscrt`, and `make setup` installs it. It is not in the `lambda` dependency group, so the sync function's zip is unchanged.

## Why

I picked the local copy over DuckDB reading S3 on 2026-12-15. My reason, given on 2026-12-17, in my words: "Re-loads are free and offline". A second load finds every file already here, so it fetches nothing and needs no network.

For the sign-in I took the recommendation and gave no reason of my own. The recommendation's reason: boto3 uses the `aws login` session as it is, with one package added and nothing new to set up on my laptop.

`make load OFFLINE=1` exists because the copy is for offline re-loads. It is a flag, so a load from a stale copy is never silent.

## Alternatives considered

- **DuckDB's `httpfs` extension reads S3 directly:** no copy to keep. But it is an extension to install and a second place that handles the AWS sign-in, and every load reads every file again over the network.
- **`aws s3 sync` from the Makefile:** no Python, and the CLI signs in by itself. But its output and errors name the bucket, and the name holds the account ID. It decides by size and time, and it can only be tested against the real bucket.
- **A `credential_process` profile:** the AWS CLI hands its credentials to boto3, so there is no new package. But it is one more profile to set up, and the CLI starts on every load.

## Consequences

- My laptop holds a second copy of real plays, inside `data/`, which git ignores.
- The bucket stays the real record. The copy can be deleted and fetched again.
- S3 charges per request. A load is one list request per 1,000 keys plus one get per new file. At 36 sync runs a day that is a few thousand gets a month: well under one US cent at S3's list prices. The download itself sits inside the 100 GB a month AWS doesn't charge for. A re-load fetches nothing.
- `awscrt` is a new compiled dependency, to keep in step with boto3.
- ADR 0005 said `make load` builds the warehouse from the bucket. It now builds it from the local copy, and the read-only role is what tops the copy up.
- The first real load is mine. It is what confirms the key of a play on real data ([ADR 0021](0021-staging-removes-the-repeats.md)), so the phase 2 spec's question on the key stays open until then.
- The phase 2 spec's question on whether `make load` reads S3 directly is closed.
