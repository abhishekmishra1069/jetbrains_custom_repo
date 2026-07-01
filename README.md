# JetBrains Internal Plugin Repository Generator

Generates a JetBrains-compatible `updatePlugins.xml` for a **private, internally
hosted plugin marketplace** (e.g. an IntelliJ-family "custom plugin repository"
backed by Nexus Repository Manager). This is designed for regulated / air-gapped
environments where IDEs are pointed at an internal repository URL instead of
`https://plugins.jetbrains.com`.

## How it works

1. Parses your target IDE build from `inputVersion.txt`.
2. Parses the list of approved plugin IDs from `AllowedPlugin.xml`.
3. For each plugin, calls the public JetBrains Marketplace redirect endpoint
   (`pluginManager?action=download`) and follows the `302` to the real,
   versioned download URL.
4. Rewrites that URL's relative path onto your internal Nexus base URL.
5. Derives the plugin `version` and IDE `since-build` / `until-build` range.
6. Emits a validated `updatePlugins.xml` in the exact format JetBrains IDEs expect.

A single plugin failing to resolve (404, network error, etc.) is logged as a
warning and skipped — it will not abort the whole run unless you pass
`--fail-on-error`.

## Project structure

```
.
├── generator.py                    # Main script
├── requirements.txt
├── run.sh                          # Local convenience wrapper
├── sample-input/
│   ├── inputVersion.txt            # Example target IDE version
│   └── AllowedPlugin.xml           # Example allow-list
└── .github/workflows/release.yml   # CI/CD: generate + publish as a GitHub Release
```

## Input file layouts

### `inputVersion.txt`

Single line, format `<VersionId>-<ProductCode>-<Build>`:

```
2026.1.1-IU-171.3780.107
```

Common product codes: `IU` (IntelliJ IDEA Ultimate), `WS` (WebStorm),
`PY` (PyCharm Professional), `CL` (CLion), `GO` (GoLand), `DB` (DataGrip),
`RD` (Rider), `RR` (RustRover).

### `AllowedPlugin.xml`

```xml
<?xml version="1.0" encoding="UTF-8"?>
<allowedPlugins>
    <pluginID>org.intellij.scala</pluginID>
    <pluginID>com.jetbrains.python</pluginID>
</allowedPlugins>
```

Plugin IDs are the same IDs used in the JetBrains Marketplace URL /
`plugin.xml` (e.g. `org.intellij.scala`).

## Output

`updatePlugins.xml`, e.g.:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<plugins>
  <plugin id="org.intellij.scala" url="https://nexus.internal.example.com/repository/jetbrains-plugins/files/1347/36872/scala-intellij-bin-2017.1.20.zip" version="2017.1.20">
    <idea-version since-build="171.3780" until-build="171.*" />
  </plugin>
</plugins>
```

Point your IDE(s) at this file via **Settings → Plugins → ⚙ → Manage Plugin
Repositories**, using the internal URL where you host it.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Requires Python 3.9+ (uses `dataclasses`, f-strings; a manual XML pretty-printer
is included so it also works on versions without `ET.indent`, i.e. < 3.9 with a
minor tweak — 3.9+ recommended).

## Running locally

```bash
python generator.py \
  --input-version sample-input/inputVersion.txt \
  --allowed-plugins sample-input/AllowedPlugin.xml \
  --nexus-url https://nexus.internal.example.com/repository/jetbrains-plugins \
  --output updatePlugins.xml
```

Or use the wrapper, which creates a venv and installs dependencies for you:

```bash
export NEXUS_URL="https://nexus.internal.example.com/repository/jetbrains-plugins"
./run.sh
```

### CLI flags

| Flag | Env var fallback | Default | Description |
|---|---|---|---|
| `--input-version` | — | `inputVersion.txt` | Path to the version file |
| `--allowed-plugins` | — | `AllowedPlugin.xml` | Path to the allow-list |
| `--nexus-url` | `NEXUS_URL` | *(required)* | Internal Nexus mirror base URL |
| `--output` | — | `updatePlugins.xml` | Output file path |
| `--timeout` | `REQUEST_TIMEOUT` | `20` | Per-request HTTP timeout (seconds) |
| `--max-retries` | `MAX_RETRIES` | `3` | Retry attempts per plugin (backoff on 429/5xx) |
| `--fail-on-error` | — | off | Exit non-zero if *any* plugin fails to resolve |
| `--dry-run` | — | off | Resolve plugins but skip writing the output file |

Set `LOG_LEVEL=DEBUG` for verbose request-level logging.

## Error handling

The script distinguishes between:
- **Fatal input errors** (missing/malformed `inputVersion.txt` or
  `AllowedPlugin.xml`) — exits immediately with code `2`.
- **Per-plugin resolution failures** (connection drops, timeouts, `404`s for
  plugins with no build compatible with your target IDE) — logged as
  warnings, plugin is skipped, run continues.
- **Total failure** (zero plugins resolved) — exits with code `1` and writes
  no output file, so you never publish an empty/broken `updatePlugins.xml`.

## GitHub Actions pipeline (`.github/workflows/release.yml`)

The included workflow:

1. Runs on a weekly schedule, on `workflow_dispatch`, or when the input files
   change on `main`.
2. Installs dependencies and runs `generator.py`, reading the Nexus base URL
   from the `NEXUS_URL` repository secret.
3. Validates the resulting XML is well-formed.
4. Uploads `updatePlugins.xml` as a build artifact.
5. Creates a timestamped GitHub Release with `updatePlugins.xml` attached,
   so you (or an internal sync job) can pull the latest generated file from
   the release assets into your air-gapped Nexus/artifact store.

### Required repository configuration

- **Secret**: `NEXUS_URL` — base URL of your internal Nexus plugin repository.
- **Permissions**: the workflow requests `contents: write` (needed to create
  releases/tags).

If your internal Nexus/artifact promotion is itself a separate pipeline (common
in air-gapped setups), point that job at the GitHub Release assets or the
uploaded build artifact rather than granting this workflow direct network
access to your internal network.
