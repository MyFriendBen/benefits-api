"""
Pytest configuration for integration tests with VCR.

This module configures VCR (Video Cassette Recorder) to record and replay
HTTP interactions during tests. It automatically scrubs sensitive information
from cassettes using VCR's built-in filtering capabilities.

VCR behavior controlled by VCR_MODE environment variable:
- VCR_MODE=none (PRs and push to main): Replays only, never records, errors on any new HTTP request
- VCR_MODE=once (local default): Replays existing interactions and errors on a request the cassette
  doesn't hold, but records live when the cassette file is missing entirely. Downgraded to `none`
  inside an xdist worker unless PE_RECORD is set, so a parallel run cannot record a missing
  cassette live (see vcr_record_mode)
- VCR_MODE=new_episodes: Replays existing interactions, records NEW HTTP requests not in cassette
- PolicyEngine harness tests replay strictly (`none`) under any mode unless PE_RECORD is set with
  credentials, so they never call the API without the opt-in (see cassette_record_mode)
- VCR_MODE=all (manual only): Never replays, re-records ALL cassettes from scratch

A run that may write a cassette is forced single-process (see pytest_configure): parallel
workers would issue duplicate live calls and race to write the same file.

All integration tests marked with @pytest.mark.integration automatically use VCR.

Two integrations use this harness:
- HUD income limits (integrations/clients/hud_income_limits) — needs HUD_API_TOKEN to record
- PolicyEngine program tests — see programs/framework/tests/
  programs/programs/testing_fixtures/pe_integration.py and docs/TESTING.md
"""

import json
import logging
import os
import re
from typing import Any, Iterator, Optional
from unittest.mock import patch
from urllib.parse import urlsplit, urlunsplit

from asgiref.local import Local

import pytest
import vcr as vcrpy
from decouple import config

logger = logging.getLogger(__name__)

# PolicyEngine's household endpoint. Every program's eligibility comes from a POST to the
# same URL, so cassette matching for this host has to consider the request body — see
# policy_engine_body().
PE_API_HOST = "household.api.policyengine.org"

# Tests that need real HUD credentials to record. Used to scope the no-token skip below to
# HUD only, instead of disabling every integration test in the suite.
HUD_TEST_PATH_FRAGMENT = "hud_income_limits"

# Hosts VCR passes straight through, never recording. PolicyEngine's OAuth exchange lives
# here: its response body is a real bearer token, so it must not be written to a cassette.
# Recording fetches a token live; replay patches the fetch instead (see
# programs/programs/testing_fixtures/pe_integration.py::stub_pe_token_for_replay).
VCR_IGNORE_HOSTS = ["policyengine.uk.auth0.com"]

# Recording PolicyEngine cassettes is an explicit opt-in rather than a VCR_MODE, so the
# serial-run check below has to consider it too. Mirrors
# programs/programs/testing_fixtures/pe_integration.py.
PE_RECORD_ENV_VAR = "PE_RECORD"
PE_RECORD_TRUTHY = ("1", "true", "yes")

# Record modes VCR_MODE may name. Anything else falls back to "once".
VALID_VCR_MODES = ("none", "new_episodes", "all", "once")
DEFAULT_VCR_MODE = "once"


def _in_xdist_worker() -> bool:
    """Whether this process is one of several running tests concurrently."""
    return bool(os.environ.get("PYTEST_XDIST_WORKER"))


def vcr_record_mode() -> str:
    """The record mode this run uses. Raises on a VCR_MODE we don't recognize.

    The single source of truth for reading VCR_MODE. Anything deciding behavior off the mode
    goes through this rather than reading the environment directly, so nothing can disagree
    with the mode the cassette is actually opened in.

    An unrecognized value is an error rather than a silent fall back to the default: the modes
    differ in whether they touch the network, so quietly substituting one for another turns a
    typo into a behavior change. Mistyping ``none`` is the case that matters — the run was
    meant to be strict, offline replay, and any other mode may record and authenticate live.
    Unset (or empty) is not a typo and still means the default.
    """
    mode = os.getenv("VCR_MODE", "").strip().lower()

    if not mode:
        mode = DEFAULT_VCR_MODE
    elif mode not in VALID_VCR_MODES:
        raise ValueError(f"Unrecognized VCR_MODE {mode!r}. Expected one of: {', '.join(VALID_VCR_MODES)}.")

    # "once" is write-protected only once a cassette has been loaded --
    # Cassette.write_protected is `rewound and record_mode == ONCE`, and `rewound` is set
    # only by a successful _load(). So a missing cassette file makes "once" record live,
    # and two workers reaching the same missing cassette would both call the live API and
    # race to write one file. Serializing every "once" run would make the default run
    # (VCR_MODE unset) single-process; downgrading to "none" instead keeps the fan-out and
    # removes the write path altogether, turning a missing cassette into a failure rather
    # than a live call. Recording is unaffected: it is single-process by then.
    if mode == "once" and _in_xdist_worker() and not _recording_opted_in():
        return "none"

    return mode


# Sensitive headers to redact in VCR cassettes
SENSITIVE_HEADERS = [
    "authorization",
    "x-api-key",
    "api-key",
    "apikey",
    "x-auth-token",
    "auth-token",
    "cookie",
    "set-cookie",
]

# Sensitive query parameters to redact
SENSITIVE_QUERY_PARAMS = [
    "api_key",
    "apikey",
    "token",
    "auth",
    "api-key",
]

# Sensitive POST data parameters to redact
SENSITIVE_POST_PARAMS = [
    "api_key",
    "apiKey",
    "token",
    "access_token",
    "refresh_token",
    "id_token",
    "client_secret",
    "secret",
    "password",
]


def scrub_response_body(response):
    """
    Scrub sensitive data from response bodies that VCR can't auto-detect.

    This handles dynamic patterns in response bodies:
    - Bearer tokens in Authorization header values within JSON
    - Email addresses (PII) in error messages
    - IP addresses in error messages
    - File paths and stack traces in error responses

    VCR's built-in filters already handle:
    - Headers (via filter_headers)
    - Query parameters (via filter_query_parameters)
    - POST data (via filter_post_data_parameters)

    Args:
        response: VCR response object

    Returns:
        Modified response with sensitive data redacted, or None to skip recording
    """
    if "body" not in response or "string" not in response["body"]:
        return response

    body = response["body"]["string"]
    if isinstance(body, bytes):
        body_str = body.decode("utf-8", errors="ignore")
    else:
        body_str = body

    # Only scrub patterns that VCR can't handle with built-in filters
    patterns = [
        # Bearer tokens embedded in response bodies (e.g., JSON with auth info)
        (r"Bearer\s+[A-Za-z0-9\-._~+/]+=*", "Bearer REDACTED"),
        # Email addresses (PII in error messages)
        (r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b", "user@REDACTED.com"),
        # IP addresses in error messages
        (r"\b(?:\d{1,3}\.){3}\d{1,3}\b", "XXX.XXX.XXX.XXX"),
    ]

    for pattern, replacement in patterns:
        body_str = re.sub(pattern, replacement, body_str, flags=re.IGNORECASE)

    # Scrub error response details (status >= 400)
    if "status" in response and "code" in response["status"]:
        status_code = response["status"]["code"]
        if status_code >= 400:
            # Scrub stack traces and internal paths
            body_str = re.sub(r'File "([^"]*)"', 'File "REDACTED"', body_str)
            body_str = re.sub(r"(/[a-zA-Z0-9_\-./]+/[a-zA-Z0-9_\-./]+)", "REDACTED_PATH", body_str)

    # Convert back to original type
    if isinstance(body, bytes):
        response["body"]["string"] = body_str.encode("utf-8")
    else:
        response["body"]["string"] = body_str

    return response


def _json_body(request):
    """Parse a VCR request body as JSON, falling back to the raw bytes if it isn't JSON."""
    body = request.body
    if body is None:
        return None
    if isinstance(body, bytes):
        try:
            body = body.decode("utf-8")
        except UnicodeDecodeError:
            return request.body
    try:
        return json.loads(body)
    except (TypeError, ValueError):
        return body


REPO_ROOT = os.path.dirname(os.path.abspath(__file__))

# Redirects every cassette into a parallel tree rooted here instead of next to its test, so a
# run can record at a new PolicyEngine version without touching the committed cassettes.
# Used by programs/management/commands/record_and_diff.py.
CASSETTE_ROOT_ENV_VAR = "PE_CASSETTE_ROOT"


def cassette_dir_for(test_dir: str) -> str:
    """The cassettes directory for tests in ``test_dir``: beside them, or mirrored under the root."""
    root = os.getenv(CASSETTE_ROOT_ENV_VAR)
    if not root:
        return os.path.join(test_dir, "cassettes")

    return os.path.join(root, os.path.relpath(os.path.abspath(test_dir), REPO_ROOT), "cassettes")


# Set by record_and_diff on each pytest pass it runs. pe_integration.py::capture_result writes
# each scenario's PolicyEngine outcome here, and record_test_outcome writes each test's
# pass/fail/skip beneath it, so a scenario whose assertions fail at a new PolicyEngine version
# is never mistaken for an unchanged one.
PE_CAPTURE_DIR_ENV_VAR = "PE_CAPTURE_DIR"
TEST_OUTCOMES_SUBDIR = "outcomes"


def record_test_outcome(report: pytest.TestReport) -> None:
    """Append a test phase's outcome under the capture directory, when one is set.

    Every failed or skipped phase is written, but a pass only for the call phase: a test passed
    when its call passed and nothing else failed. record_and_diff reads the worst outcome per test.
    """
    capture_dir = os.getenv(PE_CAPTURE_DIR_ENV_VAR)
    if not capture_dir or (report.passed and report.when != "call"):
        return

    outcomes_dir = os.path.join(capture_dir, TEST_OUTCOMES_SUBDIR)
    os.makedirs(outcomes_dir, exist_ok=True)
    worker = os.getenv("PYTEST_XDIST_WORKER", "main")
    with open(os.path.join(outcomes_dir, f"{worker}.jsonl"), "a") as f:
        f.write(json.dumps({"test": report.nodeid, "outcome": report.outcome}) + "\n")


def cassette_name(request) -> str:
    """Cassette filename for a test, qualified by its class when it has one.

    The bare test name is ambiguous: two identically-named methods in different classes in
    the same module would share one cassette and silently replay each other's recording.
    Class-qualifying makes the filename unique for every test that can exist in a module.
    """
    test_class = getattr(request.node, "cls", None)
    if test_class is None:
        return f"{request.node.name}.yaml"

    return f"{test_class.__name__}.{request.node.name}.yaml"


def policy_engine_body(r1, r2):
    """Match PolicyEngine requests on their body; ignore every other host.

    All PolicyEngine calls go to the same URL (POST household.api.../us/calculate): the
    household and the pinned model version travel in the JSON body. Matching only on
    method/path would make a cassette replay its recorded response for *any* payload, so a
    regression in how we assemble the request would replay the old answer and still pass —
    exactly the wiring bug these tests exist to catch.

    Household member ids are compared as recorded, deliberately un-normalized. The response
    is keyed by those same ids (PrivateApiSim.value reads result[unit][member_id]), so a
    cassette recorded under different primary keys cannot be replayed at all. A clean "no
    matching request" error is the honest signal; see docs/TESTING.md on assigning explicit
    primary keys in PolicyEngine tests.

    Non-PolicyEngine requests return a match here and are still discriminated by the other
    matchers (method/scheme/host/port/path/query), so existing cassettes are unaffected.
    """
    if r1.host != PE_API_HOST and r2.host != PE_API_HOST:
        return True

    body1 = _json_body(r1)
    body2 = _json_body(r2)
    if body1 != body2:
        raise AssertionError(
            "PolicyEngine request body does not match the recorded cassette. Either the "
            "household/version changed (re-record the cassette) or the test's primary keys "
            "differ from the recorded ones (assign explicit ids)."
        )
    return True


# Redis serves databases 0-15 by default. Database 0 is reserved for whatever a
# non-xdist run uses, so workers get 1-15 and at most 15 can be isolated.
REDIS_DATABASE_COUNT = 16
MAX_ISOLATED_WORKERS = REDIS_DATABASE_COUNT - 1


def redis_url_for_database(location: str, db: int) -> str:
    """``location`` with its database index replaced by ``db``.

    Split on the URL structure rather than the last "/": a Heroku-style
    ``rediss://host:6379/0?ssl_cert_reqs=none`` carries a query string, and treating
    that as part of the path produces ``...?ssl_cert_reqs=none/1`` -- an unusable URL
    that still parses as a string. See benefits/cache_config.py for that shape.
    """
    parts = urlsplit(location)
    return urlunsplit(parts._replace(path=f"/{db}"))


def _redis_database(location: str) -> int:
    """The database index ``location`` names, or 0 when it names none."""
    path = urlsplit(location).path.lstrip("/")
    return int(path) if path.isdigit() else 0


def _isolate_cache_per_xdist_worker(worker_id: str) -> None:
    """Point this xdist worker at its own Redis database.

    ``clear_cache`` flushes the cache before every test, and on django_redis ``clear()``
    issues FLUSHDB -- the whole database, not just this run's prefix. Workers sharing a
    database therefore delete each other's entries mid-test: the symptom is a worker
    losing the bearer token a test had just written and authenticating against live
    PolicyEngine ("client id or secret not configured" in CI).

    Workers map to the databases above the one REDIS_URL names, leaving that one to non-xdist
    runs and to ``benefits/tests/test_redis_backend.py``, which pins REDIS_URL directly. More
    workers than databases wrap around and share, so
    ``pytest_configure`` caps the worker count instead of letting that happen.

    Rewriting ``settings.CACHES`` is not enough on its own: the connection handler caches
    connection objects, and the default connection already exists by this point --
    django-parler evaluates ``cache.default_timeout`` as a default argument at import
    (``parler/cache.py``), so ``django.setup()`` builds it, and pytest-django calls that
    from ``pytest_load_initial_conftests``, before any ``pytest_configure``. The rebuild
    below is what actually moves the connection; without it the mutation is visible in
    settings while every worker keeps flushing database 0.
    """
    from django.conf import settings

    if not _cache_needs_per_worker_database():
        return

    location = settings.CACHES["default"]["LOCATION"]

    # Offset from the database REDIS_URL already names, not from 0. That database is the
    # one a serial run uses and the one benefits/tests/test_redis_backend.py pins, so a
    # worker landing on it recreates the cross-process flush this function exists to
    # prevent -- and the repo's own .env points at /1, not /0.
    index = int(worker_id.removeprefix("gw"))
    db = _redis_database(location) + 1 + index
    settings.CACHES["default"]["LOCATION"] = redis_url_for_database(location, db)
    _rebuild_cache_connections()


def _cache_needs_per_worker_database() -> bool:
    """Whether the configured cache is a Redis one workers would otherwise share."""
    from django.conf import settings

    location = settings.CACHES.get("default", {}).get("LOCATION", "")
    return isinstance(location, str) and location.startswith(("redis://", "rediss://"))


def _rebuild_cache_connections() -> None:
    """Drop cached cache connections so the next access reads current settings.

    Mirrors Django's own ``clear_cache_handlers`` (``django/test/signals.py``), which is
    what fires when ``override_settings`` changes CACHES. Called directly here because
    mutating ``settings.CACHES`` in place sends no ``setting_changed`` signal.
    """
    from django.core.cache import caches, close_caches

    close_caches()
    caches._settings = caches.settings = caches.configure_settings(None)
    caches._connections = Local()


def _isolatable_database_count() -> int:
    """How many workers can get a database of their own.

    Workers are offset above the database REDIS_URL names, so a URL pointing at a higher
    database leaves fewer to hand out. Redis serves 0-15 by default.
    """
    from django.conf import settings

    location = settings.CACHES.get("default", {}).get("LOCATION", "")
    if not isinstance(location, str):
        return MAX_ISOLATED_WORKERS

    return max(0, REDIS_DATABASE_COUNT - 1 - _redis_database(location))


def _recording_opted_in() -> bool:
    """Whether this run explicitly asked to record PolicyEngine cassettes."""
    return os.getenv(PE_RECORD_ENV_VAR, "").lower() in PE_RECORD_TRUTHY


def _run_records_cassettes(mode: str) -> bool:
    """Whether this run may write a cassette, and so must not fan out across workers.

    ``all`` and ``new_episodes`` record on a cassette miss, and ``PE_RECORD`` is the
    explicit opt-in that makes an otherwise-replaying run record -- see docs/TESTING.md.

    ``once`` does not qualify on its own. It is the default when VCR_MODE is unset, and
    a run of a fully-recorded suite only replays; treating it as recording would make
    every default run serial. It *can* still write when a cassette file is missing
    entirely, which is why ``vcr_record_mode`` downgrades it to ``none`` on a parallel
    run rather than this function claiming such a run is safe.
    """
    if mode in ("all", "new_episodes"):
        return True

    return _recording_opted_in()


# Marks the PolicyEngine harness's tests (PeIntegrationTestCase), whose live calls need the
# PE_RECORD opt-in whatever VCR_MODE says. Registered in pytest.ini.
PE_CASSETTE_MARKER = "pe_cassette"


def pe_may_record(mode: str) -> bool:
    """Whether a PolicyEngine harness test may send a request live, rather than only replay.

    Recording PolicyEngine is opted into with ``PE_RECORD``, needs credentials to get a real
    bearer token, and can't happen under ``none``. Anything short of all three would send a
    placeholder token live, which can only 401 -- and a 401 makes ``PrivateApiSim`` evict the
    real token cached in Redis.
    """
    if not _recording_opted_in() or mode == "none":
        return False

    return bool(config("POLICY_ENGINE_CLIENT_ID", default="")) and bool(
        config("POLICY_ENGINE_CLIENT_SECRET", default="")
    )


def cassette_record_mode(mode: str, pe_test: bool) -> str:
    """The record mode a test's cassette opens in.

    VCR's ``once`` records when the cassette file is missing, and ``new_episodes`` records any
    request that matches nothing, a changed PolicyEngine body included. Neither is a recording
    opt-in for PolicyEngine, so a PolicyEngine test that may not record replays strictly: a
    miss fails as "no match" instead of calling the API. Other integrations (HUD) keep the
    mode as given; they record a missing cassette under ``once`` by design.
    """
    if pe_test and not pe_may_record(mode):
        return "none"

    return mode


def pytest_configure(config):
    """Reject an unrecognized VCR_MODE before any test runs, and isolate per-worker state.

    vcr_record_mode() would raise anyway at the point of use, but that surfaces as an error on
    each integration test partway into the run. Checking at startup fails the whole session
    immediately with the typo named. Re-raised as UsageError so it prints as a one-line
    message about the environment rather than an internal traceback.
    """
    try:
        mode = vcr_record_mode()
    except ValueError as e:
        raise pytest.UsageError(str(e)) from e

    # A run that may write cassettes has to be single-process: workers would issue
    # duplicate live calls and race to write the same file. Enforced here rather than in
    # CI alone so it also covers the recording commands in docs/TESTING.md.
    #
    # "once" is deliberately not treated as recording on its own. It is the default when
    # VCR_MODE is unset, and it only writes when an entire cassette file is absent --
    # every fully-recorded run replays. Treating it as recording made the default local
    # run serial, contradicting the parallel-by-default behaviour pytest.ini configures.
    # PE_RECORD is the explicit opt-in that turns a "once" run into a recording one
    # (docs/TESTING.md records PolicyEngine cassettes with PE_RECORD=1 VCR_MODE=once).
    if _run_records_cassettes(mode) and config.getoption("numprocesses", default=None):
        config.option.numprocesses = 0
        config.option.dist = "no"

    # --maxprocesses in pytest.ini caps the fan-out to the databases available for
    # per-worker cache isolation. Read the worker list rather than numprocesses: xdist
    # applies the cap when it builds config.option.tx and never rewrites numprocesses,
    # so on a machine with more cores than databases numprocesses still reports the
    # uncapped count and comparing against it aborts a run that was correctly capped.
    # config.option.tx is likewise stale once the recording override above zeroes
    # numprocesses, so a serial run is exempt regardless of what tx still holds.
    running_parallel = bool(config.getoption("numprocesses", default=None))
    worker_count = len(config.option.tx or [])
    available = _isolatable_database_count()
    if running_parallel and worker_count > available and _cache_needs_per_worker_database():
        raise pytest.UsageError(
            f"{worker_count} workers exceeds the {available} Redis databases available for "
            "per-worker cache isolation; workers would share a database and flush each "
            f"other's entries. Pass --maxprocesses {available}, or point REDIS_URL at a "
            "lower database number to free more."
        )

    worker_id = os.environ.get("PYTEST_XDIST_WORKER")
    if worker_id:
        _isolate_cache_per_xdist_worker(worker_id)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport(item, call):
    """Stash each phase's report on the item so fixtures can see whether the test failed.

    Needed because pytest does not throw a test's exception into a fixture generator: the
    generator simply resumes at teardown. A fixture that opens a resource around ``yield``
    (``auto_vcr`` and its cassette) therefore cannot tell a pass from a failure on its own,
    and VCR's own ``record_on_exception`` never fires. See ``auto_vcr``.
    """
    report = yield
    setattr(item, f"rep_{report.when}", report)
    record_test_outcome(report)
    return report


def _test_failed(request) -> bool:
    """Whether the test body itself failed (as opposed to setup or teardown)."""
    report = getattr(request.node, "rep_call", None)

    return report is not None and report.failed


def _discard_failed_recording(cassette_path: str, contents_before: Optional[bytes]) -> None:
    """Undo any cassette write made by a failing test.

    A failed recording — bad credentials, a 4xx, an unserved API version — otherwise leaves
    a cassette holding the error response, which then replays forever and reads as a code
    failure rather than as the recording problem it was. Restores the previous contents, or
    removes the file if the test created it.
    """
    if contents_before is None:
        if os.path.exists(cassette_path):
            os.remove(cassette_path)
            logger.warning("Discarded cassette recorded by a failing test: %s", cassette_path)
        return

    if not os.path.exists(cassette_path):
        return

    with open(cassette_path, "rb") as f:
        if f.read() == contents_before:
            return

    with open(cassette_path, "wb") as f:
        f.write(contents_before)
    logger.warning("Reverted cassette modified by a failing test: %s", cassette_path)


@pytest.fixture(scope="module")
def vcr_config(request: pytest.FixtureRequest) -> dict[str, Any]:
    """
    Configure VCR with security-focused defaults.

    Cassettes are stored in a 'cassettes' directory next to the test file.
    For example: integrations/clients/hud_income_limits/tests/cassettes/

    Args:
        request: pytest request object to get test file path

    Returns:
        dict: VCR configuration options
    """
    # Get the directory containing the test file
    test_dir = os.path.dirname(str(request.fspath))
    cassette_dir = cassette_dir_for(test_dir)

    return {
        "cassette_library_dir": cassette_dir,
        "record_mode": "once",  # Record once, then replay. Use 'new_episodes' to add new interactions
        # policy_engine_body is a no-op for every host except PolicyEngine, whose requests
        # are only distinguishable by their body (registered in auto_vcr).
        "match_on": ["method", "scheme", "host", "port", "path", "query", "policy_engine_body"],
        # Use VCR's built-in filtering for headers, query params, and POST data
        "filter_headers": SENSITIVE_HEADERS,
        "filter_query_parameters": SENSITIVE_QUERY_PARAMS,
        "filter_post_data_parameters": SENSITIVE_POST_PARAMS,
        "ignore_hosts": VCR_IGNORE_HOSTS,
        # Only use custom scrubbing for response body patterns VCR can't auto-detect
        "before_record_response": scrub_response_body,
        "decode_compressed_response": True,  # Auto-decompress gzipped responses
        # Don't write a cassette when the test raises. Belt-and-braces only: VCR checks this
        # in Cassette.__exit__, keyed on an exception propagating out of the `with` block,
        # and pytest never throws a test failure into a fixture generator — so for a cassette
        # opened inside auto_vcr this never fires. The discard in auto_vcr is what actually
        # keeps a failed recording out of the repo.
        "record_on_exception": False,
    }


@pytest.fixture(autouse=True)
def auto_vcr(request, vcr_config):
    """
    Automatically apply VCR to integration tests.

    This fixture:
    - Detects if a test is marked with @pytest.mark.integration
    - Automatically uses VCR to record/replay HTTP interactions
    - VCR_MODE=none (PRs and push to main): Read-only - replays only, never records, errors on new HTTP requests
    - VCR_MODE=once (local default): replays existing cassettes and errors on a new HTTP request, but
      records when the cassette file is missing. Becomes `none` in a parallel worker unless PE_RECORD is set
    - PolicyEngine harness tests replay with `none` under any mode unless they may record
      (see cassette_record_mode)
    - VCR_MODE=new_episodes: Flexible - replays existing, records new HTTP requests not yet in cassette
    - VCR_MODE=all (manual only): Fresh start - never replays, re-records all cassettes from scratch

    Cassettes are stored in: <test_dir>/cassettes/<TestClass>.<test_name>.yaml
    Example: integrations/clients/hud_income_limits/tests/cassettes/
             TestHudIntegrationMTSP.test_real_api_call_cook_county_il.yaml

    Anything recorded by a failing test is discarded on teardown, so a bad recording can't
    leave an error response behind to replay (see _discard_failed_recording).

    Args:
        request: pytest request object
        vcr_config: VCR configuration dict
    """
    marker = request.node.get_closest_marker("integration")

    # Only apply VCR to integration-marked tests
    if not marker:
        yield
        return

    # Determine VCR record mode based on VCR_MODE environment variable
    # Possible values:
    #   - "new_episodes": Flexible - replays existing, records new HTTP requests
    #   - "all": Fresh start - never replays, re-records everything from scratch (manual only)
    #   - "once" (default): replays existing, errors on a new HTTP request, records a missing cassette file
    #   - "none": Read-only - replays only, never records, errors on new HTTP requests (strict mode)
    record_mode = cassette_record_mode(
        vcr_record_mode(), pe_test=request.node.get_closest_marker(PE_CASSETTE_MARKER) is not None
    )

    # Log VCR configuration for visibility in CI
    logger.info(f"VCR mode: {record_mode} | Test: {request.node.name}")

    # Create VCR instance and use cassette. Custom matchers must be registered on the
    # instance before the cassette is used (match_on names are resolved lazily).
    vcr = vcrpy.VCR(**vcr_config)
    vcr.register_matcher("policy_engine_body", policy_engine_body)

    # Snapshot the cassette so a failing test's recording can be thrown away afterwards.
    # record_on_exception can't do this from inside a fixture — see pytest_runtest_makereport.
    cassette_path = os.path.join(vcr_config["cassette_library_dir"], cassette_name(request))
    contents_before = None
    if os.path.exists(cassette_path):
        with open(cassette_path, "rb") as f:
            contents_before = f.read()

    with vcr.use_cassette(cassette_name(request), record_mode=record_mode):
        yield

    if _test_failed(request):
        _discard_failed_recording(cassette_path, contents_before)


def _preserved_cache_entries():
    """Snapshot the cache entries that must survive a between-test flush.

    Only the PolicyEngine bearer token: it is a credential rather than application state, and
    PolicyEngine issues a limited number of long-life tokens per month. Flushing it between tests
    means a recording run re-authenticates for every test that hits the network, minting one
    30-day token per test.
    """
    from django.core.cache import cache

    from integrations.clients.policyengine.engines import _PE_TOKEN_CACHE_KEY

    value = cache.get(_PE_TOKEN_CACHE_KEY)
    if value is None:
        return []

    # django_redis reports seconds remaining, None for "no expiry", and 0 for a key that is
    # absent or already expired - which the read above can race. Restoring on a 0 would put a
    # dead token back with no expiry at all, so drop it and let the next caller mint one.
    # LocMemCache has no ttl() to consult, so fall back to no expiry and let a 401 evict.
    timeout = None
    if hasattr(cache, "ttl"):
        timeout = cache.ttl(_PE_TOKEN_CACHE_KEY)
        if timeout == 0:
            return []

    return [(_PE_TOKEN_CACHE_KEY, value, timeout)]


@pytest.fixture(autouse=True)
def clear_cache():
    """Start every test with an empty cache, except for preserved credentials.

    LocMemCache gives each process its own cache, so isolation was implicit while
    CI set no REDIS_URL. Against a real Redis the state outlives both the test and
    the run, which makes order-dependent passes and stale-value failures easy to
    introduce. Note this flushes the configured cache database, so pointing
    REDIS_URL at a Redis you also use for development will clear it.

    See ``_preserved_cache_entries`` for what is carried across the flush and why.
    """
    from django.core.cache import cache

    preserved = _preserved_cache_entries()
    cache.clear()
    for key, value, timeout in preserved:
        cache.set(key, value, timeout=timeout)
    yield


@pytest.fixture(autouse=True)
def frozen_screening_date(request: pytest.FixtureRequest) -> Iterator[None]:
    """Give a test that pins no date of its own `TEST_TODAY` rather than the real date.

    `screener.clock.today()` is how eligibility reads the calendar (screen ages, SNAP's month,
    the prior-tax-year warning). On the real date, a test that mixes a fixed year with a
    date-derived age passes for part of the year and fails after New Year or a member's
    birthday. A test's own pin (`reference_date`, or a patch of `screener.clock.today`) wins,
    but only for screens built after it starts: a screen fixes its date on first read, which
    `add_member` does. A test of date-dependent behavior is marked `real_clock`.

    Function-scoped, so `setUpTestData`, `setUpClass` and wider fixtures run before it, on the
    real date: build households in `setUp` or the test. Timestamps (`timezone.now()`) stay
    real, since code compares them with Postgres `NOW()`.
    """
    if request.node.get_closest_marker("real_clock"):
        yield
        return

    from programs.programs.testing_fixtures.clock import TEST_TODAY

    with patch("screener.clock.today", return_value=TEST_TODAY):
        yield


@pytest.fixture(autouse=True)
def pe_versions_offline(request: pytest.FixtureRequest) -> Iterator[None]:
    """Answer PolicyEngine's ``/versions/us`` lookup locally in every non-integration test.

    Building a PE payload without a pinned version asks PolicyEngine which version
    ``current`` is, to decide which version-gated inputs and outputs to send. Unmocked, that
    is a live network call from a unit test, repeated per test because ``clear_cache``
    empties the cached answer; and when PolicyEngine is slow or down the gated fields are
    withheld, so tests asserting them fail for reasons unrelated to the change under test.

    Only that one URL is answered, with ``PE_TEST_VERSION`` as both ``current`` and
    ``frontier``; every other ``requests.get`` passes through, and the cached answer is
    deleted afterwards. A test's own patch of ``versions.requests.get`` is applied on top
    and wins. Integration tests are left alone:
    they replay cassettes and pin their version.
    """
    if request.node.get_closest_marker("integration"):
        yield
        return

    import requests

    from integrations.clients.policyengine import versions
    from programs.programs.testing_fixtures.pe_integration import PE_TEST_VERSION

    real_get = requests.get

    def offline_get(url: str, *args: Any, **kwargs: Any) -> requests.Response:
        if url != versions.PE_VERSIONS_URL:
            return real_get(url, *args, **kwargs)
        response = requests.Response()
        response.status_code = 200
        response.url = url
        response._content = json.dumps({"current": PE_TEST_VERSION, "frontier": PE_TEST_VERSION}).encode()
        return response

    from django.core.cache import cache

    # `new=` installs the plain function, not a MagicMock, so a test can still autospec
    # `requests.get`; its own patch is applied on top and wins.
    with patch.object(versions.requests, "get", new=offline_get):
        yield
    # The fake answer went into the real cache; don't leave it for anything else sharing it.
    cache.delete(versions._PE_VERSIONS_CACHE_KEY)


@pytest.fixture
def integration_requires_token():
    """
    Skip integration test if HUD_API_TOKEN is not available.

    Use this in tests that absolutely require real API credentials:

    @pytest.mark.integration
    def test_something(integration_requires_token):
        # Test code that needs HUD_API_TOKEN
        ...
    """
    has_token = bool(config("HUD_API_TOKEN", default=None))
    if not has_token:
        pytest.skip("HUD_API_TOKEN not set - skipping integration test")


def _requires_hud_token(item) -> bool:
    """Whether an integration test needs real HUD credentials.

    Scoped by test location and by use of the ``integration_requires_token`` fixture rather
    than by the ``integration`` marker, which other integrations (PolicyEngine) also use.
    """
    if HUD_TEST_PATH_FRAGMENT in str(getattr(item, "fspath", "")):
        return True

    return "integration_requires_token" in getattr(item, "fixturenames", ())


def pytest_collection_modifyitems(config, items):
    """
    Skip HUD integration tests when no API token is configured.

    Fork PR workflows do not receive repository secrets, so ``HUD_API_TOKEN`` is
    unset. Unittest TestCase subclasses do not always honor ``pytest_runtest_setup``;
    applying a skip marker at collection time is reliable.

    Only HUD tests are skipped. Integration tests for other services replay from their
    cassettes without credentials, and skipping them here would silently report them as
    green while never running them.
    """
    from decouple import config as decouple_config

    token = decouple_config("HUD_API_TOKEN", default=None)
    if token:
        return
    skip_integration = pytest.mark.skip(reason="HUD_API_TOKEN not set - skipping HUD integration tests")
    for item in items:
        if item.get_closest_marker("integration") and _requires_hud_token(item):
            item.add_marker(skip_integration)
