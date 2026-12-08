#!/bin/bash
#SBATCH --job-name=DANDI-Compute-Submitter
# Every workflow step on this runner runs inside this job, beside the runner itself and the
# DataLad and duct of launcher/record.sh. Creating job capsules alone peaks above 500 MB.
#SBATCH --mem=4GB
#SBATCH --cpus-per-task 1
#SBATCH --partition=mit_preemptable
# Each relaunch leaves the runner offline for a few minutes (cron resubmits within a minute, then
# the job waits its turn in the queue) and kills any workflow step running on it, so the job asks for
# the partition's longest time limit. --time-min lets the backfill scheduler start it with less, down
# to 12 hours, when the full 2 days would run into a maintenance reservation, so it is never held
# back by one longer than the 12-hour job it replaces was.
#SBATCH --time=2-00:00:00
#SBATCH --time-min=12:00:00

source /etc/profile.d/modules.sh
module load miniforge
conda activate /orcd/data/dandi/001/environments/name-dandi+compute_env
# Without -n: a standby submitted before the running job's time limit (see
# launcher/submit_submitter.sh) waits here for the old runner to end, then takes over at once.
flock /orcd/data/dandi/001/dandi-compute/flocks/submitter.lock /orcd/data/dandi/001/dandi-compute/runners/submitter/actions-runner/run.sh
