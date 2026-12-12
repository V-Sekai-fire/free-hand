"""A release's version in each package format, from its Go pseudo-version (RFD66606-2312).

The release tag and the npm package carry the Go pseudo-version, `v0.0.0-<UTC yyyymmddhhmmss>-<12 hex of the commit>`.
PEP 440 rejects that form, so the Python package carries what Pulumi gives its Python SDK builds: the time as an alpha
number and no hash (PyPI refuses a local `+hash` label). `0.0.0-20261209193943-0f7282207170` is `0.0.0a20261209193943`.
"""
from __future__ import annotations

import re

# vX.Y.Z-<time>-<hash> with no earlier tag; vX.Y.(Z+1)-0.<time>-<hash> after the release vX.Y.Z
_PSEUDO = re.compile(r"^v?(\d+\.\d+\.\d+)-(?:0\.)?(\d{14})-([0-9a-f]{12})$")


def pep440(go_version: str) -> str:
    """The PEP 440 form of a Go version. A plain release (`v0.1.4`) reads the same in both, without the `v`."""
    m = _PSEUDO.match(go_version)
    if m:
        return f"{m.group(1)}a{m.group(2)}"
    return go_version[1:] if go_version.startswith("v") else go_version
