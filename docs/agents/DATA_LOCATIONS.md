# Where things live

One data folder per machine, with the same layout inside (`raw/`, `processed/`, `quarantine/`, `databases/`, `logs/`).
Do not create other data folders.

| What | Where | Notes |
|---|---|---|
| Code | this repository on the PC (and GitHub); a checkout at `~/workspace/baseballpy` on the homelab | no data in it |
| **Data lake (main copy)** | `/mnt/storage/data-lake/baseballpy` on `cbwdellr720` (`~/.baseballpy` there links to it) | copied and verified 2026-12-04; also holds `old-test-data/` |
| Old PC copy | `~/.baseballpy` on the PC | kept until the owner says to remove it; do not download new data into it |
| Backup of the original downloads | `~/backups/baseballpy/current` on `cbwdellr720` (a different physical disk from the lake) | `raw`, `quarantine`, `state`, `inbox`, `logs`; made 2026-12-04; not automatic; `processed` is rebuilt from `raw` |
| Offsite backup | Google Drive `backups/baseballpy/current` (plain files, no password) | `scripts/backup_offsite.sh`; changed files go to `replaced/<date>/` |
| Throwaway test homes | the session's temporary folder, or `/tmp` | delete after use |

## Working on the homelab

    ssh cbwdellr720
    cd ~/workspace/baseballpy
    git pull && sh scripts/setup_no_avx2.sh     # only after a code update
    .venv/bin/baseballpy home                   # not `uv run`: it would reinstall wheels that crash on this CPU

- The CPU has no AVX2: duckdb is held at 1.5.4 and polars uses its compatible runtime. After a code update run `.venv/bin/baseballpy db sync` as well.
- Database views hold fixed paths: after moving a lake run `baseballpy db sync` (it rebuilds them; the file holds no data).
- `mlbpy` is at `~/workspace/mlbpy` (with `sabermetricspy` beside it). Its `pyproject.toml` and `uv.lock` name the PC's
  Windows paths; in this checkout they were changed to `../` by hand (not committed).
- Kalshi key: `.env.txt` and `.kalshi_key.txt` in the checkout, mode 600, ignored by git. Set
  `BASEBALLPY_KALSHI_KEY_ID` (the `KALSHI_TOKEN` line) and `BASEBALLPY_KALSHI_PRIVATE_KEY_PATH`.
- Only one machine downloads or records at a time: the host locks do not see each other across machines.

## Folder layout of the backups

Lowercase names with hyphens, one `backups/<project>` folder per place:

    homelab  ~/backups/baseballpy/current/            plain copy of raw, quarantine, state, inbox, logs
    homelab  ~/backups/baseballpy/replaced/<date>/    older versions of files a later copy changed
    Drive    backups/baseballpy/current/              the same plain copy
    Drive    backups/baseballpy/replaced/<date>/      older versions of changed files
    Drive    backups/README.txt                       says what the folder is

## Refresh the backups

On the homelab. Neither deletes anything, and neither runs by itself.

Second disk (protects against a deletion or a failed disk array):

    cd /mnt/storage/data-lake/baseballpy
    for d in raw quarantine state inbox logs; do
      rsync -a --backup --backup-dir="$HOME/backups/baseballpy/replaced/$(date +%F)" "$d" ~/backups/baseballpy/current/
    done

Google Drive (also protects against losing the server):

    cd ~/workspace/baseballpy
    sh scripts/backup_offsite.sh start
    sh scripts/backup_offsite.sh status
    sh scripts/backup_offsite.sh check     # compares Drive with the lake, changes nothing

The files are not encrypted (the owner chose no password; the data is public baseball and market data).

## Move check, 2026-12-04

42,171 files copied; 42,170 identical by SHA-256, and `logs/audit.jsonl` identical up to one line added on the homelab
afterwards. 346 database views gave the same row counts on both machines (486,603,906 rows). `mlbpy` read the lake.
A 90 s Kalshi and Polymarket test recording and conversion worked (no gaps, clock within 5 ms).

To use another folder for one run or one project, set `BASEBALLPY_HOME`, or `home` under `[tool.baseballpy]` in the
project's `pyproject.toml` (ADR 135). `baseballpy doctor` shows the layout and disk use.

Other folders under `data-lake` or `~/workspace` on the homelab belong to other projects: leave them alone.

Before moving data: say what, from where and to where; copy, verify with checksums, then remove.

## Speed test, 2026-12-03 (statcast pitches, 2.5 GB, 40 files, same copy on both machines)

PC: 2x Xeon Gold 5120, 96 GB, NVMe, DuckDB 2.0.0. Homelab: 2x Xeon E5-2660 v2 (no AVX2), 125 GB, RAID5 of 5 SAS disks,
DuckDB 1.4.4. Second run of each query, seconds:

| Query | PC | Homelab |
|---|---|---|
| count all pitches | 0.07 | 0.12 |
| average velocity by pitcher | 0.25 | 0.05 |
| one season by pitch type | 0.08 | 0.04 |
| every column for one pitcher (37,319 rows) | 12.4 | 1.7 |

Homelab disk: write 210 MB/s, read 450 MB/s. Network to the PC: 113 MB/s (wired 1 Gbps). Not measured: queries from the
PC over a shared folder, (baseballpy itself ran on the homelab on 2026-12-04, below the table above).

## Weekly Drive backup (2026-12-06)

A cron job on `cbwdellr720` runs `scripts/backup_offsite.sh start` every Sunday at 04:00 (server time). It copies new and changed files to Google Drive `backups/baseballpy/current`; changed files keep their older version in `replaced/<date>/`. Progress: `sh scripts/backup_offsite.sh status`. The old copy of the lake on the PC (`C:\Users\blain\.baseballpy`) was deleted on 2026-12-06 after the Drive check found 0 differences. The disk-to-disk copy in `~/backups/baseballpy` is still made by hand.
