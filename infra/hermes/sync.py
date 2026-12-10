#!/usr/bin/env python3
"""Sync Hermes profile files (SOUL.md, config.yaml, profile.yaml) between repo and host.

Runs ON THE HERMES HOST with the system python3 (stdlib only); `sync.sh` sends it
there over SSH. Never run it against a home directory you don't own.

  sync.py diff  <stage> [profile …]   show what `apply` would change (secrets masked)
  sync.py apply <stage> [profile …]   write the rendered files (the gateway reloads them
                                      at once), keep a .bak of each
  sync.py pull  [profile …]           write a tar of repo templates to stdout
  sync.py receive                     apply a tar of profiles from stdin, quiet output
                                      (forced command of the CI deploy key)

The repo holds templates with ${VAR} placeholders. Two kinds of variables:

* Deploy values (hosts, paths, chat IDs): listed in DEPLOY_VARS, read from
  $HERMES_HOME/deploy.env and overridden by profiles/<p>/deploy.env. They are
  filled in here, because Hermes does not expand variables in SOUL.md.
* Everything else (API keys, tokens): left as ${VAR} for Hermes, which expands
  it from the profile's own .env. The variable must be defined there.

`pull` does the inverse: deploy values go back to their placeholders and inline
secrets become ${NAME}, so the output is safe to commit (check the diff anyway).
"""

from __future__ import annotations

import difflib
import io
import os
import re
import sys
import tarfile
import time
from pathlib import Path

HERMES_HOME = Path(os.environ.get("HERMES_HOME", Path.home() / ".hermes"))
FILES = ("SOUL.md", "config.yaml", "profile.yaml")
DEPLOY_VARS = {
    "HERMES_HOME",  # filled in automatically
    "GPU_HOST",  # address of the GPU host (llama-server, proxies)
    "MATTERMOST_URL",
    "MM_HOME_CHANNEL_ID",
    "MM_BOT_USER_ID",
    "MM_ALLOWED_USERS",  # comma-separated Mattermost user IDs
    "ALLOWED_SENDER",  # Mattermost user name the daten-test profile trusts
}
PLACEHOLDER = re.compile(r"\$\{([A-Z_][A-Z0-9_]*)\}")
SECRET_LINE = re.compile(
    r'^(\s*-?\s*)([A-Za-z0-9_]*(?:KEY|TOKEN|SECRET|api_key)[A-Za-z0-9_]*): *"?([^"\s]+)"?\s*$'
)
HARMLESS = {"llama", "dummy", "ollama"}
IP = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")


def profile_dir(name: str) -> Path:
    return HERMES_HOME if name == "default" else HERMES_HOME / "profiles" / name


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if path.is_file():
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                value = re.sub(r"\s+#.*$", "", value)  # inline comment
                values[key.strip().removeprefix("export ").strip()] = value.strip().strip("\"'")
    return values


def deploy_values(profile: str) -> dict[str, str]:
    values = read_env(HERMES_HOME / "deploy.env")
    values.update(read_env(profile_dir(profile) / "deploy.env"))
    values["HERMES_HOME"] = str(HERMES_HOME)
    return {k: v for k, v in values.items() if k in DEPLOY_VARS}


def render(text: str, profile: str) -> tuple[str, list[str]]:
    values = deploy_values(profile)
    hermes_env = read_env(profile_dir(profile) / ".env")
    errors = []
    for name in sorted(set(PLACEHOLDER.findall(text))):
        if name in DEPLOY_VARS and name not in values:
            errors.append(f"{name} missing in deploy.env")
        elif name not in DEPLOY_VARS and name not in hermes_env and name not in os.environ:
            errors.append(f"{name} missing in the profile's .env")
    rendered = PLACEHOLDER.sub(lambda m: values.get(m.group(1), m.group(0)), text)
    return rendered, errors


def unrender(text: str, profile: str) -> str:
    # Longest value first, so a path is replaced before a value it contains.
    for name, value in sorted(deploy_values(profile).items(), key=lambda kv: -len(kv[1])):
        if value:
            text = text.replace(value, "${" + name + "}")
    lines, block = text.split("\n"), "model"
    for i, line in enumerate(lines):
        top = re.match(r"^  ([\w-]+):\s*$", line)  # e.g. a provider under providers:
        if top:
            block = top.group(1)
        m = SECRET_LINE.match(line)
        if m and m.group(3) not in HARMLESS and not m.group(3).startswith("${"):
            # api_key of provider "requesty" -> ${REQUESTY_API_KEY}; FOO_TOKEN -> ${FOO_TOKEN}
            name = m.group(2) if m.group(2).isupper() else block.upper() + "_API_KEY"
            name = re.sub(r"\W", "_", name)
            lines[i] = f"{m.group(1)}{m.group(2)}: ${{{name}}}"
    text = "\n".join(lines)
    return IP.sub("${GPU_HOST}", text)  # an address deploy.env doesn't know yet


def mask(line: str) -> str:
    m = SECRET_LINE.match(line[1:])
    if m and m.group(3) not in HARMLESS and not m.group(3).startswith("${"):
        return f"{line[0]}{m.group(1)}{m.group(2)}: [MASKED]"
    return line


def profiles_in(stage: Path, wanted: list[str]) -> list[str]:
    found = sorted(p.name for p in stage.iterdir() if p.is_dir())
    unknown = set(wanted) - set(found)
    if unknown:
        sys.exit(f"not in the repo: {', '.join(sorted(unknown))}")
    return wanted or found


def deploy(stage: Path, wanted: list[str], write: bool, quiet: bool = False) -> int:
    """Render every file first; write only if nothing failed (all or nothing).

    quiet: print file names and problems only, no diff and no paths, for public CI logs.
    """
    problems: list[str] = []
    changes: list[tuple[str, Path, str, str]] = []
    for profile in profiles_in(stage, wanted):
        target_dir = profile_dir(profile)
        if not target_dir.is_dir():
            problems.append(f"{profile}: profile missing on the host; create it with hermes first")
            continue
        for name in FILES:
            src = stage / profile / name
            if not src.is_file():
                continue
            new, errors = render(src.read_text(), profile)
            if errors:
                problems.append(f"{profile}/{name}: " + "; ".join(errors))
                continue
            dst = target_dir / name
            old = dst.read_text() if dst.is_file() else ""
            if old != new:
                changes.append((f"{profile}/{name}", dst, old, new))

    for label, _dst, old, new in changes:
        if quiet:
            print(f"changed: {label}")
            continue
        diff = difflib.unified_diff(
            old.splitlines(), new.splitlines(), f"host/{label}", f"repo/{label}", lineterm=""
        )
        print("\n".join(mask(line) if line[:1] in "+- " else line for line in diff))
    for problem in problems:
        print(f"!! {problem}")

    if write and problems:
        print(f"\n{len(problems)} problem(s): nothing written")
        return 1
    if write:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        for _label, dst, old, new in changes:
            if dst.is_file():
                dst.with_name(f"{dst.name}.bak.{stamp}").write_text(old)
            dst.write_text(new)
            dst.chmod(0o600)
    verb = "written" if write else "would change (nothing written)"
    print(f"\n{len(changes)} file(s) {verb}, {len(problems)} problem(s)")
    return 1 if problems else 0


PROFILE_NAME = r"[a-z0-9][a-z0-9_-]*"
SAFE_DIR = re.compile(rf"^(?:\.|\./)?(?:{PROFILE_NAME}/?)?$")
SAFE_FILE = re.compile(rf"^(?:\./)?({PROFILE_NAME})/(SOUL\.md|config\.yaml|profile\.yaml)$")
MAX_TAR_BYTES = 5 * 1024 * 1024


def receive() -> int:
    """Apply a tar of infra/hermes/profiles/ read from stdin (forced command of the CI key).

    Accepts only <profile>/ directories and <profile>/{SOUL.md,config.yaml,profile.yaml};
    any other entry (links, other names, paths outside) rejects the whole upload.
    """
    import tempfile

    data = sys.stdin.buffer.read(MAX_TAR_BYTES + 1)
    if len(data) > MAX_TAR_BYTES:
        print("!! upload larger than 5 MiB: refused")
        return 1
    with tempfile.TemporaryDirectory() as tmp, tarfile.open(fileobj=io.BytesIO(data)) as tar:
        stage = Path(tmp)
        for member in tar.getmembers():
            if member.isdir() and SAFE_DIR.match(member.name):
                continue
            m = SAFE_FILE.match(member.name)
            if not (m and member.isfile()):
                print(f"!! refused tar entry: {member.name!r}")
                return 1
            target = stage / m.group(1) / m.group(2)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(tar.extractfile(member).read())
        return deploy(stage, [], write=True, quiet=True)


def pull(wanted: list[str]) -> int:
    if not (HERMES_HOME / "deploy.env").is_file():
        # Without it, IDs, paths and hosts would end up in the public repo.
        print(f"{HERMES_HOME / 'deploy.env'} missing: create it first", file=sys.stderr)
        return 1
    names = ["default", *sorted(p.name for p in (HERMES_HOME / "profiles").iterdir() if p.is_dir())]
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for profile in wanted or names:
            for name in FILES:
                src = profile_dir(profile) / name
                if src.is_file():
                    data = unrender(src.read_text(), profile).encode()
                    info = tarfile.TarInfo(f"{profile}/{name}")
                    info.size, info.mode = len(data), 0o644
                    tar.addfile(info, io.BytesIO(data))
    sys.stdout.buffer.write(buf.getvalue())
    return 0


def main(argv: list[str]) -> int:
    if argv == ["receive"]:
        return receive()
    if not argv or argv[0] not in {"diff", "apply", "pull"}:
        print(__doc__, file=sys.stderr)
        return 2
    if argv[0] == "pull":
        return pull(argv[1:])
    if len(argv) < 2:
        print("diff/apply need the stage directory", file=sys.stderr)
        return 2
    return deploy(Path(argv[1]), argv[2:], write=argv[0] == "apply")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
