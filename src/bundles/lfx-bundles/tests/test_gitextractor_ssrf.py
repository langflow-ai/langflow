"""Security regression tests for the Git components.

A tenant-controlled repository URL handed to ``git clone`` enables RCE via the ``ext::``
remote helper, arbitrary local-file disclosure via ``file://`` / bare paths, and SSRF to
internal hosts. These tests confirm the dangerous URL never reaches ``git.Repo.clone_from``.
"""

from contextlib import asynccontextmanager
from unittest.mock import MagicMock, patch

import pytest

pytest.importorskip("lfx_bundles")


@pytest.fixture
def ssrf_on():
    with patch("lfx.utils.ssrf_protection.get_settings_service") as mock_get:
        s = MagicMock()
        s.settings.ssrf_protection_enabled = True
        s.settings.ssrf_allowed_hosts = []
        s.settings.restrict_local_file_access = False
        mock_get.return_value = s
        yield


@pytest.mark.usefixtures("ssrf_on")
@pytest.mark.parametrize(
    "url",
    [
        'ext::sh -c "touch /tmp/pwned"',  # remote-helper RCE
        "file:///etc/passwd",  # local file read
        "/etc/passwd",  # bare local path
        "http://169.254.169.254/latest/meta-data/",  # cloud metadata SSRF
        "-upload-pack=evil",  # git option injection
    ],
)
async def test_gitextractor_blocks_dangerous_url(url):
    from lfx.components.git.gitextractor import GitExtractorComponent
    from lfx.utils.ssrf_protection import SSRFProtectionError

    component = GitExtractorComponent(repository_url=url)
    with patch("lfx.components.git.gitextractor.git.Repo.clone_from") as mock_clone:
        with pytest.raises((SSRFProtectionError, ValueError)):
            await component.get_repository_info()
        assert mock_clone.call_count == 0


@pytest.mark.usefixtures("ssrf_on")
async def test_gitloader_blocks_dangerous_clone_url():
    from lfx.components.git.git import GitLoaderComponent
    from lfx.utils.ssrf_protection import SSRFProtectionError

    component = GitLoaderComponent(repo_source="Remote", clone_url='ext::sh -c "id"')
    with patch("lfx.components.git.git.GitLoader") as mock_loader:
        with pytest.raises((SSRFProtectionError, ValueError)):
            await component.build_gitloader()
        assert mock_loader.call_count == 0


@pytest.mark.usefixtures("ssrf_on")
@pytest.mark.parametrize("component_name", ["GitExtractor", "GitLoader"])
async def test_http_clones_use_approved_addresses(component_name, monkeypatch):
    import git
    from lfx.components.git.git import GitLoaderComponent
    from lfx.components.git.gitextractor import GitExtractorComponent

    url = "https://example.com:8443/project.git"
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setattr("lfx.utils.ssrf_protection.resolve_hostname", lambda _: ["8.8.8.8", "2606:4700:4700::1111"])
    with patch.object(git.Repo, "clone_from") as clone:
        if component_name == "GitLoader":
            import shutil

            component = GitLoaderComponent(repo_source="Remote", clone_url=url, branch="main")
            loader = await component.build_gitloader()
            try:
                list(loader.lazy_load())
            finally:
                shutil.rmtree(loader.repo_path, ignore_errors=True)
        else:
            component = GitExtractorComponent(repository_url=url)
            async with component.temp_git_repo():
                pass

    assert clone.call_args.args[0] == url
    assert clone.call_args.kwargs["env"] == {
        "GIT_CONFIG_COUNT": "4",
        "GIT_CONFIG_KEY_1": "http.followRedirects",
        "GIT_CONFIG_VALUE_1": "false",
        "GIT_CONFIG_KEY_2": "http.proxy",
        "GIT_CONFIG_VALUE_2": "",
        "GIT_CONFIG_KEY_3": "http.curloptResolve",
        "GIT_CONFIG_VALUE_3": "example.com:8443:8.8.8.8,[2606:4700:4700::1111]",
    }


@pytest.mark.usefixtures("ssrf_on")
def test_http_clone_requires_git_with_dns_pinning(monkeypatch):
    from lfx_bundles.git._clone import Git, git_clone_environment

    monkeypatch.setattr(Git, "version_info", (2, 36, 0))
    monkeypatch.setattr("lfx.utils.ssrf_protection.resolve_hostname", lambda _: ["8.8.8.8"])
    with pytest.raises(ValueError, match=r"Git 2\.37"):
        git_clone_environment("http://example.com/project.git")


@pytest.mark.usefixtures("ssrf_on")
def test_older_git_can_clone_a_validated_ip_literal(monkeypatch):
    from lfx_bundles.git._clone import Git, git_clone_environment

    monkeypatch.setattr(Git, "version_info", (2, 36, 0))
    monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)
    env = git_clone_environment("http://8.8.8.8/project.git")
    assert env["GIT_CONFIG_COUNT"] == "2"
    assert env["GIT_CONFIG_KEY_0"] == "http.followRedirects"
    assert env["GIT_CONFIG_VALUE_0"] == "false"


class TestGitExtractorComponent:
    @pytest.fixture
    def component_class(self):
        from lfx.components.git.gitextractor import GitExtractorComponent

        return GitExtractorComponent

    @pytest.fixture
    def default_kwargs(self):
        return {"repository_url": "https://example.com/repository.git"}

    @pytest.fixture
    def gitextractor_repo_with_symlink(self, component_class, default_kwargs, tmp_path, monkeypatch):
        """Provide a checked-out tree whose symlinks point outside the repository."""
        repository = tmp_path / "repository"
        repository.mkdir()
        (repository / "README.md").write_bytes(b"repository content\n")

        outside_file = tmp_path / "outside.txt"
        outside_file.write_text("SAFE_CANARY\n" * 3, encoding="utf-8")
        (repository / "linked.txt").symlink_to(outside_file)

        outside_directory = tmp_path / "outside-directory"
        outside_directory.mkdir()
        (repository / "linked-directory").symlink_to(outside_directory, target_is_directory=True)

        @asynccontextmanager
        async def fake_temp_git_repo(_self):
            yield str(repository)

        monkeypatch.setattr(component_class, "temp_git_repo", fake_temp_git_repo)
        return component_class(**default_kwargs)

    async def test_files_content_skips_symlinks(self, gitextractor_repo_with_symlink):
        result = await gitextractor_repo_with_symlink.get_files_content()

        assert [item.data["path"] for item in result] == ["README.md"]
        assert "SAFE_CANARY" not in result[0].data["content"]

    async def test_text_content_skips_symlinks(self, gitextractor_repo_with_symlink):
        result = await gitextractor_repo_with_symlink.get_text_based_file_contents()

        assert "README.md" in result.text
        assert "linked.txt" not in result.text
        assert "SAFE_CANARY" not in result.text

    async def test_statistics_skips_symlinks(self, gitextractor_repo_with_symlink):
        result = await gitextractor_repo_with_symlink.get_statistics()

        assert result[0].data["total_files"] == 1
        assert result[0].data["total_lines"] == 1
        assert result[0].data["total_size_bytes"] == len(b"repository content\n")
        assert result[0].data["directories"] == 0


@pytest.mark.usefixtures("ssrf_on")
class TestGitLoaderComponent:
    @pytest.fixture
    def gitloader_repo_with_symlinks(self, tmp_path, monkeypatch):
        from git import Repo
        from lfx.components.git.git import GitLoaderComponent

        settings = MagicMock()
        settings.settings.restrict_local_file_access = False
        monkeypatch.setattr("lfx.utils.file_path_security.get_settings_service", lambda: settings)

        repository = tmp_path / "loader-repository"
        repository.mkdir()
        (repository / "README.md").write_text("repository readme\n", encoding="utf-8")
        (repository / "docs").mkdir()
        (repository / "docs" / "guide.txt").write_text("repository guide\n", encoding="utf-8")

        outside_directory = tmp_path / "loader-outside"
        outside_directory.mkdir()
        outside_file = outside_directory / "outside.txt"
        outside_file.write_text("OUTSIDE_REPOSITORY_CONTENT\n", encoding="utf-8")
        (outside_directory / "nested.txt").write_text("OUTSIDE_REPOSITORY_CONTENT\n", encoding="utf-8")

        (repository / "linked.txt").symlink_to(outside_file)
        (repository / "linked-directory").symlink_to(outside_directory, target_is_directory=True)

        git_repo = Repo.init(repository, initial_branch="main")
        git_repo.index.add(["README.md", "docs/guide.txt", "linked.txt", "linked-directory"])
        with git_repo.config_writer() as config:
            config.set_value("user", "name", "Test User")
            config.set_value("user", "email", "test@example.com")
        git_repo.index.commit("Add repository fixtures")

        component = GitLoaderComponent(repo_source="Local", repo_path=str(repository), branch="main")
        return component, repository

    async def test_load_documents_skips_symlinks(self, gitloader_repo_with_symlinks):
        component, _ = gitloader_repo_with_symlinks

        result = await component.load_documents()

        assert sorted(item.data["source"] for item in result) == ["README.md", "docs/guide.txt"]
        assert all("OUTSIDE_REPOSITORY_CONTENT" not in item.data["text"] for item in result)

    def test_combined_filter_rejects_symlinks(self, gitloader_repo_with_symlinks):
        component, repository = gitloader_repo_with_symlinks
        filter_func = component.build_combined_filter(repo_path=repository)

        assert filter_func(str(repository / "README.md"))
        assert not filter_func(str(repository / "linked.txt"))
        assert not filter_func(str(repository / "linked-directory" / "nested.txt"))
        assert not filter_func(str(repository / ".." / "loader-outside" / "nested.txt"))

    async def test_remote_load_documents_preserves_safe_files(self, gitloader_repo_with_symlinks, monkeypatch):
        from contextlib import asynccontextmanager
        from pathlib import Path

        import anyio
        from lfx.components.git.git import GitLoaderComponent

        _, repository = gitloader_repo_with_symlinks
        monkeypatch.setattr("lfx.components.git.git.validate_git_repository_url", lambda _: None)
        component = GitLoaderComponent(repo_source="Remote", clone_url=repository.as_uri(), branch="main")
        clone_dirs: list[Path] = []
        original_temp_clone_dir = component.temp_clone_dir

        @asynccontextmanager
        async def tracked_temp_clone_dir():
            async with original_temp_clone_dir() as temp_dir:
                clone_dirs.append(Path(temp_dir))
                yield temp_dir

        monkeypatch.setattr(component, "temp_clone_dir", tracked_temp_clone_dir)

        result = await component.load_documents()

        assert sorted(item.data["source"] for item in result) == ["README.md", "docs/guide.txt"]
        assert all("OUTSIDE_REPOSITORY_CONTENT" not in item.data["text"] for item in result)
        assert len(clone_dirs) == 1
        assert not await anyio.Path(clone_dirs[0]).exists()

    async def test_temp_clone_dir_removes_empty_directory(self):
        from pathlib import Path

        import anyio
        from lfx.components.git.git import GitLoaderComponent

        component = GitLoaderComponent(repo_source="Remote", clone_url="https://example.com/repo.git")
        async with component.temp_clone_dir() as temp_dir:
            clone_dir = Path(temp_dir)
            assert clone_dir.exists()

        assert not await anyio.Path(clone_dir).exists()

    async def test_temp_clone_dir_removes_non_empty_git_and_readonly_contents(self):
        import stat
        from pathlib import Path

        import anyio
        from git import Repo
        from lfx.components.git.git import GitLoaderComponent

        component = GitLoaderComponent(repo_source="Remote", clone_url="https://example.com/repo.git")
        readonly_dir: Path | None = None
        clone_dir: Path | None = None
        try:
            async with component.temp_clone_dir() as temp_dir:
                clone_dir = Path(temp_dir)
                Repo.init(clone_dir, initial_branch="main")
                readonly_dir = clone_dir / "readonly_dir"
                readonly_dir.mkdir()
                readonly_file = readonly_dir / "pack.idx"
                readonly_file.write_text("immutable\n", encoding="utf-8")
                readonly_file.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
                readonly_dir.chmod(stat.S_IRUSR | stat.S_IXUSR)

            assert clone_dir is not None
            assert not await anyio.Path(clone_dir).exists()
        finally:
            if readonly_dir is not None and readonly_dir.exists():
                readonly_dir.chmod(stat.S_IRWXU)

    async def test_temp_clone_dir_does_not_mask_body_exception(self):
        from pathlib import Path

        import anyio
        from lfx.components.git.git import GitLoaderComponent

        component = GitLoaderComponent(repo_source="Remote", clone_url="https://example.com/repo.git")
        clone_dirs: list[Path] = []

        async def fail_inside():
            async with component.temp_clone_dir() as temp_dir:
                clone_dir = Path(temp_dir)
                clone_dirs.append(clone_dir)
                (clone_dir / "cloned.txt").write_text("data\n", encoding="utf-8")
                msg = "ORIGINAL_LOAD_ERROR"
                raise RuntimeError(msg)

        with pytest.raises(RuntimeError, match="ORIGINAL_LOAD_ERROR"):
            await fail_inside()

        assert len(clone_dirs) == 1
        assert not await anyio.Path(clone_dirs[0]).exists()

    async def test_temp_clone_dir_does_not_mask_body_exception_when_cleanup_fails(self, monkeypatch):
        import shutil
        from pathlib import Path

        import lfx.components.git.git as git_module

        def fail_cleanup(_temp_dir: str) -> None:
            msg = "CLEANUP_FAILED"
            raise OSError(msg)

        monkeypatch.setattr(git_module, "_remove_temp_directory", fail_cleanup)
        component = git_module.GitLoaderComponent(repo_source="Remote", clone_url="https://example.com/repo.git")
        clone_dirs: list[Path] = []

        async def fail_inside():
            async with component.temp_clone_dir() as temp_dir:
                clone_dir = Path(temp_dir)
                clone_dirs.append(clone_dir)
                (clone_dir / "cloned.txt").write_text("data\n", encoding="utf-8")
                msg = "ORIGINAL_LOAD_ERROR"
                raise RuntimeError(msg)

        try:
            with pytest.raises(RuntimeError, match="ORIGINAL_LOAD_ERROR"):
                await fail_inside()
        finally:
            for d in clone_dirs:
                shutil.rmtree(d, ignore_errors=True)

    async def test_temp_clone_dir_cleans_up_when_cancelled(self):
        from pathlib import Path

        import anyio
        from lfx.components.git.git import GitLoaderComponent

        component = GitLoaderComponent(repo_source="Remote", clone_url="https://example.com/repo.git")
        clone_dirs: list[Path] = []

        with anyio.CancelScope() as cancel_scope:
            async with component.temp_clone_dir() as temp_dir:
                clone_dir = Path(temp_dir)
                clone_dirs.append(clone_dir)
                (clone_dir / "cloned.txt").write_text("data\n", encoding="utf-8")
                cancel_scope.cancel()

        assert len(clone_dirs) == 1
        assert not await anyio.Path(clone_dirs[0]).exists()

    async def test_remote_load_documents_cleans_up_on_load_failure(self, gitloader_repo_with_symlinks, monkeypatch):
        from contextlib import asynccontextmanager
        from pathlib import Path

        import anyio
        from lfx.components.git.git import GitLoaderComponent

        _, repository = gitloader_repo_with_symlinks
        monkeypatch.setattr("lfx.components.git.git.validate_git_repository_url", lambda _: None)
        component = GitLoaderComponent(
            repo_source="Remote",
            clone_url=repository.as_uri(),
            branch="nonexistent-branch",
        )
        clone_dirs: list[Path] = []
        original_temp_clone_dir = component.temp_clone_dir

        @asynccontextmanager
        async def tracked_temp_clone_dir():
            async with original_temp_clone_dir() as temp_dir:
                clone_dirs.append(Path(temp_dir))
                yield temp_dir

        monkeypatch.setattr(component, "temp_clone_dir", tracked_temp_clone_dir)

        with pytest.raises(Exception):  # noqa: B017, PT011
            await component.load_documents()

        assert len(clone_dirs) == 1
        assert not await anyio.Path(clone_dirs[0]).exists()

    async def test_remote_load_documents_waits_for_clone_worker_before_cleanup(self, monkeypatch):
        import threading
        from contextlib import asynccontextmanager
        from pathlib import Path

        import anyio
        import git
        import lfx.components.git.git as git_module

        events: list[str] = []
        worker_started = threading.Event()
        allow_worker_finish = threading.Event()
        clone_dirs: list[Path] = []
        real_remove = git_module._remove_temp_directory

        def slow_clone(_url, repo_path, env=None):  # noqa: ARG001
            events.append("worker_started")
            worker_started.set()
            assert allow_worker_finish.wait(timeout=5)
            repo = git.Repo.init(repo_path, initial_branch="main")
            (Path(repo_path) / "README.md").write_text("late write\n", encoding="utf-8")
            repo.index.add(["README.md"])
            with repo.config_writer() as config:
                config.set_value("user", "name", "Test User")
                config.set_value("user", "email", "test@example.com")
            repo.index.commit("init")
            events.append("worker_finished")
            return repo

        def tracked_remove(temp_dir: str) -> None:
            events.append("cleanup_started")
            real_remove(temp_dir)

        monkeypatch.setattr(git_module, "validate_git_repository_url", lambda _: None)
        monkeypatch.setattr(git_module, "_remove_temp_directory", tracked_remove)
        monkeypatch.setattr(git.Repo, "clone_from", slow_clone)

        component = git_module.GitLoaderComponent(
            repo_source="Remote",
            clone_url="https://example.com/repo.git",
            branch="main",
        )
        original_temp_clone_dir = component.temp_clone_dir

        @asynccontextmanager
        async def tracked_temp_clone_dir():
            async with original_temp_clone_dir() as temp_dir:
                clone_dirs.append(Path(temp_dir))
                yield temp_dir

        monkeypatch.setattr(component, "temp_clone_dir", tracked_temp_clone_dir)

        inner_scope_ready = anyio.Event()
        inner_scope: anyio.CancelScope | None = None

        async def run_load():
            nonlocal inner_scope
            with anyio.CancelScope() as scope:
                inner_scope = scope
                inner_scope_ready.set()
                await component.load_documents()

        async with anyio.create_task_group() as tg:
            tg.start_soon(run_load)
            await inner_scope_ready.wait()
            await anyio.to_thread.run_sync(worker_started.wait, 5)
            try:
                assert inner_scope is not None
                inner_scope.cancel()
                await anyio.sleep(0.05)
                # Cleanup must not start until the in-flight clone worker exits.
                assert events == ["worker_started"]
                assert clone_dirs
                assert clone_dirs[0].exists()
            finally:
                allow_worker_finish.set()

        assert events == ["worker_started", "worker_finished", "cleanup_started"]
        assert len(clone_dirs) == 1
        assert not await anyio.Path(clone_dirs[0]).exists()

    async def test_load_documents_combines_confinement_and_filters(self, gitloader_repo_with_symlinks):
        from lfx.components.git.git import GitLoaderComponent

        _, repository = gitloader_repo_with_symlinks
        component = GitLoaderComponent(
            repo_source="Local",
            repo_path=str(repository),
            branch="main",
            file_filter="*.txt",
            content_filter="repository|OUTSIDE",
        )

        result = await component.load_documents()

        assert [item.data["source"] for item in result] == ["docs/guide.txt"]
        assert result[0].data["text"] == "repository guide\n"

    async def test_load_documents_path_swap_does_not_read_outside(self, gitloader_repo_with_symlinks, monkeypatch):
        component, repository = gitloader_repo_with_symlinks
        tracked_file = repository / "README.md"
        outside_file = repository.parent / "loader-outside" / "outside.txt"
        original_build_filter = component.build_combined_filter

        def build_filter_with_path_swap(*args, **kwargs):
            filter_func = original_build_filter(*args, **kwargs)

            def filter_and_swap(file_path):
                allowed = filter_func(file_path)
                if allowed and file_path == str(tracked_file):
                    tracked_file.unlink()
                    tracked_file.symlink_to(outside_file)
                return allowed

            return filter_and_swap

        monkeypatch.setattr(component, "build_combined_filter", build_filter_with_path_swap)

        result = await component.load_documents()

        assert [item.data["source"] for item in result] == ["docs/guide.txt"]
        assert all("OUTSIDE_REPOSITORY_CONTENT" not in item.data["text"] for item in result)

    async def test_load_documents_parent_swap_does_not_read_outside(self, gitloader_repo_with_symlinks, monkeypatch):
        component, repository = gitloader_repo_with_symlinks
        outside_directory = repository.parent / "loader-outside"
        (outside_directory / "guide.txt").write_text("OUTSIDE_REPOSITORY_CONTENT\n", encoding="utf-8")
        original_build_filter = component.build_combined_filter

        def build_filter_with_parent_swap(*args, **kwargs):
            filter_func = original_build_filter(*args, **kwargs)

            def filter_and_swap(file_path):
                allowed = filter_func(file_path)
                if allowed and file_path == str(repository / "docs" / "guide.txt"):
                    (repository / "docs").rename(repository / "original-docs")
                    (repository / "docs").symlink_to(outside_directory, target_is_directory=True)
                return allowed

            return filter_and_swap

        monkeypatch.setattr(component, "build_combined_filter", build_filter_with_parent_swap)

        result = await component.load_documents()

        assert [item.data["source"] for item in result] == ["README.md"]
        assert all("OUTSIDE_REPOSITORY_CONTENT" not in item.data["text"] for item in result)

    async def test_load_documents_keeps_modified_working_tree_content(self, gitloader_repo_with_symlinks):
        component, repository = gitloader_repo_with_symlinks
        (repository / "README.md").write_text("local modification\n", encoding="utf-8")

        result = await component.load_documents()

        assert (
            next(item.data["text"] for item in result if item.data["source"] == "README.md") == "local modification\n"
        )

    async def test_load_documents_requires_secure_path_opens(self, gitloader_repo_with_symlinks, monkeypatch):
        import os

        component, _ = gitloader_repo_with_symlinks
        monkeypatch.delattr(os, "O_NOFOLLOW")

        with pytest.raises(NotImplementedError, match="Secure Git working-tree reads"):
            await component.load_documents()

    async def test_load_documents_relative_local_root(self, gitloader_repo_with_symlinks, monkeypatch):
        from lfx.components.git.git import GitLoaderComponent

        _, repository = gitloader_repo_with_symlinks
        monkeypatch.chdir(repository.parent)
        component = GitLoaderComponent(repo_source="Local", repo_path=repository.name, branch="main")

        result = await component.load_documents()

        assert sorted(item.data["source"] for item in result) == ["README.md", "docs/guide.txt"]

    async def test_load_documents_symlinked_local_root(self, gitloader_repo_with_symlinks):
        from lfx.components.git.git import GitLoaderComponent

        _, repository = gitloader_repo_with_symlinks
        repository_link = repository.parent / "repository-link"
        repository_link.symlink_to(repository, target_is_directory=True)
        component = GitLoaderComponent(repo_source="Local", repo_path=str(repository_link), branch="main")

        result = await component.load_documents()

        assert sorted(item.data["source"] for item in result) == ["README.md", "docs/guide.txt"]

    @pytest.mark.parametrize("repo_source", ["Local", "Remote"])
    async def test_windows_fallback_preserves_safe_loading(
        self, gitloader_repo_with_symlinks, monkeypatch, repo_source
    ):
        import lfx.components.git.git as git_module

        _, repository = gitloader_repo_with_symlinks
        monkeypatch.setattr(git_module, "_IS_WINDOWS", True)
        monkeypatch.setattr(git_module, "_read_file_bytes_windows", git_module._read_file_bytes_posix)
        monkeypatch.setattr(git_module, "validate_git_repository_url", lambda _: None)
        component_kwargs = (
            {"repo_path": str(repository)} if repo_source == "Local" else {"clone_url": repository.as_uri()}
        )
        component = git_module.GitLoaderComponent(repo_source=repo_source, branch="main", **component_kwargs)

        result = await component.load_documents()

        assert sorted(item.data["source"] for item in result) == ["README.md", "docs/guide.txt"]

    @pytest.mark.parametrize(
        ("handle_path", "repository_root", "expected"),
        [
            (r"\\?\C:\repo\docs\guide.txt", r"C:\repo", True),
            (r"\\?\C:\outside\guide.txt", r"C:\repo", False),
            (r"\\?\UNC\server\share\repo\guide.txt", r"\\server\share\repo", True),
            (r"\\?\UNC\server\share\outside\guide.txt", r"\\server\share\repo", False),
        ],
    )
    def test_windows_handle_path_confinement(self, handle_path, repository_root, expected):
        from lfx.components.git.git import _windows_path_is_within_root

        assert _windows_path_is_within_root(handle_path, repository_root) is expected
