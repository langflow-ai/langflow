"""``FolderSource.validate_config`` checks the allow-list before the filesystem.

Any signed-in user can reach folder ingestion, so validation must not tell
them anything about a path outside the configured roots. These tests use only
``tmp_path`` and need no credentials.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from lfx.base.knowledge_bases.ingestion_sources.folder import FolderSource

if TYPE_CHECKING:
    from pathlib import Path


class TestFolderSourcePathDisclosure:
    """The allow-list gates the filesystem, so nothing outside it is probed or echoed."""

    @staticmethod
    async def _error_for(path: str, allowed_roots: list[str]) -> str:
        source = FolderSource(user_id=None, source_config={"path": path, "allowed_roots": allowed_roots})
        with pytest.raises(ValueError, match=r".+") as exc_info:
            await source.validate_config()
        return str(exc_info.value)

    @staticmethod
    async def _error_and_filesystem_calls(
        path: str, allowed_roots: list[str], monkeypatch: pytest.MonkeyPatch
    ) -> tuple[str, list[str]]:
        """Run validation and report which ``Path`` filesystem methods it reached."""
        from pathlib import Path as _Path

        calls: list[str] = []
        source = FolderSource(user_id=None, source_config={"path": path, "allowed_roots": allowed_roots})
        error: ValueError | None = None
        with monkeypatch.context() as patched:
            for name in ("expanduser", "resolve", "exists", "is_dir"):
                original = getattr(_Path, name)

                def _spy(self, *args, _name=name, _original=original, **kwargs):
                    calls.append(_name)
                    return _original(self, *args, **kwargs)

                patched.setattr(_Path, name, _spy)
            try:
                await source.validate_config()
            except ValueError as exc:
                error = exc
        assert error is not None, "validate_config accepted a path it must refuse"
        return str(error), calls

    async def test_empty_allow_list_gives_one_answer_for_any_path(self, tmp_path: Path):
        outside_file = tmp_path / "outside_file.txt"
        outside_file.write_text("x")
        outside_dir = tmp_path / "outside_dir"
        outside_dir.mkdir()
        missing = tmp_path / "nonexistent_target"

        messages = {await self._error_for(str(path), []) for path in (outside_file, outside_dir, missing)}

        assert len(messages) == 1
        message = messages.pop()
        assert "LANGFLOW_KB_ALLOWED_FOLDER_ROOTS" in message
        assert str(tmp_path) not in message

    async def test_empty_allow_list_refuses_before_filesystem_access(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        message, calls = await self._error_and_filesystem_calls(str(tmp_path), [], monkeypatch)

        assert "LANGFLOW_KB_ALLOWED_FOLDER_ROOTS" in message
        assert calls == []

    async def test_outside_allow_list_gives_one_answer_for_any_path(self, tmp_path: Path):
        root = tmp_path / "allowed"
        root.mkdir()
        outside_file = tmp_path / "outside_file.txt"
        outside_file.write_text("x")
        outside_dir = tmp_path / "outside_dir"
        outside_dir.mkdir()
        missing = tmp_path / "nonexistent_target"

        messages = {await self._error_for(str(path), [str(root)]) for path in (outside_file, outside_dir, missing)}

        assert len(messages) == 1
        message = messages.pop()
        assert "outside the configured allow-list" in message
        assert str(tmp_path) not in message
        assert "allowed" not in message.replace("allow-list", "")

    async def test_symlink_escape_does_not_disclose_target(self, tmp_path: Path):
        root = tmp_path / "allowed"
        root.mkdir()
        outside = tmp_path / "secret-target"
        outside.mkdir()
        (root / "escape").symlink_to(outside)

        message = await self._error_for(str(root / "escape"), [str(root)])

        assert "outside the configured allow-list" in message
        assert "secret-target" not in message

    async def test_errors_inside_allow_list_do_not_echo_resolved_path(self, tmp_path: Path):
        root = tmp_path / "allowed"
        root.mkdir()
        (root / "a.txt").write_text("x")

        missing = await self._error_for(str(root / "missing"), [str(root)])
        not_a_dir = await self._error_for(str(root / "a.txt"), [str(root)])

        assert "does not exist" in missing
        assert "not a directory" in not_a_dir
        assert str(tmp_path) not in missing
        assert str(tmp_path) not in not_a_dir

    @pytest.mark.parametrize(
        "prefix",
        ["//", "\\\\", "\\/", "/\\"],
        ids=["forward", "backslash", "backslash-forward", "forward-backslash"],
    )
    async def test_unc_and_device_prefixes_rejected_before_resolution(
        self, prefix: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        message, calls = await self._error_and_filesystem_calls(
            f"{prefix}example.invalid/share", [str(tmp_path)], monkeypatch
        )

        assert "UNC" in message
        assert "example.invalid" not in message
        assert calls == []

    async def test_unc_home_directory_rejected_before_resolution(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        # A home directory can sit on a share. ``~`` then expands to a UNC path
        # that the check on the submitted text never saw.
        monkeypatch.setenv("HOME", "//fileserver.invalid/share/home")

        message, calls = await self._error_and_filesystem_calls("~/docs", [str(tmp_path)], monkeypatch)

        assert "UNC" in message
        assert "fileserver.invalid" not in message
        assert calls == ["expanduser"]

    async def test_home_expansion_to_a_local_directory_still_works(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        home = tmp_path / "home"
        (home / "docs").mkdir(parents=True)
        monkeypatch.setenv("HOME", str(home))
        source = FolderSource(user_id=None, source_config={"path": "~/docs", "allowed_roots": [str(home)]})

        await source.validate_config()  # no raise

    async def test_unresolvable_path_matches_outside_allow_list(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        from pathlib import Path as _Path

        root = tmp_path / "allowed"
        root.mkdir()
        outside = tmp_path / "outside_dir"
        outside.mkdir()
        known_outside = await self._error_for(str(outside), [str(root)])

        original = _Path.resolve

        def _resolve(self, *args, **kwargs):
            if self.name == "unresolvable":
                msg = "resolution failed"
                raise OSError(msg)
            return original(self, *args, **kwargs)

        monkeypatch.setattr(_Path, "resolve", _resolve)
        unresolvable = await self._error_for(str(root / "unresolvable"), [str(root)])

        assert unresolvable == known_outside

    async def test_nul_byte_rejected_before_resolution(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        root = str(tmp_path)

        message, calls = await self._error_and_filesystem_calls(f"{root}/docs\x00.txt", [root], monkeypatch)

        assert "null byte" in message
        assert root not in message
        assert calls == []

    async def test_unknown_home_directory_matches_outside_allow_list(self, tmp_path: Path):
        root = tmp_path / "allowed"
        root.mkdir()
        outside = tmp_path / "outside_dir"
        outside.mkdir()

        unknown_user = await self._error_for("~langflow-no-such-user-3623/docs", [str(root)])
        known_outside = await self._error_for(str(outside), [str(root)])

        assert unknown_user == known_outside
