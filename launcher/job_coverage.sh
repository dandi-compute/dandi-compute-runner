#!/bin/bash
#
# Count, for each pipeline, how many of the assets that qualify for it have a successful job, and
# publish the counts to the job-coverage branch of the global logs repository, where the Status page
# of dandi-compute-page can read them. Run by the crontab on the login node every 4 hours.
#
# The counts are what `dandicompute jobs coverage` of dandi-compute-core writes, in total and per
# Dandiset, one JSON file per pipeline. It reads only public data. When it fails for a pipeline, that
# pipeline's earlier file stays, if there is one. Its `generated_at` says when it was made. The run
# still publishes the other pipelines, and then fails.
#
# Run on its own it records itself in the global logs repository (see launcher/record.sh).
if [ -z "${DANDI_COMPUTE_RECORDED:-}" ]; then
    exec /orcd/data/dandi/001/dandi-compute/dandi-compute-runner/launcher/record.sh logs job-coverage -- "$0"
fi

set -uo pipefail

# The pipelines of dandi-compute-core's pipeline_configs.json.
PIPELINES=(aind+ephys lfp)
# publish_checksum_mismatches.sh publishes every .json file in here.
DIRECTORY=/orcd/data/dandi/001/dandi-compute/dandi-compute-global-logs/untracked/job-coverage
RUNNER_REPOSITORY=/orcd/data/dandi/001/dandi-compute/dandi-compute-runner
# dandi-compute-core's command, from the shared environment Update codebase installs it in.
DANDICOMPUTE=/orcd/data/dandi/001/environments/name-dandi+compute_env/bin/dandicompute
# For each pipeline. It takes under a minute, so a run this long is stuck.
TIMEOUT_SECONDS=1800

mkdir -p "$DIRECTORY" || exit 1
status=0
for pipeline in "${PIPELINES[@]}"; do
    file="$DIRECTORY/$pipeline.json"
    # Moved into place in one step, so that half a file is never published.
    timeout --kill-after=60 "$TIMEOUT_SECONDS" "$DANDICOMPUTE" jobs coverage --pipeline "$pipeline" --output "$file.new" \
        && mv "$file.new" "$file" && continue
    echo "$pipeline: not counted; any earlier file stays" >&2
    status=1
done

"$RUNNER_REPOSITORY/launcher/publish_checksum_mismatches.sh" job-coverage || status=1
exit "$status"
