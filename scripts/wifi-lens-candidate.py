"""Plan a verified WiFi Lens cask change, or render strictly its two fields."""

import hashlib
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

CASK = Path(__file__).resolve().parent.parent / "Casks/wifi-lens.rb"
VERSION = r"[0-9]+\.[0-9]+\.[0-9]+"
SHA = r"[0-9a-f]{64}"


def fields(text):
    result = []
    for key, pattern in (("version", VERSION), ("sha256", SHA)):
        values = re.findall(rf'^  {key} "([^"]+)"$', text, re.M)
        if len(values) != 1 or not re.fullmatch(pattern, values[0]):
            raise ValueError(f"Cask needs exactly one valid {key} stanza.")
        result.append(values[0])
    return tuple(result)


def render(path, version, sha):
    text = path.read_text(encoding="utf-8")
    old, old_sha = fields(text)
    if not re.fullmatch(VERSION, version) or not re.fullmatch(SHA, sha):
        raise ValueError("Invalid cask version or SHA-256.")
    if tuple(map(int, version.split("."))) < tuple(map(int, old.split("."))):
        raise ValueError(f"Refusing to downgrade WiFi Lens from {old} to {version}.")
    return re.sub(rf'^  sha256 "{old_sha}"$', f'  sha256 "{sha}"',
                  re.sub(rf'^  version "{re.escape(old)}"$', f'  version "{version}"',
                         text, flags=re.M), flags=re.M)


def release_info(tag):
    if tag and not re.fullmatch("v" + VERSION, tag):
        raise ValueError("Expected a stable release tag, e.g. v2.1.1.")
    path = "tags/" + tag if tag else "latest"
    release = json.loads(subprocess.check_output(["gh", "api", "repos/SHIINASAMA/wifi-lens/releases/" + path]))
    release_tag = release.get("tag_name", "")
    if (release.get("draft") is not False or release.get("prerelease") is not False
            or not re.fullmatch("v" + VERSION, release_tag) or (tag and release_tag != tag)):
        raise ValueError("Release must be the requested published stable tag.")
    assets = [a for a in release["assets"] if a["name"] == "WiFiLens.dmg"]
    if len(assets) != 1:
        raise ValueError(f"Expected exactly one WiFiLens.dmg in {release_tag}.")
    asset = assets[0]
    url = asset["browser_download_url"]
    if urlsplit(url).scheme != "https" or not urlsplit(url).hostname:
        raise ValueError("Missing or invalid HTTPS release asset URL.")
    digest = asset.get("digest")
    if digest is not None and (not isinstance(digest, str) or not re.fullmatch("sha256:" + SHA, digest)):
        raise ValueError("Malformed release asset SHA-256.")
    published = digest[7:] if digest else None
    return release_tag[1:], published, url


def download_sha(url):
    with tempfile.TemporaryDirectory(prefix="wifi-lens-cask-") as directory:
        dmg = Path(directory) / "WiFiLens.dmg"
        subprocess.run(["curl", "--proto", "=https", "--proto-redir", "=https",
                        "--fail", "--location", "--silent", "--show-error", "--retry", "3",
                        "--output", str(dmg), url], check=True)
        sha = hashlib.sha256()
        with dmg.open("rb") as stream:
            for part in iter(lambda: stream.read(1024 * 1024), b""):
                sha.update(part)
        return sha.hexdigest()


def plan(tag):
    version, published, url = release_info(tag)
    old, old_sha = fields(CASK.read_text(encoding="utf-8"))
    render(CASK, version, old_sha)  # Reject downgrades before any download.
    if version == old and published == old_sha:
        return
    actual = download_sha(url)
    if published is not None and published != actual:
        raise ValueError("Downloaded WiFiLens.dmg does not match the GitHub release digest.")
    if (version, actual) != (old, old_sha):
        print(version, actual)


def verify_current(tag, wanted_version, wanted_sha):
    version, published, url = release_info(tag)
    if version != wanted_version or (published or download_sha(url)) != wanted_sha:
        raise ValueError("The published release changed during validation; refusing the stale update.")


def main(args):
    if args[:1] == ["--plan"] and len(args) <= 2:
        plan(args[1] if len(args) == 2 else "")
    elif args[:1] == ["--verify-current"] and len(args) == 4:
        verify_current(args[3], args[1], args[2])
    elif args[:1] == ["--apply"] and len(args) in (3, 4):
        path = Path(args[3]) if len(args) == 4 else CASK
        path.write_text(render(path, args[1], args[2]), encoding="utf-8")
    else:
        raise ValueError("Usage: --plan [tag] | --apply VERSION SHA256 [cask path]")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
