from __future__ import annotations

import argparse
import ast
from contextlib import redirect_stderr, redirect_stdout
import copy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import Mock, patch


TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR.parent))
sys.path.insert(0, str(TESTS_DIR))

from runpodkit import RunPodError, RunPodTimeoutError, __version__, cli
import helpers
from helpers import http_error, json_response, load_fixture


class CliTests(helpers.OfflineTestCase):
    KEY = "offline-cli-api-key"
    BASE = "https://api.runpod.io/v2"

    def setUp(self) -> None:
        super().setUp()
        env = patch.dict(os.environ, {"RUNPOD_API_KEY": self.KEY}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.running = load_fixture("pod_running.json")
        self.exited = load_fixture("pod_exited.json")
        self.pod = dict(self.running, env={"SECRET_TOKEN": "s3cr3t"})

    def invoke(self, argv: list[str], stdin: str = "") -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr), patch("sys.stdin", io.StringIO(stdin)):
            code = cli.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def assert_json(self, result: tuple[int, str, str], expected: object,
                    code: int = 0) -> None:
        self.assertEqual(result, (code, json.dumps(expected, indent=2) + "\n", ""))

    def assert_error(self, result: tuple[int, str, str], code: int = 1,
                     stdout: str = "") -> str:
        actual_code, actual_stdout, stderr = result
        self.assertEqual(actual_code, code)
        self.assertEqual(actual_stdout, stdout)
        self.assertEqual(len(stderr.splitlines()), 1)
        self.assertTrue(stderr.startswith("runpodkit: "), stderr)
        self.assertTrue(stderr.endswith("\n"))
        self.assertNotIn("Traceback", stderr)
        self.assertNotIn(self.KEY, actual_stdout + stderr)
        return stderr

    def assert_http(self, http: helpers.FakeUrlopen, method: str, path: str,
                    body: object = None) -> None:
        self.assertEqual(len(http.calls), 1)
        self.assertEqual(http.outcomes, [])
        self.assertEqual(http.calls[0]["method"], method)
        self.assertEqual(http.calls[0]["full_url"], self.BASE + path)
        self.assertEqual(http.calls[0]["body"], body)

    def body_file(self, content: str) -> str:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "body.json"
        path.write_text(content, encoding="utf-8")
        return str(path)

    def test_get_strips_env(self) -> None:
        http = self.mock_http([json_response(self.pod)])
        self.assert_json(self.invoke(["get", "p"]), self.running)
        self.assert_http(http, "GET", "/pods/p")

    def test_list_strips_env(self) -> None:
        http = self.mock_http([json_response({"pods": [self.pod, self.pod]})])
        result = self.invoke(["list"])
        self.assert_json(result, [self.running, self.running])
        self.assertNotIn("s3cr3t", result[1])
        self.assert_http(http, "GET", "/pods")

    def test_start_strips_env(self) -> None:
        http = self.mock_http([json_response(self.pod)])
        self.assert_json(self.invoke(["start", "p"]), self.running)
        self.assert_http(http, "POST", "/pods/p/action", {"action": "start"})

    def test_create_strips_env(self) -> None:
        body = {"name": "job"}
        http = self.mock_http([json_response({"pods": []}), json_response(self.pod, 201)])
        path = self.body_file(json.dumps(body))
        self.assert_json(self.invoke(["create", "--body", path]), self.running)
        # create() snapshots same-name pods (GET /pods) before its one POST
        self.assertEqual([c["method"] for c in http.calls], ["GET", "POST"])
        self.assertEqual(http.outcomes, [])
        self.assertEqual(http.calls[1]["full_url"], self.BASE + "/pods")
        self.assertEqual(http.calls[1]["body"], body)

    def test_with_env_keeps_env_on_every_pod_json_command(self) -> None:
        commands = [["list"], ["get", "p"], ["wait-status", "p", "RUNNING"],
                    ["start", "p"], ["stop", "p"], ["restart", "p"],
                    ["create", "--body", "-"]]
        for argv in commands:
            with self.subTest(command=argv[0]):
                response = {"pods": [self.pod]} if argv[0] == "list" else self.pod
                snapshot = [json_response({"pods": []})] if argv[0] == "create" else []
                http = self.mock_http(snapshot + [json_response(response)])
                result = self.invoke(argv + ["--with-env"], '{"name": "job"}')
                self.assert_json(result, [self.pod] if argv[0] == "list" else self.pod)
                self.assertIn("s3cr3t", result[1])
                self.assertEqual(len(http.calls), 2 if argv[0] == "create" else 1)
                self.assertEqual(http.outcomes, [])

    def test_emit_json_does_not_mutate_input(self) -> None:
        original = copy.deepcopy(self.pod)
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            cli._emit_json([self.pod], with_env=False)
        self.assertEqual(self.pod, original)
        self.assertEqual(json.loads(stdout.getvalue()), [self.running])

    def test_emit_json_only_removes_top_level_pod_env(self) -> None:
        pod = dict(self.pod, nested={"env": "preserved"})
        http = self.mock_http([json_response(pod)])
        self.assert_json(self.invoke(["get", "p"]), dict(self.running, nested={"env": "preserved"}))
        self.assert_http(http, "GET", "/pods/p")

    def test_state_stdin_running_subprocess_without_key(self) -> None:
        env = dict(os.environ, PYTHONPATH=str(TESTS_DIR.parent))
        env.pop("RUNPOD_API_KEY", None)
        result = subprocess.run(
            [sys.executable, "-m", "runpodkit", "state", "-"],
            input=json.dumps(self.running), text=True, capture_output=True,
            env=env, cwd=tempfile.gettempdir(), timeout=10,
        )
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "RUNNING\n", ""))

    def test_state_stdin_never_constructs_client(self) -> None:
        with patch.dict(os.environ, {}, clear=True), patch.object(cli, "RunPod") as client:
            self.assertEqual(self.invoke(["state", "-"], json.dumps(self.running)),
                             (0, "RUNNING\n", ""))
            client.assert_not_called()

    def test_state_stdin_garbage_is_notfound(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(self.invoke(["state", "-"], "garbage"), (0, "NOTFOUND\n", ""))

    def test_state_stdin_empty_is_notfound(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(self.invoke(["state", "-"]), (0, "NOTFOUND\n", ""))

    def test_state_stdin_json_garbage_is_notfound(self) -> None:
        for text in ('null', '[]', '42', '"text"', '{}', '{"status":404}'):
            with self.subTest(text=text):
                self.assertEqual(self.invoke(["state", "-"], text), (0, "NOTFOUND\n", ""))

    def test_state_id_running(self) -> None:
        http = self.mock_http([json_response(self.running)])
        self.assertEqual(self.invoke(["state", "p"]), (0, "RUNNING\n", ""))
        self.assert_http(http, "GET", "/pods/p")

    def test_state_id_404_is_notfound(self) -> None:
        http = self.mock_http([http_error(404, {"detail": "pod not found"})])
        self.assertEqual(self.invoke(["state", "p"]), (0, "NOTFOUND\n", ""))
        self.assert_http(http, "GET", "/pods/p")

    def test_ssh_stdin_running_without_key_or_client(self) -> None:
        with patch.dict(os.environ, {}, clear=True), patch.object(cli, "RunPod") as client:
            self.assertEqual(self.invoke(["ssh", "-"], json.dumps(self.running)),
                             (0, "203.0.113.10 22088\n", ""))
            client.assert_not_called()

    def test_ssh_stdin_exited_is_quiet(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(self.invoke(["ssh", "-"], json.dumps(self.exited)), (1, "", ""))

    def test_ssh_stdin_garbage_is_quiet(self) -> None:
        self.assertEqual(self.invoke(["ssh", "-"], "garbage"), (1, "", ""))

    def test_ssh_id_running(self) -> None:
        http = self.mock_http([json_response(self.running)])
        self.assertEqual(self.invoke(["ssh", "p"]), (0, "203.0.113.10 22088\n", ""))
        self.assert_http(http, "GET", "/pods/p")

    def test_ssh_id_404_is_quiet(self) -> None:
        http = self.mock_http([http_error(404, "pod not found")])
        self.assertEqual(self.invoke(["ssh", "p"]), (1, "", ""))
        self.assert_http(http, "GET", "/pods/p")

    def test_ssh_auth_error_is_reported(self) -> None:
        http = self.mock_http([http_error(401, {"detail": "bad credential"})])
        self.assertIn("HTTP 401: bad credential", self.assert_error(self.invoke(["ssh", "p"])))
        self.assert_http(http, "GET", "/pods/p")

    def test_get_404_has_json_and_exit_3(self) -> None:
        http = self.mock_http([http_error(404, {"detail": "pod not found"})])
        self.assert_json(self.invoke(["get", "p"]), {"detail": "pod not found"}, code=3)
        self.assert_http(http, "GET", "/pods/p")

    def test_list_hides_terminated(self) -> None:
        dead = dict(self.exited, id="dead", status="TERMINATED")
        http = self.mock_http([json_response({"pods": [dead, self.running, self.exited]})])
        self.assert_json(self.invoke(["list"]), [self.running, self.exited])
        self.assert_http(http, "GET", "/pods")

    def test_list_all_shows_terminated(self) -> None:
        dead = dict(self.exited, id="dead", status="TERMINATED")
        http = self.mock_http([json_response({"pods": [dead, self.running]})])
        self.assert_json(self.invoke(["list", "--all"]), [dead, self.running])
        self.assert_http(http, "GET", "/pods")

    def test_delete_prints_204(self) -> None:
        http = self.mock_http([(204, b"")])
        self.assertEqual(self.invoke(["delete", "p"]), (0, "204\n", ""))
        self.assert_http(http, "DELETE", "/pods/p")

    def test_delete_404_prints_404_and_succeeds(self) -> None:
        http = self.mock_http([http_error(404, "already gone")])
        self.assertEqual(self.invoke(["delete", "p"]), (0, "404\n", ""))
        self.assert_http(http, "DELETE", "/pods/p")

    def test_delete_500_prints_code_and_error(self) -> None:
        http = self.mock_http([http_error(500, {"detail": "server failure"})])
        self.assertIn("HTTP 500: server failure",
                      self.assert_error(self.invoke(["delete", "p"]), stdout="500\n"))
        self.assert_http(http, "DELETE", "/pods/p")

    def test_delete_transport_error_has_no_stdout(self) -> None:
        http = self.mock_http([urllib.error.URLError("offline")])
        self.assertIn("offline", self.assert_error(self.invoke(["delete", "p"])))
        self.assert_http(http, "DELETE", "/pods/p")

    def test_create_repeated_gpu_flags_pass_flat_list(self) -> None:
        body = {"name": "job", "gpu": {"count": 2}}
        path = self.body_file(json.dumps(body))
        with patch.object(cli.RunPod, "create", return_value=self.running) as create:
            self.assert_json(self.invoke(["create", "--body", path, "--gpu", "A", "--gpu", "B"]),
                             self.running)
        create.assert_called_once_with(body, gpu_ids=["A", "B"])

    def test_create_multi_gpu_flag_preserves_spaces(self) -> None:
        body = {"name": "job"}
        with patch.object(cli.RunPod, "create", return_value=self.running) as create:
            self.assert_json(self.invoke(["create", "--body", "-", "--gpu", "NVIDIA RTX A5000",
                                          "NVIDIA A40"], json.dumps(body)), self.running)
        create.assert_called_once_with(body, gpu_ids=["NVIDIA RTX A5000", "NVIDIA A40"])

    def test_create_gpu_fallback_through_real_client(self) -> None:
        body = {"name": "job", "gpu": {"count": 2}}
        http = self.mock_http([json_response({"pods": []}), http_error(400, {"detail": "no capacity"}),
                               json_response({"pods": []}), json_response(self.running, 201)])
        self.assert_json(self.invoke(["create", "--body", "-", "--gpu", "A", "B"],
                                     json.dumps(body)), self.running)
        self.assertEqual([request["method"] for request in http.calls], ["GET", "POST", "GET", "POST"])
        self.assertEqual(http.calls[1]["body"]["gpu"], {"id": "A", "count": 2})
        self.assertEqual(http.calls[3]["body"]["gpu"], {"id": "B", "count": 2})
        self.assertEqual(http.outcomes, [])

    def test_create_stdin_body(self) -> None:
        body = {"name": "stdin-job"}
        http = self.mock_http([json_response({"pods": []}), json_response(self.running, 201)])
        self.assert_json(self.invoke(["create", "--body", "-"], json.dumps(body)), self.running)
        # create() snapshots same-name pods (GET /pods) before its one POST
        self.assertEqual([c["method"] for c in http.calls], ["GET", "POST"])
        self.assertEqual(http.outcomes, [])
        self.assertEqual(http.calls[1]["full_url"], self.BASE + "/pods")
        self.assertEqual(http.calls[1]["body"], body)

    def test_create_unreadable_body_file(self) -> None:
        path = str(Path(self.body_file("{}")) / "missing")
        self.assertIn(path, self.assert_error(self.invoke(["create", "--body", path])))

    def test_create_invalid_json_file(self) -> None:
        path = self.body_file("not JSON")
        self.assertIn("Expecting value", self.assert_error(self.invoke(["create", "--body", path])))

    def test_create_invalid_json_stdin(self) -> None:
        self.assertIn("Expecting property name enclosed in double quotes",
                      self.assert_error(self.invoke(["create", "--body", "-"], "{")))

    def test_create_nonobject_body(self) -> None:
        for body in ("[]", "null", '"text"', "42"):
            with self.subTest(body=body):
                self.assertEqual(self.assert_error(self.invoke(["create", "--body", "-"], body)),
                                 "runpodkit: create body must be a JSON object\n")

    def test_create_invalid_utf8_file(self) -> None:
        path = Path(self.body_file("{}"))
        path.write_bytes(b"\xff")
        self.assertIn("codec can't decode", self.assert_error(self.invoke(["create", "--body", str(path)])))

    def test_create_missing_name_value_error(self) -> None:
        self.assertIn("non-empty str name", self.assert_error(self.invoke(["create", "--body", "-"], "{}")))

    def test_wait_ssh_timeout_exit_3(self) -> None:
        clock = self.mock_clock()
        http = self.mock_http([json_response(self.exited), json_response(self.exited)])
        self.assertIn("timed out after 1.0s", self.assert_error(
            self.invoke(["wait-ssh", "p", "--timeout", "1"]), code=3))
        self.assertEqual(clock.sleeps, [1])
        self.assertEqual(len(http.calls), 2)
        self.assertEqual(http.outcomes, [])

    def test_wait_ssh_success_uses_tcp_probe(self) -> None:
        http = self.mock_http([json_response(self.running)])
        connection = Mock()
        with patch("runpodkit.client.socket.create_connection", return_value=connection) as connect:
            self.assertEqual(self.invoke(["wait-ssh", "p"]), (0, "203.0.113.10 22088\n", ""))
        connect.assert_called_once_with(("203.0.113.10", 22088), timeout=5)
        connection.close.assert_called_once_with()
        self.assert_http(http, "GET", "/pods/p")

    def test_wait_ssh_auth_error_exit_1(self) -> None:
        http = self.mock_http([http_error(403, {"detail": "denied"})])
        self.assertIn("HTTP 403: denied", self.assert_error(self.invoke(["wait-ssh", "p"])))
        self.assert_http(http, "GET", "/pods/p")

    def test_wait_status_success_prints_json_and_strips_env(self) -> None:
        clock = self.mock_clock()
        http = self.mock_http([json_response(self.exited), json_response(self.pod)])
        self.assert_json(self.invoke(["wait-status", "p", "RUNNING"]), self.running)
        self.assertEqual(clock.sleeps, [6])
        self.assertEqual(len(http.calls), 2)
        self.assertEqual(http.outcomes, [])

    def test_wait_status_timeout_exit_3(self) -> None:
        clock = self.mock_clock()
        http = self.mock_http([json_response(self.exited), json_response(self.exited)])
        self.assertIn("reach RUNNING", self.assert_error(
            self.invoke(["wait-status", "p", "RUNNING", "--timeout", "2"]), code=3))
        self.assertEqual(clock.sleeps, [2])
        self.assertEqual(len(http.calls), 2)
        self.assertEqual(http.outcomes, [])

    def test_wait_status_auth_error_exit_1(self) -> None:
        http = self.mock_http([http_error(401, {"detail": "unauthorized"})])
        self.assertIn("HTTP 401", self.assert_error(self.invoke(["wait-status", "p", "RUNNING"])))
        self.assert_http(http, "GET", "/pods/p")

    def test_wait_timeouts_default_and_override(self) -> None:
        for name, default in (("wait-ssh", 320), ("wait-status", 240)):
            for timeout in (None, 1.5):
                with self.subTest(command=name, timeout=timeout):
                    argv = [name, "p"] + (["RUNNING"] if name == "wait-status" else [])
                    if timeout is not None:
                        argv += ["--timeout", str(timeout)]
                    result = ("host", 22) if name == "wait-ssh" else self.running
                    with patch.object(cli.RunPod, name.replace("-", "_"), return_value=result) as wait:
                        code, stdout, stderr = self.invoke(argv)
                    self.assertEqual((code, stderr), (0, ""))
                    self.assertTrue(stdout)
                    positional = ("p", "RUNNING") if name == "wait-status" else ("p",)
                    wait.assert_called_once_with(*positional, timeout=default if timeout is None else timeout)

    def test_wait_invalid_timeout_is_value_error_exit_1(self) -> None:
        for value in ("0", "-1", "nan", "inf"):
            with self.subTest(value=value):
                self.assertIn("finite number greater than zero", self.assert_error(
                    self.invoke(["wait-ssh", "p", "--timeout", value])))

    def test_stop_prints_json_and_strips_env(self) -> None:
        http = self.mock_http([json_response(dict(self.exited, env={"SECRET_TOKEN": "s3cr3t"}))])
        self.assert_json(self.invoke(["stop", "p"]), self.exited)
        self.assert_http(http, "POST", "/pods/p/action", {"action": "stop"})

    def test_restart_prints_json_and_strips_env(self) -> None:
        http = self.mock_http([json_response(self.pod)])
        self.assert_json(self.invoke(["restart", "p"]), self.running)
        self.assert_http(http, "POST", "/pods/p/action", {"action": "restart"})

    def test_volumes_prints_json_array(self) -> None:
        volumes = [{"id": "volume", "env": "volume metadata"}]
        http = self.mock_http([json_response({"networkVolumes": volumes})])
        self.assert_json(self.invoke(["volumes"]), volumes)
        self.assert_http(http, "GET", "/network-volumes")

    def test_http_error_is_one_stderr_line(self) -> None:
        http = self.mock_http([http_error(500, {"detail": "first line\nsecond line\rthird line"})])
        self.assertEqual(self.assert_error(self.invoke(["list"])),
                         "runpodkit: GET /pods → HTTP 500: first line second line third line\n")
        self.assert_http(http, "GET", "/pods")

    def test_transport_error_is_one_stderr_line(self) -> None:
        http = self.mock_http([urllib.error.URLError("connection\nlost")])
        self.assertIn("connection lost", self.assert_error(self.invoke(["list"])))
        self.assert_http(http, "GET", "/pods")

    def test_invalid_api_json_is_one_stderr_line(self) -> None:
        http = self.mock_http([(200, b"not JSON")])
        self.assertIn("invalid JSON response", self.assert_error(self.invoke(["list"])))
        self.assert_http(http, "GET", "/pods")

    def test_missing_key_exit_1(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(self.assert_error(self.invoke(["list"])),
                             "runpodkit: RUNPOD_API_KEY is not set (pass api_key= or export RUNPOD_API_KEY)\n")

    def test_usage_unknown_command_exit_2(self) -> None:
        self.assertIn("invalid choice", self.assert_error(self.invoke(["bogus"]), code=2))

    def test_usage_missing_required_arguments_exit_2(self) -> None:
        for argv in ([], ["get"], ["create"], ["wait-status", "p"], ["create", "--body", "-", "--gpu"]):
            with self.subTest(argv=argv):
                self.assert_error(self.invoke(argv), code=2)

    def test_usage_api_key_flag_is_rejected_and_redacted(self) -> None:
        self.assert_error(self.invoke(["list", "--api-key", self.KEY]), code=2)

    def test_usage_timeout_requires_a_number(self) -> None:
        self.assertIn("invalid float", self.assert_error(
            self.invoke(["wait-ssh", "p", "--timeout", "bad"]), code=2))

    def test_help_returns_zero(self) -> None:
        code, stdout, stderr = self.invoke(["--help"])
        self.assertEqual((code, stderr), (0, ""))
        self.assertIn("usage: runpodkit", stdout)
        for command in cli._COMMANDS:
            self.assertIn(command, stdout)
        for text in ("RUNPOD_API_KEY", "RUNPOD_API_URL",
                     "0 ok, 1 error, 2 usage, 3 not found / timeout"):
            self.assertIn(text, " ".join(stdout.split()))

    def test_every_subcommand_and_argument_has_one_line_help(self) -> None:
        parser = cli._parser()
        subcommands = next(action for action in parser._actions
                           if isinstance(action, argparse._SubParsersAction))
        for action in subcommands._choices_actions:
            with self.subTest(command=action.dest):
                self.assertTrue(action.help)
                self.assertEqual(len(action.help.splitlines()), 1)
        for name, command in subcommands.choices.items():
            code, stdout, stderr = self.invoke([name, "--help"])
            self.assertEqual((code, stderr), (0, ""))
            for action in command._actions:
                with self.subTest(command=name, argument=action.dest):
                    self.assertTrue(action.help)
                    self.assertEqual(len(action.help.splitlines()), 1)
                    self.assertIn(" ".join(action.help.replace("%(default)s", str(action.default)).split()),
                                  " ".join(stdout.split()))
        self.assertIn("keep the pod env (may contain secrets)",
                      " ".join(self.invoke(["get", "--help"])[1].split()))

    def test_parser_system_exit_codes(self) -> None:
        for code, expected in ((0, 0), (2, 2), (7, 7), (None, 0), ("message", 2), ("7", 2)):
            with self.subTest(code=code), patch.object(cli._Parser, "parse_args",
                                                     side_effect=SystemExit(code)):
                self.assertEqual(self.invoke([]), (expected, "", ""))

    def test_bash_lib_resolves_existing_absolute_package_path(self) -> None:
        # Slice C owns the real library; model its installed location in a temp tree.
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory) / "runpodkit"
            library = package / "lib" / "runpod.sh"
            library.parent.mkdir(parents=True)
            library.write_text("# test package library\n", encoding="utf-8")
            with patch.dict(os.environ, {}, clear=True), patch.object(cli, "RunPod") as client:
                with patch.object(cli, "__file__", str(package / "cli.py")):
                    code, stdout, stderr = self.invoke(["bash-lib"])
                client.assert_not_called()
            path = Path(stdout.strip())
            self.assertEqual((code, stderr), (0, ""))
            self.assertEqual(path, library.resolve())
            self.assertTrue(path.is_absolute())
            self.assertTrue(path.is_file())
            self.assertTrue(str(path).endswith("runpodkit/lib/runpod.sh"))

    def test_bash_lib_uses_real_package_location(self) -> None:
        expected = Path(cli.__file__).resolve().parent / "lib" / "runpod.sh"
        self.assertEqual(self.invoke(["bash-lib"]), (0, str(expected) + "\n", ""))

    def test_version_without_key_or_client(self) -> None:
        with patch.dict(os.environ, {}, clear=True), patch.object(cli, "RunPod") as client:
            self.assertEqual(self.invoke(["version"]), (0, f"runpodkit {__version__}\n", ""))
            client.assert_not_called()
        self.assertRegex(__version__, r"^\d+\.\d+\.\d+$")

    def test_gpus_and_min_vram(self) -> None:
        self.mock_http([json_response(load_fixture("gpu_types.json"))] * 2)
        code, out, err = self.invoke(["gpus"])
        self.assertEqual((code, err), (0, ""))
        self.assertEqual([g["id"] for g in json.loads(out)], ["NVIDIA GeForce RTX 3090", "NVIDIA RTX A5000", "NVIDIA A40"])
        code, out, _ = self.invoke(["gpus", "--min-vram", "40"])
        self.assertEqual([g["id"] for g in json.loads(out)], ["NVIDIA A40"])

    def test_version_flag(self) -> None:
        with patch.dict(os.environ, {}, clear=True), patch.object(cli, "RunPod") as client:
            self.assertEqual(self.invoke(["--version"]), (0, f"runpodkit {__version__}\n", ""))
            client.assert_not_called()

    def test_short_placeholder_key_does_not_mangle_output(self) -> None:
        with patch.dict(os.environ, {"RUNPOD_API_KEY": "k"}, clear=True):
            code, stdout, stderr = self.invoke(["bash-lib"])
            self.assertEqual((code, stderr), (0, ""))
            self.assertTrue(stdout.strip().endswith("runpodkit/lib/runpod.sh"), stdout)
            self.assertNotIn("[REDACTED]", stdout)

    def test_key_never_in_http_error_output(self) -> None:
        http = self.mock_http([http_error(401, {"title": self.KEY, "detail": "invalid " + self.KEY})])
        self.assertIn("[REDACTED]", self.assert_error(self.invoke(["get", "p"])))
        self.assert_http(http, "GET", "/pods/p")

    def test_key_never_in_local_error_output(self) -> None:
        path = str(Path(self.body_file("{}")).parent / (self.KEY + "\nmissing.json"))
        self.assertIn("[REDACTED]", self.assert_error(self.invoke(["create", "--body", path])))

    def test_key_never_in_pod_json_even_with_env(self) -> None:
        pod = dict(self.pod, name=self.KEY, env={"API_KEY": self.KEY})
        http = self.mock_http([json_response(pod)])
        result = self.invoke(["get", "p", "--with-env"])
        self.assert_json(result, dict(self.pod, name="[REDACTED]", env={"API_KEY": "[REDACTED]"}))
        self.assertNotIn(self.KEY, result[1] + result[2])
        self.assert_http(http, "GET", "/pods/p")

    def test_escaped_key_redaction_keeps_json_valid(self) -> None:
        key = 'key"\\\nsecret'
        http = self.mock_http([json_response(dict(self.running, name=key))])
        with patch.dict(os.environ, {"RUNPOD_API_KEY": key}):
            self.assert_json(self.invoke(["get", "p"]), dict(self.running, name="[REDACTED]"))
        self.assert_http(http, "GET", "/pods/p")

    def test_keyboard_interrupt_exit_130(self) -> None:
        http = self.mock_http([json_response(self.running)])
        with patch.object(cli.RunPod, "list_pods", side_effect=KeyboardInterrupt):
            self.assertEqual(self.invoke(["list"]), (130, "", ""))
        self.assertEqual(http.calls, [])

    def test_wait_transport_error_without_timeout_prefix_is_exit_1(self) -> None:
        with patch.object(cli.RunPod, "wait_ssh", side_effect=RunPodError("connection lost")):
            self.assertEqual(self.assert_error(self.invoke(["wait-ssh", "p"])),
                             "runpodkit: connection lost\n")

    def test_wait_error_type_controls_timeout_exit_code(self) -> None:
        for argv in (["wait-ssh", "p"], ["wait-status", "p", "RUNNING"]):
            for error, code in ((RunPodError("timed out after transport failure"), 1),
                                (RunPodTimeoutError("deadline passed"), 3)):
                with self.subTest(command=argv[0], error=type(error).__name__):
                    with patch.object(cli.RunPod, argv[0].replace("-", "_"), side_effect=error):
                        self.assertEqual(self.assert_error(self.invoke(argv), code=code),
                                         "runpodkit: " + str(error) + "\n")

    def test_wait_missing_key_exit_1(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            for argv in (["wait-ssh", "p"], ["wait-status", "p", "RUNNING"]):
                with self.subTest(command=argv[0]):
                    self.assertEqual(self.assert_error(self.invoke(argv)),
                                     "runpodkit: RUNPOD_API_KEY is not set "
                                     "(pass api_key= or export RUNPOD_API_KEY)\n")

    def test_broken_pipe_exit_1_quietly_redirects_stdout(self) -> None:
        class BrokenOutput(io.StringIO):
            def write(self, text: str) -> int:
                raise BrokenPipeError("closed pipe")

        stderr = io.StringIO()
        with redirect_stdout(BrokenOutput()), redirect_stderr(stderr):
            code = cli.main(["version"])
            replacement = sys.stdout
            try:
                self.assertEqual(replacement.name, os.devnull)
            finally:
                replacement.close()
        self.assertEqual((code, stderr.getvalue()), (1, ""))

    def test_broken_pipe_during_flush_is_quiet(self) -> None:
        class BrokenFlush(io.StringIO):
            def flush(self) -> None:
                raise BrokenPipeError("closed during flush")

        stderr = io.StringIO()
        with redirect_stdout(BrokenFlush()), redirect_stderr(stderr):
            code = cli.main(["version"])
            sys.stdout.close()
        self.assertEqual((code, stderr.getvalue()), (1, ""))

    def test_broken_pipe_subprocess_has_no_shutdown_traceback(self) -> None:
        env = dict(os.environ, PYTHONPATH=str(TESTS_DIR.parent))
        with tempfile.TemporaryFile() as stderr:
            process = subprocess.Popen(
                [sys.executable, "-m", "runpodkit", "version"],
                stdout=subprocess.PIPE, stderr=stderr, env=env,
            )
            self.addCleanup(process.kill if process.poll() is None else lambda: None)
            process.stdout.close()
            self.assertEqual(process.wait(timeout=10), 1)
            stderr.seek(0)
            self.assertEqual(stderr.read(), b"")

    def test_cli_parses_as_python_39(self) -> None:
        for path in (Path(cli.__file__), Path(cli.__file__).with_name("__main__.py"), Path(__file__)):
            with self.subTest(path=path.name):
                source = path.read_text(encoding="utf-8")
                self.assertTrue(source.startswith("from __future__ import annotations\n"))
                ast.parse(source, filename=str(path), feature_version=(3, 9))


if __name__ == "__main__":
    unittest.main()
