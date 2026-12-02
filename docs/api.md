# API reference

This page lists every call the gateway forwards, the rules each one must pass, and every error the
gateway answers with. Use it when a client call is refused: find the `code` in the
[error table](#errors), then the rule behind it. The gateway keeps Atlassian's path layout, so a
client points its Jira API URL at the gateway and changes nothing else.

New to a term such as grant, cloud id, JQL or pre-flight? See [Terms](../README.md#terms).

- [Endpoint allowlist](#endpoint-allowlist)
- [Rules on every call](#rules-on-every-call)
- [Issue property keys](#issue-property-keys)
- [JQL grammar](#jql-grammar)
- [Pre-flight](#pre-flight)
- [Response filtering](#response-filtering)
- [Errors](#errors)

## Endpoint allowlist

Paths are relative to `/ex/jira/{cloudId}/rest/api/3`. Everything else gets `403`.

- **Level** is the level the project the call touches must be granted at. Write routes need
  `write` on the issue's resolved project, or, for a create, on the project named in the body.
  Read routes accept either level.
- **Pre-flight** means the gateway first asks Jira which issue the key names
  ([below](#pre-flight)).
- Read routes use the read OAuth client and write routes the write one, pre-flights included,
  whatever the project's level.
- A write call is refused at once, with no upstream call, when the grant has `write` on no project,
  or when an issue key's prefix names a project granted `read` only. The level is still checked on
  the resolved project after the pre-flight.

| Call | Level | Checks | Query parameters accepted |
|---|---|---|---|
| `GET /myself` | read | none | none |
| `GET /status/{id or name}` | read | none (a global read; names are accepted as well as ids) | none |
| `GET /project/{key}/role`, `GET /project/{key}/role/{id}` | read | key in grant | none |
| `GET /user/groups` | read | none | `accountId`, exactly once, required |
| `GET /issue/{key}` | read | key prefix in grant, pre-flight; response filtered, and its `key` must equal the requested key | none |
| `GET /issue/{key}/comment` | read | key prefix in grant, pre-flight | `orderBy=created`, `maxResults`, `startAt`, `expand=properties` |
| `GET /issue/{key}/changelog` | read | key prefix in grant, pre-flight; response filtered to labels and status items | `maxResults`, `startAt` |
| `GET /issue/{key}/transitions` | read | key prefix in grant, pre-flight | `expand=transitions.fields` |
| `GET /issue/{key}/properties/{k}` | read | key prefix in grant, pre-flight; `{k}` is one of the caller's [two poller keys](#issue-property-keys) | none |
| `POST /search/jql` | read | [JQL grammar](#jql-grammar); body keys `jql`, `maxResults`, `fields`, `nextPageToken` only; response filtered | none |
| `POST /issue/{key}/comment` | write | pre-flight; body keys `body`, `properties` only | none |
| `PUT /issue/{key}/comment/{id}` | write | pre-flight, numeric id, the comment belongs to the issue; body keys `body` and/or `properties` only | none |
| `DELETE /issue/{key}/comment/{id}` | write | pre-flight, numeric id, the comment belongs to the issue | none |
| `POST /issue/{key}/transitions` | write | pre-flight; body `transition` (`{"id":"<digits>"}`), optional `fields` holding only `resolution` (`{"name"}` or `{"id"}`), optional `update` holding only `comment` | none |
| `PUT /issue/{key}/properties/{k}` | write | pre-flight; `{k}` is a poller key; body any strict-JSON value up to 32 KiB | none |
| `DELETE /issue/{key}/properties/{k}` | write | pre-flight; `{k}` is the poller's `.lock` key | none |
| `PUT /issue/{key}` | write | pre-flight; body exactly `{"update":{"labels":[{"add":"x"} or {"remove":"x"}, ...]}}` | none |
| `POST /issue` | write | `fields.project.key` granted at write level; `fields.parent.key`, if present, granted and pre-flighted, with write level on its resolved project (a subtask edits the parent); `fields` keys `project`, `issuetype`, `summary`, `parent`, `description` only | none |
| `POST /issueLink` | write | both issue keys in grant and pre-flighted, write level on both resolved projects; body exactly `type`, `inwardIssue`, `outwardIssue` | none |
| `/comment/...`, any method | none: always refused | `403 endpoint_not_allowed`, see below | none |

Every path that starts with `/comment/` is refused, whatever follows and whatever the method.
Such a path names a comment but no issue, so the gateway cannot pre-flight it and cannot tie it to
a granted project. Comment calls go through `/issue/{key}/comment/...` instead.

### Request body rules

| Call | Body rule |
|---|---|
| `POST /search/jql` | `jql` a string of at most 4096 bytes of valid UTF-8 (longer gets `jql_grammar`); `maxResults` an integer from 0 to 100; `fields` at most 50 names matching `^\*?[A-Za-z0-9_.-]{1,64}$`; `nextPageToken` a string of at most 4096 bytes. Any other key, such as `reconcileIssues`, is refused: it would add issues by id outside the query |
| `POST /issue/{key}/comment`, `PUT .../comment/{id}` | At least one of `body` (an object, the Atlassian document) and `properties` (an array) |
| `POST /issue` | Exactly one top-level key, `fields`. Required: `project`, as `{"key":"ABC"}`. Optional: `issuetype` (`{"id"}` or `{"name"}`), `summary` (a string), `description` (an object) and `parent` (`{"key":"ABC-1"}`). The gateway checks only these shapes; Jira itself may require more, such as `issuetype` and `summary`, and its `400` passes back |
| `POST /issueLink` | `type` is `{"name"}`; `inwardIssue` and `outwardIssue` are `{"key"}` |
| `PUT /issue/{key}` | `update.labels` is a non-empty list of `{"add":...}` or `{"remove":...}` |
| `POST /issue/{key}/transitions` | Custom fields are refused: a field value can name another issue |

### Query parameters

The table lists every parameter the gateway accepts, so query parameters are coupled to the
client. A new parameter in fullsend's Jira client gets `403 query_not_allowed` until the gateway
allows it. Each parameter may appear once.

- Values are limited to `[A-Za-z0-9_.-]` and each route's own pattern. `maxResults` is 1 to 4
  digits and `startAt` 1 to 9.
- `accountId` is `<digits>:<uuid>` or 24 lowercase hex digits. Send `:` as `%3A`; the gateway
  decodes it once, so `%253A` is refused. A raw `:` is accepted too.

## Rules on every call

- **Issue keys** must match `^[A-Z][A-Z0-9_]+-[1-9][0-9]{0,17}$`: the number has at most 18
  digits. Numeric issue ids, lowercase keys and zero-padded numbers (`ABC-01`) are refused,
  because Jira resolves `ABC-01` to `ABC-1`.
- **Paths** must already be clean. An empty segment (`//`, a trailing slash), a dot segment in any
  encoding (`..`, `%2e%2e`), an encoded slash or backslash (`%2F`, `%2f`, `%5C`), a control
  character or a bad escape gets `403`. `/rest/api/2` and `/rest/agile` paths are refused. On
  Cloud Run, Google's front end may clean `..` and `//` before the gateway sees the path; the
  answer is then the decision on the cleaned path.
- **Bodies** are strict JSON: valid UTF-8, no duplicate keys at any depth (keys that differ only in
  ASCII case count as duplicates), no trailing data, and an object at the top level (except the
  issue property PUT). `Content-Type` must be `application/json`, optionally with
  `charset=utf-8`. GET and DELETE take no body.
- **The token** must come in exactly one `Authorization: Bearer <jwt>` header, signed with RS256,
  in the compact form: base64url characters and dots only, with no whitespace, CR or LF.
  `GET /healthz` is the only path that answers without one.

## Issue property keys

A caller may touch only its own poller keys, built the way fullsend's poller builds them
(`internal/jirapoll/lock.go` in fullsend):

| Key | Methods |
|---|---|
| `fullsend.poll.<esc(owner)>.<esc(repo)>.lock` | GET, PUT, DELETE |
| `fullsend.poll.<esc(owner)>.<esc(repo)>.lastCheck` | GET, PUT |

- `owner` and `repo` come from the verified token's `repository` claim, split on the last `/`.
- `esc` replaces each `.` with the literal three characters `%2E`. On the wire fullsend
  path-escapes the whole key, so `my.repo` arrives as `my%252Erepo`. The gateway decodes the
  segment exactly once (giving `my%2Erepo`) and compares. It never decodes twice.
- Owner and repo compare ignoring case; everything else, `%2E` included, compares exactly.
- Any other key, another repository's key, an unescaped dot, a single-encoded `%2E` on the wire, a
  triple-encoded form and GitLab-form keys get `403 not_granted`, or `endpoint_not_allowed` for a
  malformed segment.

Example: repository `Example-Org/my.repo-x` may use
`/issue/ABC-1/properties/fullsend.poll.Example-Org.my%252Erepo-x.lock`.

## JQL grammar

JQL is Jira's query language. `POST /search/jql` is forwarded only if its `jql` matches this
grammar and every project it names is in the grant. The gateway forwards the query unchanged: it
never adds or rewrites a clause. A query longer than 4096 bytes, or not valid UTF-8, is refused
with `jql_grammar` before it is parsed.

```text
query   := conj [ORDER BY sort {"," sort}]
conj    := term {AND term}
term    := clause | "(" conj ")"                 at most 3 levels of parentheses
clause  := project = KEY
         | project IN (KEY {, KEY})
         | FIELD OP VALUE
         | FIELD [NOT] IN (VALUE {, VALUE})
         | FIELD IS [NOT] EMPTY|NULL
sort    := updated | created | key | priority | status   [ASC|DESC]
```

- **At least one project clause** is required. Every key in every project clause must be in the
  grant, written exactly as in the grant (`ABC`, not `abc`). Numeric project ids and project names
  are outside the grammar.
- **AND only.** Every clause narrows the result, so one project clause confines the query.
- Keywords and field names are case-insensitive (`and`, `Order By`, `Status`).
- `KEY` and `VALUE` are a quoted string (`"..."` or `'...'`, escapes `\"`, `\'`, `\\` only) or an
  unquoted word of `[A-Za-z0-9_-]` that is not a keyword.
- The keywords, in any case, are `AND`, `OR`, `NOT`, `IN`, `IS`, `EMPTY`, `NULL`, `ORDER`, `BY`,
  `ASC`, `DESC`, `WAS`, `CHANGED`, `ON`, `BEFORE`, `AFTER`, `DURING`, `FROM` and `TO`. Some of them
  are not in the grammar at all; they are reserved so that, for example, `status = was` is refused
  instead of being read as a value. Quote a value that spells a keyword: `status = "To"`.
- A query may have at most 512 tokens, and a list at most 50 values.

| Field | Operators |
|---|---|
| `project` | `=`, `IN` |
| `status`, `statusCategory`, `issuetype`, `labels`, `assignee` | `=`, `!=`, `IN`, `NOT IN`, `IS [NOT] EMPTY`, `= EMPTY`, `!= EMPTY` |
| `updated` | `=`, `!=`, `>`, `>=`, `<`, `<=`, `IS [NOT] EMPTY` |

Accepted, with a grant on `ABC` and `XYZ`:

```text
project = "ABC" AND statusCategory != Done ORDER BY updated DESC
project = "ABC" AND (statusCategory != Done) ORDER BY updated DESC
project IN (ABC, XYZ) AND status IN (Open, "To Do") AND labels NOT IN (wontfix)
project = ABC AND assignee IS EMPTY AND updated >= -7d ORDER BY priority DESC, key
```

The first two are what fullsend sends with no custom poll query.

Refused:

| Query | Code |
|---|---|
| `project = OTHER`, `project IN (ABC, OTHER)`, `project = ABC AND project = OTHER` | `not_granted` (inside the grammar, project outside the grant) |
| `statusCategory != Done` (no project clause) | `jql_grammar` |
| `project = ABC OR project = OTHER`, `... \|\| ...` | `jql_grammar` |
| `project = ABC AND status = Open) OR (project = OTHER` | `jql_grammar` |
| `project != ABC`, `project NOT IN (X)`, `NOT status = Open`, `!(...)` | `jql_grammar` |
| `project = abc`, `project = 10000`, `project = "My Project"` | `jql_grammar` |
| `summary ~ "x"`, `text ~ "x"`, `issue = X-1`, `key = X-1`, `parent = X-1`, `filter = 1`, `reporter = x`, `cf[1] = x` | `jql_grammar` |
| `assignee = currentUser()`, `issue in linkedIssues(X-1)` | `jql_grammar` |
| `status WAS Open`, `status CHANGED`, `ORDER BY summary`, `"project" = ABC` | `jql_grammar` |
| non-ASCII outside quotes, control characters, Unicode quotes or format characters in strings, `&`, `\|`, `;`, `#`, `[`, unbalanced quotes | `jql_grammar` |

A grammar refusal is exactly `{"code":"jql_grammar","error":"jql outside the accepted grammar"}`,
with no echo of the query. If a repository's custom poll query (`tracker.jira.poll.query`) is wider
than this grammar, simplify it or keep static Jira credentials for that repository.

## Pre-flight

A **pre-flight** is the gateway's own lookup of an issue key before it forwards a call. It is
needed because Jira resolves an issue key case-insensitively and follows moves: after `ABC-5` moves
to project `OTHER`, `GET /issue/ABC-5` returns the moved issue under its new key, with no redirect.

Before forwarding any call on an issue key (every `/issue/{key}...` route, both `issueLink` keys
and `POST /issue`'s `parent.key`), the gateway calls `GET /issue/{key}?fields=project`, with the
write client on write routes and the read client on read ones. It requires:

- status 200, and the returned `key` equal to the requested key exactly;
- `fields.project.key` granted to the caller, at the write level when the route is a write one.

The call is then forwarded with the requested key, so Jira's answer matches what the client asked
for. For `PUT` and `DELETE` on `/issue/{key}/comment/{id}`, the gateway also reads
`GET /issue/{key}/comment/{id}` with the write client and requires the issue id in the comment's
`self` URL to equal the pre-flighted issue's id. On `GET /issue/{key}`, the `key` in Jira's answer
must also equal the requested key, which catches an issue that moved after a cached pre-flight.

Nothing is forwarded unless the pre-flight succeeds:

| Pre-flight answer | Caller gets |
|---|---|
| 200 with the requested key in a granted project | the call is forwarded |
| 200 with another key, a project outside the grant, or a body it cannot read; 404, 403, 400 | `403 not_granted`, the same as any grant refusal, so a moved issue cannot be told from one never granted |
| 429 (Jira's `Retry-After` is passed back), 5xx, a redirect, a transport error, a timeout (10 s) | `502 upstream_error`; retry later |
| 401 after a token refresh, or the token endpoint refusing the client | `502 upstream_auth` |

Read routes may reuse a confirmed lookup from the [pre-flight cache](operations.md#pre-flight-cache);
write routes always ask Jira.

## Response filtering

On every 2xx answer the gateway filters three responses, whatever `fields` the request asked for,
and sets `Content-Length`:

| Response | Filter |
|---|---|
| `GET /issue/{key}` | removes `fields.parent`, `fields.subtasks`, `fields.issuelinks` (and the same under `renderedFields`) |
| `POST /search/jql` | the same on every element of `issues[]`, every page |
| `GET /issue/{key}/changelog` | in every `values[]` entry, keeps only `items[]` whose `field` is `labels` or `status`, the only ones fullsend reads, and whose `fieldId` is the same; an item with no or an empty `fieldId` (older history) passes only when its `fieldtype` is `jira`, so a custom field with that name stays out. Entries stay even when emptied, and `startAt`, `maxResults`, `total` and `isLast` are untouched, because fullsend pages with `startAt += len(values)` |

The filter copies kept values byte for byte; it never re-encodes them. It refuses invalid JSON or
UTF-8, trailing data, exact duplicate keys and nesting deeper than 256 with `502 upstream_error`.
Keys that differ only in case are allowed in responses, because Jira field ids may. fullsend does
not read the removed data.

## Errors

Every gateway error body is `{"error":"<fixed text>","code":"<stable code>"}`. Branch on `code`.
No error carries request or upstream text.

| Code | Status | `error` text | Meaning | What the caller should do |
|---|---|---|---|---|
| `unauthenticated` | 401 | `unauthorized` | Missing, bad or expired token; wrong audience or issuer; `alg: none` or any algorithm but RS256; a quoted or fractional `exp`/`nbf`; a token in another header than `Authorization`; two `Authorization` headers; whitespace or a character outside base64url and `.` in the token | Request the OIDC token for the gateway's audience, send it as `Authorization: Bearer`, refresh it before its `exp` |
| `not_granted` | 403 | `not granted` | No grant for the repository, or its ids differ; the path's `{cloudId}` differs from the grant; an issue or project key outside the grant; in-grammar JQL naming a project outside the grant; a write on a project granted `read` (including a create in such a project); a moved issue or a pre-flight 404/403; `GET /issue/{key}` answered with another `key`; a comment id used through another issue's path; another repository's or a non-poller property key | Check the grant (see [grants](grants.md#troubleshooting)) and the issue's current key. Do not retry unchanged |
| `endpoint_not_allowed` | 403 | `endpoint not allowed` | A route not in the allowlist: `/comment/...`, a numeric issue id, a lowercase key, `../`, `%2F`, `//`, `/rest/api/2`, agile paths | Use an allowed route; the client needs a gateway change for a new one |
| `query_not_allowed` | 403 | `query not allowed` | An unlisted, repeated or missing query parameter, or a value outside its pattern | Send only the listed parameters |
| `jql_grammar` | 403 | `jql outside the accepted grammar` | JQL outside the grammar | Simplify the query to the [grammar](#jql-grammar) |
| `body_not_allowed` | 403 | `request body not allowed` | Duplicate or unknown body key, a non-JSON body, a wrong `Content-Type`, a body on GET or DELETE | Send the body shape the route lists |
| `body_not_allowed` | 413 | `request too large` | Body over `max_request_bytes` | Send a smaller body |
| `upstream_auth` | 502 | `upstream authentication failed` | Atlassian refused the gateway's own credential: the token endpoint answered 400/401/403, or Jira answered 401 twice (once with a fresh token) | Do not retry. Tell the gateway operator |
| `upstream_error` | 502 | `upstream unavailable` | Pre-flight 429 (with Jira's `Retry-After`), 5xx, redirect, transport error or timeout; a forwarding transport failure | Retry later, after `Retry-After` if present |
| `upstream_error` | 502 | `upstream redirect` | Jira answered with a redirect | Retry later; tell the operator if it persists |
| `upstream_error` | 502 | `upstream refused the call` | Jira answered 403 to an allowed call | Check the Jira service account's permissions on the project |
| `upstream_error` | 502 | `upstream error` | Jira answered a status outside the pass-through list, such as 405, 410, 413, 422 or any 5xx | Retry later |
| `upstream_error` | 502 | `upstream response too large` | Jira's body was over `max_response_bytes` | Ask for less (`maxResults`, `fields`) |
| `upstream_error` | 502 | `upstream response not decodable` | A filtered response was not clean JSON | Retry; tell the operator if it persists |
| `upstream_error` | 503 | `gateway busy` | No response-filter slot within 5 s | Retry |
| `upstream_error` | 503 | `grants unavailable` | The dynamic grant table is older than its maximum age | Retry later; the operator fixes the grant fetch |

Jira's own 2xx, 400, 404, 409 and 429 answers to allowed calls pass back with their body,
`Content-Type` and `Retry-After`, because fullsend reads their error messages. Every other status
gets a fixed body as above. A Jira 401 never reaches the caller as 401, so fullsend cannot mistake
it for a refusal of its own token.

`GET /healthz` (and `HEAD`) answers `200 {"status":"ok"}` without authentication and without
calling Jira or Atlassian. No other route answers without a token. To see the dynamic table's
state, read the `grants_fetch` and `grants_skip` log lines; see
[operations](operations.md#logs-and-audit-events).
