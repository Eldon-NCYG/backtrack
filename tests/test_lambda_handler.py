"""Tests for the Lambda entry point. No network, no AWS and no real settings.

The file has three parts.

Part 1 tests how the handler loads its settings. Parameter Store is a real boto3 SSM
client whose calls are answered by botocore's Stubber, and the sync's main() is swapped
for a stand-in that records what it was given.

Part 2 tests what the handler does around the sync: the heartbeat ping, and which errors
may leave it. The heartbeat service is faked by replacing requests.get.

Part 3 runs the real main() through the handler, with Spotify faked and S3 stubbed.
"""

import ast
import json
import os
import socket
import sys
import traceback
from pathlib import Path

import boto3
import pytest
import requests
from botocore.exceptions import EndpointConnectionError, NoCredentialsError
from botocore.stub import Stubber

from ingestion import fake_api
from ingestion.api import lambda_handler
from ingestion.api import sync_recently_played as sync
from ingestion.api.lambda_handler import HandlerError, HeartbeatError, SettingsError, SyncFailed

ROOT = Path(__file__).resolve().parents[1]

PREFIX = "/fake/sync"
REGION = "ap-southeast-2"
BUCKET = "fake-raw-bucket"
PING_URL = "https://heartbeat.example.test/ping/fake-heartbeat-id"
# What Parameter Store holds: each parameter's name after the prefix, and its value.
VALUES = {
    "spotify_client_id": "fake-client-id",
    "spotify_client_secret": "fake-client-secret",
    "spotify_refresh_token": "fake-refresh-token",
    "heartbeat_url": PING_URL,
}
NAMES = [f"{PREFIX}/{leaf}" for leaf in VALUES]
# The settings the sync reads, and the parameter each one comes from.
SPOTIFY_SETTINGS = {
    "SPOTIFY_CLIENT_ID": "spotify_client_id",
    "SPOTIFY_CLIENT_SECRET": "spotify_client_secret",
    "SPOTIFY_REFRESH_TOKEN": "spotify_refresh_token",
}
ACCESS_TOKEN = "fake-access-token"
# The kind of text AWS puts in an error message. None of it may reach the log.
AWS_MESSAGE = (
    "User: arn:aws:sts::000000000000:assumed-role/fake-sync/run is not authorized to "
    f"perform: ssm:GetParameters on resource: arn:aws:ssm:{REGION}:000000000000:parameter{PREFIX}"
)
# No value, no part of the heartbeat URL, and nothing an AWS message would give away.
NEVER_SHOWN = (
    *VALUES.values(),
    "heartbeat.example.test",
    "fake-heartbeat-id",
    ACCESS_TOKEN,
    BUCKET,
    "arn:aws",
    "000000000000",
    "not authorized",
)

SYNC_FAILED = "The sync failed. Its own line, just above this one in the log, says why."
PING_FAILED = "The plays are saved, but the heartbeat ping failed 3 times. Last result: {}."
S3_OK_LINE = "Sync ok: saved 1 response.\n"

# The handler's own client factory, kept so one test can look at the client it builds.
REAL_SSM_CLIENT = lambda_handler.ssm_client


@pytest.fixture(autouse=True)
def in_lambda(monkeypatch, tmp_path):
    """The environment the function runs in, with nothing of this machine's AWS setup.

    What Terraform will set (the prefix, the target, the bucket), what the Lambda runtime
    sets (its region, the function's name), and no Spotify setting: those come from
    Parameter Store. Fake keys end boto3's search for a sign-in, as in the sync's tests.
    """
    monkeypatch.chdir(tmp_path)
    for name in ("CI", "GITHUB_ACTIONS", "RAW_ROOT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "fake-sync")
    monkeypatch.setenv("AWS_REGION", REGION)
    monkeypatch.setenv("PARAMETER_PREFIX", PREFIX)
    monkeypatch.setenv("SYNC_TARGET", "s3")
    monkeypatch.setenv("RAW_BUCKET", BUCKET)
    for name in SPOTIFY_SETTINGS:
        # Set, then removed. The handler writes these itself, and monkeypatch only puts
        # back a variable it has changed: this way the handler's values never outlive a test.
        monkeypatch.setenv(name, "left over from another test")
        monkeypatch.delenv(name)
    for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", os.devnull)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", os.devnull)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "fake")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "fake")


@pytest.fixture(autouse=True)
def nothing_real(monkeypatch):
    """Every way out of the handler is shut unless a test opens it with a fake."""

    def refuse(*args, **kwargs):
        raise AssertionError("A test reached for the real thing.")

    monkeypatch.setattr(requests, "get", refuse)
    monkeypatch.setattr(requests, "post", refuse)
    monkeypatch.setattr(lambda_handler, "ssm_client", refuse)
    monkeypatch.setattr(sync, "s3_client", refuse)
    # And under all of those: no connection can be opened, whatever asks for one.
    monkeypatch.setattr(socket.socket, "connect", refuse)
    # The pause between two tries of the ping.
    monkeypatch.setattr(lambda_handler.time, "sleep", lambda seconds: None)


@pytest.fixture
def order():
    """What happened, in order: `parameters`, `sync` and `ping`, as each fake is reached."""
    return []


class StubbedParameters:
    """Parameter Store as a real boto3 SSM client that can't reach AWS.

    Tests queue the answer it gives. .calls holds the parameters of every get_parameters
    call, in order. .regions holds the region each time the handler asked for a client.
    """

    def __init__(self, order: list):
        self.client = boto3.client(
            "ssm", region_name=REGION, aws_access_key_id="fake", aws_secret_access_key="fake"
        )
        self.calls: list[dict] = []
        self.regions: list[str] = []

        def record(params, **_):
            self.calls.append(dict(params))
            order.append("parameters")

        self.client.meta.events.register_first("provide-client-params.ssm.GetParameters", record)
        self.stubber = Stubber(self.client)
        self.stubber.activate()

    def holds(self, values: dict | None = None, missing: tuple = (), prefix: str = PREFIX) -> None:
        """Answer with these values. A name in `missing` comes back as one AWS doesn't have."""
        values = VALUES if values is None else values
        answer: dict = {
            "Parameters": [
                {"Name": f"{prefix}/{leaf}", "Type": "SecureString", "Value": value}
                for leaf, value in values.items()
                if leaf not in missing
            ]
        }
        if missing:
            answer["InvalidParameters"] = [f"{prefix}/{leaf}" for leaf in missing]
        self.stubber.add_response("get_parameters", answer)

    def refuses(self, code: str, status: int = 400) -> None:
        self.stubber.add_client_error(
            "get_parameters",
            service_error_code=code,
            service_message=AWS_MESSAGE,
            http_status_code=status,
        )


@pytest.fixture
def parameters(monkeypatch, order):
    """Swap the handler's SSM client for a stubbed one."""
    stubbed = StubbedParameters(order)

    def ssm_client(region):
        stubbed.regions.append(region)
        return stubbed.client

    monkeypatch.setattr(lambda_handler, "ssm_client", ssm_client)
    yield stubbed
    stubbed.stubber.deactivate()
    # An answer a test queued and the handler never asked for is a read that didn't happen.
    stubbed.stubber.assert_no_pending_responses()


class FakeSync:
    """Stands in for the sync's main(). .started holds the environment it saw, once per run."""

    def __init__(self, order: list):
        self.order = order
        self.started: list[dict] = []
        self.ends_with: BaseException | None = None  # raised by main(), as sys.exit(1) would be

    def main(self) -> None:
        self.order.append("sync")
        self.started.append(dict(os.environ))
        if self.ends_with is not None:
            raise self.ends_with


@pytest.fixture
def the_sync(monkeypatch, order):
    """Swap the sync's main() for one that does nothing but record that it ran."""
    fake = FakeSync(order)
    monkeypatch.setattr(sync, "main", fake.main)
    return fake


class FakeResponse:
    """Just enough of requests.Response for the handler and the sync."""

    def __init__(self, status_code: int, body=None):
        self.status_code = status_code
        self.headers: dict = {}
        self.content = body if isinstance(body, bytes) else json.dumps(body).encode()

    def json(self):
        return json.loads(self.content)


class FakeHeartbeat:
    """The heartbeat service. .answers are given one per ping; after the last, each ping is a 200.

    An answer that is an exception is raised, as requests would raise it. .pings holds
    every request made, and .environments the environment at the moment of each.
    """

    def __init__(self, order: list):
        self.order = order
        self.answers: list = []
        self.pings: list[tuple[str, dict]] = []
        self.environments: list[dict] = []

    def get(self, url, **kwargs):
        self.order.append("ping")
        self.pings.append((url, kwargs))
        self.environments.append(dict(os.environ))
        answer = self.answers.pop(0) if self.answers else FakeResponse(200)
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def heartbeat(monkeypatch, order):
    """Swap requests.get, as the handler reaches it, for the fake heartbeat service."""
    fake = FakeHeartbeat(order)
    monkeypatch.setattr(lambda_handler.requests, "get", fake.get)
    return fake


ONE_PING = [(PING_URL, {"timeout": 10})]


def shown_to_the_runtime(problem: BaseException) -> str:
    """All Python would print for an error: its message, its frames, and any error chained to it."""
    return "".join(traceback.format_exception(problem))


def assert_nothing_secret_in(*texts: str) -> None:
    for text in texts:
        for secret in NEVER_SHOWN:
            assert secret not in text


# Part 1: loading the settings.


class TestSettings:
    def test_the_four_parameters_are_read_in_one_decrypted_call(
        self, parameters, the_sync, heartbeat
    ):
        parameters.holds()

        lambda_handler.handler({}, None)

        assert parameters.calls == [{"Names": NAMES, "WithDecryption": True}]
        assert parameters.regions == [REGION]

    def test_the_spotify_values_are_in_the_environment_before_the_sync_starts(
        self, parameters, the_sync, heartbeat
    ):
        parameters.holds()

        lambda_handler.handler({}, None)

        (seen,) = the_sync.started
        assert {name: seen.get(name) for name in SPOTIFY_SETTINGS} == {
            "SPOTIFY_CLIENT_ID": "fake-client-id",
            "SPOTIFY_CLIENT_SECRET": "fake-client-secret",
            "SPOTIFY_REFRESH_TOKEN": "fake-refresh-token",
        }

    def test_the_heartbeat_url_is_never_in_the_environment(self, parameters, the_sync, heartbeat):
        parameters.holds()

        lambda_handler.handler({}, None)

        # Not when the sync starts, not when the ping is sent, and not afterwards.
        environments = [*the_sync.started, *heartbeat.environments, dict(os.environ)]
        assert len(environments) == 3
        for environment in environments:
            assert all("heartbeat" not in name.lower() for name in environment)
            assert all("heartbeat.example.test" not in value for value in environment.values())

    def test_the_sync_is_given_nothing_but_its_three_settings(
        self, parameters, the_sync, heartbeat
    ):
        before = dict(os.environ)
        parameters.holds()

        lambda_handler.handler({}, None)

        (seen,) = the_sync.started
        assert set(seen) - set(before) == set(SPOTIFY_SETTINGS)
        assert {name: seen[name] for name in before} == before

    @pytest.mark.parametrize("prefix", ["/fake/sync", "/fake/sync/", "/fake/sync//"])
    def test_a_prefix_with_or_without_a_closing_slash_builds_the_same_names(
        self, parameters, the_sync, heartbeat, monkeypatch, prefix
    ):
        monkeypatch.setenv("PARAMETER_PREFIX", prefix)
        parameters.holds()

        lambda_handler.handler({}, None)

        assert parameters.calls[0]["Names"] == [
            "/fake/sync/spotify_client_id",
            "/fake/sync/spotify_client_secret",
            "/fake/sync/spotify_refresh_token",
            "/fake/sync/heartbeat_url",
        ]

    def test_spaces_around_a_value_are_dropped_before_it_is_used(
        self, parameters, the_sync, heartbeat
    ):
        padded = {leaf: f" {value}\n" for leaf, value in VALUES.items()}
        parameters.holds(padded)

        lambda_handler.handler({}, None)

        assert the_sync.started[0]["SPOTIFY_REFRESH_TOKEN"] == "fake-refresh-token"
        assert heartbeat.pings == ONE_PING

    @pytest.mark.parametrize("leaf", list(VALUES))
    def test_a_parameter_aws_does_not_have_is_named_and_nothing_else_runs(
        self, parameters, the_sync, heartbeat, capsys, leaf
    ):
        parameters.holds(missing=(leaf,))

        with pytest.raises(SettingsError) as raised:
            lambda_handler.handler({}, None)

        assert str(raised.value) == f"Missing or empty in Parameter Store: {leaf}."
        assert the_sync.started == [] and heartbeat.pings == []
        printed = capsys.readouterr()
        assert printed.out == "" and printed.err == ""
        assert_nothing_secret_in(shown_to_the_runtime(raised.value))

    @pytest.mark.parametrize("leaf", list(VALUES))
    @pytest.mark.parametrize("empty", ["", "   ", "\n"])
    def test_a_parameter_that_is_empty_is_named_and_nothing_else_runs(
        self, parameters, the_sync, heartbeat, capsys, leaf, empty
    ):
        parameters.holds({**VALUES, leaf: empty})

        with pytest.raises(SettingsError) as raised:
            lambda_handler.handler({}, None)

        assert str(raised.value) == f"Missing or empty in Parameter Store: {leaf}."
        assert the_sync.started == [] and heartbeat.pings == []
        printed = capsys.readouterr()
        assert printed.out == "" and printed.err == ""
        assert_nothing_secret_in(shown_to_the_runtime(raised.value))

    def test_every_parameter_that_is_missing_is_named_at_once(
        self, parameters, the_sync, heartbeat
    ):
        parameters.holds({**VALUES, "spotify_client_secret": " "}, missing=("heartbeat_url",))

        with pytest.raises(SettingsError) as raised:
            lambda_handler.handler({}, None)

        assert str(raised.value) == (
            "Missing or empty in Parameter Store: spotify_client_secret, heartbeat_url."
        )

    def test_a_setting_is_not_handed_to_the_sync_when_another_is_missing(
        self, parameters, the_sync, heartbeat
    ):
        parameters.holds(missing=("heartbeat_url",))

        with pytest.raises(SettingsError):
            lambda_handler.handler({}, None)

        assert all(name not in os.environ for name in SPOTIFY_SETTINGS)

    def test_a_parameter_under_another_prefix_does_not_count(self, parameters, the_sync, heartbeat):
        parameters.holds(prefix="/some/other")

        with pytest.raises(SettingsError) as raised:
            lambda_handler.handler({}, None)

        assert str(raised.value) == (
            "Missing or empty in Parameter Store: spotify_client_id, spotify_client_secret, "
            "spotify_refresh_token, heartbeat_url."
        )
        assert the_sync.started == []

    @pytest.mark.parametrize("name", ["PARAMETER_PREFIX", "AWS_REGION"])
    @pytest.mark.parametrize("value", [None, "", "   "])
    def test_a_missing_function_setting_is_named_and_aws_is_never_asked(
        self, parameters, the_sync, heartbeat, monkeypatch, capsys, name, value
    ):
        if value is None:
            monkeypatch.delenv(name)
        else:
            monkeypatch.setenv(name, value)

        with pytest.raises(SettingsError) as raised:
            lambda_handler.handler({}, None)

        assert str(raised.value) == f"{name} is not set on the function."
        assert parameters.calls == [] and parameters.regions == []
        assert the_sync.started == [] and heartbeat.pings == []
        printed = capsys.readouterr()
        assert printed.out == "" and printed.err == ""

    def test_a_refusal_from_aws_gives_only_its_short_code(
        self, parameters, the_sync, heartbeat, capsys
    ):
        parameters.refuses("AccessDeniedException")

        with pytest.raises(SettingsError) as raised:
            lambda_handler.handler({}, None)

        assert str(raised.value) == "Could not read the parameters (AccessDeniedException)."
        assert the_sync.started == [] and heartbeat.pings == []
        printed = capsys.readouterr()
        assert printed.out == "" and printed.err == ""
        assert_nothing_secret_in(shown_to_the_runtime(raised.value))
        assert PREFIX not in shown_to_the_runtime(raised.value)

    @pytest.mark.parametrize(
        "problem",
        [
            NoCredentialsError(),
            EndpointConnectionError(endpoint_url="https://ssm.fake.example/000000000000"),
        ],
        ids=["no sign-in", "no connection"],
    )
    def test_no_answer_from_aws_gives_only_the_kind_of_failure(
        self, the_sync, heartbeat, monkeypatch, capsys, problem
    ):
        class Client:
            def get_parameters(self, **kwargs):
                raise problem

        monkeypatch.setattr(lambda_handler, "ssm_client", lambda region: Client())

        with pytest.raises(SettingsError) as raised:
            lambda_handler.handler({}, None)

        assert str(raised.value) == f"Could not read the parameters ({type(problem).__name__})."
        assert the_sync.started == [] and heartbeat.pings == []
        printed = capsys.readouterr()
        assert printed.out == "" and printed.err == ""
        assert_nothing_secret_in(shown_to_the_runtime(raised.value))

    def test_a_client_that_cannot_be_built_gives_only_the_kind_of_failure(
        self, the_sync, heartbeat, monkeypatch
    ):
        def no_client(region):
            raise NoCredentialsError()

        monkeypatch.setattr(lambda_handler, "ssm_client", no_client)

        with pytest.raises(SettingsError) as raised:
            lambda_handler.handler({}, None)

        assert str(raised.value) == "Could not read the parameters (NoCredentialsError)."
        assert the_sync.started == []

    def test_the_ssm_client_retries_three_times_in_all_and_never_waits_long(self):
        client = REAL_SSM_CLIENT(REGION)

        config = client.meta.config
        assert client.meta.service_model.service_name == "ssm"
        assert client.meta.region_name == REGION
        assert config.retries["mode"] == "standard"
        assert config.retries["total_max_attempts"] == 3
        assert config.connect_timeout == 5
        assert config.read_timeout == 10


# Part 2: around the sync.


class TestTheSyncAndTheHeartbeat:
    def test_a_good_sync_is_followed_by_exactly_one_ping_with_a_timeout(
        self, parameters, the_sync, heartbeat
    ):
        parameters.holds()

        assert lambda_handler.handler({}, None) is None

        assert len(the_sync.started) == 1
        assert heartbeat.pings == ONE_PING

    def test_the_parameters_come_first_then_the_sync_then_the_ping(
        self, parameters, the_sync, heartbeat, order
    ):
        parameters.holds()

        lambda_handler.handler({}, None)

        assert order == ["parameters", "sync", "ping"]

    def test_the_handler_prints_nothing_of_its_own(self, parameters, the_sync, heartbeat, capsys):
        parameters.holds()

        lambda_handler.handler({"anything": "at all"}, object())

        printed = capsys.readouterr()
        assert printed.out == "" and printed.err == ""

    @pytest.mark.parametrize("code", [1, 2, "a reason given as text"])
    def test_a_failed_sync_raises_in_fixed_words_and_sends_no_ping(
        self, parameters, the_sync, heartbeat, capsys, code
    ):
        parameters.holds()
        the_sync.ends_with = SystemExit(code)

        with pytest.raises(SyncFailed) as raised:
            lambda_handler.handler({}, None)

        assert str(raised.value) == SYNC_FAILED
        assert heartbeat.pings == []
        # Nothing chained for the runtime to print, and nothing more said about why:
        # main() has already printed its one line.
        assert raised.value.__cause__ is None and raised.value.__suppress_context__
        assert "SystemExit" not in shown_to_the_runtime(raised.value)
        printed = capsys.readouterr()
        assert printed.out == "" and printed.err == ""

    @pytest.mark.parametrize("code", [0, None])
    def test_a_sync_that_exits_cleanly_counts_as_a_good_one(
        self, parameters, the_sync, heartbeat, code
    ):
        parameters.holds()
        the_sync.ends_with = SystemExit(code)

        lambda_handler.handler({}, None)

        assert heartbeat.pings == ONE_PING

    @pytest.mark.parametrize("status", [200, 201, 204, 299])
    def test_any_2xx_answer_to_the_ping_is_a_good_one(
        self, parameters, the_sync, heartbeat, status
    ):
        parameters.holds()
        heartbeat.answers = [FakeResponse(status)]

        lambda_handler.handler({}, None)

        assert heartbeat.pings == ONE_PING

    @pytest.mark.parametrize(
        ("answer", "last"),
        [
            (FakeResponse(503), "HTTP 503"),
            (FakeResponse(404), "HTTP 404"),
            (FakeResponse(302), "HTTP 302"),
            (requests.ConnectTimeout(f"Connection to {PING_URL} timed out"), "ConnectTimeout"),
            (requests.ReadTimeout(f"Read timed out: {PING_URL}"), "ReadTimeout"),
            (requests.ConnectionError(f"Max retries with url: {PING_URL}"), "ConnectionError"),
            (requests.exceptions.InvalidURL(f"Invalid URL {PING_URL!r}"), "InvalidURL"),
        ],
        ids=["503", "404", "302", "connect timeout", "read timeout", "no connection", "bad url"],
    )
    def test_a_failed_ping_is_tried_three_times_then_raises_without_the_url(
        self, parameters, the_sync, heartbeat, capsys, answer, last
    ):
        parameters.holds()
        heartbeat.answers = [answer, answer, answer]

        with pytest.raises(HeartbeatError) as raised:
            lambda_handler.handler({}, None)

        assert heartbeat.pings == ONE_PING * 3
        assert str(raised.value) == PING_FAILED.format(last)
        # The requests error holds the URL in its text. It is not chained to what is
        # raised, so the runtime has nothing of it to print.
        assert raised.value.__cause__ is None and raised.value.__context__ is None
        assert_nothing_secret_in(shown_to_the_runtime(raised.value))
        printed = capsys.readouterr()
        assert printed.out == "" and printed.err == ""

    @pytest.mark.parametrize("failures", [1, 2])
    @pytest.mark.parametrize(
        "failure",
        [FakeResponse(500), requests.ConnectTimeout(f"Connection to {PING_URL} timed out")],
        ids=["500", "timeout"],
    )
    def test_a_ping_that_works_on_a_later_try_is_a_good_run(
        self, parameters, the_sync, heartbeat, capsys, failures, failure
    ):
        parameters.holds()
        heartbeat.answers = [failure] * failures + [FakeResponse(200)]

        lambda_handler.handler({}, None)

        assert heartbeat.pings == ONE_PING * (failures + 1)
        printed = capsys.readouterr()
        assert printed.out == "" and printed.err == ""

    def test_the_ping_waits_two_seconds_between_tries_and_not_after_the_last(
        self, parameters, the_sync, heartbeat, monkeypatch
    ):
        waits = []
        monkeypatch.setattr(lambda_handler.time, "sleep", waits.append)
        parameters.holds()
        heartbeat.answers = [FakeResponse(503)] * 3

        with pytest.raises(HeartbeatError):
            lambda_handler.handler({}, None)

        assert waits == [2, 2]

    def test_a_second_invocation_reads_the_parameters_again_and_uses_what_it_finds(
        self, parameters, the_sync, heartbeat
    ):
        # Lambda keeps the process between invocations, and with it os.environ. A value
        # changed in Parameter Store must still be the one the next run uses.
        new_url = "https://heartbeat.example.test/ping/fake-second-id"
        parameters.holds()
        parameters.holds(
            {**VALUES, "spotify_refresh_token": "fake-newer-token", "heartbeat_url": new_url}
        )

        lambda_handler.handler({}, None)
        lambda_handler.handler({}, None)

        assert len(parameters.calls) == 2
        first, second = the_sync.started
        assert first["SPOTIFY_REFRESH_TOKEN"] == "fake-refresh-token"
        assert second["SPOTIFY_REFRESH_TOKEN"] == "fake-newer-token"
        assert [url for url, _ in heartbeat.pings] == [PING_URL, new_url]

    def test_a_parameter_that_goes_missing_stops_the_next_run_using_the_old_value(
        self, parameters, the_sync, heartbeat
    ):
        parameters.holds()
        parameters.holds(missing=("spotify_refresh_token",))

        lambda_handler.handler({}, None)
        with pytest.raises(SettingsError):
            lambda_handler.handler({}, None)

        assert len(the_sync.started) == 1 and len(heartbeat.pings) == 1

    def test_the_sync_is_not_run_again_when_the_ping_fails(self, parameters, the_sync, heartbeat):
        parameters.holds()
        heartbeat.answers = [FakeResponse(503)] * 3

        with pytest.raises(HeartbeatError):
            lambda_handler.handler({}, None)

        assert len(the_sync.started) == 1


class TestWhatMayLeaveTheHandler:
    def test_each_of_its_errors_is_a_handler_error(self):
        for kind in (SettingsError, SyncFailed, HeartbeatError):
            assert issubclass(kind, HandlerError)
        # And not a SyncError: main() would catch that and print its text.
        assert not issubclass(HandlerError, sync.SyncError)

    @pytest.mark.parametrize("stage", ["parameters", "sync", "ping"])
    def test_an_error_nobody_planned_for_leaves_as_the_handlers_own_with_only_its_kind(
        self, parameters, the_sync, heartbeat, monkeypatch, capsys, stage
    ):
        def broken(*args, **kwargs):
            raise RuntimeError(f"something with fake-client-secret and {PING_URL} in it")

        if stage == "parameters":
            monkeypatch.setattr(lambda_handler, "ssm_client", broken)
        else:
            parameters.holds()
        if stage == "sync":
            monkeypatch.setattr(sync, "main", broken)
        if stage == "ping":
            monkeypatch.setattr(lambda_handler.requests, "get", broken)

        with pytest.raises(HandlerError) as raised:
            lambda_handler.handler({}, None)

        assert type(raised.value) is HandlerError
        assert str(raised.value) == "Unexpected RuntimeError in the handler."
        # The first error's text can't be vouched for, so the runtime is shown none of it.
        assert raised.value.__cause__ is None and raised.value.__suppress_context__
        shown = shown_to_the_runtime(raised.value)
        assert "something with" not in shown
        assert_nothing_secret_in(shown)
        printed = capsys.readouterr()
        assert printed.out == "" and printed.err == ""
        if stage != "ping":
            assert heartbeat.pings == []

    def test_an_answer_from_aws_in_a_shape_nobody_planned_for_is_wrapped_too(
        self, the_sync, heartbeat, monkeypatch
    ):
        class Client:
            def get_parameters(self, **kwargs):
                return {"Parameters": [{"Name": NAMES[0], "Value": None}, "not a parameter"]}

        monkeypatch.setattr(lambda_handler, "ssm_client", lambda region: Client())

        with pytest.raises(HandlerError) as raised:
            lambda_handler.handler({}, None)

        assert str(raised.value) == "Unexpected AttributeError in the handler."
        assert_nothing_secret_in(shown_to_the_runtime(raised.value))
        assert the_sync.started == [] and heartbeat.pings == []


def imported_by(path: Path) -> set[str]:
    """The first part of every module a file imports, wherever in the file the import is."""
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "a relative import"
            found.add(node.module.split(".")[0])
    return found


def test_the_handler_imports_only_what_the_package_holds():
    # The zip holds the standard library's runtime, the lambda group and ingestion/. A
    # new import here would fail in Lambda and pass on my laptop, where everything is installed.
    allowed = {"boto3", "botocore", "requests", "ingestion"}

    imports = imported_by(ROOT / "ingestion" / "api" / "lambda_handler.py")

    assert imports - set(sys.stdlib_module_names) <= allowed
    assert {"boto3", "requests", "ingestion"} <= imports


def test_importing_the_handler_does_nothing_but_define_it():
    tree = ast.parse((ROOT / "ingestion" / "api" / "lambda_handler.py").read_text())

    for node in tree.body:
        is_docstring = isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        assert is_docstring or isinstance(
            node, ast.Import | ast.ImportFrom | ast.Assign | ast.FunctionDef | ast.ClassDef
        )
        if isinstance(node, ast.Assign):
            # A constant: nothing is called, so nothing can reach AWS when Lambda loads the file.
            assert not any(isinstance(inner, ast.Call) for inner in ast.walk(node))


# Part 3: the real main(), through the handler.


def a_real_shaped_body() -> bytes:
    """One full fake response, 50 plays, as the bytes Spotify would send."""
    _, response = fake_api.build_responses(seed=1, days=7)[100]
    assert len(response["items"]) == 50
    return json.dumps(response).encode()


class FakeSpotify:
    """Spotify's token and recently-played endpoints. No playlist can be read."""

    def __init__(self):
        self.token = FakeResponse(200, {"access_token": ACCESS_TOKEN})
        self.plays = FakeResponse(200, a_real_shaped_body())
        self.posts: list[tuple[str, dict]] = []
        self.gets: list[tuple[str, dict]] = []


@pytest.fixture
def spotify(monkeypatch, heartbeat):
    """Fake Spotify beside the fake heartbeat. requests.get serves both, told apart by address."""
    fake = FakeSpotify()

    def post(url, **kwargs):
        fake.posts.append((url, kwargs))
        return fake.token

    def get(url, **kwargs):
        if url == sync.RECENTLY_PLAYED_URL:
            fake.gets.append((url, kwargs))
            return fake.plays
        if url.startswith(sync.PLAYLIST_URL):
            return FakeResponse(404, {"error": {"status": 404, "message": "Resource not found"}})
        return heartbeat.get(url, **kwargs)

    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(requests, "get", get)
    return fake


class StubbedS3:
    """A real boto3 S3 client that can't reach AWS. .puts holds every put_object call."""

    def __init__(self, order: list):
        self.client = boto3.client(
            "s3", region_name=REGION, aws_access_key_id="fake", aws_secret_access_key="fake"
        )
        self.puts: list[dict] = []

        def record(params, **_):
            self.puts.append(dict(params))
            order.append("upload")

        self.client.meta.events.register_first("provide-client-params.s3.PutObject", record)
        self.stubber = Stubber(self.client)
        self.stubber.activate()

    def saves(self) -> None:
        self.stubber.add_response("put_object", {"ETag": '"fake-etag"'})


@pytest.fixture
def s3(monkeypatch, order):
    """Swap the sync's S3 client for a stubbed one."""
    stubbed = StubbedS3(order)
    monkeypatch.setattr(sync, "s3_client", lambda region: stubbed.client)
    yield stubbed
    stubbed.stubber.deactivate()
    stubbed.stubber.assert_no_pending_responses()


class TestEndToEnd:
    def test_a_good_run_uploads_the_plays_prints_the_syncs_one_line_and_pings_once(
        self, parameters, spotify, s3, heartbeat, order, capsys
    ):
        parameters.holds()
        s3.saves()

        lambda_handler.handler({}, None)

        # The values from Parameter Store are the ones Spotify was sent.
        (_, token_request), (_, plays_request) = spotify.posts[0], spotify.gets[0]
        assert token_request["auth"] == ("fake-client-id", "fake-client-secret")
        assert token_request["data"]["refresh_token"] == "fake-refresh-token"
        assert plays_request["headers"] == {"Authorization": f"Bearer {ACCESS_TOKEN}"}
        # The plays went to the bucket as delivered, with a write that can't replace.
        (put,) = s3.puts
        assert put["Bucket"] == BUCKET
        assert put["Key"].startswith("raw/spotify_api/recently_played/dt=")
        assert put["Body"] == spotify.plays.content
        assert put["IfNoneMatch"] == "*"
        # One ping, after the upload, and the log holds the sync's line and nothing else.
        assert heartbeat.pings == ONE_PING
        assert order == ["parameters", "upload", "ping"]
        printed = capsys.readouterr()
        assert printed.out == S3_OK_LINE
        assert printed.err == ""

    def test_a_run_spotify_refuses_prints_the_syncs_reason_raises_and_sends_no_ping(
        self, parameters, spotify, s3, heartbeat, capsys
    ):
        parameters.holds()
        spotify.token = FakeResponse(400, {"error": "invalid_grant"})

        with pytest.raises(SyncFailed) as raised:
            lambda_handler.handler({}, None)

        assert str(raised.value) == SYNC_FAILED
        assert s3.puts == [] and heartbeat.pings == []
        printed = capsys.readouterr()
        assert printed.out == ""
        assert printed.err == (
            "Sync failed: Spotify refused the refresh token (invalid_grant). Run `make auth`.\n"
        )
        assert_nothing_secret_in(printed.err, shown_to_the_runtime(raised.value))

    def test_a_bug_in_the_sync_prints_one_short_line_and_no_frames(
        self, parameters, spotify, s3, heartbeat, capsys, monkeypatch
    ):
        # Only AWS_LAMBDA_FUNCTION_NAME says this isn't my laptop: no CI variable is set.
        assert "CI" not in os.environ and "GITHUB_ACTIONS" not in os.environ
        parameters.holds()

        def broken(*args):
            raise RuntimeError(f"something with {ACCESS_TOKEN} in it")

        monkeypatch.setattr(sync, "land", broken)

        with pytest.raises(SyncFailed):
            lambda_handler.handler({}, None)

        assert heartbeat.pings == []
        printed = capsys.readouterr()
        assert printed.out == ""
        assert printed.err == "Sync failed: unexpected RuntimeError.\n"

    def test_a_missing_bucket_setting_fails_in_the_syncs_words_before_spotify_is_called(
        self, parameters, spotify, s3, heartbeat, capsys, monkeypatch
    ):
        monkeypatch.delenv("RAW_BUCKET")
        parameters.holds()

        with pytest.raises(SyncFailed):
            lambda_handler.handler({}, None)

        assert spotify.posts == [] and heartbeat.pings == []
        assert capsys.readouterr().err.startswith("Sync failed: RAW_BUCKET is not set.")
