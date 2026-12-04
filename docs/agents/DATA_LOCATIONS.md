# Where things live

One data folder per machine, with the same layout inside (`raw/`, `processed/`, `quarantine/`, `databases/`, `logs/`).
Do not create other data folders.

| What | Where | Notes |
|---|---|---|
| Code | this repository on the PC (and GitHub) | no data in it |
| Working data lake | `~/.baseballpy` on the PC | the default of every command |
| Homelab data folder | `/mnt/storage/data-lake/baseballpy` on `cbwdellr720` | `~/.baseballpy` there links to it; holds archived market recordings under `raw/`, and `old-test-data/` |
| Throwaway test homes | the session's temporary folder | delete after use |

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
PC over a shared folder, and running baseballpy itself on the homelab.
