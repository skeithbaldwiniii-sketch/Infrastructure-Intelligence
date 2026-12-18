"""Portable deployment rendering safeguards."""

import pytest

from scripts.render_systemd import TEMPLATE_ROOT, render_units


OPTIONS = {
    "project_root": "/home/example/infra",
    "backup_root": "/home/example/backups",
    "python": "/home/example/infra/.venv/bin/python",
    "service_user": "example",
}


def render(destination, templates=TEMPLATE_ROOT, **overrides):
    return render_units(
        templates,
        destination,
        **{**OPTIONS, **overrides},
    )


def test_render_complete_deployment(tmp_path):
    destination = tmp_path / "units"

    files = render(destination)

    assert len(files) == 13
    assert len(list(destination.glob("*.service"))) == 5
    assert len(list(destination.glob("*.timer"))) == 4

    for name in files:
        source = (destination / name).read_text()

        assert "@PROJECT_ROOT@" not in source
        assert "@BACKUP_ROOT@" not in source
        assert "@SERVICE_USER@" not in source
        assert "@PYTHON@" not in source

    service = (
        destination / "infrastructure-telemetry.service"
    ).read_text()

    assert "User=example" in service
    assert "WorkingDirectory=/home/example/infra" in service
    assert "EnvironmentFile=-/home/example/infra/config/local.env" in service


def test_render_refuses_existing_destination(tmp_path):
    destination = tmp_path / "units"
    destination.mkdir()

    sentinel = destination / "existing.txt"
    sentinel.write_text("preserve")

    with pytest.raises(FileExistsError):
        render(destination)

    assert sentinel.read_text() == "preserve"


def test_render_refuses_dangling_symlink(tmp_path):
    target = tmp_path / "missing"
    destination = tmp_path / "units"
    destination.symlink_to(target)

    with pytest.raises(FileExistsError):
        render(destination)

    assert not target.exists()


def test_render_rejects_root_account(tmp_path):
    with pytest.raises(ValueError, match="Root"):
        render(tmp_path / "units", service_user="root")


def test_render_rejects_unsafe_path(tmp_path):
    with pytest.raises(ValueError, match="Unsupported deployment path"):
        render(
            tmp_path / "units",
            project_root="/home/example/project with spaces",
        )


def test_render_rejects_unknown_placeholder(tmp_path):
    templates = tmp_path / "templates"
    templates.mkdir()

    (templates / "example.service").write_text(
        "ExecStart=@UNKNOWN@\n"
    )

    destination = tmp_path / "units"

    with pytest.raises(ValueError, match="Unresolved"):
        render(destination, templates=templates)

    assert not destination.exists()


def test_render_refuses_output_inside_templates(tmp_path):
    templates = tmp_path / "templates"
    templates.mkdir()

    with pytest.raises(ValueError, match="inside"):
        render(
            templates / "units",
            templates=templates,
        )
