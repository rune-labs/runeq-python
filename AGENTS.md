# Overview

runeq-python is `runeq`, Rune Labs' public Python SDK for querying Rune APIs. It is published to PyPI and used by pharma partners, data science (`datascience-monorepo`) and python-mono's runecore (the `runeq` extra). Changes ship to external users, so treat the public API as a contract: avoid breaking changes and call out behaviour changes in the PR and release notes.

It talks to three APIs, all behind the same load balancer (60s idle timeout):

- **GraphQL API** (carrot-graph, `graph_url`): metadata such as orgs, patients, devices, projects, users and stream metadata. Accessed with `GraphClient`.
- **V2 Stream API** (carrot-stream, `stream_url`): timeseries data and availability. Accessed with `StreamClient`.
- **Strive API** (tangerine, `strive_url`): StrivePD data such as sleep metrics. Accessed with `StriveClient`.

## Repo layout

├── ./runeq/__init__.py         # Public exports: Config, initialize, Session, resources.
├── ./runeq/config.py           # Config/BaseConfig: credentials, API URLs, timeout and retry settings, and the shared HTTP session.
├── ./runeq/http_session.py     # Shared requests.Session: default timeout and retry policy (see "HTTP behaviour").
├── ./runeq/errors.py           # RuneError, APIError, InitializationError.
├── ./runeq/resources/client.py # GraphClient, StreamClient, StriveClient, global initialize() and global_*_client().
├── ./runeq/resources/common.py # ItemBase/ItemSet base classes for resources.
├── ./runeq/resources/internal.py # Internal helpers (time conversion). Not public.
├── ./runeq/resources/<name>.py # One module per resource: org, patient, project, user, event, stream, stream_metadata, sleep.
├── ./runeq/resources/session/  # Session (session.py) and one namespace class per resource (namespaces.py).
├── ./cli/                      # `runeq` command line tool (writes ~/.rune/config).
├── ./tests/                    # unittest tests; tests/resources/ mirrors runeq/resources/.
├── ./docs/                     # Sphinx docs, published on ReadTheDocs. pages/*.rst list each public function and class explicitly.
├── ./examples/                 # Jupyter notebooks for users. Not linted or tested.
└── ./example_config.yaml       # Documented example of ~/.rune/config.

## Development

### Common commands

Development uses [uv](https://docs.astral.sh/uv/). Make is used for most commands.

> If `.venv/` does not exist yet, run `make init` before any other Python command in this directory.

Usage: make <target>
Targets:

Local Development Setup
   init                 Initialize the project on a local machine (installs dev dependencies).

Run tests.
   test                 Run unit tests.
   test-single          Run a single test by name. `make test-single TEST_NAME=test_to_run`
   test-coverage        Run unit tests with a coverage report.

Run linters and formatters.
   lint                 Check formatting, run lint checks and pyright.
   pyright              Run pyright type checks.
   format               Format code, sort imports and apply safe lint fixes.

Docs and packaging.
   build-docs           Build the docs as HTML (docs/_build/html).
   build-dist           Build the sdist and wheel for PyPI.

Run `make lint` and `make test` before pushing; CI runs both. CI is CircleCI (`.circleci/config.yml`): tests on Python 3.10-3.13, lint, docs and build on 3.13. Docs also build on ReadTheDocs from `.readthedocs.yml`.

### Tests

- Tests use `unittest` and mock the network: patch `runeq.http_session.RuneHTTPSession.get`/`.request`, or set `config.http_session` on a `mock.Mock(spec=BaseConfig)`. Never patch `requests.get`; the clients don't use it.
- `tests/test_session.py` fails if a public function in a resource module has no matching method on the `Session` namespace (see "Adding a resource").
- `Config()` creates a boto3 Cognito client even for non-Cognito auth. If tests fail inside `boto3.client(...)` because of your local AWS profile, run them with `env -u AWS_PROFILE AWS_CONFIG_FILE=/dev/null AWS_SHARED_CREDENTIALS_FILE=/dev/null make test`.

## Adding a resource

A resource is a module in `runeq/resources/` with module-level functions that call an API, usually returning `ItemBase`/`ItemSet` subclasses. `runeq/resources/user.py` is a small example.

1. **Module**: add `runeq/resources/<name>.py` with a module docstring. Every function that calls an API takes an optional `client` (the matching `GraphClient`, `StreamClient` or `StriveClient`) as its last parameter and falls back to the global client: `client = client or global_graph_client()`. Functions that need two clients name them `graph_client` and `stream_client`.
2. **Items**: return `ItemBase` subclasses for single items and `ItemSet[...]` subclasses for collections, so users get `.to_dict()`, `.to_list()` and `.to_dataframe()`. Normalize IDs with a `normalize_id` static method if the API returns prefixed IDs.
3. **Export**: import the module in `runeq/resources/__init__.py` and add it to `__all__`.
4. **Session namespace**: in `runeq/resources/session/namespaces.py`, add a `<Name>Namespace` class that stores its client(s) and has one method per public module function, with the same signature minus `client`, passing `client=self.client`. Then add the attribute to `Session` in `session/session.py` (class annotation and `__init__`). The attribute name must match the module name: `tests/test_session.py` checks this.
5. **Tests**: add `tests/resources/test_<name>.py`, mocking the client.
6. **Docs**: add a section to `docs/pages/resources.rst` (functions and classes are listed explicitly), and add the namespace to the list and the API reference in `docs/pages/session.rst`.

Methods on items that call an API (e.g. `StreamMetadataSet.get_stream_dataframe`) default to the global clients and have no Session equivalent; give Session users a namespace method instead.

## HTTP behaviour

All clients created from one config share `config.http_session` (`runeq/http_session.py`). Don't create sessions or call `requests` directly in resource code.

- Default timeout is (10s connect, 70s read): just above the load balancer's 60s, so its 504 arrives first and is retried.
- Retries use exponential backoff on connection errors, read timeouts, 429 and 5xx, honoring `Retry-After` up to 60s.
- After a request is sent, only idempotent methods are retried, except the GraphQL endpoint, where every request is retried because queries are POSTs. A GraphQL mutation can therefore be applied twice: any new mutation must be safe to repeat.
- A forked child process gets its own session.

## Release process

Versions follow semver; while below 1.0, a minor bump (0.x.0) signals behaviour or API changes.

1. Open a PR that bumps the version: `uv version --bump patch` (or `minor`). This updates `pyproject.toml` and the `runeq` entry in `uv.lock`; commit both. Merge it to `main`.
2. Create a GitHub release on `main` with tag `vX.Y.Z` (e.g. `gh release create vX.Y.Z --target main --generate-notes`). Add notes for any behaviour changes.
3. Publish to PyPI from the tagged commit: `make build-dist`, then `uv publish` with a PyPI API token that has upload rights to the `runeq` project. Nothing in CI publishes automatically.
4. Check the new version on https://pypi.org/project/runeq/ and that the ReadTheDocs build passed.

## Style

- Comments: only for "why", not "what" (business context or opaque logic).
- Docstrings: Google style (`Args:`, `Returns:`, `Raises:`), rendered by Sphinx napoleon. Public functions and classes need one.
- Types: annotate public functions; pyright runs in CI and the package ships `py.typed`, so annotations must be accurate. Use Python 3.10 syntax (`X | None`, `list[str]`); ruff enforces it.
- Tests: use parametric arrays (`self.subTest`), avoid redundant assertions.
- Format: `make format` (ruff).
- Supported Python versions: 3.10+. Don't use syntax or stdlib features newer than 3.10.
