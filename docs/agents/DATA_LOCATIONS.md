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
