from __future__ import annotations

import sys
from pathlib import Path

from packaging.requirements import Requirement
from packaging.version import Version

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_bundle_lfx_floor import bundle_packages, import_failures, lfx_requirement, oldest_final_lfx

PUBLISHED = ["1.13.5", "1.14.0.dev52", "1.14.0rc0", "1.14.0", "1.14.1", "1.15.0.dev1"]


def test_a_dev_floor_resolves_to_the_first_final_release_of_its_line():
    assert oldest_final_lfx(Requirement("lfx>=1.14.0.dev0,<2.0.0"), PUBLISHED) == Version("1.14.0")


def test_a_line_with_no_final_release_yet_has_no_floor_to_check():
    # After `make patch` moves the pins to a new line, only its nightlies exist until the release.
    assert oldest_final_lfx(Requirement("lfx>=1.15.0.dev0,<2.0.0"), PUBLISHED) is None


def test_the_requirement_and_packages_come_from_the_bundle_pyproject(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        """
[project]
name = "lfx-demo"
dependencies = ["lfx>=1.14.0.dev0,<2.0.0", "requests>=2"]

[project.entry-points."langflow.extensions"]
lfx-demo = "lfx_demo"
""",
        encoding="utf-8",
    )

    assert str(lfx_requirement(tmp_path / "pyproject.toml")) == "lfx<2.0.0,>=1.14.0.dev0"
    assert bundle_packages(tmp_path / "pyproject.toml") == (["lfx_demo"], False)


def test_only_the_metapackage_leaves_provider_sdks_optional(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        """
[project]
name = "lfx-bundles"
dependencies = ["lfx>=1.14.0.dev0,<2.0.0"]

[project.entry-points."lfx.bundles"]
openai = "lfx_bundles.openai"
aiml = "lfx_bundles.aiml"
""",
        encoding="utf-8",
    )

    assert bundle_packages(tmp_path / "pyproject.toml") == (["lfx_bundles.aiml", "lfx_bundles.openai"], True)


def _demo_bundle(tmp_path, monkeypatch):
    package = tmp_path / "floor_demo_bundle"
    (package / "components").mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "components" / "__init__.py").write_text("", encoding="utf-8")
    (package / "components" / "fine.py").write_text("import json\n", encoding="utf-8")
    # The shape of the original break: a name the installed library does not have.
    (package / "components" / "gap.py").write_text("from json import NOT_IN_THIS_RELEASE\n", encoding="utf-8")
    (package / "components" / "sdk.py").write_text("import floor_demo_missing_sdk\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))


def test_the_metapackage_skips_a_missing_provider_sdk_but_fails_an_import_gap(tmp_path, monkeypatch):
    _demo_bundle(tmp_path, monkeypatch)

    failures, skipped = import_failures(["floor_demo_bundle"], optional_sdks=True)

    assert [line.split(":", 1)[0] for line in failures] == ["floor_demo_bundle.components.gap"]
    assert [line.split(":", 1)[0] for line in skipped] == ["floor_demo_bundle.components.sdk"]


def test_a_single_provider_bundle_fails_a_missing_dependency(tmp_path, monkeypatch):
    # Its dependencies are all required, so a missing one is a package newer lfx used to bring in.
    _demo_bundle(tmp_path, monkeypatch)

    failures, skipped = import_failures(["floor_demo_bundle"], optional_sdks=False)

    assert sorted(line.split(":", 1)[0] for line in failures) == [
        "floor_demo_bundle.components.gap",
        "floor_demo_bundle.components.sdk",
    ]
    assert skipped == []


def test_a_bundle_package_missing_from_the_wheel_fails(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(tmp_path))

    failures, skipped = import_failures(["floor_demo_not_in_the_wheel"], optional_sdks=True)

    assert [line.split(":", 1)[0] for line in failures] == ["floor_demo_not_in_the_wheel"]
    assert skipped == []


def test_a_missing_lfx_module_is_a_failure_not_an_optional_sdk(tmp_path, monkeypatch):
    package = tmp_path / "floor_demo_lfx_gap"
    package.mkdir()
    (package / "__init__.py").write_text("import lfx.floor_demo_module_added_later\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))

    failures, skipped = import_failures(["floor_demo_lfx_gap"], optional_sdks=True)

    assert len(failures) == 1
    assert skipped == []
