# The four secrets the sync's Lambda function reads at the start of every run
# (ADR 0016): the three Spotify values and the heartbeat URL.
#
# They live in Parameter Store, AWS's key-value store for settings. Terraform only
# makes the four names. I put the real values in by hand in the console, so no
# secret is ever in this repo, in a plan or in the state file.

# One block makes all four: for_each runs it once for each name in the list. The
# names are the ones ingestion/api/lambda_handler.py asks for, and a test compares the
# two lists.
resource "aws_ssm_parameter" "sync" {
  for_each = toset([
    "spotify_client_id",
    "spotify_client_secret",
    "spotify_refresh_token",
    "heartbeat_url",
  ])

  name = "/backtrack/sync/${each.key}"

  # A SecureString is stored encrypted. No key is named here, so AWS uses its own
  # key for Parameter Store, which is free. A key of my own would cost US$1 a month.
  type = "SecureString"

  # A parameter can't be created empty, so it starts with a dummy value. value_wo
  # is write-only: Terraform sends it to AWS and never saves it in the state file,
  # and it never reads the real value back.
  value_wo = "placeholder"

  # Terraform sends value_wo again only when this number changes. Raising it would
  # put the placeholder back over the real value in all four, so it stays 1.
  value_wo_version = 1

  # The console's edit form has a description box beside the value. This block sets
  # no description, so one typed there would make Terraform plan an update to take
  # it off again. An update re-sends the parameter, and Terraform has no real value
  # to send. So it leaves the description alone.
  lifecycle {
    ignore_changes = [description]
  }
}
