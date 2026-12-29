"""Assemble the six-file guest demo from a single committed source tree."""

import argparse
import os
import re
import subprocess
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory

SOURCE = "src/console/templates/sandbox"
ASSETS = ("walkthrough.mp4", "walkthrough.en.vtt", "walkthrough.es.vtt", "walkthrough.ru.vtt")
FULL_ID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
MARKER = '<meta name="agentops-source-sha" content="">'


def git(*args: str, data: bytes | None = None) -> bytes:
    return subprocess.run(
        ["git", "--no-replace-objects", *args],
        input=data,
        capture_output=True,
        check=True,
    ).stdout


def resolve_commit(revision: str) -> str:
    if revision != "HEAD" and not FULL_ID.fullmatch(revision.lower()):
        raise ValueError("Use HEAD or a full hexadecimal commit ID")
    # Resolve once and inspect the object itself. Peeling a tag would accept its ID.
    info = git(
        "cat-file", "--batch-check=%(objectname) %(objecttype)", data=f"{revision}\n".encode()
    )
    sha, kind = info.decode("ascii").split()
    if kind != "commit" or not FULL_ID.fullmatch(sha):
        raise ValueError("The revision must identify an existing commit")
    if revision != "HEAD" and sha != revision.lower():
        raise ValueError("An abbreviated object ID cannot identify a release")
    return sha


class SourceMarker(HTMLParser):
    """Check the actual meta tag, ignoring scripts, comments and unrelated hashes."""

    def __init__(self) -> None:
        super().__init__()
        self.in_head = False
        self.count = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "head":
            self.in_head = True
        if tag == "meta" and ("name", "agentops-source-sha") in attrs:
            if not self.in_head or self.get_starttag_text() != MARKER:
                raise ValueError("Expected the empty source SHA marker in the document head")
            self.count += 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "head":
            self.in_head = False


def render(template: bytes, sha: str) -> bytes:
    marker = SourceMarker()
    marker.feed(template.decode("utf-8"))
    marker.close()
    token = MARKER.encode()
    if marker.count != 1 or template.count(token) != 1:
        raise ValueError("Expected exactly one empty source SHA marker")
    stamped = MARKER.replace('content=""', f'content="{sha}"').encode()
    html = template.replace(token, stamped, 1)
    if html.count(stamped) != 1 or html.replace(stamped, token, 1) != template:
        raise ValueError("Failed to verify the source SHA in index.html")
    return html


def build(revision: str, output: Path) -> str:
    sha = resolve_commit(revision)

    def blob(filename: str) -> bytes:
        return git("cat-file", "blob", f"{sha}:{SOURCE}/{filename}")

    files = {"index.html": render(blob("platform.html"), sha), ".nojekyll": b""}
    files.update({name: blob(name) for name in ASSETS})
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        stage = Path(temporary) / "site"
        stage.mkdir()
        for name, data in files.items():
            (stage / name).write_bytes(data)
        if {p.name: p.read_bytes() for p in stage.iterdir()} != files:
            raise ValueError("The staged guest site is incomplete or changed")
        if os.path.lexists(output):
            raise FileExistsError("Choose a new output directory")
        stage.rename(output)
    return sha


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True, help="HEAD or a full commit ID")
    parser.add_argument("--output", required=True, type=Path, help="New directory for the site")
    args = parser.parse_args()
    try:
        sha = build(args.revision, args.output)
    except subprocess.CalledProcessError as error:
        parser.error(error.stderr.decode("utf-8", errors="replace").strip() or "Git read failed")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(f"Source: {sha}")


if __name__ == "__main__":
    main()
