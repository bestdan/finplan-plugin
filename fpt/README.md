# fpt

A thin local command-line client for FinPlan. It moves state files and bulk data between disk and the FinPlan server so a coding agent sees a short summary instead of the whole document.

fpt holds no financial logic: every calculation and validation rule lives on the server. It never imports `finplan_core` or `finplan_mcp`, and a test enforces that.

Changing fpt? Read `packages/fpt/dev_docs/security.md` in the FinPlan source repository first. fpt holds users' keys and writes their plans, and that page sets out the rules that keep both safe. It isn't published with fpt.

## Install

fpt is published in the public [`bestdan/finplan-plugin`](https://github.com/bestdan/finplan-plugin) repo, in its `fpt/` directory, with a `fpt-v<version>` tag for each release. Install a release with [uv](https://docs.astral.sh/uv/):

```bash
uv tool install "git+https://github.com/bestdan/finplan-plugin@fpt-v0.4.0#subdirectory=fpt"
fpt --version
```

To move to a newer release, run the same command with the new tag and `--force`. `uv tool upgrade` keeps the source an install came from, so it won't move a pinned install to a new tag, or a checkout install to the public repo. From a FinPlan checkout, `uv tool install ./packages/fpt` installs the working copy.

The distribution is named `finplantools-fpt`; the command is `fpt`. It needs Python 3.10 or newer.

## Commands

- `fpt save --state FILE --response RESPONSE [--expect-hash HASH]`: merge a `manage_state` response into the state file. Nothing is written unless the result reproduces the response's `state_hash`, and, when the file exists, unless it still has the hash given as `--expect-hash`. With `--from-url URL --state-hash HASH` in place of `--response`, it installs a full document the server served as a `urls.data` download. `--dry-run` checks everything and writes nothing.
- `fpt hash FILE`: print the file's content hash as `data.hash`, the value `--expect-hash` takes.
- `fpt check-saved FILE [--restore]`: report whether the state file changed outside `save` since the last save, which keeps a copy of what it wrote as `FILE.last-saved.json`. `data.status` is `match`, `no_record` (no copy to compare with; not a change) or `changed`, with `data.changes` listing up to 20 JSON Pointers that differ, with before and after values, and `data.more_changes` counting the rest. Exits 3 on `changed`; `--restore` puts the saved document back instead and exits 0 with `data.status` `restored` (the edited file becomes `FILE.bak`, named in `data.backup`).
- `fpt diff A.json B.json [--out FILE]`: show what an import or a migration changed between two state files, offline. Records in each list section match by their id field (`account_id` for accounts, `id` for goals, income streams and expenses, and `system` plus `external_id` for excluded external accounts), so a reorder is no change. `data.summary` counts added, removed and changed records per section, and differing fields outside the sections as `document`. In `data.changes.sections`, each changed field is a JSON Pointer relative to its record; entries in `data.changes.document` are pointers from the document root. Each has `before` and `after`; a field that is missing on one side has no `before` or no `after`, which is how a missing value differs from `null`. Without `--out`, up to 20 changes come inline as `data.changes`; past that, `metadata.next_action` gives the command with `--out`. `--out` always writes the full detail to FILE (`metadata.out`) and leaves `data.changes` out. It reports changes to the document, not to projected outcomes, and exits 0 whether or not the files differ.
- `fpt check FILE [--limit N] [--cursor C]`: check a state file's shape offline. The file's `schema_fingerprint` selects the schema, fetched from `GET /v1/schema/state/{fingerprint}` and cached in `$FPT_CACHE_DIR`, else `$XDG_CACHE_HOME/fpt`, else the user cache directory (`~/.cache/fpt`, `~/Library/Caches/fpt`), keyed by fingerprint; the state file is never sent anywhere. A valid file prints `data.valid: true`. An invalid one exits 2 with `errors[]` on standard error (`pointer`, `detail`, `type`, `expected`, `found`, as in the server's `POST /state` 400, plus `account_id` and `account_name` for an account, or `record_id` and `record_pointer` for another record), sorted by pointer with list indexes in numeric order, `--limit` (default 20) at a time with `total`, `truncated` and `next_cursor`. A cursor is tied to the file it came from: while an edited file still has errors, `fpt check` refuses it, so run again without `--cursor`. A file the edit made valid reports valid. A JSON syntax error reports the line, column and surrounding lines. A file on an older schema is checked against that schema and warned to be refreshed with `migrate_state`. The warning comes from the server's answer. A schema cached while it was current is rechecked with a conditional GET once a day after the server last confirmed it (`data.schema.confirmed_at`), so the warning fires on the first run that reaches the server once that day is up. That can be soon after a newer schema ships. (An entry cached by an older fpt has no ETag, so its first recheck is a plain GET.) When that recheck gets no usable answer (offline, rate-limited, a server error, or another fingerprint's schema), the file is still checked against the cached schema, `data.schema.current` is `null`, `data.schema.confirmed_at` still dates the last confirmation when there was one (an entry cached by an older fpt has none, so the field is absent), and a warning says the currency is unknown. An unknown fingerprint is an error with the migrate hint. This is a shape check only: the server stays the final validator.
- `fpt upload FILE`: upload the state file to the server you are signed in to (`POST /state`, with an `Idempotency-Key` derived from its content) and print its `state_ref` as `data.state_ref`. Pass that to a FinPlan tool in place of `state_json`, so the plan never passes through the agent's context. When the server migrates the document on the way in, its version is installed in `FILE` first, through the same guarded write as `save` (`data.installed`), so the file holds what the ref holds. The ref is cached in `FILE.refs.json` beside the state file (mode `0600`), keyed by server, signed-in key and content hash: a ref is never reused on another server or under another account.
- `fpt ref FILE [--rejected REF]`: print a live `state_ref` for the file's current content: the cached one (`data.cached: true`), else a fresh upload. A cached ref is taken to last an hour from the upload or save that gave it, less five minutes, since fpt cannot see the tool calls that renew it on the server. When a tool refuses a ref with `state_ref_expired`, run `fpt ref FILE --rejected REF`: that ref is dropped and the file uploaded once more. `fpt save` caches the `state_ref` a `manage_state` response carries (or `--state-ref REF`, for a `--from-url` save), so after a save the next `ref` needs no upload.
- `fpt forget FILE`: delete the file's cached refs from the server (`DELETE /state/{ref}`) and from `FILE.refs.json`. Refs cached for another server or key are kept and counted as `data.kept`; they lapse on their own.
- `fpt skills install <claude|codex|cursor|gemini|opencode>`: copy the skill that describes this fpt (`fpt/skill/SKILL.md`, in the open Agent Skills format) into the agent's user skills directory, replacing an older copy. Claude Code's follows `CLAUDE_CONFIG_DIR`, Codex's `CODEX_HOME`, and OpenCode's `XDG_CONFIG_HOME`. Run it again after upgrading fpt, so the skill matches the CLI.
- `fpt skills list`: show the skill this fpt ships, where each agent loads it from, and which agents have it.
- `fpt auth login [--no-browser] [--device]`: sign in through the browser with OAuth and PKCE. After signing in, click Continue on the page that follows. `--no-browser` prints the sign-in link instead, and keeps this flow even over SSH or with no display. Open the link in a browser that can reach this machine's `127.0.0.1`, which over SSH means forwarding the port the link names; without that, leave the flag off or use `--device`. Otherwise, where this machine has no usable browser (over SSH, on Linux with no display, or when the browser fails to open), or with `--device`, fpt prints a page and a short code instead: open the page in a browser on any device, enter the code, and approve, and fpt finishes on its own. Enter a code only from a login you started yourself. The key is stored in the OS keychain (macOS Keychain, Windows Credential Manager, Linux Secret Service), or, when the keychain cannot take it (there is none, or it is locked, as a macOS login keychain is over SSH), in `credentials.json` in fpt's config directory with mode `0600`, and login says which and why. It lasts 30 days and cannot be refreshed: log in again when it expires.
- `fpt auth status`: the server, the signed-in user, where the key comes from (`environment`, `keychain` or `file`), the key's public `key_prefix`, and its expiry. Exits 5 when not signed in or the key is refused.
- `fpt auth logout`: delete the stored key. The key stays valid until it expires; revoke it at `/auth/api-keys` in a browser to end it now.

No command prints the document: not `upload`, `ref` or `forget`, and not the upload's rollups or download link. `FILE.refs.json` holds no plan data, only refs, the server and a short hash of the key; when the state file lives in a git repository, add `*.refs.json` to its `.gitignore`.

`FPT_API_KEY` in the environment wins over a stored sign-in, for CI and scripts. `FPT_SERVER_URL` points fpt at another server (default `https://mcp.finplan.tools`); sign-ins are kept per server. It must be https, except for `localhost`, `127.0.0.1` or `::1`, so a key never travels in cleartext off the machine. `FPT_CONFIG_DIR` moves the config directory from its default (`$XDG_CONFIG_HOME/fpt` or `~/.config/fpt`; `%APPDATA%\fpt` on Windows). No command prints a key.

`fpt save` is the plugin's `finplan.py save`, from the same source (`fpt/save.py`): it takes the same arguments, prints the same envelope on success and writes the same file. Usage errors differ: both exit 2, but `fpt` prints a JSON error on standard error where `finplan.py` prints argparse's usage text. `fpt save --help` has the details.

When fpt is installed, the plugin's `finplan.py save` runs `fpt save` in its place, provided `fpt --version` is in the range the plugin supports (`_FPT_MIN` and `_FPT_BELOW` in `finplan.py`). Raising fpt's minor version therefore needs a plugin release that widens that range, or plugin users keep saving with their own copy and see a warning.

## Output

Every command prints one JSON object on standard output and nothing else:

```json
{
  "data": {},
  "metadata": {
    "input_hash": null,
    "result_hash": null,
    "schema_fingerprint": null,
    "out": null,
    "truncated": false,
    "next_cursor": null,
    "next_action": null,
    "warnings": []
  }
}
```

A failure with codes 2–7 prints one JSON object on standard error, naming the field at fault (`pointer`, a JSON Pointer), what to change (`hint`), and the exit code below. Code 1 is a bug in fpt: it exits with Python's own traceback, so report it with the command you ran.

| Code | Name            | Meaning                                             |
| ---- | --------------- | --------------------------------------------------- |
| 0    | `ok`            | success                                             |
| 1    | `internal`      | an uncaught error; a bug                            |
| 2    | `validation`    | bad arguments or input                              |
| 3    | `hash_mismatch` | a hash mismatch or stale write; nothing was written |
| 4    | `local_io`      | a local file could not be read or written           |
| 5    | `auth`          | not signed in, or the key was refused               |
| 6    | `network`       | the server could not be reached                     |
| 7    | `server`        | the server answered with an error                   |

The codes are the same as the plugin's `finplan.py`, so a caller branches on either the same way.

## Requests

Every request to the FinPlan API sends `User-Agent: fpt/<version>`; `save --from-url` downloads don't yet. When fpt runs under a coding agent it can recognise from the environment (Claude Code, Codex, or any agent that sets `AI_AGENT` or `AGENT`), it adds an `ai-agent <name>` token. Nothing else changes: output is the same for people and agents.
