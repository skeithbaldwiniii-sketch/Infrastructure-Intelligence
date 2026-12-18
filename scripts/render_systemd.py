"""Render systemd deployment templates without installing them."""

import argparse
import os
import pwd
import re

from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_ROOT = PROJECT_ROOT / "deployment/systemd"


def safe_path(path):
    value = str(path)

    if (
        not Path(value).is_absolute()
        or not re.fullmatch(r"/[A-Za-z0-9_./-]+", value)
        or ".." in Path(value).parts
    ):
        raise ValueError(f"Unsupported deployment path: {value}")

    return value


def render_units(
    templates,
    destination,
    *,
    project_root,
    backup_root,
    python,
    service_user,
):
    templates = Path(templates).resolve()
    destination = Path(destination)

    if destination.exists() or destination.is_symlink():
        raise FileExistsError("Deployment output already exists")

    destination = destination.resolve()

    if destination.is_relative_to(templates):
        raise ValueError("Output cannot be inside template directory")

    if not re.fullmatch(
        r"[a-z_][a-z0-9_-]*",
        service_user,
    ):
        raise ValueError("Unsupported service username")

    if service_user == "root":
        raise ValueError("Root deployment is not supported")

    values = {
        "@PROJECT_ROOT@": safe_path(project_root),
        "@BACKUP_ROOT@": safe_path(backup_root),
        "@PYTHON@": safe_path(python),
        "@SERVICE_USER@": service_user,
    }

    rendered = {}

    for path in sorted(templates.rglob("*")):
        if path.is_symlink():
            raise ValueError("Unexpected symbolic link in templates")

        if (
            not path.is_file()
            or path.suffix not in (".service", ".timer", ".conf")
        ):
            continue

        source = path.read_text()

        for placeholder, value in values.items():
            source = source.replace(placeholder, value)

        if re.search(r"@[A-Z_]+@", source):
            raise ValueError(f"Unresolved placeholder in {path}")

        rendered[path.relative_to(templates)] = source

    if not rendered:
        raise ValueError("No deployment templates found")

    destination.mkdir(mode=0o700, exist_ok=False)

    for relative, source in rendered.items():
        path = destination / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)

    return sorted(str(path) for path in rendered)


def main():
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--python", type=Path)

    args = parser.parse_args()

    account = pwd.getpwuid(os.getuid())

    python = (
        args.python
        if args.python is not None
        else PROJECT_ROOT / ".venv/bin/python"
    )

    if not python.is_file() or not os.access(python, os.X_OK):
        raise RuntimeError("Deployment interpreter unavailable")

    for path in render_units(
        TEMPLATE_ROOT,
        args.output,
        project_root=PROJECT_ROOT,
        backup_root=Path(account.pw_dir) / "infrastructure_backups",
        python=python,
        service_user=account.pw_name,
    ):
        print(path)

    print("Deployment rendering: PASS")
    print("No services installed or modified.")


if __name__ == "__main__":
    main()
