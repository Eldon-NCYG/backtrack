# 0017: The Terraform is grouped into three modules by use case

- **Status:** accepted
- **Date:** 2026-12-14
- **Changed by:** [ADR 0016](0016-scheduler-and-lambda-run-the-sync.md). Its clean-up removed `workflow_role.tf` and the workflow's role, so there are 29 `moved` blocks, two outputs and two roles for the budget action to stop. The three modules stand.
- **Changed by:** [ADR 0028](0028-a-separate-role-uploads-the-export.md). In phase 3 the `raw_zone` module also builds the laptop's upload role and hands it to `cost`, so the budget action stops three roles and there are three outputs again.

## Context

The Terraform was 13 files, about 930 lines and 32 resources, all flat in `infra/`. Only the file names grouped them. I asked for the files to be grouped into folders by use case.

In Terraform that is more than moving files. Terraform reads only the `.tf` files in the directory it runs from. A subfolder is a separate module, a folder of `.tf` files that the top level has to call. Every resource in it gets a new address: `aws_s3_bucket.raw` becomes `module.raw_zone.aws_s3_bucket.raw`. The address is the name the state file keeps a resource under, and the state file is Terraform's record of which real resource each address stands for. So unless it is told otherwise, Terraform reads a new address as "delete the old one, create a new one".

## Decision

The files are grouped into three modules under `infra/modules/`, one per use case:

- **`raw_zone`:** the bucket and the laptop's read-only role.
- **`sync`:** the function, its secrets, its schedule, its alarm and the workflow's role.
- **`cost`:** the budget, the anomaly alerts and the budget action.

There is one `moved` block per resource, 32 in all, in `infra/moved.tf`. A `moved` block gives a resource's old address and its new one, so Terraform renames it in the state and leaves the real resource alone. Nothing in AWS changes.

The top level keeps `versions.tf`, `providers.tf`, `variables.tf` and `outputs.tf`, and a new `main.tf` calls the three modules. There is one state file, as before. The three outputs, `raw_bucket_name`, `sync_role_arn` and `read_role_arn`, keep their names.

The wiring goes one way: `raw_zone` gives the bucket to `sync`, and `sync` gives `cost` the three roles the budget action stops.

## Alternatives considered

- **Staying flat:** it costs nothing, and it is what Claude recommended. Modules usually pay off when a block is reused, such as a dev and a prod copy, and this project has one of everything. But the files stay in one folder.
- **Flat, with clearer file-name prefixes:** Terraform ignores file names, so a rename is free and needs no `moved` block. But there are still no folders.
- **A separate state per folder:** a mistake in one can't touch another. But it is three states to back up and three plans to run, for one person and one environment.

## Consequences

- A reference from one use case to another now goes through a module output and a variable. The dependencies between use cases are explicit, and they run one way.
- The safety check for the move is the plan. It must show moves only: 0 to add, 0 to change and 0 to destroy ([runbook](../runbooks/aws-setup.md)).
- No setting guards against a missed `moved` block, not even the bucket's `prevent_destroy`. That setting lives in the resource block, and Terraform does not apply it to an address whose block is gone, so it would plan the delete. For all 32 resources the check is reading the plan.
- `terraform init` has to be run once after the change, so Terraform registers the modules.
- The `moved` blocks can be removed in a later clean-up, once the apply has renamed every resource in the one state file.
- The tests that pin the Terraform now read the module folders.
