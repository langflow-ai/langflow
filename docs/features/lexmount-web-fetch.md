# Lexmount Web Fetch

Install the optional `lfx-lexmount` extension or the `langflow[bundles]` extra.
For a source checkout, run `uv sync --extra bundles` from the repository root.

Add **Lexmount Web Fetch** to the canvas. Set the project ID and a secret API
key from the same Lexmount project. The project must have Web Fetch enabled.
Enter a public URL or connect a message to **URL**. Lexmount receives the URL,
including its query string, so avoid links with private data or access tokens.

The component makes one [Extract API](https://docs.browser.lexmount.com/api/webfetch/read)
request per execution. Each successful extraction uses project quota. The
default rendering engine is automatic. For JavaScript pages, try `chrome`
under **Rendering Engine**. For JavaScript-heavy pages that still fail with
`auto` or `chrome`, try `chrome_cdp`. No browser installation is required on
the Langflow host.

Connect **Page** to **Split Text**. Keep the default text key (`text`) and
leave **Clean Output** off to retain metadata on each chunk. The `url` field
holds the requested address and `source` holds the final address after
redirects, falling back to the requested address. The result also includes
the title, author, publication time, links, and images when available.

If extraction returns no readable text or the target returns an HTTP error,
the component fails before sending content to downstream components.
