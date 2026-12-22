r"""This file contains a fix for the implementation of the `uncurl` library, which is available at https://github.com/spulec/uncurl.git.

The `uncurl` library provides a way to parse and convert cURL commands into Python requests.
However, there are some issues with the original implementation that this file aims to fix.

The `parse_context` function in this file takes a cURL command as input and returns a `ParsedContext` object,
which contains the parsed information from the cURL command, such as the HTTP method, URL, headers, cookies, etc.

The `normalize_newlines` function is a helper function that replaces the line continuation character ("\")
followed by a newline with a space.


"""

import re
import shlex
from collections import OrderedDict
from http.cookies import SimpleCookie
from typing import Any, NamedTuple


class ParsedArgs(NamedTuple):
    command: str | None
    url: str | None
    data: str | None
    data_binary: str | None
    method: str | None
    headers: list[str]
    compressed: bool
    insecure: bool
    user: tuple[str, str]
    include: bool
    silent: bool
    proxy: str | None
    proxy_user: str | None
    cookies: dict[str, str]
    data_in_query: bool


class ParsedContext(NamedTuple):
    method: str
    url: str
    data: str | None
    headers: dict[str, str]
    cookies: dict[str, str]
    verify: bool
    auth: tuple[str, str] | None
    proxy: dict[str, str] | None


def normalize_newlines(multiline_text):
    return multiline_text.replace(" \\\n", " ")


def parse_curl_command(curl_command):
    tokens = shlex.split(normalize_newlines(curl_command))
    tokens = [token for token in tokens if token and token != " "]
    if tokens and "curl" not in tokens[0]:
        msg = "Invalid curl command"
        raise ValueError(msg)
    args_template: dict[str, Any] = {
        "command": None,
        "url": None,
        "data": None,
        "data_binary": None,
        "method": None,
        "headers": [],
        "compressed": False,
        "insecure": False,
        "user": (),
        "include": False,
        "silent": False,
        "proxy": None,
        "proxy_user": None,
        "cookies": {},
        "data_in_query": False,
    }
    args = args_template.copy()
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token in {"-X", "--request"}:
            i += 1
            args["method"] = tokens[i].lower()
        elif token.startswith("-X"):
            args["method"] = token.removeprefix("-X").lower()
        elif token in {"-G", "--get"}:
            args["data_in_query"] = True
        elif token in {"-d", "--data"}:
            i += 1
            args["data"] = tokens[i]
        elif token in {"-b", "--cookie"}:
            i += 1
            # SimpleCookie rejects names that browsers accept, such as "AMCVS_1@AdobeOrg".
            # Without a "=", curl takes the value as the name of a cookie file.
            for pair in tokens[i].split(";"):
                name, separator, value = pair.strip().partition("=")
                if separator:
                    args["cookies"][name] = value
        elif token in {"--data-binary", "--data-raw"}:
            i += 1
            args["data_binary"] = tokens[i]
        elif token in {"-H", "--header"}:
            i += 1
            args["headers"].append(tokens[i])
        elif token == "--compressed":
            args["compressed"] = True
        elif token in {"-k", "--insecure"}:
            args["insecure"] = True
        elif token in {"-u", "--user"}:
            i += 1
            args["user"] = tuple(tokens[i].split(":"))
        elif token in {"-I", "--include"}:
            args["include"] = True
        elif token in {"-s", "--silent"}:
            args["silent"] = True
        elif token in {"-x", "--proxy"}:
            i += 1
            args["proxy"] = tokens[i]
        elif token in {"-U", "--proxy-user"}:
            i += 1
            args["proxy_user"] = tokens[i]
        elif not token.startswith("-"):
            if args["command"] is None:
                args["command"] = token
            else:
                args["url"] = token
        i += 1

    return ParsedArgs(**args)


def parse_context(curl_command):
    method = "get"
    if not curl_command or not curl_command.strip():
        return ParsedContext(
            method=method, url="", data=None, headers={}, cookies={}, verify=True, auth=None, proxy=None
        )

    # Strip whitespace to handle formatting issues
    curl_command = curl_command.strip()
    parsed_args: ParsedArgs = parse_curl_command(curl_command)

    # Safeguard against missing parsed_args attributes
    post_data = getattr(parsed_args, "data", None) or getattr(parsed_args, "data_binary", None)
    url = getattr(parsed_args, "url", "")  # Default to empty string if URL is missing
    if post_data and url and parsed_args.data_in_query:
        # -G sends the data as the query string instead of the body
        url, hash_mark, fragment = url.partition("#")
        url += ("&" if "?" in url else "?") + post_data + hash_mark + fragment
        post_data = None
    elif post_data:
        method = "post"

    # An explicit method wins over the POST that a body implies
    if parsed_args.method:
        method = parsed_args.method.lower()

    cookie_dict = OrderedDict(parsed_args.cookies)
    quoted_headers = OrderedDict()

    # Process headers safely
    for curl_header in getattr(parsed_args, "headers", []):
        if curl_header.startswith(":"):
            occurrence = [m.start() for m in re.finditer(r":", curl_header)]
            header_key, header_value = curl_header[: occurrence[1]], curl_header[occurrence[1] + 1 :]
        else:
            header_key, header_value = curl_header.split(":", 1)

        if header_key.lower().strip("$") == "cookie":
            cookie = SimpleCookie(bytes(header_value, "ascii").decode("unicode-escape"))
            for key in cookie:
                cookie_dict[key] = cookie[key].value
        else:
            quoted_headers[header_key] = header_value.strip()

    # Add auth
    user = getattr(parsed_args, "user", None)
    if user:
        user = tuple(user.split(":"))

    # Add proxy and its authentication if available
    proxies = getattr(parsed_args, "proxy", None)
    if proxies and getattr(parsed_args, "proxy_user", None):
        proxies = {
            "http": f"http://{parsed_args.proxy_user}@{parsed_args.proxy}/",
            "https": f"http://{parsed_args.proxy_user}@{parsed_args.proxy}/",
        }
    elif proxies:
        proxies = {
            "http": f"http://{parsed_args.proxy}/",
            "https": f"http://{parsed_args.proxy}/",
        }

    return ParsedContext(
        method=method,
        url=url,
        data=post_data,
        headers=quoted_headers,
        cookies=cookie_dict,
        verify=getattr(parsed_args, "insecure", True),  # Default to True if missing
        auth=user,
        proxy=proxies,
    )
