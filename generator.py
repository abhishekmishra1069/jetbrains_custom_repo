#!/usr/bin/env python3
"""
generator.py

Builds a JetBrains-compatible updatePlugins.xml for a private, internally
hosted plugin marketplace (e.g. backed by Nexus Repository Manager).

It reads:
  - inputVersion.txt   -> target IDE version string: <VersionId>-<ProductCode>-<Build>
  - AllowedPlugin.xml  -> <allowedPlugins><pluginID>...</pluginID>...</allowedPlugins>

For every allowed plugin ID it resolves the real JetBrains Marketplace
download redirect, rewrites the resulting URL to point at an internal
Nexus mirror, and emits a valid updatePlugins.xml.

Usage:
    python generator.py \
        --input-version inputVersion.txt \
        --allowed-plugins AllowedPlugin.xml \
        --nexus-url https://nexus.internal.example.com/repository/jetbrains-plugins \
        --output updatePlugins.xml

Environment variables (used as defaults if the matching CLI flag is omitted):
    NEXUS_URL         Base URL of the internal Nexus mirror
    REQUEST_TIMEOUT   HTTP timeout in seconds (default: 20)
    MAX_RETRIES       Max retry attempts per plugin (default: 3)
    LOG_LEVEL         Logging verbosity (default: INFO)
"""

import argparse
import logging
import os
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import List, Optional
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# --------------------------------------------------------------------------- #
# Logging setup
# --------------------------------------------------------------------------- #

LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format=LOG_FORMAT)
logger = logging.getLogger("plugin-repo-generator")

JETBRAINS_DOWNLOAD_TEMPLATE = (
    "https://plugins.jetbrains.com/pluginManager"
    "?action=download&id={plugin_id}&build={build_string}"
)

# Matches: <VersionId>-<ProductCode>-<Build>, e.g. 2026.1.1-IU-171.3780.107
VERSION_LINE_RE = re.compile(
    r"^(?P<version_id>[\w.]+)-(?P<product_code>[A-Z]{2,3})-(?P<build>[\d.]+)\s*$"
)

# Matches a version-like token at the end of a plugin archive filename,
# e.g. scala-intellij-bin-2017.1.20.zip -> 2017.1.20
FILENAME_VERSION_RE = re.compile(r"(\d+(?:\.\d+){1,4})(?=\.(?:zip|jar))", re.IGNORECASE)


class GeneratorError(Exception):
    """Base class for expected, reportable errors in this tool."""


class InputParsingError(GeneratorError):
    """Raised when inputVersion.txt or AllowedPlugin.xml is missing/malformed."""


@dataclass
class IdeTarget:
    version_id: str
    product_code: str
    build: str

    @property
    def build_string(self) -> str:
        return f"{self.product_code}-{self.build}"

    @property
    def core_branch(self) -> str:
        """e.g. 171.3780.107 -> 171.3780"""
        parts = self.build.split(".")
        return ".".join(parts[:2]) if len(parts) >= 2 else self.build


@dataclass
class ResolvedPlugin:
    plugin_id: str
    version: str
    since_build: str
    until_build: str
    internal_url: str


# --------------------------------------------------------------------------- #
# Input parsing
# --------------------------------------------------------------------------- #

def parse_input_version(path: str) -> IdeTarget:
    """Parse inputVersion.txt -> IdeTarget."""
    if not os.path.isfile(path):
        raise InputParsingError(f"inputVersion file not found: {path}")

    with open(path, "r", encoding="utf-8") as f:
        first_line = f.readline().strip()

    match = VERSION_LINE_RE.match(first_line)
    if not match:
        raise InputParsingError(
            f"Could not parse version string '{first_line}'. "
            "Expected format: <VersionId>-<ProductCode>-<Build>, "
            "e.g. 2026.1.1-IU-171.3780.107"
        )

    target = IdeTarget(**match.groupdict())
    logger.info(
        "Parsed target IDE: product=%s build=%s (core branch=%s)",
        target.product_code, target.build, target.core_branch,
    )
    return target


def parse_allowed_plugins(path: str) -> List[str]:
    """Parse AllowedPlugin.xml -> list of plugin id strings."""
    if not os.path.isfile(path):
        raise InputParsingError(f"AllowedPlugin.xml not found: {path}")

    try:
        tree = ET.parse(path)
    except ET.ParseError as exc:
        raise InputParsingError(f"Invalid XML in {path}: {exc}") from exc

    root = tree.getroot()
    plugin_ids = [
        el.text.strip() for el in root.findall("pluginID") if el.text and el.text.strip()
    ]

    if not plugin_ids:
        raise InputParsingError(f"No <pluginID> entries found in {path}")

    logger.info("Loaded %d allowed plugin id(s): %s", len(plugin_ids), ", ".join(plugin_ids))
    return plugin_ids


# --------------------------------------------------------------------------- #
# HTTP session with retry/backoff
# --------------------------------------------------------------------------- #

def build_session(max_retries: int = 3) -> requests.Session:
    session = requests.Session()
    retry_strategy = Retry(
        total=max_retries,
        backoff_factor=1.5,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET", "HEAD"],
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry_strategy)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update({"User-Agent": "internal-plugin-repo-generator/1.0"})
    return session


# --------------------------------------------------------------------------- #
# Core resolution logic
# --------------------------------------------------------------------------- #

def resolve_plugin(
    session: requests.Session,
    plugin_id: str,
    target: IdeTarget,
    nexus_url: str,
    timeout: int = 20,
) -> Optional[ResolvedPlugin]:
    """
    Resolve a single plugin id to its final JetBrains download URL, rewrite it
    to the internal Nexus mirror, and derive version/build metadata.

    Returns None (and logs a warning) if the plugin cannot be resolved for the
    given build, so a single bad plugin doesn't abort the whole run.
    """
    download_url = JETBRAINS_DOWNLOAD_TEMPLATE.format(
        plugin_id=plugin_id, build_string=target.build_string
    )
    logger.debug("Resolving %s via %s", plugin_id, download_url)

    try:
        response = session.get(download_url, timeout=timeout, allow_redirects=True)
    except requests.exceptions.ConnectionError as exc:
        logger.error("Connection error resolving %s: %s", plugin_id, exc)
        return None
    except requests.exceptions.Timeout as exc:
        logger.error("Timeout resolving %s: %s", plugin_id, exc)
        return None
    except requests.exceptions.RequestException as exc:
        logger.error("Unexpected request error resolving %s: %s", plugin_id, exc)
        return None

    if response.status_code == 404:
        logger.warning(
            "Plugin '%s' has no build compatible with %s (404). Skipping.",
            plugin_id, target.build_string,
        )
        return None

    if not response.ok:
        logger.warning(
            "Plugin '%s' resolution failed with HTTP %s. Skipping.",
            plugin_id, response.status_code,
        )
        return None

    final_url = response.url
    logger.info("Plugin '%s' resolved to: %s", plugin_id, final_url)

    parsed = urlparse(final_url)
    relative_path = parsed.path.lstrip("/")  # e.g. files/1347/36872/scala-intellij-bin-2017.1.20.zip

    if not relative_path:
        logger.warning("Could not extract a relative path for plugin '%s'. Skipping.", plugin_id)
        return None

    version = extract_version_from_path(relative_path)
    if not version:
        logger.warning(
            "Could not derive a version number from '%s' for plugin '%s'. "
            "Falling back to IDE core branch version.",
            relative_path, plugin_id,
        )
        version = target.core_branch

    internal_url = rewrite_to_internal(nexus_url, relative_path)

    return ResolvedPlugin(
        plugin_id=plugin_id,
        version=version,
        since_build=target.core_branch,
        until_build=f"{target.core_branch.split('.')[0]}.*",
        internal_url=internal_url,
    )


def extract_version_from_path(relative_path: str) -> Optional[str]:
    filename = relative_path.rsplit("/", 1)[-1]
    match = FILENAME_VERSION_RE.search(filename)
    return match.group(1) if match else None


def rewrite_to_internal(nexus_url: str, relative_path: str) -> str:
    """Join the Nexus base URL with the plugin's relative path, stripping any
    query string/fragment from the original JetBrains URL."""
    base = nexus_url.rstrip("/")
    return f"{base}/{relative_path}"


# --------------------------------------------------------------------------- #
# XML output
# --------------------------------------------------------------------------- #

def build_update_plugins_xml(resolved: List[ResolvedPlugin]) -> ET.ElementTree:
    root = ET.Element("plugins")
    for plugin in resolved:
        plugin_el = ET.SubElement(
            root,
            "plugin",
            {
                "id": plugin.plugin_id,
                "url": plugin.internal_url,
                "version": plugin.version,
            },
        )
        ET.SubElement(
            plugin_el,
            "idea-version",
            {
                "since-build": plugin.since_build,
                "until-build": plugin.until_build,
            },
        )
    return ET.ElementTree(root)


def indent(elem: ET.Element, level: int = 0) -> None:
    """Pretty-print helper (works on Python versions without ET.indent, <3.9)."""
    i = "\n" + level * "  "
    if len(elem):
        if not elem.text or not elem.text.strip():
            elem.text = i + "  "
        for child in elem:
            indent(child, level + 1)
            if not child.tail or not child.tail.strip():
                child.tail = i + "  "
        if not elem[-1].tail or not elem[-1].tail.strip():
            elem[-1].tail = i
    else:
        if level and (not elem.tail or not elem.tail.strip()):
            elem.tail = i


def write_output(tree: ET.ElementTree, output_path: str) -> None:
    root = tree.getroot()
    indent(root)
    tree.write(output_path, encoding="UTF-8", xml_declaration=True)
    logger.info("Wrote %s", output_path)


# --------------------------------------------------------------------------- #
# CLI / main
# --------------------------------------------------------------------------- #

def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate an internal updatePlugins.xml for a private JetBrains plugin repository."
    )
    parser.add_argument("--input-version", default="inputVersion.txt", help="Path to inputVersion.txt")
    parser.add_argument("--allowed-plugins", default="AllowedPlugin.xml", help="Path to AllowedPlugin.xml")
    parser.add_argument(
        "--nexus-url",
        default=os.environ.get("NEXUS_URL"),
        required=os.environ.get("NEXUS_URL") is None,
        help="Base URL of the internal Nexus mirror (or set NEXUS_URL env var)",
    )
    parser.add_argument("--output", default="updatePlugins.xml", help="Output XML file path")
    parser.add_argument(
        "--timeout", type=int, default=int(os.environ.get("REQUEST_TIMEOUT", 20)),
        help="HTTP timeout per request in seconds",
    )
    parser.add_argument(
        "--max-retries", type=int, default=int(os.environ.get("MAX_RETRIES", 3)),
        help="Max retry attempts per plugin request",
    )
    parser.add_argument(
        "--fail-on-error", action="store_true",
        help="Exit non-zero if ANY plugin fails to resolve (default: warn and continue)",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Resolve plugins but do not write the output file"
    )
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)

    try:
        target = parse_input_version(args.input_version)
        plugin_ids = parse_allowed_plugins(args.allowed_plugins)
    except InputParsingError as exc:
        logger.error(str(exc))
        return 2

    session = build_session(max_retries=args.max_retries)

    resolved_plugins: List[ResolvedPlugin] = []
    failed_plugins: List[str] = []

    for plugin_id in plugin_ids:
        resolved = resolve_plugin(
            session=session,
            plugin_id=plugin_id,
            target=target,
            nexus_url=args.nexus_url,
            timeout=args.timeout,
        )
        if resolved:
            resolved_plugins.append(resolved)
        else:
            failed_plugins.append(plugin_id)

    if not resolved_plugins:
        logger.error("No plugins were successfully resolved. Aborting without writing output.")
        return 1

    if failed_plugins:
        logger.warning(
            "%d of %d plugin(s) failed to resolve and were skipped: %s",
            len(failed_plugins), len(plugin_ids), ", ".join(failed_plugins),
        )
        if args.fail_on_error:
            return 1

    tree = build_update_plugins_xml(resolved_plugins)

    if args.dry_run:
        logger.info("Dry-run mode: skipping write of %s", args.output)
    else:
        write_output(tree, args.output)

    logger.info("Done. Resolved %d/%d plugin(s).", len(resolved_plugins), len(plugin_ids))
    return 0


if __name__ == "__main__":
    sys.exit(main())
