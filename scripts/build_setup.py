"""Build the standalone client installer from the same archive as the site release."""

import json
import sys
from pathlib import Path
from zipfile import ZipFile

REQUIRED = {
    "ordinary-research-survey": ("acquisition.md", "evidence.md", "search-strategy.md"),
    "deep-research": ("save-pair.md",),
    "novelty-check": (),
    "research-prefill": (),
}


def build(output, host, root, config, revision, shared_bin):
    repo = Path(__file__).resolve().parents[1]
    files = repo / "integrations"
    skills = repo / "skills"
    for name, guides in REQUIRED.items():
        for guide in ("SKILL.md", *guides):
            if not (skills / name / guide).is_file():
                raise ValueError(f"Missing {name}/{guide}")
    with ZipFile(output, "x") as app:
        app.writestr(
            "site.json",
            json.dumps(
                dict(host=host, root=root, config=config, revision=revision, bin=shared_bin)
            ),
        )
        app.write(files / "setup_client.py", "__main__.py")
        for name in ("site_launcher.py", "install-policy.sh", "research-library.md"):
            app.write(files / name, name)
        for path in sorted(skills.rglob("*")):
            if path.is_symlink():
                raise ValueError(f"Unexpected skill symlink: {path}")
            if path.is_file():
                app.write(path, path.relative_to(repo))


if __name__ == "__main__":
    build(*sys.argv[1:])
