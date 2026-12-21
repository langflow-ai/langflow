"""Transport settings scoped to an individual Git clone."""

import os
from urllib.parse import urlsplit

from git import Git
from lfx.utils.ssrf_protection import is_ssrf_protection_enabled, validate_and_resolve_url


def git_clone_environment(url: str) -> dict[str, str]:
    parsed = urlsplit(url)
    scheme = parsed.scheme.removeprefix("git+")
    if scheme not in {"http", "https"}:
        return {}

    # Git 2.31 introduced command settings through GIT_CONFIG_COUNT.
    git_version = Git().version_info[:2]
    if git_version < (2, 31):
        msg = "HTTP repository clones require Git 2.31 or later."
        raise ValueError(msg)

    settings = {"http.followRedirects": "false"}
    _, validated_ips = validate_and_resolve_url(parsed._replace(scheme=scheme).geturl())
    if is_ssrf_protection_enabled():
        # A proxy would resolve the hostname independently of the approved DNS answers.
        settings["http.proxy"] = ""
    hostname = parsed.hostname
    if validated_ips and validated_ips != [hostname]:
        if git_version < (2, 37):
            msg = "Pinning the address of an HTTP repository requires Git 2.37 or later."
            raise ValueError(msg)
        if not hostname or not hostname.isascii():
            msg = "Use the ASCII form of the Git repository hostname for DNS pinning."
            raise ValueError(msg)
        if parsed.port == 0:
            msg = "Git repository port must be between 1 and 65535."
            raise ValueError(msg)
        port = parsed.port or (443 if scheme == "https" else 80)
        addresses = ",".join(f"[{ip}]" if ":" in ip else ip for ip in validated_ips)
        settings["http.curloptResolve"] = f"{hostname}:{port}:{addresses}"

    # Append to inherited command settings without changing the worker environment.
    start = int(os.environ.get("GIT_CONFIG_COUNT", "0"))
    env = {"GIT_CONFIG_COUNT": str(start + len(settings))}
    for index, (name, value) in enumerate(settings.items(), start=start):
        env[f"GIT_CONFIG_KEY_{index}"] = name
        env[f"GIT_CONFIG_VALUE_{index}"] = value
    return env
