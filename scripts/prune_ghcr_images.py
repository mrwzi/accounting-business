#!/usr/bin/env python3
"""Keep only the newest tagged SHA releases in the GitHub Container Registry."""

import argparse
import json
import os
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


API_ROOT = "https://api.github.com"
RELEASE_TAG = re.compile(r"^[0-9a-f]{40}$")


def _api_request(url, token, opener, method="GET"):
    request = Request(
        url,
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    return opener(request, timeout=30)


def _next_page(link_header):
    for part in (link_header or "").split(","):
        match = re.match(r'\s*<([^>]+)>\s*;\s*rel="next"\s*$', part)
        if match:
            next_url = match.group(1)
            parsed = urlparse(next_url)
            if parsed.scheme != "https" or parsed.hostname != "api.github.com":
                raise RuntimeError("GitHub returned an invalid package-version page URL.")
            return next_url
    return None


def list_versions(owner, package, token, opener=urlopen):
    url = f"{API_ROOT}/users/{owner}/packages/container/{package}/versions?per_page=100"
    versions = []
    while url:
        with _api_request(url, token, opener) as response:
            page = json.loads(response.read().decode("utf-8"))
            if not isinstance(page, list):
                raise RuntimeError("GitHub returned an invalid package-version response.")
            versions.extend(page)
            url = _next_page(response.headers.get("Link"))
    return versions


def prune_versions(versions, keep_last, delete_version):
    if keep_last < 1:
        raise ValueError("At least one release image must be retained.")

    releases = []
    for version in versions:
        metadata = version.get("metadata") or {}
        container = metadata.get("container") or {}
        tags = container.get("tags") or []
        # Only delete immutable SHA-tagged releases. Untagged manifest records,
        # including architecture manifests, may still be referenced by GHCR.
        if not tags or not all(RELEASE_TAG.fullmatch(tag) for tag in tags):
            continue
        if "id" not in version or not version.get("created_at"):
            raise RuntimeError("GitHub returned an incomplete tagged image version.")
        releases.append(version)

    releases.sort(key=lambda version: (version["created_at"], int(version["id"])), reverse=True)
    obsolete = releases[keep_last:]
    for version in obsolete:
        delete_version(version["id"])
    return [version["id"] for version in obsolete]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-owner", required=True)
    parser.add_argument("--package-name", required=True)
    parser.add_argument("--keep-last", type=int, default=10)
    args = parser.parse_args()
    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        parser.error("GITHUB_TOKEN must be set by the workflow")
    if args.keep_last < 1:
        parser.error("--keep-last must be at least 1")

    try:
        versions = list_versions(args.package_owner, args.package_name, token)
        base = f"{API_ROOT}/users/{args.package_owner}/packages/container/{args.package_name}/versions"
        deleted = prune_versions(
            versions,
            args.keep_last,
            lambda version_id: _api_request(f"{base}/{version_id}", token, urlopen, "DELETE").close(),
        )
    except (HTTPError, URLError, OSError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
        print(f"Image retention failed: {exc}", file=sys.stderr)
        return 1
    print(f"Retained {len(versions) - len(deleted)} tagged image version(s); deleted {len(deleted)} older release(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
