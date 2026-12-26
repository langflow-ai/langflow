import pytest
from lfx.base.curl.parse import parse_context

URL = "https://example.com/items"


@pytest.mark.parametrize(
    ("command", "method"),
    [
        (f"curl {URL}", "get"),
        (f"curl -X PUT {URL}", "put"),
        (f"curl -XDELETE {URL}", "delete"),
        (f"curl --location --request POST '{URL}'", "post"),
        (f"curl {URL} --request DELETE", "delete"),
        (f"curl {URL} --request PATCH -d '{{}}'", "patch"),
        # curl switches to POST when a body is given without an explicit method.
        (f"curl {URL} -d '{{}}'", "post"),
        (f"curl --location '{URL}' --data '{{}}'", "post"),
        (f"curl '{URL}' --data-raw '{{}}'", "post"),
        (f"curl -X GET {URL} -d '{{}}'", "get"),
        # A cookie is not a body.
        (f"curl '{URL}' -b 'session=1'", "get"),
    ],
)
def test_parse_context_uses_the_method_curl_would_send(command, method):
    parsed = parse_context(command)

    assert parsed.method == method
    assert parsed.url == URL


@pytest.mark.parametrize(
    ("command", "method", "url"),
    [
        (f"curl -G {URL} -d 'q=1'", "get", f"{URL}?q=1"),
        (f"curl {URL} --get -d 'q=1'", "get", f"{URL}?q=1"),
        (f"curl -G '{URL}?page=2#top' --data-raw 'q=1'", "get", f"{URL}?page=2&q=1#top"),
        (f"curl -G '{URL}?page=2' -d 'tag=fern' -d 'zone=west'", "get", f"{URL}?page=2&tag=fern&zone=west"),
        (f"curl -G {URL}", "get", URL),
        # An explicit method is kept, but the data still goes in the query string.
        (f"curl -X DELETE -G {URL} -d 'q=1'", "delete", f"{URL}?q=1"),
    ],
)
def test_parse_context_sends_data_as_the_query_with_get_option(command, method, url):
    parsed = parse_context(command)

    assert parsed.method == method
    assert parsed.url == url
    assert parsed.data is None


@pytest.mark.parametrize(
    ("options", "data"),
    [
        ("-d 'a=1' -d 'b=2'", "a=1&b=2"),
        ("--data-raw 'b=2' -d 'a=1'", "b=2&a=1"),
        ("-d 'a=1' --data-raw 'b=2' --data-binary 'c=3' --data 'd=4'", "a=1&b=2&c=3&d=4"),
    ],
)
def test_parse_context_joins_repeated_data_options(options, data):
    parsed = parse_context(f"curl {URL} {options}")

    assert parsed.method == "post"
    assert parsed.data == data


def test_parse_context_does_not_use_cookies_as_the_body():
    parsed = parse_context(f"curl '{URL}' -b 'session=1; theme=dark'")

    assert parsed.data is None
    assert parsed.cookies == {"session": "1", "theme": "dark"}


def test_parse_context_accepts_cookie_names_that_browsers_send():
    parsed = parse_context(f"curl '{URL}' -b 'AMCVS_1234@AdobeOrg=1; token=a=b'")

    assert parsed.method == "get"
    assert parsed.url == URL
    assert parsed.cookies == {"AMCVS_1234@AdobeOrg": "1", "token": "a=b"}
