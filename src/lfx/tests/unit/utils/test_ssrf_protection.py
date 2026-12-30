"""Unit tests for SSRF protection utilities."""

import os
from contextlib import contextmanager
from unittest.mock import MagicMock, patch
from urllib.parse import urlencode

import pytest
from lfx.services.settings.groups import SecuritySettings
from lfx.utils.ssrf_protection import (
    SSRFProtectionError,
    get_allowed_hosts,
    is_host_allowed,
    is_ip_blocked,
    is_ssrf_protection_enabled,
    resolve_hostname,
    validate_and_resolve_url,
    validate_connector_database_url_for_ssrf,
    validate_connector_hostname_for_ssrf,
    validate_connector_url_for_ssrf,
    validate_database_url_for_ssrf,
    validate_git_repository_url,
    validate_url_for_ssrf,
)


@contextmanager
def mock_ssrf_settings(
    *, enabled=False, allowed_hosts=None, restrict_files=False, connector_validation=True, tls_dir=None
):
    """Context manager to mock SSRF settings."""
    if allowed_hosts is None:
        allowed_hosts = []

    mock_settings = MagicMock()
    mock_settings.settings.ssrf_protection_enabled = enabled
    mock_settings.settings.ssrf_allowed_hosts = allowed_hosts
    mock_settings.settings.connector_ssrf_validation_enabled = connector_validation
    # Explicit (not a truthy MagicMock) so DB local-file checks behave deterministically.
    mock_settings.settings.restrict_local_file_access = restrict_files
    mock_settings.settings.database_tls_files_dir = tls_dir
    # The local-file-restriction read lives in file_path_security (is_local_file_access_restricted,
    # reused by the DB/git validators here), so patch its settings source too.
    with (
        patch("lfx.utils.ssrf_protection.get_settings_service", return_value=mock_settings),
        patch("lfx.utils.file_path_security.get_settings_service", return_value=mock_settings),
    ):
        yield


def _sqlalchemy_odbc_connect_string(uri: str) -> str:
    """Return SQLAlchemy's serialized PyODBC connection string when available."""
    sqlalchemy = pytest.importorskip("sqlalchemy")
    pyodbc = pytest.importorskip("sqlalchemy.dialects.mssql.pyodbc")
    connect_args, _connect_kwargs = pyodbc.MSDialect_pyodbc().create_connect_args(sqlalchemy.engine.make_url(uri))
    return connect_args[0]


class TestSSRFProtectionConfiguration:
    """Test SSRF protection configuration and environment variables."""

    def test_ssrf_protection_disabled_by_default(self):
        """Test that SSRF protection is disabled by default (for now)."""
        # TODO: Update this test when default changes to enabled in v2.0
        with patch("lfx.utils.ssrf_protection.get_settings_service") as mock_get_settings:
            mock_settings = MagicMock()
            mock_settings.settings.ssrf_protection_enabled = False
            mock_get_settings.return_value = mock_settings
            assert is_ssrf_protection_enabled() is False

    @pytest.mark.parametrize(
        ("setting_value", "expected"),
        [
            (True, True),
            (False, False),
        ],
    )
    def test_ssrf_protection_setting(self, setting_value, expected):
        """Test SSRF protection setting value."""
        with patch("lfx.utils.ssrf_protection.get_settings_service") as mock_get_settings:
            mock_settings = MagicMock()
            mock_settings.settings.ssrf_protection_enabled = setting_value
            mock_get_settings.return_value = mock_settings
            assert is_ssrf_protection_enabled() == expected

    def test_allowed_hosts_empty_by_default(self):
        """Test that allowed hosts is empty by default."""
        with patch("lfx.utils.ssrf_protection.get_settings_service") as mock_get_settings:
            mock_settings = MagicMock()
            mock_settings.settings.ssrf_allowed_hosts = []
            mock_get_settings.return_value = mock_settings
            assert get_allowed_hosts() == []

    @pytest.mark.parametrize(
        ("setting_value", "expected"),
        [
            ([], []),
            (["example.com"], ["example.com"]),
            (["example.com", "api.example.com"], ["example.com", "api.example.com"]),
            (["192.168.1.0/24", "10.0.0.5"], ["192.168.1.0/24", "10.0.0.5"]),
            (["  example.com  ", "  api.example.com  "], ["example.com", "api.example.com"]),
            (["*.example.com"], ["*.example.com"]),
            (["", "example.com", "  ", "api.example.com"], ["example.com", "api.example.com"]),  # Test filtering
        ],
    )
    def test_allowed_hosts_parsing(self, setting_value, expected):
        """Test allowed hosts list cleaning and filtering."""
        with patch("lfx.utils.ssrf_protection.get_settings_service") as mock_get_settings:
            mock_settings = MagicMock()
            mock_settings.settings.ssrf_allowed_hosts = setting_value
            mock_get_settings.return_value = mock_settings
            assert get_allowed_hosts() == expected


class TestIPBlocking:
    """Test IP address blocking functionality."""

    @pytest.mark.parametrize(
        "ip",
        [
            # Loopback
            "127.0.0.1",
            "127.0.0.2",
            "127.255.255.255",
            "::1",
            # Private networks (RFC 1918)
            "10.0.0.1",
            "10.255.255.255",
            "172.16.0.1",
            "172.31.255.255",
            "192.168.0.1",
            "192.168.255.255",
            # Link-local / Cloud metadata
            "169.254.0.1",
            "169.254.169.254",  # AWS/GCP/Azure metadata
            "169.254.255.255",
            # Carrier-grade NAT
            "100.64.0.1",
            "100.127.255.255",
            # Documentation/Test ranges
            "192.0.2.1",
            "198.51.100.1",
            "203.0.113.1",
            # Multicast
            "224.0.0.1",
            "239.255.255.255",
            # Reserved
            "240.0.0.1",
            "255.255.255.254",
            # Broadcast
            "255.255.255.255",
            # IPv6 ranges
            "::2",  # IPv4-compatible
            "::ffff:0:0:1",  # IPv4-translated
            "64:ff9b:1::1",  # Local-use translation
            "fec0::1",  # Site-local
            "fc00::1",  # ULA
            "fe80::1",  # Link-local
            "ff00::1",  # Multicast
            # IPv6 transition prefixes whose embedded IPv4 is blocked (decoded + re-checked, SSRF)
            "2002:a9fe:a9fe::1",  # 6to4 of 169.254.169.254 (metadata)
            "2002:0a00:0005::1",  # 6to4 of 10.0.0.5 (RFC 1918)
            "64:ff9b::a9fe:a9fe",  # NAT64 of 169.254.169.254 (metadata)
            "64:ff9b::169.254.169.254",  # NAT64 dotted form of metadata
        ],
    )
    def test_blocked_ips(self, ip):
        """Test that private/internal IPs are blocked."""
        assert is_ip_blocked(ip) is True

    @pytest.mark.parametrize(
        "ip",
        [
            # Public IPv4 addresses
            "8.8.8.8",  # Google DNS
            "1.1.1.1",  # Cloudflare DNS
            "93.184.216.34",  # example.com
            "151.101.1.140",  # Reddit
            "13.107.42.14",  # Microsoft
            # Public IPv6 addresses
            "2001:4860:4860::8888",  # Google DNS
            "2606:4700:4700::1111",  # Cloudflare DNS
            # Transition prefixes encoding a *public* IPv4 must stay reachable (IPv6-only / DNS64)
            "64:ff9b::8.8.8.8",  # NAT64 of 8.8.8.8 (public)
            "64:ff9b::0808:0808",  # NAT64 of 8.8.8.8, hextet form
            "2002:0808:0808::1",  # 6to4 of 8.8.8.8 (public)
        ],
    )
    def test_allowed_ips(self, ip):
        """Test that public IPs are allowed."""
        assert is_ip_blocked(ip) is False

    def test_invalid_ip_is_blocked(self):
        """Test that invalid IPs are treated as blocked for safety."""
        assert is_ip_blocked("not.an.ip.address") is True
        assert is_ip_blocked("999.999.999.999") is True


class TestHostnameAllowlist:
    """Test hostname allowlist functionality."""

    def test_exact_hostname_match(self):
        """Test exact hostname matching in allowlist."""
        with patch("lfx.utils.ssrf_protection.get_settings_service") as mock_get_settings:
            mock_settings = MagicMock()
            mock_settings.settings.ssrf_allowed_hosts = ["internal.company.local"]
            mock_get_settings.return_value = mock_settings
            assert is_host_allowed("internal.company.local") is True
            assert is_host_allowed("other.company.local") is False

    def test_wildcard_hostname_match(self):
        """Test wildcard hostname matching in allowlist."""
        with patch("lfx.utils.ssrf_protection.get_settings_service") as mock_get_settings:
            mock_settings = MagicMock()
            mock_settings.settings.ssrf_allowed_hosts = ["*.company.local"]
            mock_get_settings.return_value = mock_settings
            assert is_host_allowed("api.company.local") is True
            assert is_host_allowed("internal.company.local") is True
            assert is_host_allowed("company.local") is True
            assert is_host_allowed("other.domain.com") is False

    def test_exact_ip_match(self):
        """Test exact IP matching in allowlist."""
        with patch("lfx.utils.ssrf_protection.get_settings_service") as mock_get_settings:
            mock_settings = MagicMock()
            mock_settings.settings.ssrf_allowed_hosts = ["192.168.1.5"]
            mock_get_settings.return_value = mock_settings
            assert is_host_allowed("example.com", "192.168.1.5") is True
            assert is_host_allowed("example.com", "192.168.1.6") is False

    def test_cidr_range_match(self):
        """Test CIDR range matching in allowlist."""
        with patch("lfx.utils.ssrf_protection.get_settings_service") as mock_get_settings:
            mock_settings = MagicMock()
            mock_settings.settings.ssrf_allowed_hosts = ["192.168.1.0/24", "10.0.0.0/16"]
            mock_get_settings.return_value = mock_settings
            assert is_host_allowed("example.com", "192.168.1.5") is True
            assert is_host_allowed("example.com", "192.168.1.255") is True
            assert is_host_allowed("example.com", "192.168.2.5") is False
            assert is_host_allowed("example.com", "10.0.0.1") is True
            assert is_host_allowed("example.com", "10.0.255.255") is True
            assert is_host_allowed("example.com", "10.1.0.1") is False

    def test_multiple_allowed_hosts(self):
        """Test multiple entries in allowlist."""
        with patch("lfx.utils.ssrf_protection.get_settings_service") as mock_get_settings:
            mock_settings = MagicMock()
            mock_settings.settings.ssrf_allowed_hosts = ["internal.local", "192.168.1.0/24", "*.api.company.com"]
            mock_get_settings.return_value = mock_settings
            assert is_host_allowed("internal.local") is True
            assert is_host_allowed("v1.api.company.com") is True
            assert is_host_allowed("example.com", "192.168.1.100") is True
            assert is_host_allowed("other.com", "10.0.0.1") is False

    def test_empty_allowlist(self):
        """Test that empty allowlist returns False."""
        with patch("lfx.utils.ssrf_protection.get_settings_service") as mock_get_settings:
            mock_settings = MagicMock()
            mock_settings.settings.ssrf_allowed_hosts = []
            mock_get_settings.return_value = mock_settings
            assert is_host_allowed("example.com") is False
            assert is_host_allowed("example.com", "192.168.1.1") is False


class TestHostnameResolution:
    """Test DNS hostname resolution."""

    def test_resolve_public_hostname(self):
        """Test resolving a public hostname."""
        # Use a stable public hostname
        ips = resolve_hostname("dns.google")
        assert len(ips) > 0
        # Should resolve to public IPs (8.8.8.8 or 8.8.4.4)
        assert any(not is_ip_blocked(ip) for ip in ips)

    def test_resolve_localhost(self):
        """Test resolving localhost."""
        ips = resolve_hostname("localhost")
        assert len(ips) > 0
        # Should include 127.0.0.1 or ::1
        assert any(ip in ("127.0.0.1", "::1") for ip in ips)

    def test_resolve_invalid_hostname(self):
        """Test that invalid hostnames raise SSRFProtectionError."""
        with pytest.raises(SSRFProtectionError, match="DNS resolution failed"):
            resolve_hostname("this-hostname-definitely-does-not-exist-12345.invalid")


class TestURLValidation:
    """Test URL validation for SSRF protection."""

    def test_protection_disabled_allows_all(self):
        """Test that when protection is disabled, all URLs are allowed."""
        with patch("lfx.utils.ssrf_protection.get_settings_service") as mock_get_settings:
            mock_settings = MagicMock()
            mock_settings.settings.ssrf_protection_enabled = False
            mock_get_settings.return_value = mock_settings
            # These should all pass without errors when protection is disabled
            validate_url_for_ssrf("http://127.0.0.1", warn_only=False)
            validate_url_for_ssrf("http://169.254.169.254", warn_only=False)
            validate_url_for_ssrf("http://192.168.1.1", warn_only=False)

    def test_invalid_scheme_blocked(self):
        """Test that non-http/https schemes are blocked."""
        with patch("lfx.utils.ssrf_protection.get_settings_service") as mock_get_settings:
            mock_settings = MagicMock()
            mock_settings.settings.ssrf_protection_enabled = True
            mock_get_settings.return_value = mock_settings

            with pytest.raises(SSRFProtectionError, match="Invalid URL scheme"):
                validate_url_for_ssrf("ftp://example.com", warn_only=False)

            with pytest.raises(SSRFProtectionError, match="Invalid URL scheme"):
                validate_url_for_ssrf("file:///etc/passwd", warn_only=False)

    def test_valid_schemes_allowed(self):
        """Test that http and https schemes are explicitly allowed."""
        with (
            mock_ssrf_settings(enabled=True),
            patch("lfx.utils.ssrf_protection.resolve_hostname") as mock_resolve,
        ):
            mock_resolve.return_value = ["93.184.216.34"]  # Public IP (example.com)

            # Should not raise - valid schemes with public IPs
            validate_url_for_ssrf("http://example.com", warn_only=False)
            validate_url_for_ssrf("https://example.com", warn_only=False)
            validate_url_for_ssrf("https://api.example.com/v1", warn_only=False)

    def test_dns_pinning_validator_blocks_ambiguous_authority(self):
        """The DNS-pinning validator applies the same raw-authority validation."""
        with (
            mock_ssrf_settings(enabled=True),
            patch("lfx.utils.ssrf_protection.resolve_hostname") as mock_resolve,
            pytest.raises(SSRFProtectionError, match="backslash"),
        ):
            validate_and_resolve_url("http://127.0.0.1\\@1.1.1.1/")
        mock_resolve.assert_not_called()

    def test_direct_ip_blocking(self):
        """Test blocking of direct IP addresses."""
        with mock_ssrf_settings(enabled=True):
            # Loopback
            with pytest.raises(SSRFProtectionError, match="blocked"):
                validate_url_for_ssrf("http://127.0.0.1", warn_only=False)

            # Private network
            with pytest.raises(SSRFProtectionError, match="blocked"):
                validate_url_for_ssrf("http://192.168.1.1", warn_only=False)

            # Metadata endpoint
            with pytest.raises(SSRFProtectionError, match="blocked"):
                validate_url_for_ssrf("http://169.254.169.254/latest/meta-data/", warn_only=False)

    def test_public_ips_allowed(self):
        """Test that public IP addresses are allowed."""
        with mock_ssrf_settings(enabled=True):
            # Should not raise
            validate_url_for_ssrf("http://8.8.8.8", warn_only=False)
            validate_url_for_ssrf("http://1.1.1.1", warn_only=False)

    def test_public_hostnames_allowed(self):
        """Test that public hostnames are allowed."""
        with mock_ssrf_settings(enabled=True):
            # Test with real DNS to stable Google service
            validate_url_for_ssrf("https://www.google.com", warn_only=False)

            # Mock DNS for other domains
            with patch("lfx.utils.ssrf_protection.resolve_hostname") as mock_resolve:
                mock_resolve.return_value = ["93.184.216.34"]  # Public IP
                validate_url_for_ssrf("https://api.example.com", warn_only=False)
                validate_url_for_ssrf("https://example.com", warn_only=False)

    def test_localhost_hostname_blocked(self):
        """Test that localhost hostname is blocked."""
        with mock_ssrf_settings(enabled=True), pytest.raises(SSRFProtectionError, match="blocked IP address"):
            validate_url_for_ssrf("http://localhost:8080", warn_only=False)

    def test_allowlist_bypass_hostname(self):
        """Test that allowlisted hostnames bypass SSRF checks."""
        with mock_ssrf_settings(enabled=True, allowed_hosts=["internal.company.local"]):
            # Should not raise even if it resolves to private IP
            # (We can't easily test actual resolution without mocking, but the allowlist check happens first)
            validate_url_for_ssrf("http://internal.company.local", warn_only=False)

    def test_allowlist_bypass_ip(self):
        """Test that allowlisted IPs bypass SSRF checks."""
        with mock_ssrf_settings(enabled=True, allowed_hosts=["192.168.1.5"]):
            # Should not raise
            validate_url_for_ssrf("http://192.168.1.5", warn_only=False)

    def test_allowlist_bypass_cidr(self):
        """Test that IPs in allowlisted CIDR ranges bypass SSRF checks."""
        with mock_ssrf_settings(enabled=True, allowed_hosts=["192.168.1.0/24"]):
            # Should not raise
            validate_url_for_ssrf("http://192.168.1.5", warn_only=False)
            validate_url_for_ssrf("http://192.168.1.100", warn_only=False)

    @pytest.mark.parametrize(
        ("validator", "url"),
        [
            (validate_url_for_ssrf, "https://rebind.example/feed"),
            (validate_database_url_for_ssrf, "postgresql://rebind.example/app"),
            (validate_git_repository_url, "https://rebind.example/repo.git"),
        ],
    )
    @pytest.mark.parametrize(
        "resolved_ips",
        [
            ["169.254.169.254", "192.168.1.99"],
            ["192.168.1.99", "169.254.169.254"],
        ],
    )
    def test_allowlisted_dns_answer_does_not_hide_blocked_peer(self, validator, url, resolved_ips):
        """An IP/CIDR allowlist applies per answer; a mixed DNS set must still fail."""
        with (
            mock_ssrf_settings(enabled=True, allowed_hosts=["192.168.1.0/24"]),
            patch("lfx.utils.ssrf_protection.resolve_hostname", return_value=resolved_ips),
            pytest.raises(SSRFProtectionError, match=r"169\.254\.169\.254"),
        ):
            validator(url)

    def test_hostname_with_only_allowlisted_dns_answers_still_passes(self):
        with (
            mock_ssrf_settings(enabled=True, allowed_hosts=["192.168.1.0/24"]),
            patch("lfx.utils.ssrf_protection.resolve_hostname", return_value=["192.168.1.99"]),
        ):
            validate_url_for_ssrf("https://internal.example/api")

    def test_warn_only_mode_logs_warnings(self):
        """Test that warn_only mode logs warnings instead of raising errors."""
        with mock_ssrf_settings(enabled=True), patch("lfx.utils.ssrf_protection.logger") as mock_logger:
            # Should not raise, but should log warning
            validate_url_for_ssrf("http://127.0.0.1", warn_only=True)

            # Check that warning was logged
            mock_logger.warning.assert_called()
            assert any("SSRF Protection Warning" in str(call) for call in mock_logger.warning.call_args_list)

    def test_malformed_url_raises_value_error(self):
        """Test that malformed URLs raise ValueError."""
        with mock_ssrf_settings(enabled=True), pytest.raises(ValueError, match="Invalid URL"):
            validate_url_for_ssrf("not a valid url", warn_only=False)

    def test_missing_hostname_blocked(self):
        """Test that URLs without hostname are blocked."""
        with mock_ssrf_settings(enabled=True), pytest.raises(SSRFProtectionError, match="valid hostname"):
            validate_url_for_ssrf("http://", warn_only=False)

    @pytest.mark.parametrize(
        "url",
        [
            "http://[::1]",  # IPv6 loopback
            "http://[::1]:8080/admin",
            "http://[fc00::1]",  # IPv6 ULA
            "http://[fe80::1]",  # IPv6 link-local
        ],
    )
    def test_ipv6_blocking(self, url):
        """Test that private IPv6 addresses are blocked."""
        with mock_ssrf_settings(enabled=True), pytest.raises(SSRFProtectionError, match="blocked"):
            validate_url_for_ssrf(url, warn_only=False)

    def test_ipv6_public_allowed(self):
        """Test that public IPv6 addresses are allowed."""
        with mock_ssrf_settings(enabled=True):
            # Should not raise
            validate_url_for_ssrf("http://[2001:4860:4860::8888]", warn_only=False)


class TestIntegrationScenarios:
    """Test realistic integration scenarios."""

    def test_aws_metadata_blocked(self):
        """Test that AWS metadata endpoint is blocked."""
        with mock_ssrf_settings(enabled=True), pytest.raises(SSRFProtectionError):
            validate_url_for_ssrf("http://169.254.169.254/latest/meta-data/iam/security-credentials/", warn_only=False)

    def test_internal_admin_panel_blocked(self):
        """Test that internal admin panels are blocked."""
        with mock_ssrf_settings(enabled=True), pytest.raises(SSRFProtectionError):
            validate_url_for_ssrf("http://192.168.1.1/admin", warn_only=False)

    def test_legitimate_api_allowed(self):
        """Test that legitimate external APIs are allowed."""
        with (
            mock_ssrf_settings(enabled=True),
            patch("lfx.utils.ssrf_protection.resolve_hostname") as mock_resolve,
        ):
            mock_resolve.return_value = ["104.16.132.229"]  # Public IP

            # Should all pass - mocked as public IPs
            validate_url_for_ssrf("https://api.openai.com/v1/chat/completions", warn_only=False)
            validate_url_for_ssrf("https://api.github.com/repos/langflow-ai/langflow", warn_only=False)
            validate_url_for_ssrf("https://www.googleapis.com/auth/cloud-platform", warn_only=False)

    def test_docker_internal_networking_requires_allowlist(self):
        """Test that Docker internal networking requires allowlist configuration."""
        with (
            mock_ssrf_settings(enabled=True),
            patch("lfx.utils.ssrf_protection.resolve_hostname") as mock_resolve,
        ):
            mock_resolve.return_value = ["172.18.0.2"]  # Docker bridge network IP

            # Without allowlist, should be blocked
            with pytest.raises(SSRFProtectionError):
                validate_url_for_ssrf("http://database:5432", warn_only=False)

        # With allowlist, should be allowed
        with (
            mock_ssrf_settings(enabled=True, allowed_hosts=["database", "*.internal.local"]),
            patch("lfx.utils.ssrf_protection.resolve_hostname") as mock_resolve,
        ):
            mock_resolve.return_value = ["172.18.0.2"]  # Docker bridge network IP

            validate_url_for_ssrf("http://database:5432", warn_only=False)
            validate_url_for_ssrf("http://api.internal.local", warn_only=False)


class TestDatabaseURLValidation:
    """Tests for validate_database_url_for_ssrf (tenant-controlled DB URIs)."""

    def test_protection_disabled_allows_all(self):
        """With SSRF off and file access unrestricted (explicit opt-out), sqlite/local URIs are allowed."""
        with mock_ssrf_settings(enabled=False, restrict_files=False):
            validate_database_url_for_ssrf("sqlite:////etc/passwd")
            validate_database_url_for_ssrf("postgresql://127.0.0.1:5432/db")

    def test_sqlite_allowed_when_file_access_unrestricted(self):
        """SQLite keeps working when the operator explicitly disables file restriction."""
        with mock_ssrf_settings(enabled=True, restrict_files=False):
            validate_database_url_for_ssrf("sqlite:///./local.db")
            validate_database_url_for_ssrf("sqlite:///:memory:")

    @pytest.mark.parametrize(
        "uri",
        [
            "sqlite:////etc/passwd",
            "sqlite:////app/data/.cache/langflow/secret_key",
            "duckdb:///data.duckdb",
        ],
    )
    def test_local_file_dialects_blocked_by_default(self, uri):
        """Regression for H1-3982171: local-file dialects are blocked at the default settings.

        ``LANGFLOW_RESTRICT_LOCAL_FILE_ACCESS`` defaults to True, so an authenticated user can
        no longer turn a SQL Database component URI into an arbitrary local file read.
        """
        default_settings = MagicMock()
        default_settings.settings = SecuritySettings()
        with (
            patch("lfx.utils.ssrf_protection.get_settings_service", return_value=default_settings),
            patch("lfx.utils.file_path_security.get_settings_service", return_value=default_settings),
            pytest.raises(SSRFProtectionError, match="local filesystem"),
        ):
            validate_database_url_for_ssrf(uri)

    def test_local_file_dialects_blocked_when_settings_unavailable(self):
        """The restriction read fails closed, so an unreadable settings service still denies.

        ``get_settings_service()`` returns None when service creation fails. The SSRF toggle is
        read from the environment first, so it answers without the settings service and the
        dialect check is still reached -- a fail-open read of ``restrict_local_file_access``
        there would re-open ``sqlite:////etc/passwd`` without any operator opt-out.
        """
        with (
            patch.dict(os.environ, {"LANGFLOW_SSRF_PROTECTION_ENABLED": "true"}),
            patch("lfx.utils.file_path_security.get_settings_service", return_value=None),
            pytest.raises(SSRFProtectionError, match="local filesystem"),
        ):
            validate_database_url_for_ssrf("sqlite:////etc/passwd")

    @pytest.mark.parametrize(
        "uri",
        [
            "sqlite:////etc/passwd",
            "sqlite:///./local.db",
            "sqlite+aiosqlite:////var/lib/secret.db",
            "duckdb:///data.duckdb",
        ],
    )
    def test_local_file_dialects_blocked_when_restricted(self, uri):
        """Local-file dialects are rejected when file access is restricted (multi-tenant)."""
        with (
            mock_ssrf_settings(enabled=True, restrict_files=True),
            pytest.raises(SSRFProtectionError, match="local filesystem"),
        ):
            validate_database_url_for_ssrf(uri)

    @pytest.mark.parametrize(
        "uri",
        [
            "postgresql://127.0.0.1:5432/db",
            "postgresql://localhost/db",
            "mysql://10.0.0.5:3306/db",
            "postgresql+psycopg2://user:pass@192.168.1.10/db",  # pragma: allowlist secret
        ],
    )
    def test_internal_hosts_blocked(self, uri):
        """Network DB URIs pointing at internal/loopback hosts are blocked (SSRF)."""
        with mock_ssrf_settings(enabled=True), pytest.raises(SSRFProtectionError):
            validate_database_url_for_ssrf(uri)

    def test_public_host_allowed(self):
        """A network DB URI to a public host is allowed."""
        with (
            mock_ssrf_settings(enabled=True),
            patch("lfx.utils.ssrf_protection.resolve_hostname") as mock_resolve,
        ):
            mock_resolve.return_value = ["93.184.216.34"]  # public IP
            validate_database_url_for_ssrf("postgresql://db.example.com:5432/app")

    def test_allowlisted_dns_answer_does_not_hide_blocked_answer(self):
        with (
            mock_ssrf_settings(enabled=True, allowed_hosts=["8.8.8.8"]),
            patch("lfx.utils.ssrf_protection.resolve_hostname", return_value=["8.8.8.8", "169.254.169.254"]),
            pytest.raises(SSRFProtectionError),
        ):
            validate_database_url_for_ssrf("postgresql://db.example.com/app")

    @pytest.mark.parametrize("delimiter", ["?", "#"])
    def test_sqlalchemy_username_delimiter_cannot_hide_blocked_host(self, delimiter):
        uri = f"postgresql://8.8.8.8{delimiter}x:pw@169.254.169.254:5432/db"  # pragma: allowlist secret
        with mock_ssrf_settings(enabled=True), pytest.raises(SSRFProtectionError):
            validate_database_url_for_ssrf(uri)

    def test_sqlalchemy_username_delimiter_cannot_hide_target_query(self):
        uri = "postgresql://8.8.8.8?x:pw@8.8.4.4:5432/db?hostaddr=169.254.169.254"
        with mock_ssrf_settings(enabled=True), pytest.raises(SSRFProtectionError, match="connection target"):
            validate_database_url_for_ssrf(uri)

    @pytest.mark.parametrize(
        "query",
        [
            "host=127.0.0.1",
            "h%6fst=127.0.0.1",
            "host=1.1.1.1&host=127.0.0.1",
            "hostaddr=127.0.0.1",
            "port=15432",
            "unix_socket=%2Fvar%2Frun%2Fdatabase.sock",
            "odbc_connect=SERVER%3D127.0.0.1",
            "dsn=127.0.0.1%3A15432%2Fapp",
        ],
    )
    def test_connection_target_query_overrides_blocked(self, query):
        """DBAPI query options cannot replace the network target that passed validation."""
        with (
            mock_ssrf_settings(enabled=True),
            patch("lfx.utils.ssrf_protection.resolve_hostname", return_value=["93.184.216.34"]),
            pytest.raises(SSRFProtectionError, match="connection target"),
        ):
            validate_database_url_for_ssrf(f"postgresql://db.example.com:5432/app?{query}")

    @pytest.mark.parametrize("key", ["conninfo", "CONNINFO", "conn%69nfo"])
    @pytest.mark.parametrize(("enabled", "files"), [(True, False), (False, True), (True, True)])
    def test_nested_connection_options_rejected_by_either_policy(self, key, enabled, files):
        with (
            mock_ssrf_settings(enabled=enabled, restrict_files=files),
            pytest.raises(SSRFProtectionError, match="conninfo"),
        ):
            validate_connector_database_url_for_ssrf(f"postgresql+psycopg://db.example/app?{key}=options")

    @pytest.mark.parametrize("key", ["http_proxy", "https_proxy", "interface", "alt_hosts"])
    def test_clickhouse_target_options_rejected(self, key):
        with mock_ssrf_settings(enabled=True), pytest.raises(SSRFProtectionError, match=key):
            validate_connector_database_url_for_ssrf(f"clickhousedb://db.example/app?{key}=override")

    @pytest.mark.parametrize("key", ["ca_cert", "client_cert", "client_cert_key"])
    def test_clickhouse_file_options_rejected_independently(self, key):
        with mock_ssrf_settings(restrict_files=True), pytest.raises(SSRFProtectionError, match=key):
            validate_connector_database_url_for_ssrf(f"clickhousedb://db.example/app?{key}=file")

    @pytest.mark.parametrize("scheme", ["clickhousedb", "clickhousedb+connect", "clickhouse", "clickhouse+http"])
    def test_driver_redirects_require_network_opt_out(self, scheme):
        uri = f"{scheme}://db.example/app"
        with mock_ssrf_settings(enabled=True), pytest.raises(SSRFProtectionError, match="ClickHouse HTTP"):
            validate_connector_database_url_for_ssrf(uri)
        with mock_ssrf_settings(enabled=True, restrict_files=True, connector_validation=False):
            validate_connector_database_url_for_ssrf(uri)

    def test_nested_connection_options_require_both_opt_outs(self):
        with mock_ssrf_settings(enabled=False, restrict_files=False):
            validate_connector_database_url_for_ssrf("postgresql+psycopg://db.example/app?conninfo=options")

    def test_native_clickhouse_still_checks_host(self):
        with (
            mock_ssrf_settings(enabled=True),
            patch("lfx.utils.ssrf_protection.resolve_hostname", return_value=["93.184.216.34"]) as resolve,
        ):
            validate_connector_database_url_for_ssrf("clickhouse+native://db.example/app")
            resolve.assert_called_once_with("db.example")

    def test_non_target_query_options_allowed(self):
        """Connection options that cannot redirect the target remain supported."""
        with (
            mock_ssrf_settings(enabled=True),
            patch("lfx.utils.ssrf_protection.resolve_hostname", return_value=["93.184.216.34"]),
        ):
            validate_database_url_for_ssrf("postgresql://db.example.com:5432/app?sslmode=require")

    @pytest.mark.parametrize(
        ("dialect", "key"),
        [
            ("postgresql", "sslkey"),
            ("postgresql", "sslcert"),
            ("postgresql", "sslrootcert"),
            ("postgresql", "passfile"),
            ("postgresql", "sslkeylogfile"),
            ("postgresql", "sslcrl"),
            ("postgresql", "sslcrldir"),
            ("postgresql", "servicefile"),
            ("mysql", "local_infile"),
            ("mysql", "read_default_file"),
            ("mysql", "read_default_group"),
            ("mysql", "ssl_ca"),
            ("mysql", "ssl_cert"),
            ("mysql", "ssl_key"),
            ("mysql", "ssl_capath"),
        ],
    )
    def test_database_local_file_query_options_blocked_when_restricted(self, dialect, key):
        with (
            mock_ssrf_settings(enabled=False, restrict_files=True),
            pytest.raises(SSRFProtectionError, match="local filesystem"),
        ):
            validate_database_url_for_ssrf(f"{dialect}://db.example.com/app?{key}=/tmp/client")

    @pytest.mark.parametrize(
        ("scheme", "key", "required_option"),
        [
            ("postgresql+psycopg2", "sslrootcert", ""),
            ("postgresql+psycopg", "sslcert", ""),
            ("postgresql", "sslkey", ""),
            ("mysql+pymysql", "ssl_ca", ""),
            ("mysql+mysqlconnector", "ssl_cert", "allow_local_infile=false"),
            ("mariadb+mariadbconnector", "ssl_key", "local_infile=false"),
        ],
    )
    def test_admin_scoped_database_tls_file_allowed(self, tmp_path, scheme, key, required_option):
        tls_dir = tmp_path / "operator tls"
        tls_dir.mkdir()
        cert = tls_dir / "client cert.pem"
        cert.write_text("test certificate")
        query = urlencode({key: str(cert)})
        if required_option:
            query += f"&{required_option}"
        with mock_ssrf_settings(enabled=False, restrict_files=True, tls_dir=tls_dir):
            validate_database_url_for_ssrf(f"{scheme}://db.example.com/app?{query}")

    @pytest.mark.parametrize("path_kind", ["traversal", "symlink", "relative", "missing", "unc"])
    def test_admin_scoped_database_tls_file_rejects_escaping_or_invalid_path(self, tmp_path, path_kind):
        tls_dir = tmp_path / "operator-tls"
        tls_dir.mkdir()
        outside = tmp_path / "outside.pem"
        outside.write_text("not approved")
        if path_kind == "traversal":
            candidate = tls_dir / ".." / outside.name
        elif path_kind == "symlink":
            candidate = tls_dir / "link.pem"
            try:
                candidate.symlink_to(outside)
            except (NotImplementedError, OSError):
                pytest.skip("symlinks unavailable")
        elif path_kind == "relative":
            candidate = "client.pem"
        elif path_kind == "missing":
            candidate = tls_dir / "missing.pem"
        else:
            candidate = r"\\server\share\client.pem"
        with (
            mock_ssrf_settings(enabled=False, restrict_files=True, tls_dir=tls_dir),
            pytest.raises(SSRFProtectionError, match="local filesystem"),
        ):
            validate_database_url_for_ssrf(
                f"postgresql://db.example.com/app?{urlencode({'sslrootcert': str(candidate)})}"
            )

    @pytest.mark.parametrize("configured_dir", [None, "missing", "relative"])
    def test_admin_scoped_database_tls_file_requires_valid_configured_directory(self, tmp_path, configured_dir):
        cert = tmp_path / "client.pem"
        cert.write_text("test certificate")
        tls_dir = tmp_path / "missing" if configured_dir == "missing" else configured_dir
        with (
            mock_ssrf_settings(enabled=False, restrict_files=True, tls_dir=tls_dir),
            pytest.raises(SSRFProtectionError, match="local filesystem"),
        ):
            validate_database_url_for_ssrf(f"postgresql://db.example.com/app?{urlencode({'sslrootcert': str(cert)})}")

    def test_admin_scoped_database_tls_file_rejects_duplicate_key_aliases(self, tmp_path):
        tls_dir = tmp_path / "operator-tls"
        tls_dir.mkdir()
        cert = tls_dir / "client.pem"
        cert.write_text("test certificate")
        query = f"sslrootcert={cert}&ssl%72ootcert={cert}"
        with (
            mock_ssrf_settings(enabled=False, restrict_files=True, tls_dir=tls_dir),
            pytest.raises(SSRFProtectionError, match="duplicate"),
        ):
            validate_database_url_for_ssrf(f"postgresql://db.example.com/app?{query}")

    @pytest.mark.parametrize("key", ["passfile", "sslkeylogfile", "option_files", "sslcrldir"])
    def test_admin_scoped_database_tls_dir_does_not_allow_other_file_options(self, tmp_path, key):
        tls_dir = tmp_path / "operator-tls"
        tls_dir.mkdir()
        file = tls_dir / "file.pem"
        file.write_text("test certificate")
        with (
            mock_ssrf_settings(enabled=False, restrict_files=True, tls_dir=tls_dir),
            pytest.raises(SSRFProtectionError, match="local filesystem"),
        ):
            validate_database_url_for_ssrf(f"postgresql://db.example.com/app?{urlencode({key: str(file)})}")

    def test_admin_scoped_database_tls_file_does_not_bypass_host_ssrf(self, tmp_path):
        tls_dir = tmp_path / "operator-tls"
        tls_dir.mkdir()
        cert = tls_dir / "ca.pem"
        cert.write_text("test certificate")
        with (
            mock_ssrf_settings(enabled=True, restrict_files=True, tls_dir=tls_dir),
            pytest.raises(SSRFProtectionError),
        ):
            validate_database_url_for_ssrf(f"postgresql://169.254.169.254/app?{urlencode({'sslrootcert': str(cert)})}")

    @pytest.mark.parametrize(
        ("scheme", "disable_option"),
        [
            ("mysql+mysqlconnector", "allow_local_infile=false"),
            ("mariadb+mariadbconnector", "local_infile=false"),
        ],
    )
    def test_mysql_connector_requires_explicit_local_infile_opt_out(self, scheme, disable_option):
        with (
            mock_ssrf_settings(enabled=False, restrict_files=True),
            pytest.raises(SSRFProtectionError, match="explicitly disable"),
        ):
            validate_database_url_for_ssrf(f"{scheme}://db.example.com/app")

        uri = f"{scheme}://db.example.com/app?{disable_option}"
        with mock_ssrf_settings(enabled=False, restrict_files=True):
            validate_database_url_for_ssrf(uri)

        from sqlalchemy.dialects.mysql.mariadbconnector import MySQLDialect_mariadbconnector
        from sqlalchemy.dialects.mysql.mysqlconnector import MySQLDialect_mysqlconnector
        from sqlalchemy.engine import make_url

        dialect = MySQLDialect_mysqlconnector() if "mysqlconnector" in scheme else MySQLDialect_mariadbconnector()
        _args, kwargs = dialect.create_connect_args(make_url(uri))
        assert kwargs[disable_option.partition("=")[0]] is False

    @pytest.mark.parametrize(
        ("scheme", "query"),
        [
            ("mysql+mysqlconnector", "allow_local_infile=true"),
            ("mysql+mysqlconnector", "allow_local_infile=false&allow_local_infile=true"),
            ("mariadb+mariadbconnector", "local_infile=true"),
            ("mariadb+mariadbconnector", "local_infile=false&local_infile=true"),
        ],
    )
    def test_mysql_connector_local_infile_cannot_be_enabled(self, scheme, query):
        with (
            mock_ssrf_settings(enabled=False, restrict_files=True),
            pytest.raises(SSRFProtectionError),
        ):
            validate_database_url_for_ssrf(f"{scheme}://db.example.com/app?{query}")

    @pytest.mark.parametrize(
        ("scheme", "disable_option", "key"),
        [
            ("mysql+mysqlconnector", "allow_local_infile=false", "option_files"),
            ("mysql+mysqlconnector", "allow_local_infile=false", "oci_config_file"),
            ("mysql+mysqlconnector", "allow_local_infile=false", "openid_token_file"),
            ("mysql+mysqlconnector", "allow_local_infile=false", "allow_local_infile_in_path"),
            ("mysql+mysqlconnector", "allow_local_infile=false", "client_flags"),
            ("mariadb+mariadbconnector", "local_infile=false", "default_file"),
            ("mariadb+mariadbconnector", "local_infile=false", "default_group"),
            ("mariadb+mariadbconnector", "local_infile=false", "ssl_crlpath"),
            ("mariadb+mariadbconnector", "local_infile=false", "tls_fp_list"),
            ("mariadb+mariadbconnector", "local_infile=false", "plugin_dir"),
            ("mariadb+mariadbconnector", "local_infile=false", "client_flag"),
        ],
    )
    def test_mysql_connector_file_options_blocked_even_with_local_infile_disabled(self, scheme, disable_option, key):
        with (
            mock_ssrf_settings(enabled=False, restrict_files=True),
            pytest.raises(SSRFProtectionError, match=key),
        ):
            validate_database_url_for_ssrf(f"{scheme}://db.example.com/app?{disable_option}&{key}=/tmp/client")

    def test_mysqlconnector_local_infile_path_cannot_override_disabled_flag(self):
        with (
            mock_ssrf_settings(enabled=False, restrict_files=True),
            pytest.raises(SSRFProtectionError, match="allow_local_infile_in_path"),
        ):
            validate_database_url_for_ssrf(
                "mysql+mysqlconnector://db.example.com/app?allow_local_infile=false&allow_local_infile_in_path=%2F"
            )

    @pytest.mark.parametrize("target_key", ["SERVER", "Address", "Addr", "Network+Address", "Data+Source"])
    def test_odbc_connection_target_query_aliases_blocked(self, target_key):
        """ODBC aliases cannot supersede the server from the validated authority."""
        with (
            mock_ssrf_settings(enabled=True),
            patch("lfx.utils.ssrf_protection.resolve_hostname", return_value=["93.184.216.34"]),
            pytest.raises(SSRFProtectionError, match="connection target"),
        ):
            validate_database_url_for_ssrf(
                f"mssql+pyodbc://db.example.com/app?driver=ODBC+Driver+18&{target_key}=127.0.0.1"
            )

    @pytest.mark.parametrize(
        ("scheme", "query_key"),
        [
            # SQLAlchemy before 2.0.52, which lfx still allows, serializes this as a second Server attribute.
            ("mssql+pyodbc", "trace%3BServer=alternate.example.com"),
            ("mssql+aioodbc", "trace%3Dextra"),
            ("mssql", "trace%0Aextra"),
            ("mysql+pyodbc", "trace%00extra"),
        ],
    )
    def test_odbc_connection_string_delimiters_and_controls_blocked(self, scheme, query_key):
        """Unsafe ODBC key characters are rejected before SQLAlchemy serializes them."""
        with (
            mock_ssrf_settings(enabled=True),
            patch("lfx.utils.ssrf_protection.resolve_hostname", return_value=["93.184.216.34"]),
            pytest.raises(SSRFProtectionError, match="unsupported ODBC query key"),
        ):
            validate_database_url_for_ssrf(f"{scheme}://db.example.com/app?driver=ODBC+Driver+18&{query_key}=enabled")

    def test_unknown_odbc_driver_attribute_blocked(self):
        """Driver-defined attributes are denied unless explicitly classified as safe."""
        with (
            mock_ssrf_settings(enabled=True),
            pytest.raises(SSRFProtectionError, match="unsupported ODBC query key"),
        ):
            validate_database_url_for_ssrf(
                "mssql+pyodbc://db.example.com/app?driver=ODBC+Driver+18&VendorOption=enabled"
            )

    def test_unknown_odbc_driver_attribute_allowed_when_protections_disabled(self):
        """The explicit OSS opt-out preserves vendor-specific ODBC attributes."""
        with mock_ssrf_settings(enabled=False, restrict_files=False):
            validate_database_url_for_ssrf(
                "mssql+pyodbc://db.example.com/app?driver=ODBC+Driver+18&VendorOption=enabled"
            )

    def test_odbc_filedsn_target_override_blocked(self):
        """FILEDSN is serialized as a target source and cannot bypass authority validation."""
        uri = "mssql+pyodbc://db.example.com/app?driver=ODBC+Driver+18&FILEDSN=%2Ftmp%2Fconnection.dsn"
        assert ";FILEDSN=/tmp/connection.dsn" in _sqlalchemy_odbc_connect_string(uri)

        with (
            mock_ssrf_settings(enabled=True, restrict_files=False),
            pytest.raises(SSRFProtectionError, match="connection target"),
        ):
            validate_database_url_for_ssrf(uri)

    def test_odbc_failover_partner_target_override_blocked(self):
        """Failover_Partner cannot supply an alternate server target."""
        uri = "mssql+pyodbc://db.example.com/app?driver=ODBC+Driver+18&Failover_Partner=alternate.example.com"
        assert ";Failover_Partner=alternate.example.com" in _sqlalchemy_odbc_connect_string(uri)

        with (
            mock_ssrf_settings(enabled=True, restrict_files=False),
            pytest.raises(SSRFProtectionError, match="connection target"),
        ):
            validate_database_url_for_ssrf(uri)

    @pytest.mark.parametrize(
        ("query_key", "query_value"),
        [
            ("SAVEFILE", "/tmp/connection.dsn"),
            ("ClientCertificate", "file:/tmp/client.pem"),
            ("ClientKey", "file:/tmp/client.key"),
            ("QueryLogFile", "/tmp/query.log"),
            ("ServerCertificate", "/tmp/server.pem"),
            ("StatsLogFile", "/tmp/stats.log"),
        ],
    )
    def test_odbc_local_file_options_blocked_when_restricted(self, query_key, query_value):
        """ODBC client-file options are blocked even when network SSRF validation is disabled."""
        query = urlencode({"driver": "ODBC Driver 18", query_key: query_value})
        uri = f"mssql+pyodbc://db.example.com/app?{query}"
        assert f";{query_key}={query_value}" in _sqlalchemy_odbc_connect_string(uri)

        with (
            mock_ssrf_settings(enabled=False, restrict_files=True),
            pytest.raises(SSRFProtectionError, match="local filesystem"),
        ):
            validate_database_url_for_ssrf(uri)

    @pytest.mark.parametrize("certificate", ["sha1:0123456789abcdef", "subject:Langflow Client"])
    def test_odbc_certificate_store_selectors_allowed_when_local_files_restricted(self, certificate):
        """Non-file ClientCertificate forms do not access the local filesystem."""
        query = urlencode({"driver": "ODBC Driver 18", "ClientCertificate": certificate})
        with mock_ssrf_settings(enabled=False, restrict_files=True):
            validate_database_url_for_ssrf(f"mssql+pyodbc://db.example.com/app?{query}")

    def test_safe_odbc_query_options_allowed(self):
        """Common ODBC options with safe key names remain supported."""
        with (
            mock_ssrf_settings(enabled=True),
            patch("lfx.utils.ssrf_protection.resolve_hostname", return_value=["93.184.216.34"]),
        ):
            validate_database_url_for_ssrf(
                "mssql+pyodbc://db.example.com/app?driver=ODBC+Driver+18"
                "&TrustServerCertificate=yes&Application+Name=Langflow"
            )

    def test_missing_host_blocked(self):
        """A non-file dialect with no host cannot be validated -> blocked (fail closed)."""
        with mock_ssrf_settings(enabled=True), pytest.raises(SSRFProtectionError, match="network host"):
            validate_database_url_for_ssrf("postgresql:///db")


class TestGitRepositoryURLValidation:
    """Tests for validate_git_repository_url (tenant-controlled git clone URLs)."""

    @pytest.mark.parametrize(
        "url",
        [
            'ext::sh -c "touch /tmp/pwned"',  # remote-helper RCE
            "ext::git-upload-pack",
            "fd::17/foo",
            "::bar",  # default remote helper
        ],
    )
    def test_remote_helper_transports_always_blocked(self, url):
        """ext::/fd:: remote helpers (RCE) are blocked regardless of toggles."""
        with (
            mock_ssrf_settings(enabled=False, restrict_files=False),
            pytest.raises(SSRFProtectionError, match="remote-helper"),
        ):
            validate_git_repository_url(url)

    def test_option_injection_always_blocked(self):
        """A leading '-' is parsed by git as an option => always blocked."""
        with (
            mock_ssrf_settings(enabled=False, restrict_files=False),
            pytest.raises(SSRFProtectionError, match="option injection"),
        ):
            validate_git_repository_url("-upload-pack=evil")

    @pytest.mark.parametrize(
        "url",
        ["file:///etc/passwd", "/etc/passwd", "./local/repo", "~/repo", "../escape"],
    )
    def test_local_paths_blocked_when_ssrf_on(self, url):
        """file:// and bare local paths read arbitrary server files -> blocked with SSRF on."""
        with mock_ssrf_settings(enabled=True), pytest.raises(SSRFProtectionError, match="local-filesystem"):
            validate_git_repository_url(url)

    def test_local_paths_allowed_when_all_off(self):
        """With SSRF off and file access unrestricted, local clones are allowed (single-tenant)."""
        with mock_ssrf_settings(enabled=False, restrict_files=False):
            validate_git_repository_url("/srv/repos/myrepo")
            validate_git_repository_url("file:///srv/repos/myrepo")

    def test_local_paths_blocked_when_file_restricted(self):
        """Local clones are blocked when local-file access is restricted, even with SSRF off."""
        with (
            mock_ssrf_settings(enabled=False, restrict_files=True),
            pytest.raises(SSRFProtectionError, match="local-filesystem"),
        ):
            validate_git_repository_url("/etc/passwd")

    @pytest.mark.parametrize(
        "url",
        [
            "http://169.254.169.254/latest/meta-data/",
            "http://127.0.0.1/x",
            "https://10.0.0.5/repo.git",
            "git@127.0.0.1:user/repo.git",  # scp-like to internal host
        ],
    )
    def test_internal_hosts_blocked(self, url):
        """Network clone URLs pointing at internal/metadata hosts are blocked."""
        with mock_ssrf_settings(enabled=True), pytest.raises(SSRFProtectionError):
            validate_git_repository_url(url)

    def test_disallowed_scheme_blocked(self):
        with mock_ssrf_settings(enabled=True), pytest.raises(SSRFProtectionError, match="scheme"):
            validate_git_repository_url("gopher://x/y")

    @pytest.mark.parametrize(
        "url",
        [
            "https://github.com/user/repo.git",
            "https://git@github.com/user/my%20repo.git",
            "ssh://git@github.com:22/user/repo.git",
        ],
    )
    def test_public_url_with_scheme_allowed(self, url):
        with (
            mock_ssrf_settings(enabled=True),
            patch("lfx.utils.ssrf_protection.resolve_hostname") as mock_resolve,
        ):
            mock_resolve.return_value = ["140.82.112.3"]  # public IP
            validate_git_repository_url(url)
        mock_resolve.assert_called_once_with("github.com")

    @pytest.mark.parametrize(
        "url",
        [
            "https://us%65r@github.com/user/repo.git",
            "https://g%69thub.com/user/repo.git",
        ],
    )
    def test_percent_encoded_authority_rejected_before_dns(self, url):
        with (
            mock_ssrf_settings(enabled=True),
            patch("lfx.utils.ssrf_protection.resolve_hostname") as mock_resolve,
            pytest.raises(SSRFProtectionError, match="Percent-encoding"),
        ):
            validate_git_repository_url(url)
        mock_resolve.assert_not_called()

    def test_public_scp_like_allowed(self):
        with (
            mock_ssrf_settings(enabled=True),
            patch("lfx.utils.ssrf_protection.resolve_hostname") as mock_resolve,
        ):
            mock_resolve.return_value = ["140.82.112.3"]
            validate_git_repository_url("git@github.com:user/repo.git")

    def test_empty_url_rejected(self):
        with mock_ssrf_settings(enabled=True), pytest.raises(ValueError, match="non-empty"):
            validate_git_repository_url("   ")

    def test_allowlist_bypass(self):
        """An allowlisted internal host is permitted (operator opt-in)."""
        with (
            mock_ssrf_settings(enabled=True, allowed_hosts=["database"]),
            patch("lfx.utils.ssrf_protection.resolve_hostname") as mock_resolve,
        ):
            mock_resolve.return_value = ["172.18.0.2"]
            validate_git_repository_url("https://database/user/repo.git")


class TestConnectorURLValidation:
    """Tests for validate_connector_url_for_ssrf."""

    def test_noop_when_connector_validation_explicitly_disabled(self):
        """With the connector flag off, even a metadata URL is a no-op."""
        with (
            patch.dict(os.environ, {"LANGFLOW_CONNECTOR_SSRF_VALIDATION_ENABLED": "false"}),
            mock_ssrf_settings(enabled=True),
        ):
            validate_connector_url_for_ssrf("http://169.254.169.254/latest/meta-data/")

    def test_blocks_metadata_by_default(self):
        """With global SSRF on, a metadata URL is blocked by default."""
        with (
            patch.dict(os.environ, {}, clear=True),
            mock_ssrf_settings(enabled=True),
            pytest.raises(SSRFProtectionError),
        ):
            validate_connector_url_for_ssrf("http://169.254.169.254/")

    def test_blocks_metadata_when_env_enabled(self):
        """An explicit true env var also blocks metadata URLs."""
        with (
            patch.dict(os.environ, {"LANGFLOW_CONNECTOR_SSRF_VALIDATION_ENABLED": "true"}),
            mock_ssrf_settings(enabled=True),
            pytest.raises(SSRFProtectionError),
        ):
            validate_connector_url_for_ssrf("http://169.254.169.254/")

    @pytest.mark.parametrize(
        "url",
        ["host:19530", "localhost:19530", "10.0.0.5:5432", "my-milvus", "grpc://h:443"],
    )
    def test_scheme_less_host_gives_clear_error(self, url):
        """A bare host[:port] / non-http scheme yields a connector-specific message.

        Without this, urlparse maps these to a missing/garbage scheme and the shared validator
        would surface a confusing "Invalid URL scheme ''" instead.
        """
        with (
            patch.dict(os.environ, {"LANGFLOW_CONNECTOR_SSRF_VALIDATION_ENABLED": "true"}),
            mock_ssrf_settings(enabled=True),
            pytest.raises(SSRFProtectionError, match=r"http\(s\) URL with a host"),
        ):
            validate_connector_url_for_ssrf(url)

    def test_scheme_less_noop_when_global_ssrf_off(self):
        """When global SSRF protection is off, the wrapper stays a no-op even for a bare host."""
        with (
            patch.dict(os.environ, {"LANGFLOW_CONNECTOR_SSRF_VALIDATION_ENABLED": "true"}),
            mock_ssrf_settings(enabled=False),
        ):
            validate_connector_url_for_ssrf("host:19530")


class TestConnectorHostnameValidation:
    @pytest.mark.parametrize("host", ["169.254.169.254", "10.0.0.5", "::ffff:169.254.169.254", "[fe80::1]"])
    def test_blocks_internal_host(self, host):
        with mock_ssrf_settings(enabled=True), pytest.raises(SSRFProtectionError):
            validate_connector_hostname_for_ssrf(host)

    @pytest.mark.parametrize("host", ["8.8.8.8@169.254.169.254", "8.8.8.8,169.254.169.254", ""])
    def test_rejects_ambiguous_or_missing_host(self, host):
        with mock_ssrf_settings(enabled=True), pytest.raises(SSRFProtectionError):
            validate_connector_hostname_for_ssrf(host)

    def test_allows_public_ipv4_and_ipv6(self):
        with mock_ssrf_settings(enabled=True):
            validate_connector_hostname_for_ssrf("8.8.8.8")
            validate_connector_hostname_for_ssrf("2606:4700:4700::1111")
            validate_connector_hostname_for_ssrf("[2606:4700:4700::1111]")

    def test_respects_operator_allowlist_and_disabled_setting(self):
        with mock_ssrf_settings(enabled=True, allowed_hosts=["10.0.0.0/8"]):
            validate_connector_hostname_for_ssrf("10.0.0.5")
        with mock_ssrf_settings(enabled=True, connector_validation=False):
            validate_connector_hostname_for_ssrf("169.254.169.254")
