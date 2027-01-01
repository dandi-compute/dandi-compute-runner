# DANDI Compute (Runner)

Automatic CRON-based submission of jobs from the [DANDI Compute: AIND Queue](https://github.com/dandi-compute/queue).



## Why doesn't this repository allow Pull Requests from external forks?

This repository uses a self-hosted runner instead of GitHub-hosted Actions runners.

This means that external users could fork and submit a pull request that contains code modifications that might expose secrets or other hostile actions.

While this could be mitigated through careful permissioning and approval of run triggers before accepting contributions, it is much safer overall to simply disable them.

If you have any questions or suggestions, please raise an Issue instead.

The repository is kept public to allow anyone to see the runtime logs of the submission process, as well as the success/failure/timestamp of the triggers.



## How to setup the runners

1. Go to Settings -> Actions -> Runners -> New self-hosted runner -> Linux
2. Log into https://engaging-ood.mit.edu/ -> Open a new cluster shell
3. `cd /orcd/data/dandi/001/dandi-compute/dandi-compute-runner`
4. Follow copy & paste instructions from Settings
5. Use the default runner group
6. Give the runner the name `submitter`
7. Add the labels `mit`, `engaging`, and `submitter`
8. Use the default work directory
9. On the login node, install the crontab from [`launcher/crontab`](launcher/crontab):

   ```bash
   crontab /orcd/data/dandi/001/dandi-compute/dandi-compute-runner/launcher/crontab
   ```

   That file is the only copy of the crontab. It replaces the whole user crontab, including the backup jobs it also lists. It is reinstalled automatically (see [Keeping the crontab installed](#keeping-the-crontab-installed)), so change the file rather than the live crontab.

The runner itself runs as a Slurm job of up to 2 days (at least 12 hours, when a maintenance reservation is near) on `mit_preemptable` with 4 GB of memory ([`launcher/launch_submitter.sh`](launcher/launch_submitter.sh)). Every step of the workflows on this runner runs inside that job and shares its memory with the runner and with the DataLad and duct that record the step. A step that goes over it is killed with exit code 137. A change to the job's resources takes effect when the runner is next relaunched. To apply one sooner, cancel the `dc-man` job while no workflow is running on it, and cron resubmits it within a minute.

## Keeping the crontab installed

The cluster's periodic cleanup can wipe the user crontab on the login node. That stops every entry in it, including the one that relaunches the runner (which runs as a Slurm job of up to 2 days), so the runner goes offline at its next time limit and the cluster triggers stop.

```
source /orcd/data/dandi/001/dandi-compute/dandi-compute-runner/launcher/install_crontab.sh
```

[`launcher/install_crontab.sh`](launcher/install_crontab.sh) reinstalls `launcher/crontab` whenever the existing crontab differs from it. Three things run it:

- The [Refresh crontab](https://github.com/dandi-compute/dandi-compute-runner/actions/workflows/refresh-crontab.yml) workflow, every hour. Its schedule is on GitHub, so it still runs when the crontab is gone, and it is what sends the runner offline email (see [When the runner is offline](#when-the-runner-is-offline)). Its reinstall step runs on the runner, though, so it can only put the crontab back while the runner is still up.
- [`launcher/revive.sh`](launcher/revive.sh), a small Slurm job that reinstalls the crontab and then chains the next hour's run with `sbatch --begin`. It runs on the cluster rather than on the runner, so it is the one that puts the crontab back once both the crontab and the runner are gone — the case Refresh crontab cannot reach, since its own reinstall needs the runner. The chain has no restart of its own, so a `revive` entry in `launcher/crontab` reseeds it (guarded by job name, like the runner's submission) whenever no `dc-rev` job is queued or running; while the crontab is gone that entry is gone too, and the running chain is what carries it through until it reinstalls the crontab.
- The [Update codebase](https://github.com/dandi-compute/dandi-compute-runner/actions/workflows/update-codebase.yml) workflow, right after it pulls this repository. A change to `launcher/crontab` therefore takes effect with the scripts it calls, rather than at the next Refresh crontab run that reaches the runner. When `dc-` replaced the job names (#143), the old crontab stayed installed for 8½ hours after the pull. Its submitter line still guarded on the old job name, and it had no revive line.

If the crontab, the runner and revive's chain are all gone at once, reinstall the crontab by hand from a login node shell; cron then relaunches the runner within a minute and reseeds revive.

## When the runner is offline

The runner is usually offline only briefly, between the end of its Slurm job at its time limit (or a preemption) and the relaunch, so an offline runner is not treated as a failure and sends no email until it has lasted 3 days.

- Workflows that run unattended (Dispatch job capsules, Create job capsules, Update container images, Clean work directory and Refresh crontab) start with a GitHub-hosted **Check runner is online** job ([`.github/actions/check-runner`](.github/actions/check-runner/action.yml)). While the runner is offline, it skips the self-hosted job and the run still succeeds, with a notice saying so. Create job capsules, Update container images and Clean work directory first wait up to 60 minutes for the runner to come back. Dispatch job capsules does not wait, since the login node starts it again 15 minutes later while there is work. Skipped work is not retried until the workflow's next run.
- Workflows that are only started by hand (Archive jobs, Cleanup misplaced blobs, Create one job capsule, Update codebase) have no check. While the runner is offline, their job waits for it in GitHub's queue and runs once the runner is back. GitHub fails a self-hosted job that has waited about a day.
- Only [Refresh crontab](https://github.com/dandi-compute/dandi-compute-runner/actions/workflows/refresh-crontab.yml) reports an outage. When it finds the runner offline, its **Runner offline watchdog** job looks for the newest run of Refresh crontab that got onto the runner. If there is none from the last 72 hours (`OFFLINE_ALERT_HOURS`), the watchdog fails and the runner offline email goes out, at most once a day. GitHub's own email about the failed run comes on every run of Refresh crontab until the runner is back.

## Global logs

Everything that runs on the cluster outside a job capsule is recorded in
[dandi-compute-global-logs](https://github.com/dandi-compute/dandi-compute-global-logs), checked out at `/orcd/data/dandi/001/dandi-compute/dandi-compute-global-logs`. That covers every step of the self-hosted workflows, the cron trigger for dispatching, the submissions of the [S3 backup](#s3-backup) jobs, the daily [error report](#error-reports), a `squeue` snapshot every 5 minutes ([`launcher/monitor.sh`](launcher/monitor.sh): this user's jobs with their priority, QOS and pending reason, and beside them `sprio`'s breakdown of each pending job's priority, this user's `sshare` fair-share and the limits of the partitions and QOS the jobs run under, which are read at most once an hour; then, to show where this user stands among the others, `sprio` for every user's pending jobs in `mit_normal` and `mit_preemptable` (`priority_all.txt`) and, at most once an hour, `sshare` for every user of the `mit_general` account with recent usage (`fairshare_all.txt`). The global logs repository is public, so other users appear only under pseudonyms keyed by a salt that stays on the cluster, without their job IDs or account ([`launcher/scrub_monitor_other_users.sh`](launcher/scrub_monitor_other_users.sh) removes both from the snapshots recorded before they were left out), and where the cluster's `PrivateData` setting hides other users these two tables hold this user's rows only or are left out) and a disk usage snapshot every 30 minutes ([`launcher/disk.sh`](launcher/disk.sh): `df` for the DANDI project directories, on space and on the number of files (inodes) with their limits, then the home directory's quota report from `~/orcd/.quota`, the one shown at login, with its usage and limits on space and on the number of files; `df` of the home directory would only show the filesystem it shares with every user; then the [mirrored blobs no longer in the bucket](#s3-backup) that are waiting to be deleted from the mirror, with their list beside the output). The logs of job capsules themselves stay with each capsule and go to DANDI with it.

Each disk usage snapshot also holds `work-usage.tsv`, the size of every folder of the shared work directory `/orcd/data/dandi/001/dandi-compute/work`, largest first. Most are the Nextflow work directories of job capsules, which are kept after the job has ended until the monthly Clean work directory workflow empties them. [`launcher/work_usage.sh`](launcher/work_usage.sh) measures them once a day, at 02:40, since going through every file takes long. The snapshots in between repeat the table, and its `measured_at` column says when it was made.

[`launcher/record.sh`](launcher/record.sh) does the recording: `record.sh KIND NAME -- COMMAND...` runs the command and records it on that day's branch for its kind (`logs/YYYY-MM-DD`, `errors/YYYY-MM-DD`, `monitor/YYYY-MM-DD` or `disk/YYYY-MM-DD`, so the kinds update independently), under `logs/{timestamp}-{name}/` or, for the snapshot kinds and grouped by hour, `monitor/{HH}/{timestamp}-squeue/` and `disk/{HH}/{timestamp}-usage/`. A snapshot also writes its path relative to its kind's directory (`{HH}/{timestamp}-{name}`) to that kind's `LATEST` (`monitor/LATEST`, `disk/LATEST`), so the newest one can be looked up without listing the directory. Once a snapshot's day branch is on GitHub, it also points the persistent `monitor/latest` or `disk/latest` branch at that day: its one file, `LATEST`, names the newest day branch of that kind, so the newest snapshot can be found even on a day with no branch, such as just after midnight or while the snapshots are down. Only each day's first snapshot changes it, and it never moves back to an earlier day.

- Each record is a `datalad run` commit holding the exact command, its directory and its exit status. The command's `stdout` and `stderr` are saved beside it, and it runs inside duct, which saves its `info.json` and `usage.jsonl` under `.duct/`. DataLad and duct come from `/orcd/data/dandi/001/environments/name-datalad_env`, which the Update codebase workflow creates when it is missing, or else from the LFP capsules' `name-lfp_environment`; without either the command is recorded with plain git.
- The record is made in a throwaway clone and then moved onto the day's branch in the shared checkout's worktree for its kind (`untracked/worktrees/logs`, `untracked/worktrees/errors`, `untracked/worktrees/monitor` or `untracked/worktrees/disk`), which is locked only for that move and the push. Each kind has its own worktree and lock, so the snapshots and the tasks never wait on each other.
- Recording never stops the work: the command always runs, its exit status is passed through, and anything that went wrong is pushed in the record's `record.log`. If the shared checkout is busy or broken, the record is pushed straight to GitHub. If GitHub cannot be reached, it is kept in `untracked/unpushed/` and delivered with the next record.
- The day branches are ephemeral: each kind's first delivery of the day deletes from GitHub its day branches older than 30 days (`DAY_BRANCH_RETENTION_DAYS` in `record.sh`), and notes which in that record's `record.log`. A day branch the shared checkout could not push for that long is dropped as well. `main`, `monitor/latest`, `disk/latest`, `monitor-history` (one line per squeue snapshot, written every hour by [`launcher/publish_monitor_history.sh`](launcher/publish_monitor_history.sh) for the Status page's history charts; besides this user's own jobs, fair-share and priority it summarizes the distribution of the account's fair-share factors with this user's percentile, and the rank of this user's best pending job and of the runner's own job in each partition's queue), `checksum-mismatches` (the ledger of the [S3 backup](#s3-backup)'s checksum mismatches), `not-in-bucket` (its record of blobs no longer in the bucket), `blob-copy-repeats` (the blobs its blob backup copied more than once), `evictions` (its latest eviction plan and every blob it evicted, from [`publish_checksum_mismatches.sh evictions`](launcher/publish_checksum_mismatches.sh)) and `backup-status` (its dashboard) are never deleted; when `monitor/latest` names a deleted day, the dashboard falls back to listing the `monitor/` branches.
- Workflow steps are recorded through each self-hosted job's `defaults.run.shell`, which also keeps the step's script and the run's URL. That shell starts in plain bash and hands the step to `record.sh` only when it is on the machine, so a checkout that predates `record.sh` still runs every step (unrecorded) and the Update codebase workflow can bring it in.

To set it up, clone the repository with a token that can push to it (contents: write) in its URL:

```bash
git clone https://x-access-token:<token>@github.com/dandi-compute/dandi-compute-global-logs /orcd/data/dandi/001/dandi-compute/dandi-compute-global-logs
chmod 600 /orcd/data/dandi/001/dandi-compute/dandi-compute-global-logs/.git/config
```

Every push goes through that clone's origin. Since duct samples the command line of every process a step starts, every file and message of a record passes through [`launcher/redact.sed`](launcher/redact.sed) before it is committed, which masks GitHub tokens, `Authorization` headers, credentials in URLs and DANDI API keys, including the one `record.sh` itself runs with wherever it appears. duct's `info.json` also leaves out the `system` and `env` duct records (host, user, OS, SLURM variables), through [`launcher/strip_duct_info.py`](launcher/strip_duct_info.py). Records made before that masking can hold a token, which GitHub's push protection rejects; [`launcher/scrub_global_logs.sh`](launcher/scrub_global_logs.sh) masks every record the shared checkout has not pushed yet, rewriting only the file versions that need it without checking anything out, and the next record pushes them.

## Home directory cleanup

The home directory has a quota on both space and number of files (shown in the disk usage snapshots), and a few caches and logs fill it. As part of the cluster-wide cleanup, cron on the login node runs [`launcher/clean_home.sh`](launcher/clean_home.sh) every Sunday at 04:00 (login node time), which deletes:

- the Apptainer blobs older than 7 days in `~/.apptainer/cache/blob/blobs/sha256/`
- every dandi-cli log in `~/.local/state/dandi-cli/log/`

Something in the pipelines runs Bazel, whose output root fills with hundreds of thousands of files within hours. Cron runs [`launcher/clean_bazel.sh`](launcher/clean_bazel.sh) for it every 15 minutes (at 7, 22, 37 and 52 past the hour). A run still deleting when the next is due holds a lock in `/orcd/data/dandi/001/dandi-compute/flocks/`, and the next is skipped.

The output root is kept out of the home directory: `~/.bazelrc` is a symbolic link to [`launcher/bazelrc`](launcher/bazelrc), which sets `startup --output_user_root=/orcd/data/dandi/001/dandi-compute/work/bazel`. Each run makes the link when there is no `~/.bazelrc`. One that is anything else is left alone, and the run fails until it is removed. A container that binds the home directory but not `/orcd/data/dandi/001` sees a dangling link, which Bazel skips, so there Bazel falls back to `~/.cache/bazel/_bazel_$USER/` rather than failing. The run clears both output roots the same way. The monthly [Clean work directory](https://github.com/dandi-compute/dandi-compute-runner/actions/workflows/clean-workdir.yml) workflow leaves `work/bazel` alone (from dandi-compute-core 0.12.5), as it does `work/apptainer_cache`.

Bazel may be running on any node, and deleting what it is using would break that job, so the run deletes only what has been idle for 60 minutes (`IDLE_MINUTES`):

- each output base (one per workspace Bazel ran in, named by a hash) once nothing directly in it or in its `server/` directory has changed for that long; a running Bazel command reports its progress to `command.log` there at least once a minute, even while an action runs without a word
- `install/` (Bazel's own install bases) and `cache/` (its download cache), which every output base of the same root uses, only when none of those was kept and they have not changed for that long either

What is idle is deleted even if a program started from it is still running. For each output base, the run also says which workspace it belongs to (from Bazel's `DO_NOT_BUILD_HERE` file), which shows what is running Bazel.

Each run of either script is recorded in the global logs under `logs/` (`clean-home` and `clean-bazel`), with what each step deleted and, for Bazel, what was kept and why. A directory that is not there is skipped, and the run exits non-zero if anything could not be deleted. To run either by hand from a login node shell (they record themselves there too):

```bash
/orcd/data/dandi/001/dandi-compute/dandi-compute-runner/launcher/clean_home.sh
```

```bash
/orcd/data/dandi/001/dandi-compute/dandi-compute-runner/launcher/clean_bazel.sh
```

## S3 backup

The cluster keeps a mirror of the DANDI S3 bucket on the project partitions, and every job capsule reads its input blob from it. The jobs that keep it up to date are dandi-compute-core's `dandicompute backup` (see [its documentation of the S3 backup](https://github.com/dandi-compute/dandi-compute-core/blob/main/docs/backup.md)), formerly [simple-s3-backup](https://github.com/dandi/simple-s3-backup). Their SLURM scripts are those of the dandi-compute-core checkout at `/orcd/data/dandi/001/dandi-compute/dandi-compute-core`, in `src/dandi_compute_code/backup/slurm/`, and they run from the shared `name-dandi+compute_env` environment, which the [Update codebase](https://github.com/dandi-compute/dandi-compute-runner/actions/workflows/update-codebase.yml) workflow installs that checkout in. The backup runs whatever that checkout holds: an unmerged branch checked out by hand in the old simple-s3-backup checkout stopped the blob backup from June to November 2026, and the `backup-checkout` section of the [error report](#error-reports) shows the checkout against GitHub's `main`. The crontab submits the jobs through [`launcher/backup.sh`](launcher/backup.sh), which names them:

| Job | Cron (login node time) | What it does |
|---|---|---|
| `dc-Backup-Blobs` | daily at 22:00, unless the previous array is still running | Copies new blobs, in a 16-task array with one task per first hex digit of the content ID, each task running for up to 48 hours |
| `dc-Backup-Nonblobs` | daily at 18:00 | Copies everything outside `blobs/` and `zarr/` |
| `dc-Update-Backup-Dashboard` | daily at 06:00 | Writes the backup's dashboard, which is published to [the `backup-status` branch](https://github.com/dandi-compute/dandi-compute-global-logs/tree/backup-status) of the global logs (see below) |
| `dc-Verify-Checksums` | daily at 10:00 | Compares the content of each mirrored blob with its ETag in the bucket, in a 16-task array, 4 tasks at a time |
| `dc-Verify-Blobs` | daily at 11:30 | Checks, by listing directories only, that each blob head is on the partition `partitions.json` assigns it and on no other |
| `dc-Backup-Priority-Blobs` | every 4 hours from 00:40, unless the previous one is still running | Copies the blobs of assets qualifying for the AIND ephys pipeline that no partition holds yet (`dandicompute backup priority-blobs`), so their job capsules need not wait up to two days for the blob array to reach them. The 00:40 run comes shortly after the 00:00 trigger of Create job capsules. It never touches a blob the mirror holds, and its lock is its own, so it may run while the blob array does |
| `dc-Evict-Blobs` | daily at 20:00 | Keeps each partition at 90% (`dandicompute backup evict`). Blobs under 6 months old or under 1 GB are kept. Every other blob scores its size times its age over its accesses (downloads and views, all history), and the plan keeps the highest scores off the mirror. On a partition over 92% it deletes them, highest score first, until the partition is at 90%, and records each in `/orcd/data/dandi/001/backup/evicted.tsv`. It runs before the 22:00 blob array, so the array reads a fresh plan |

The Zarr backup (`backup.sh zarr`) has been disabled since May 2026.

Which partition, `001` or `002`, holds each blob head (the first hex digit of the content ID) is set in one place, the backup's [`partitions.json`](https://github.com/dandi-compute/dandi-compute-core/blob/main/src/dandi_compute_code/backup/partitions.json), which ships with dandi-compute-core. The backup jobs place the heads by it, the dashboard job publishes each head's size in the bucket and where its directories are to [`data/blob_heads.json`](https://github.com/dandi-compute/dandi-compute-global-logs/blob/backup-status/data/blob_heads.json) of the dashboard, and the `missing-blobs` section of the [error report](#error-reports) reads it too. `dc-Verify-Blobs` (`dandicompute backup verify-blobs`) fails when a head has directories on a partition the spec does not assign it to, or none on the one it does. It deletes nothing: the blob backup fills a missing head, and the copies left on the other partition, which its log names in `[MISPLACED]` lines, are deleted with the [Cleanup misplaced blobs](https://github.com/dandi-compute/dandi-compute-runner/actions/workflows/cleanup-misplaced-blobs.yml) workflow (see [Deleting misplaced blob heads](#deleting-misplaced-blob-heads)).

The blob backup's `s5cmd cp --if-size-differ` compares only sizes, so `dc-Verify-Checksums` checks the content itself (see [Verifying the content of the blob mirror](https://github.com/dandi-compute/dandi-compute-core/blob/main/docs/backup.md#verifying-the-content-of-the-blob-mirror)). It caches each blob's checksum beside it as `.{blob_id}.checksum`, so after the first pass it reads only the blobs copied since. The first pass reads the whole mirror and takes several days: its tasks time out at 12 hours, which only gives a warning, and the next run carries on where they stopped. A copy that does not match is deleted, with its cached checksum, and the next blob backup copies it afresh, as it copies any blob that is missing. The task then exits 3, and its log names each blob it deleted in a `[MISMATCH DELETED]` line. `dandicompute backup verify-checksums <task_id> --repair` copies them again at once instead.

Every mismatch, and what became of it (`deleted`, `delete-failed`, `repaired`, `repair-failed`, or `resolved` once the backup copied the blob again and it matched), is also appended to a ledger that is never pruned, `/orcd/data/dandi/001/backup/checksum_mismatches.tsv`, one tab-separated line per event with the SLURM job whose log has the details, runs by hand included. Every hour [`launcher/publish_checksum_mismatches.sh`](launcher/publish_checksum_mismatches.sh) copies it, when it has changed, to [`checksum-mismatches.tsv` on the `checksum-mismatches` branch](https://github.com/dandi-compute/dandi-compute-global-logs/blob/checksum-mismatches/checksum-mismatches.tsv) of the global logs. That branch is not dated and never deleted, and its history keeps each version; each publication is recorded under `logs/` as well. The Check backup email links to it.

A mirrored blob that is no longer in the bucket is kept for 183 days (about 6 months) from when `dc-Verify-Checksums` first finds it missing, then deleted from the mirror, so the mirror is a delayed backup of whatever DANDI deletes; one back in the bucket before then is forgotten (see [Blobs no longer in the bucket](https://github.com/dandi-compute/dandi-compute-core/blob/main/docs/backup.md#blobs-no-longer-in-the-bucket)). When each was first found missing, and what became of it, is recorded in `/orcd/data/dandi/001/backup/not_in_bucket.tsv`, which `publish_checksum_mismatches.sh not-in-bucket` copies every hour, the same way, to [`not-in-bucket.tsv` on the `not-in-bucket` branch](https://github.com/dandi-compute/dandi-compute-global-logs/blob/not-in-bucket/not-in-bucket.tsv). The same job removes, once unchanged for a day, the partial downloads (`{blob_id}{random digits}`) that a blob backup task killed by SLURM leaves behind.

Every [disk usage snapshot](#global-logs) ends with the blobs that record says are waiting to be deleted (`dandicompute backup pending-deletions`, run from the shared environment). A blob is waiting while its last event is `missing`, and its 183 days run from the first `missing` since its last other event, as the checksum job counts them. The number of days, the partitions and which head goes on which come from the backup's `partitions.json`. The snapshot gives, per partition, how many such blobs it holds, their size, and their share of its used space, which is what deleting them frees. Then it gives how many are due within a week, a month, three months or later, with the soonest. One already due goes at the next checksum run of its head. Their list, soonest first, with each blob's partition, size, when it went missing and when it is due, is saved in the snapshot's record as `blobs-not-in-bucket.tsv`. [`launcher/record.sh`](launcher/record.sh) gives each recorded command its record's directory as `DANDI_COMPUTE_RECORD_DIRECTORY` for files like this one, and masks them like the rest. Git stores the list once for as long as the record stays the same. Each blob's size is read from the mirror once and cached in the global logs checkout's `untracked/not-in-bucket-sizes.tsv` until the record changes. A size that could not be read is read again at every snapshot, and the snapshot says how many blobs count as 0B for want of one. The Status page of [dandi-compute-page](https://github.com/dandi-compute/dandi-compute-page) shows the snapshot.

Each submission is recorded in the global logs under `logs/{timestamp}-backup-{kind}/`, with the job ID `sbatch` gave it. `backup.sh` submits nothing, and says so there, while a job of the same name is still pending or running ([`launcher/guarded-submit`](launcher/guarded-submit) `-N`). A day's run does not always end before the next is due: the blob array submitted at 22:00 on 2026-11-16 waited for a maintenance reservation until 10:57 the next day, so its tasks still held the backup's per-task locks when the next array started at 22:05, and all 16 of its tasks failed on them. The blob array's tasks run for up to 48 hours, the most `mit_preemptable` allows, since s5cmd cannot resume a download and a task killed at its time limit throws away the blobs it was still downloading. So the next blob array is submitted at the first 22:00 after the previous one has ended, and on a day when none is submitted because one is still running, Check backup jobs reports that, and fails only once the running one was submitted more than 72 hours before. The checksum array, 4 tasks at a time, takes two days or more, so the next one is submitted at the first 10:00 after it has ended. Each job writes its own output to `/orcd/data/dandi/001/backup/logs/{job name}-{job ID}.log`, or `{job name}-{array job}_{task}.log` for the arrays. Logs older than 30 days are deleted at the next submission. The blobs the blob backup copies are kept for good in a ledger of their own (see [The ledger of blob copies](#the-ledger-of-blob-copies)).

The [Check backup](https://github.com/dandi-compute/dandi-compute-runner/actions/workflows/check-backup.yml) workflow checks the backup every day at 23:30 UTC (18:30 on the cluster in winter, 19:30 in summer), after the day's nonblobs job, and emails when it finds a problem.

- **Check backup jobs** runs `sacct` on the runner for the jobs above. It fails when one of them was not submitted in the last 24 hours, or when a task of one ended in that time as `FAILED`, `OUT_OF_MEMORY` or `DEADLINE`. The email then shows the last lines of the first two failed tasks' logs. A `dc-Verify-Checksums` task that exited 3 counts as a checksum mismatch rather than a failure of the job: the report names each blob it deleted, from the `[MISMATCH DELETED]` lines of its log. A `dc-Verify-Blobs` failure comes with what to do about a misplaced or missing head, pointing to the Cleanup misplaced blobs workflow for a misplaced one. A task that timed out, was preempted, was cancelled or ended on a failure of its node (`NODE_FAIL`, `BOOT_FAIL`) only gives a warning. The check is skipped while the runner is offline.
- **Check mirror growth** runs on the runner and counts the blobs the blob backup copied in the last 3 days (`GROWTH_DAYS`), from the `cp s3://dandiarchive/blobs/...` line s5cmd writes to a `dc-Backup-Blobs` task's log for each blob it copies. It reports how many were copied and how many distinct blobs that was, and fails when none was copied while the bucket gained blobs. That catches a backup that stops copying without any task failing. How many the bucket gained, **Read bucket growth** takes from the history of the dashboard on a GitHub-hosted runner; the dashboard has not counted the mirror's blobs since the backup stopped walking them, and shows `—` for them. It then reports from the [ledger of blob copies](#the-ledger-of-blob-copies) how many blobs were copied ever and in the last 3 days, how many were ever copied more than once and why, with examples, and fails when a blob was copied again in the last 3 days for no reason the ledger knows of. Unexplained copies from before then only give a warning. The check is skipped while the runner is offline.
- **Check dashboard** runs on a GitHub-hosted runner and reads the backup's dashboard. It fails when the dashboard has not been updated for 3 days (`STALE_DAYS`), or a partition of the mirror is more than 93% full (`DISK_THRESHOLD`). These were the alerts of [dandi/backup-status](https://github.com/dandi/backup-status), where the dashboard was pushed until December 2026.
- **Check deletions** runs on the runner and reads the record of blobs no longer in the bucket on the cluster. It fails when a blob is still waiting more than 7 days (`OVERDUE_DAYS`) after the date the checksum job should have deleted it from the mirror (`dandicompute backup pending-deletions --overdue`), with the grace period from the backup's `partitions.json`. A head's checksum run comes every few days, hence the margin. That catches deletions that stop happening. While there is no record yet, it passes and says so. The check is skipped while the runner is offline.

The email goes out on every failed run, so at most once a day. See [Reading the Check backup email](#reading-the-check-backup-email).

### Reading the Check backup email

dandi-compute-core's `dandicompute backup check-email` writes it from what the checks hand over (see [its documentation](https://github.com/dandi-compute/dandi-compute-core/blob/main/docs/backup.md#the-check-backup-email)); the run's summary keeps each check's full report. The subject is the verdict, such as `Backup check: 1 failed (Nonblobs), 2 warnings`. The body has a line per check, problems first, then details of the problems only:

```
❌ Nonblobs: out of memory after 1 min (31818472) · 0 done
⚠️ Blobs: 9 timed out at 48 h · 1 done · 2 running
⚠️ Verify-Checksums: timed out after 12 h (31618335_9) · 16 done · 0 mismatches
✅ Update-Dashboard 1 · Verify-Blobs 1 · Priority-Blobs 6
✅ Copies (3 d): 23,959 blobs · 0 repeats · bucket +13,923
✅ Deletions: none pending
✅ Dashboard: updated 12-05 06:07 · 001 82.8% · 002 74.4%
✅ Checksums: 86% current (712 TB/820 TB) · 1.2 TB never read · 30 TB overdue · oldest 2026-08-01
```

- ❌ is what fails a check, ⚠️ what only gives a warning, ❔ a check that did not run (the runner offline) or did not report. The marks follow the checks above; the email only lays them out.
- A backup job's line names the jobs by their name without `dc-` (and `Backup-`), says how its tasks of the last 24 hours ended, grouped by state and time (`5 timed out at 48 h`), and how many completed (`done`) or are still pending or running. A task that failed (`FAILED`, `OUT_OF_MEMORY`, `DEADLINE`) is ❌, as is a job not submitted. One that timed out, was preempted, was cancelled or lost its node is ⚠️: the next run copies again what it left, and Copies notices if the mirror stops growing. A job that submitted none because the one before is still running counts as passing (`Blobs running since 12-03 22:00`) until that one was submitted more than 72 hours before.
- The details list the IDs of those tasks (`31419544_[0,4,7]` for tasks of one array) and the last 3 lines of the log of the first two failed tasks of each job. The full ends of the logs are in the run's summary, and the logs themselves in `/orcd/data/dandi/001/backup/logs/`.
- `Verify-Checksums: N blobs mismatched, copies deleted`: a mirrored blob did not match the bucket, so the job deleted it, and the next blob backup copies it again. Job capsules that read it before then read the wrong data. The details name the first 5 blobs; all are in the Mismatches ledger.
- `Verify-Blobs: misplaced or missing blob heads`: a blob head is on a partition that `partitions.json` does not assign it to, or missing from the one it does (the `[MISPLACED]` and `[MISSING]` lines of its log name which). Nothing was deleted. The blob backup fills a missing head; for a misplaced one run the Cleanup misplaced blobs workflow, a dry run first and then with apply checked (see [Deleting misplaced blob heads](#deleting-misplaced-blob-heads)). `the check itself failed` means its log has no such lines, so the check did not get to run.
- `Copies (3 d)` is from the ledger of blob copies: the blobs copied in the window, the copies of blobs copied before (`repeats`, with how many of them no reason explains), and how many blobs the bucket gained. `NOT GROWING` means no blob was copied while the bucket gained some. Job capsules whose blob is not in the mirror fail on a missing input.
- `Deletions` and `Dashboard` are those checks: the blobs overdue for deletion, the dashboard's last update and each partition's use (`FULL` above 93%).
- `Checksums` is the checksum coverage of the blob mirror, from the dashboard's `data/checksums.json`: the share of the mirrored bytes whose checksum matched the bucket in the last 90 days, the bytes never read or overdue, and the oldest checksum. It only warns, when a head has no `dc-Verify-Checksums` run recorded in 7 days (`no run in 7 d: 3, a`).

### The backup dashboard

The dashboard job (`dc-Update-Backup-Dashboard`, `dandicompute backup dashboard`) writes the backup's dashboard every morning to `/orcd/data/dandi/001/backup/status/`: a `README.md` with the partitions' usage, the size and object count of everything in the bucket and each blob head's placement, and the same as data in `data/disk.json`, `data/content.json` and `data/blob_heads.json`. It also has a Checksum Coverage table, a row per blob head and a total, gathered from the record each `dc-Verify-Checksums` task writes when it ends, and the same as data in `data/checksums.json` (see [Checksum Coverage](https://github.com/dandi-compute/dandi-compute-core/blob/main/docs/backup.md#checksum-coverage)). Every hour `publish_checksum_mismatches.sh backup-status` copies them, when they have changed, to [the `backup-status` branch](https://github.com/dandi-compute/dandi-compute-global-logs/tree/backup-status) of the global logs, the same way as the ledgers. That branch carries on the history of [dandi/backup-status](https://github.com/dandi/backup-status), where the dashboard job pushed it until December 2026, so Read bucket growth can compare the bucket's blob count across days. The Status page of [dandi-compute-page](https://github.com/dandi-compute/dandi-compute-page) shows the blob heads from `data/blob_heads.json`.

### The ledger of blob copies

The blob backup copies a blob only when the mirror has no copy of the bucket's size, so each blob should be copied once, ever. Each blob backup task records every blob it copies, as it copies it, in `/orcd/data/dandi/001/backup/blob_copies.tsv`, which is never pruned: when, which key, which array job and task, the size of the copy, and whether it was recorded live or recovered from a log (see [The ledger of blob copies](https://github.com/dandi-compute/dandi-compute-core/blob/main/docs/backup.md#the-ledger-of-blob-copies)). Every day, Check mirror growth first runs `dandicompute backup copies backfill`, which adds the copies the task logs still on the cluster name that the ledger does not hold yet: at first, the 30 days of copies made before the backup recorded them itself, and after that any copy a task failed to record. Running it again adds nothing.

`dandicompute backup copies report` then orders each blob's copies and explains each copy after the first: `checksum-deleted` (`dc-Verify-Checksums` deleted the copy before as not matching the bucket), `not-in-bucket-deleted` or `not-in-bucket-gone` (the copy before was deleted from the mirror as no longer in the bucket, and the blob came back), `size-changed` (the copy before had another size), or `unexplained`. It writes every such copy, with the copy before it, to `/orcd/data/dandi/001/backup/blob_copy_repeats.tsv`, which is there with its header even while it has none. Every hour `publish_checksum_mismatches.sh blob-copy-repeats` copies it, when it has changed, to [`blob-copy-repeats.tsv` on the `blob-copy-repeats` branch](https://github.com/dandi-compute/dandi-compute-global-logs/blob/blob-copy-repeats/blob-copy-repeats.tsv) of the global logs, the same way as the checksum mismatch ledger. The whole ledger, about 120 bytes a copy, stays on the cluster. To see it there, from the shared environment:

```bash
dandicompute backup copies report --days 30
```

### Deleting misplaced blob heads

When `dc-Verify-Blobs` reports `[MISPLACED]` heads, such as the heads `a` to `f` left on `001` from before the `001`/`002` split, run the [Cleanup misplaced blobs](https://github.com/dandi-compute/dandi-compute-runner/actions/workflows/cleanup-misplaced-blobs.yml) workflow by hand, never on a schedule. It submits [`launcher/cleanup_misplaced_blobs.sh`](launcher/cleanup_misplaced_blobs.sh) as the SLURM job `dc-Cleanup-Misplaced-Blobs`, which runs `dandicompute backup cleanup-misplaced-blobs` (see [Fixing blob heads stranded on the wrong partition](https://github.com/dandi-compute/dandi-compute-core/blob/main/docs/backup.md#fixing-blob-heads-stranded-on-the-wrong-partition)), and ends without waiting for it: the cleanup stats every file of the misplaced directories and of their copies, which takes hours, and the runner also processes the queue.

1. Run it with **apply** unchecked, the default: a dry run, which lists each misplaced sub-directory it would delete (`[DRY-RUN] would remove ...`) and why it would skip any other, and deletes nothing.
2. Once the dry run lists what you expect, run it again with **apply** checked. It deletes a misplaced sub-directory only once the assigned partition holds a complete copy of the same size, and reports and skips anything not copied completely yet.

The run's summary gives the SLURM job ID. The job records itself in the global logs under `logs/{timestamp}-cleanup-misplaced-blobs/` (`...-apply` with apply), with its `stdout`, `stderr` and `exit_status`, on the `logs/YYYY-MM-DD` branch of the day it starts, once it ends; its SLURM log is `/orcd/data/dandi/001/backup/logs/dc-Cleanup-Misplaced-Blobs-{job ID}.log`. It runs on `mit_preemptable` with `--requeue` for up to 12 hours, which is safe since a cleanup cut short only leaves the rest for the next run. A lock in `/orcd/data/dandi/001/backup/flocks/` keeps two cleanups from running at once, and the workflow submits nothing while a `dc-Cleanup-Misplaced-Blobs` job is pending or running. The next `dc-Verify-Blobs` passes once nothing is misplaced.

## Error reports

The [Report errors](https://github.com/dandi-compute/dandi-compute-runner/actions/workflows/report-errors.yml) workflow records what is going wrong on the cluster in the global logs, under `errors/` on the day's `errors/YYYY-MM-DD` branch, so it can be read without a shell on the cluster. It runs every day at 15:07 UTC and by hand. A run takes 20 to 30 minutes and holds the runner, so it does not run on pull requests. To try a change to it before merging, dispatch it on the pull request's branch, which runs that branch's copy of the workflow and the script. [`launcher/report_errors.sh`](launcher/report_errors.sh) makes each section a record of its own, `errors/{timestamp}-{section}/`.

| Section | What it records |
|---|---|
| `backup-checkout` | The dandi-compute-core checkout the backup jobs run from: its state, its local changes against GitHub's `main`, and its job scripts as deployed. Then the crontab installed on the login node, against `launcher/crontab`. |
| `backup-environment` | The blob backup job's setup, replayed in cron's environment with every failing command reported, then `dandicompute`, `s5cmd` and a listing of the bucket. Also the lock files, whether the blob mirror's directories are writable, and when they last changed. |
| `backup-reproduce` | One task of the blob backup, submitted the way cron submits it but traced, with its log and `sacct` record. Every run but the scheduled one does this. A task that works goes on to back up its share of the bucket, as the nightly one would. |
| `slurm-failures` | Every job of the last 7 days that did not complete, grouped by name, state and exit code. Then the output of each failed job (a Nextflow task's `.command.err`, a dispatch task's log or a backup task's log) grouped by its error, with paths and IDs masked, and the end of one log for each. |
| `missing-blobs` | Every job capsule prepared on the cluster whose input blob is not in the mirror, or is on the other partition, with the partition `partitions.json` assigns it, and whether its script already ran. |
| `home-usage` | The home directory's quota report and the directories holding the most files and space. Every job of this user writes there, and the DANDI CLI opens a log file there on every call, so a full quota on either fails them all. |
| `diagnosis` | What the sections above point to: the first step that failed in the backup and its likely cause, and the most frequent failures. It is also the run's summary on GitHub. |

The records are public, so the report names the runner's user and home directory only as `<user>` and `~`, and every record passes through `launcher/redact.sed` like any other. Nothing in it fails the run or sends email. The Check backup workflow does the alerting.

## Queue state

The [Refresh state](https://github.com/dandi-compute/dandi-compute-runner/actions/workflows/refresh-state.yml) workflow rewrites `derivatives/jobs.tsv`, `paths.tsv` and their sidecars in the job capsules (001697) and failed runs archive (001873) Dandisets. It reads only from DANDI and writes only to DANDI, so it runs on a GitHub-hosted runner rather than on the cluster. It runs every hour and after each run of the workflows that change the queue, and uploads only the tables whose content changed. Its Python environment is cached per commit of dandi-compute-core's `main`.

## How to archive jobs (manual)

Use the [Archive jobs](https://github.com/dandi-compute/dandi-compute-runner/actions/workflows/archive-jobs.yml) workflow dispatch. It moves those job capsules from the job capsules Dandiset (001697) to the failed runs archive (001873) in two steps on the cluster. First, `dandicompute archive copy --job <ids>` copies them to 001873 on the DANDI server and deletes nothing. Then `dandicompute archive prune --job <ids>` deletes from 001697 only the capsules whose every asset is confirmed identical in 001873. Prune runs only if copy succeeded, and a capsule it cannot confirm stays in 001697. The run's summary shows the report of each step. Its one input, `job_ids`, is required: the bare job IDs of the capsules to archive, separated by commas, such as `2606245831f8,260624041e54-2`. A job ID is 12 lowercase hexadecimal characters, optionally followed by `-N`. There is no archiving by status or by pipeline.

The IDs are checked on a GitHub-hosted runner before anything runs on the cluster. Spaces and surrounding backticks are dropped. Everything else fails the run with an error naming the bad entries: an empty list, an empty entry, an ID with the `job-` prefix, or a pasted `dandicompute archive ... --job ...` command. Enter only the IDs.

## How to delete failed runs (manual)

Use the [Delete failed runs](https://github.com/dandi-compute/dandi-compute-runner/actions/workflows/delete-failed-runs.yml) workflow dispatch. It runs `dandicompute archive delete --job <ids>`, which permanently deletes those job capsules from the failed runs archive (001873) and nothing else. There is no preview, and a deletion cannot be undone. Its `job_ids` input is required and takes the same list as Archive jobs, checked the same way.

Every capsule must be `pending`, so it never ran and holds no logs or outputs. If any is not, the run fails, names each one with its status and deletes nothing. Checking `force`, which is off by default, adds `--force` and deletes every listed capsule whatever its status, logs and outputs included. An ID that is not in 001873 is skipped and listed in the run's summary. The workflow runs on a GitHub-hosted runner with the same cached environment as Refresh state, which runs after it so that the archive's `jobs.tsv` drops the deleted capsules.

To preview a deletion, or to delete every capsule of one pipeline version, run `dandicompute archive delete` by hand with `--preview`, or `--version` and `--pipeline`.

## SLURM limits

`sacctmgr show qos format=Name,MaxTRESPU -P | grep '^mit_' | grep -v '|$'`:

```
mit_normal|cpu=96,mem=386G
mit_normal_gpu|cpu=32,gres/gpu=2,mem=515G
mit_quicktest|cpu=48,mem=193G
mit_preemptable|cpu=1024,gres/gpu=4,mem=4T
```



## How to dispatch job capsules (manual)

Use the [Dispatch job capsules](https://github.com/dandi-compute/dandi-compute-runner/actions/workflows/process-queue.yml) workflow dispatch. It submits the job capsules that are waiting to run. The login node starts it every 15 minutes while there are any (see [Triggering workflows from the cluster](#triggering-workflows-from-the-cluster)).

| Input | Description | Default |
|---|---|---|
| `keep_task_directories` | For debugging: keep each array task's working directory on the cluster after its capsule succeeds. | `false` |

`keep_task_directories` is not a dry run: the capsules are dispatched for real. Each array task works in `processing/dc-dispatch-aind-ephys-<timestamp>/task-<array job>-<task>/` (`dc-dispatch-aind-ephys-lupin-` for the `lupin` parameter set, `dc-dispatch-lfp-` for `lfp`), which holds the copy of the capsule's `code/` that it downloaded and the marker that claims the capsule. Normally a task deletes that directory once its capsule succeeds, and a task that fails keeps it. Results and logs are written elsewhere and are kept either way. Nothing removes the kept directories on its own. To remove those of finished dispatches at least a day old, run this from a cluster shell:

```bash
dandicompute clean --dispatch --base /orcd/data/dandi/001/dandi-compute
```



## Triggering workflows from the cluster

The workflows that do recurring work have no GitHub schedule. A cron on the login node checks for work first and starts the workflow through `workflow_dispatch` only when there is some, so the runner only runs them when they have something to do. A check that finds nothing sends nothing to GitHub; each check is still recorded in the global logs.

| Workflow | Cron | Started when |
|---|---|---|
| [Dispatch job capsules](https://github.com/dandi-compute/dandi-compute-runner/actions/workflows/process-queue.yml) | every 15 minutes, [`dispatch_github_action_cron.sh`](launcher/dispatch_github_action_cron.sh) | `dandicompute jobs pending` finds job capsules waiting to be submitted |
| [Create job capsules](https://github.com/dandi-compute/dandi-compute-runner/actions/workflows/prepare-queue.yml) | daily at midnight (login node time), [`create_github_action_cron.sh`](launcher/create_github_action_cron.sh) | `dandicompute jobs creatable` finds qualifying assets without a job capsule |

Both go through [`launcher/trigger_github_action_cron.sh`](launcher/trigger_github_action_cron.sh). It skips when many jobs are held for maintenance, and fails loudly (rather than skipping) when the check itself fails.

## How to create job capsules (manual)

Use the [Create job capsules](https://github.com/dandi-compute/dandi-compute-runner/actions/workflows/prepare-queue.yml) workflow dispatch.

| Input | Description | Default |
|---|---|---|
| `limit` | Maximum number of job capsules to create per pipeline and parameter set. Creation gives each asset a capsule for every parameter set (one per spike sorter for `aind+ephys`) before the next asset, so this is a limit on assets. | `5` |

## How to create one job capsule (manual)

Use the [Create one job capsule](https://github.com/dandi-compute/dandi-compute-runner/actions/workflows/create-job-capsule.yml) workflow dispatch. It creates the job capsule of one asset for one pipeline and parameter set, against the latest pipeline version on the cluster.

| Input | Description | Default |
|---|---|---|
| `content_id` | Content ID of the asset on DANDI: the UUID of its blob, which ends the S3 address in the `contentUrl` of the asset's metadata. It is not the asset ID. Required. | |
| `pipeline` | `aind+ephys` or `lfp`. | `aind+ephys` |
| `params` | A parameter set the pipeline is configured with: `default`, `dartsort` or `lupin` for `aind+ephys`, `default` for `lfp`. | `default` |
| `config` | Registered configuration key. Not used by `lfp`. | `default` |

- An asset that already has a capsule for that pipeline, made with the same parameter file and config file, is skipped, whatever its pipeline version. The run then succeeds with a warning, and its summary says why nothing was created. A capsule that failed counts too: [archive it](#how-to-archive-jobs-manual) first to get a new one.
- A name such as `default` stands for the file dandi-compute-core currently assigns to it. Once that changes, the same inputs create another capsule.
- The asset's blob has to be in the cluster's [mirror](#s3-backup), which is where the capsule reads it from. If it is not there, the run fails and creates nothing.
- The asset is not checked against the pipeline's list of qualifying assets.
- The daily limit on new `lfp` capsules does not hold the run back. The capsule still counts towards that limit for the Create job capsules runs of the same day.
- The run only creates the capsule. The next Dispatch job capsules run submits it, once the pipeline's previous dispatch has finished (for `lupin`, which is dispatched apart from the rest, the previous `lupin` dispatch).

To try the workflow, use the test asset, `048d1ee9-83b7-491f-8f02-1ca615b1d455`. Its capsule is a real one and is dispatched like any other.

To choose the `aind+ephys` pipeline version, to name the asset by its Dandiset and path, or to submit the job at once, run `dandicompute prepare aind` from a cluster shell with `DANDI_API_KEY` set. `--version` is required, and `--params` and `--config` default to `default`. The asset is named by `--id`, or by `--dandiset` and `--dandipath`, and `--submit` submits the job once it is prepared.

```bash
cd /orcd/data/dandi/001/dandi-compute
dandicompute prepare aind --base /orcd/data/dandi/001/dandi-compute --id <content-id> --version <pipeline-version>
```

## The AIND Nextflow environment

AIND job capsules run Nextflow from a conda environment on the cluster, which dandi-compute-core names in each capsule's `submit.sh`. The [Update codebase](https://github.com/dandi-compute/dandi-compute-runner/actions/workflows/update-codebase.yml) workflow provisions it at `/orcd/data/dandi/001/environments/name-nextflow_version-25+10+4_python-3+13_environment` when it is missing, with Nextflow 25.10.4, Python 3.13 and the DANDI CLI. Python is pinned because the DANDI CLI's compiled dependencies (tensorstore, h5py) have no wheels for the newest Python, 3.15, which an unpinned environment got. Every capsule's `pip install -U dandi` then compiled them from source for hours and failed. AIND ephys pipeline 1.5.0 needs Nextflow 25.10 or later for the `nf-schema` plugin it validates its parameters with. The workflow also installs that plugin into `~/.nextflow/plugins`, so capsules that start together do not all download it. Capsules formed before it keep the environment their `submit.sh` names: `name-nextflow_version-25+10+4_environment` (Python 3.15) or the older `name-nextflow_environment`.

## How AIND container images are cached

Nextflow pulls each AIND step's container image into `work/apptainer_cache/` the first time a step needs it, inside the capsule's 1 GB driver job. Building a multi-gigabyte image takes far more memory than that, so the pull is killed and the capsule fails before any step runs.

The [Update container images](https://github.com/dandi-compute/dandi-compute-runner/actions/workflows/update-container-images.yml) workflow pulls them ahead of time instead. It works out the image tag of the latest local pipeline version, and when any of its images is not cached yet it submits the pipeline's own `pull_pipeline_images.sh` in a 32 GB job, `dc-Image-Cache`, on `mit_preemptable`. Pipeline 1.5.0 added DARTsort, which has an image of its own (`aind-ephys-spikesort-dartsort`) that the upstream script does not pull, so the job pulls it directly whenever the release's `environment/images.json` names it. Lupin runs in the base image. It runs after every [Update codebase](https://github.com/dandi-compute/dandi-compute-runner/actions/workflows/update-codebase.yml) run, since that is when a new pipeline tag arrives, and daily at 23:00 UTC.

The workflow does not wait for the job. A pull takes about 10 minutes, but on `mit_normal` it waited 6 to 13 hours in the queue in November 2026, holding the runner from every other workflow meanwhile and running into the workflow's time limit. So the workflow submits the job (through [`launcher/guarded-submit`](launcher/guarded-submit), which submits nothing while a job of that name is pending or running) and ends, and the next run checks the result:

- every image cached: nothing to do;
- an image missing and a pull job still queued or running: it leaves that job to finish;
- an image missing and no pull job left: it submits a new one. If the last pull job's log shows it was pulling the same tag, that pull ended without caching everything, so the run also prints the end of that log and fails. A failed pull is therefore reported by the run after it, not by the run that submitted it.

Each job writes its log to `processing/derivatives/logs/dandicompute-images/job-<job ID>_slurm.log`. A preempted job goes back in the queue and appends to the same log. A pull cut off partway leaves no partial image under the final name, since with its cache on `apptainer pull` writes the image under a temporary name in the cache directory and renames it into place; the job turns the cache back on in case `APPTAINER_DISABLE_CACHE` reaches it.

| Input | Description | Default |
|---|---|---|
| `version` | AIND ephys pipeline release tag whose images to cache. | latest local tag |

To do the same by hand from a cluster shell, run the script where it sits in the pipeline checkout rather than a copy of it, since from release 1.4.1 it reads the image names from `environment/images.json` beside it (with `jq`). From release 1.4.0 the image tag is the release itself, as in `pipeline/pipeline_version.txt`, and the script is under `scripts/`. Earlier releases tag images `si-` plus the `SPIKEINTERFACE_VERSION` in `pipeline/capsule_versions.env` and keep the script at the top level.

```bash
cd /orcd/data/dandi/001/dandi-compute
sbatch --mem=32GB --cpus-per-task=8 --partition=mit_preemptable --requeue --time=01:00:00 --wrap "source /etc/profile.d/modules.sh && module load apptainer && bash aind-ephys-pipeline/scripts/pull_pipeline_images.sh --cache $PWD/work/apptainer_cache --tag 1.5.0"
```
