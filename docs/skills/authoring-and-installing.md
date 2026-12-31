# Authoring & Installing Skills (`Skill`, `SKILL.md` & `installer.py`)

Create reusable custom skills as plain directories with a `SKILL.md` file, generate `SKILL_INDEX.md` automatically with `SkillLoader.build_skill_index()`, or install remote skill bundles safely from GitHub or web URLs via `install_from_url()`.

## Installation

Skill authoring and remote installation (`requests` + `pyyaml`) ship in the core Logicore package:

```bash
pip install logicore
```

## Configuration Reference

### `SKILL.md` Frontmatter (`SkillMetadata` in `logicore/skills/base.py`)

| Field | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `name` *(required)* | `str` | — | Skill name (max `64` chars in installer). |
| `description` *(required)* | `str` | — | Concise summary of when to use the skill (max `1024` chars in installer). |
| `version` | `str` | `"1.0.0"` | SemVer string parsed by `version_tuple`. |
| `author` | `str` | `""` | Skill author or team identifier. |
| `tags` | `list[str]` | `[]` | Classification tags (comma-separated in frontmatter). |
| `requires` | `list[str]` | `[]` | Dependent skill names auto-loaded by `SkillLoader.load_skill_graph()`. |
| `trigger` | `str` | `""` | Comma-separated trigger phrases used when generating `SKILL_INDEX.md`. |
| `cost_tier` | `str` | `"low"` | Relative token/execution cost hint (`low`, `medium`, `high`). |
| `min_framework_version` | `str` | `""` | Minimum Logicore version checked by `SkillMetadata.is_compatible_with()`. |
| `conflicts_with` | `list[str]` | `[]` | Mutually exclusive skill names checked by `Skill.check_conflicts()`. |

Unknown frontmatter keys are preserved in `SkillMetadata.extra`.

### Installer Functions & Safety Constants (`logicore/skills/installer.py`)

| Symbol | Signature / Value | Description |
| :--- | :--- | :--- |
| `fetch_bundle` | `fetch_bundle(url: str, session=None) -> SkillBundle` | Downloads and validates a remote GitHub (`tree`/`blob`/`raw`) or generic web skill bundle into memory. |
| `install_bundle_to_dir` | `install_bundle_to_dir(target_root, bundle, *, overwrite=False) -> dict` | Atomically writes `<target_root>/<skill_id>/SKILL.md` and safe artifacts without executing any code. |
| `install_from_url` | `install_from_url(target_root, url, *, overwrite=False, session=None) -> dict` | Convenience wrapper calling `fetch_bundle()` then `install_bundle_to_dir()`. |
| `discover_skill_roots` | `discover_skill_roots(workspace_root=None, extra_roots=None, *, include_defaults=True, include_user_home=True) -> list[str]` | Returns ordered, deduplicated, non-symlink existing skill root directories. |
| `format_skills_prompt_lines` | `format_skills_prompt_lines(skills) -> str` | Formats untrusted skill metadata as JSON-quoted lines safe for system prompts. |
| `MAX_FILES` / `MAX_FILE_BYTES` / `MAX_TOTAL_BYTES` | `200` / `8 MiB` / `40 MiB` | Hard per-file and total bundle limits. |
| `MAX_INSTRUCTIONS` / `MAX_DESCRIPTION` / `MAX_NAME` | `20,000` / `1,024` / `64` chars | Text caps applied during bundle assembly (instructions truncated with `[truncated on install]`). |
| `TIMEOUT` | `30` seconds | HTTP request timeout per remote download. |

### Environment Variables

The skill author/installer API requires no environment variables.

## Configuration Parameters

### Allowed vs. Blocked Artifact Suffixes (`installer.py`)

- **`ALLOWED_SUFFIXES`**: `.md`, `.txt`, `.json`, `.yaml`, `.yml`, `.csv`, `.tsv`, `.ttf`, `.otf`, `.woff`, `.woff2`, `.png`, `.jpg`, `.jpeg`, `.gif`, `.webp`, `.svg`, `.pdf`, `.html`, `.css`, `.py`, `.js`, `.sh`, `.toml`, `.ini`, `.cfg`.
- **`BLOCKED_SUFFIXES`**: `.exe`, `.dll`, `.so`, `.dylib`, `.bin`, `.app`, `.dmg`, `.pkg`.
- Any file outside `ALLOWED_SUFFIXES` (or any symlink / unsafe relative path) is skipped and reported in the returned `"skipped"` list.

### Supported Remote URL Formats

1. **GitHub tree/blob URLs** (`<owner>/<repo>/tree/<ref>/<path>` or `blob/<ref>/<path>/SKILL.md`) — Walks the folder via the GitHub Contents API (ignoring symlinks, capped at `500` directory visits) and downloads allowed files from `_ALLOWED_GITHUB_DOWNLOAD_HOSTS`.
2. **GitHub raw content URLs** (direct raw `SKILL.md` link) — Downloads `SKILL.md` plus sibling allowed artifacts in the same parent folder when accessible.
3. **Generic web URLs** — Downloads a standalone `SKILL.md` (or scrapes same-directory allowed artifact links if an HTML directory listing is served).

## Streaming / Sync vs. Async

- **All authoring, indexing, and remote installation helpers are synchronous** (`fetch_bundle`, `install_bundle_to_dir`, `install_from_url`, `build_skill_index`, `discover_skill_roots`).
- To install a skill from inside an async web server or agent startup hook without blocking the event loop, run `await asyncio.to_thread(install_from_url, target_root, url)`.

## Capabilities

| Capability | Status | Details |
| :--- | :--- | :--- |
| **Custom Local `SKILL.md` Packages** | Supported | Drop a directory with `SKILL.md` into `.agents/skills/` or any custom `skill_roots` path. |
| **Auto-Generated `SKILL_INDEX.md`** | Supported | `SkillLoader.build_skill_index(skills_dir)` or `python -m logicore.skills._build_index`. |
| **Dependency & Conflict Resolution** | Supported | `requires` and `conflicts_with` validated by `SkillLoader.resolve_dependencies()` / `load_skill_graph()`. |
| **Zero-Exec Atomic Remote Installation** | Supported | `install_from_url()` validates SSRF, rejects redirects/symlinks/binaries, and writes via `atomic_write_bytes()`. |
| **Unlimited Installed Skills** | Supported | No artificial 50-skill cap in `install_bundle_to_dir()`. |
| **Following HTTP Redirects During Remote Install** | Unsupported (blocked by design) | `allow_redirects=False` prevents SSRF redirect chains to private/internal hosts. |
| **Installing Native Binaries (`.exe`, `.so`, `.dylib`, `.dmg`)** | Unsupported (blocked by design) | Rejected via `BLOCKED_SUFFIXES` and `ALLOWED_SUFFIXES`. |

## Usage Recipes

### Authoring a Custom Skill Directory

```text
.agents/skills/sql_review/
├── SKILL.md
├── examples/
│   └── index_audit.md
└── validation_rules/
    └── checklist.md
```

Example `.agents/skills/sql_review/SKILL.md`:

```markdown
---
name: sql_review
description: "Audit PostgreSQL migrations for lock hazards, missing indexes, and rollback safety."
version: "1.0.0"
author: "platform-team"
tags: [postgres, migrations, review]
trigger: "sql migration, postgres schema, database review"
cost_tier: low
---

# PostgreSQL Migration Review

1. Check every `ADD COLUMN` with a volatile default or `NOT NULL` constraint on large tables.
2. Require `CREATE INDEX CONCURRENTLY` outside explicit transaction blocks.
3. Verify a tested rollback script exists before approving.
```

### Installing a Remote Skill Bundle Safely

```python
from logicore.skills.installer import install_from_url

result = install_from_url(
    target_root="./.agents/skills",
    url=skill_bundle_url,  # GitHub tree/blob/raw URL or direct SKILL.md URL
    overwrite=True,
)
print("Installed:", result["id"], "to", result["path"])
print("Artifacts:", result["artifacts"], "Skipped:", result["skipped"])
```

### Generating `SKILL_INDEX.md` for a Custom Root

```python
from logicore.skills.loader import SkillLoader

SkillLoader.build_skill_index("./.agents/skills")
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **`SkillInstallError: redirects are not permitted when downloading skills`** | The URL returned a `3xx` redirect (e.g., shortened URL or branch redirect). | Pass the canonical final repository tree or raw `SKILL.md` URL directly. |
| **`SkillInstallError: GitHub API rate limit hit`** | Unauthenticated GitHub API limit (`60 req/hr`) reached. | Use the direct raw `SKILL.md` URL instead or pass an authenticated `requests.Session` with an `Authorization` header. |
| **`FileExistsError: skill '<id>' already exists`** | Destination directory already exists and `overwrite=False`. | Pass `overwrite=True` to replace the existing skill atomically. |
| **`SkillInstallError: no SKILL.md found in that location`** | Target folder lacks `SKILL.md` / `skill.md` / `Skill.md` or URL points to a parent repo root. | Point the URL directly to the specific skill folder or its `SKILL.md` file. |
