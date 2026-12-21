# MCP Server Reference

`digital-oracle mcp` serves the oracle to any [Model Context Protocol](https://modelcontextprotocol.io)
client. It is written against the Python standard library: no MCP SDK, no web
framework, no new dependency.

- **Transports:** stdio (default), or Streamable HTTP with `--transport http`.
- **Protocol revisions:** `2024-11-05`, `2025-03-26`, `2025-06-18`. The server
  answers `initialize` with the client's revision when it supports it, and with
  its newest otherwise.
- **Capabilities:** `tools` only. There are no resources, prompts or
  server-initiated messages, so the HTTP transport needs no session and no
  stream.

Connecting a client is covered in the [README](../README.md#install).

## Tools

Every tool returns one text block holding compact JSON. The first key is
`summary_line`: one line an agent can read to decide whether it needs the rest.
A failed call comes back with `isError: true` and a JSON body of `error` and,
when there is one, `hint`: what to call instead.

### `oracle_list_topics`

No arguments. The nine preset topics, each with its id, what it covers and the
signals it gathers.

### `oracle_snapshot`

| Argument | Type | Notes |
|---|---|---|
| `topic` | string, required | A topic id (`recession`, `fed_rates`, `gold`, `btc_crypto`, `ai_bubble`, `china_macro`, `us_equities`, `geopolitics`, `energy_shipping`) or an alias such as `btc`, `ai-bubble`, `china` |
| `detail` | string, optional | `lines` (default): one summary line per card, the smallest answer. `full`: each card as an object with its numbers |

Gathers the topic's signals live and in parallel and returns:

- `cards`: one line per signal card, with value, data date, 7-day and 30-day change where the source has history, and source.
- `derived`: cross-market cards computed from the cards above.
- `divergences`: pairs that are moving against their usual relationship (gold up while real yields rise, for example), each with what that usually means. A hint is a question to investigate; the server does not call it a mispricing.
- `unavailable`: signals that could not be fetched, each with the error. They are never filled in.
- `notes`: caveats the sources attached (a venue that was geo-blocked, a partial aggregate), when there are any.

### `oracle_list_providers`

| Argument | Type | Notes |
|---|---|---|
| `provider` | string, optional | A provider id (`fred`, `kalshi`, `gpu_cloud`, …) or class name. Omit it for the list of all 34 |

Without an argument: every provider with what it reads, its signal factories and
whether it is callable here. With one: its methods and signal factories, each
with its parameters, types and defaults.

### `oracle_signal`

| Argument | Type | Notes |
|---|---|---|
| `provider` | string, required | A provider id from `oracle_list_providers` |
| `action` | string, optional | A method (`list_markets`) or signal factory (`fred_signal`). Omit it for the provider's default signal |
| `params` | object, optional | Arguments of that method or factory, as flat JSON |
| `max_items` | integer, optional | Longest list returned, 1–500 (default 30). Dated lists keep the newest entries |

A signal factory returns a signal card. A provider method returns its data with
raw payloads dropped, long lists trimmed (and the trimming reported), and
numbers rounded to seven significant digits. Query dataclasses are filled from
`params` directly: `{"series_ticker": "KXFED", "limit": 5}` is enough for
`kalshi.list_markets`.

Over HTTP, `web.fetch_page` is refused unless the server was started with
`--allow-web-fetch`, and then only for public `http(s)` addresses, because it
fetches a URL the caller chooses. That check covers the address asked for, not
the redirects it may lead to, so leave the flag off on a public endpoint.

Arguments that size a loop or a fan-out have ceilings, so one call cannot be
turned into thousands of upstream requests: at most 50 items in a list, 20
pages, 500 for a `limit`, 45 lookback days, and so on. A call over a ceiling is
refused with the ceiling in the message, before anything is fetched.

### `oracle_search_predictions`

| Argument | Type | Notes |
|---|---|---|
| `query` | string, required | Plain words: `US recession`, `Fed cut March` |
| `limit` | integer, optional | Matches per venue, 1–20 (default 5) |

Polymarket and Kalshi (real money) and Manifold (play money) are searched in
parallel. Each match carries its probability, volume, closing date, link and a
`thin` flag. `summary_line` sets the best match from each venue side by side and
gives the gap in points between those still undecided, with a reminder that
the best matches may be different questions: compare titles, deadlines and
resolution rules before reading the gap. A best match priced within three
points of 0 or 100% is marked `[near-settled]` and left out of the gap: a
"recession this year" contract in December differs from next year's by its
deadline, not by an opinion. A venue that fails is listed under `errors`; the others are still
returned. Kalshi has no documented keyword search, so this tool uses the search
endpoint behind kalshi.com, which is keyless but unofficial.

### `oracle_history`

Listed only when the server was started with `--history-db` and the file
exists.

| Argument | Type | Notes |
|---|---|---|
| `action` | string | `status` (default), `metrics`, `series` or `books` |
| `metric_id` | string | `series`: the metric to read. `metrics`: an optional substring filter on the id and, where the store has them, the label, category and source |
| `market_id` | string | `books`: the market to read. Omit it to list the markets on record |
| `days` | number | How far back to read (default 30) |
| `limit` | integer | Most points or rows to return (default 200). A longer series is thinned evenly, and the result says so |

- `status`: the tables present, row counts and the time span covered.
- `metrics`: the metric ids on record, with point counts and first and last times.
- `series`: `[time, value]` points for one metric, with first, last, low, high and change.
- `books`: recorded prediction-market order-book snapshots.

The store is a SQLite file with the tables `runs`, `series_points` and
`prediction_books`. It is opened read-only, and columns are located by name, so
a store that adds columns keeps working. A window holding more than 2,000 rows
is read from its newest end, and the answer says so. A query that runs longer
than 15 seconds is stopped.

## Command line

```bash
digital-oracle mcp
digital-oracle mcp --transport http --host 127.0.0.1 --port 8010
```

| Flag | Default | What it does |
|---|---|---|
| `--transport` | `stdio` | `stdio` for a local agent, `http` for Streamable HTTP |
| `--host` | `127.0.0.1` | HTTP: address to bind |
| `--port` | `8010` | HTTP: port to bind |
| `--history-db PATH` | off | SQLite price-history store, opened read-only. Enables `oracle_history` while the file exists |
| `--rate-limit-per-hour N` | `0` (unlimited) | HTTP: tool calls per client address per hour |
| `--usage-log PATH` | off | Append one JSON line per tool call |
| `--allow-origin ORIGIN` | loopback only | HTTP: browser origin allowed to call the server. Repeatable; `'*'` for any |
| `--client-ip-header NAME` | off | HTTP: the header your reverse proxy sets to the client address |
| `--cache-ttl SECONDS` | `60` | Answer an identical live call from memory for this long. `0` disables |
| `--tool-timeout SECONDS` | `60` | Wall-clock cap for one tool call |
| `--max-concurrent N` | `16` | HTTP: tool calls running at once before new ones get HTTP 503 |
| `--allow-web-fetch` | off over HTTP | HTTP: allow `web.fetch_page` on caller-supplied URLs. Always on over stdio |
| `--verbose`, `-v` | off | HTTP: log each request to stderr |

Over stdio the server writes only protocol messages to stdout; anything else
goes to stderr.

## HTTP endpoints

| Request | Answer |
|---|---|
| `POST /mcp` with a JSON-RPC request or batch | `200`, `Content-Type: application/json` |
| `POST /mcp` with only notifications or responses | `202`, no body |
| `GET /health` | `200`, JSON: status, version, protocol revisions, tool names, whether history is available, the rate limit |
| `GET /mcp`, `DELETE /mcp` | `405`: the server offers no stream and keeps no session |
| `OPTIONS` | `204` with CORS headers |

Errors a client can meet:

| Status | When |
|---|---|
| `400` | The body is not strict JSON, a batch holds more than 20 messages, or `MCP-Protocol-Version` names a revision the server does not support |
| `403` | The request carries an `Origin` the server does not allow |
| `413` | The body is over 1 MiB |
| `429` | The client address is over its hourly budget. `Retry-After` says how many seconds to wait, and the body is a JSON-RPC error |
| `503` | `--max-concurrent` tool calls are already running. Retry shortly |

**Rate limit.** `--rate-limit-per-hour` counts `tools/call` requests per client
address over a sliding hour. `initialize`, `ping` and `tools/list` are not
charged, so a client can always connect and see the tools; they fall under a
separate, much wider ceiling (twenty times the limit, at least 600 messages an
hour) that only a loop would reach. Every message of a batch is counted. An
IPv6 client is counted by its /64, since one subscriber usually holds a whole
/64. Answers carry `X-RateLimit-Limit` and `X-RateLimit-Remaining`.

**Other limits.** The `arguments` of one tool call may be at most 8,000
characters of JSON. A call that passes `--tool-timeout` is answered as
unavailable; if its work is still running in the background it keeps counting
against `--max-concurrent` until it ends.

**Origins.** A browser page can reach a server on your machine, so the server
checks the `Origin` header, as the MCP specification requires. By default only
pages served from loopback are accepted. Desktop clients and command-line tools
send no `Origin` and are never affected. A public endpoint meant for browser
clients passes `--allow-origin '*'`.

**Usage log.** With `--usage-log`, each tool call appends one line:

```json
{"ts": "2026-12-16T08:30:12Z", "tool": "oracle_signal", "args_summary": "provider=fred action=fred_signal params=series_id", "ok": true, "duration_ms": 412, "ip_hash": "3f9a1c0e5b7d2a44"}
```

Those six fields are all that is written. The client address is never stored:
`ip_hash` is a salted hash, and the salt is random per process unless
`ORACLE_MCP_LOG_SALT` is set, so by default hashes cannot be linked across
restarts. `args_summary` keeps the identifiers a call names (topic, provider,
action, metric or market id) and the names of `params` keys, not their values;
free text such as a search query is masked for e-mail addresses, key-shaped
strings and long numbers, and cut at 80 characters.

## Deploying behind a reverse proxy

The HTTP transport is stateless, so one process behind any proxy is enough.
Bind it to loopback and let the proxy terminate TLS:

```bash
digital-oracle mcp --transport http --host 127.0.0.1 --port 8010 --allow-origin '*' --client-ip-header X-Real-IP --rate-limit-per-hour 60 --usage-log /var/log/oracle-mcp-usage.jsonl --history-db /var/lib/oracle-history/prices.sqlite
```

```nginx
location = /mcp {
    proxy_pass http://127.0.0.1:8010;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_read_timeout 90s;
}

location = /health {
    proxy_pass http://127.0.0.1:8010;
}
```

Set `--client-ip-header` only behind a proxy you control, and have the proxy
overwrite that header as above: the server trusts it for rate limiting.
Without the flag, every request arriving through the proxy counts as one
client.

A systemd unit, for a checkout installed with `pip install .`:

```ini
[Unit]
Description=digital-oracle MCP server
After=network-online.target

[Service]
ExecStart=/usr/local/bin/digital-oracle mcp --transport http --host 127.0.0.1 --port 8010 --allow-origin * --client-ip-header X-Real-IP --rate-limit-per-hour 60 --usage-log /var/log/oracle-mcp-usage.jsonl --history-db /var/lib/oracle-history/prices.sqlite
Restart=always
# Snapshots run many short threads; without this glibc keeps the memory each one touched.
Environment=MALLOC_ARENA_MAX=2
# Leave MemoryHigh unset: past it the kernel throttles the process to a crawl instead of
# letting it hit MemoryMax, die and restart in seconds.
MemoryMax=1G

[Install]
WantedBy=multi-user.target
```

systemd does not expand the `*`. Run the unit as a user that can append to the
usage log and read the history database; the server never writes to the
database.

## Trying it by hand

```bash
curl -s http://127.0.0.1:8010/health
curl -s http://127.0.0.1:8010/mcp -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"curl","version":"0"}}}'
curl -s http://127.0.0.1:8010/mcp -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","id":2,"method":"tools/list"}'
curl -s http://127.0.0.1:8010/mcp -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"oracle_signal","arguments":{"provider":"fred","action":"fred_signal","params":{"series_id":"T10Y2Y"}}}}'
```
