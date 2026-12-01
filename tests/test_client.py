from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import sys
import unittest
import urllib.error
from unittest.mock import Mock, call, patch


TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR.parent))
sys.path.insert(0, str(TESTS_DIR))

import runpodkit
import helpers
from helpers import FakeResponse, http_error, json_response, load_fixture


class ClientTests(helpers.OfflineTestCase):
    KEY = "offline-test-secret"
    BASE = "https://api.runpod.io/v2"

    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {"RUNPOD_API_KEY": self.KEY}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("RUNPOD_API_URL", None)
        self.rp = runpodkit.RunPod()
        self.running = load_fixture("pod_running.json")
        self.exited = load_fixture("pod_exited.json")

    def assert_requests(self, http, expected, base=None, timeout=30):
        self.assertEqual(len(http.calls), len(expected))
        self.assertEqual(http.outcomes, [])
        for actual, (method, path, body) in zip(http.calls, expected):
            self.assertEqual(actual["method"], method)
            self.assertEqual(actual["full_url"], (base or self.BASE) + path)
            self.assertEqual(actual["body"], body)
            self.assertEqual(actual["timeout"], timeout)
            headers = {key.lower(): value for key, value in actual["headers"].items()}
            self.assertEqual(headers["authorization"], "Bearer " + self.KEY)
            self.assertEqual(headers["content-type"], "application/json")
            self.assertEqual(headers["accept"], "application/json")
            self.assertEqual(
                headers["user-agent"],
                "Mozilla/5.0 (X11; Linux x86_64) runpodkit/" + runpodkit.__version__,
            )

    def assert_create_posts(self, http, count):
        posts = [request for request in http.calls
                 if request["method"] == "POST" and request["full_url"].endswith("/pods")]
        self.assertEqual(len(posts), count)
        return posts

    def test_pagination_quotes_cursor(self):
        first, second = {"id": "first"}, {"id": "second"}
        http = self.mock_http([
            json_response({"pods": [first], "pagination": {
                "hasNextPage": True, "nextCursor": "a/b +?&="}}),
            json_response({"pods": [second], "pagination": {"hasNextPage": False}}),
        ])
        self.assertEqual(self.rp.list_pods(), [first, second])
        self.assert_requests(http, [
            ("GET", "/pods", None),
            ("GET", "/pods?cursor=a%2Fb%20%2B%3F%26%3D", None),
        ])

    def test_repeated_cursor_raises(self):
        page = {"pods": [], "pagination": {"hasNextPage": True, "nextCursor": "same"}}
        http = self.mock_http([json_response(page), json_response(page)])
        with self.assertRaises(runpodkit.RunPodError) as caught:
            self.rp.list_pods()
        self.assertEqual(caught.exception.status, 200)
        self.assertIn("nextCursor", caught.exception.body)
        self.assertIn("new non-empty nextCursor", str(caught.exception))
        self.assert_requests(http, [("GET", "/pods", None),
                                    ("GET", "/pods?cursor=same", None)])

    def test_get_404_returns_none(self):
        http = self.mock_http([http_error(404, {"detail": "pod not found"})])
        self.assertIsNone(self.rp.get_pod("gone"))
        self.assert_requests(http, [("GET", "/pods/gone", None)])

    def test_get_other_error_preserves_status_and_truncates_body(self):
        body = "failure " + "x" * 600
        http = self.mock_http([http_error(502, body)])
        with self.assertRaises(runpodkit.RunPodError) as caught:
            self.rp.get_pod("broken")
        self.assertEqual(caught.exception.status, 502)
        self.assertEqual(caught.exception.body, body[:500])
        self.assertEqual(len(caught.exception.body), 500)
        self.assert_requests(http, [("GET", "/pods/broken", None)])

    def test_error_message_uses_title_and_detail(self):
        body = {"title": "Unauthorized", "detail": "Invalid API key"}
        http = self.mock_http([http_error(401, body)])
        with self.assertRaises(runpodkit.RunPodError) as caught:
            self.rp.get_pod("p")
        self.assertEqual(str(caught.exception),
                         "GET /pods/p → HTTP 401: Unauthorized: Invalid API key")
        self.assertEqual(caught.exception.status, 401)
        self.assertEqual(caught.exception.body, json.dumps(body))
        self.assert_requests(http, [("GET", "/pods/p", None)])

    def test_error_message_for_400_capacity(self):
        body = {"detail": "There are no longer any instances available with the requested specifications."}
        http = self.mock_http([json_response({"pods": []}), http_error(400, body)])
        with self.assertRaises(runpodkit.RunPodError) as caught:
            self.rp.create({"name": "job"})
        self.assertEqual(str(caught.exception), "POST /pods → HTTP 400: " + body["detail"])
        self.assertEqual(caught.exception.status, 400)
        self.assertEqual(caught.exception.body, json.dumps(body))
        self.assert_create_posts(http, 1)
        self.assert_requests(http, [("GET", "/pods", None), ("POST", "/pods", {"name": "job"})])

    def test_error_message_for_400_capacity_with_title(self):
        raw = ('{"title": "Bad Request", "detail": "There are no longer any instances '
               'available with the requested specifications. Please refresh and try again.", '
               '"status": 400}')
        http = self.mock_http([json_response({"pods": []}), http_error(400, raw)])
        with self.assertRaises(runpodkit.RunPodError) as caught:
            self.rp.create({"name": "job"})
        self.assertEqual(str(caught.exception),
                         "POST /pods → HTTP 400: Bad Request: There are no longer any instances "
                         "available with the requested specifications. Please refresh and try again.")
        self.assertEqual(caught.exception.status, 400)
        self.assertEqual(caught.exception.body, raw)
        self.assert_create_posts(http, 1)
        self.assert_requests(http, [("GET", "/pods", None), ("POST", "/pods", {"name": "job"})])

    def test_timeout_error_is_exported(self):
        self.assertIn("RunPodTimeoutError", runpodkit.__all__)

    def test_transport_error_has_no_status(self):
        http = self.mock_http([urllib.error.URLError("connection lost")])
        with self.assertRaises(runpodkit.RunPodError) as caught:
            self.rp.get_pod("p")
        self.assertIsNone(caught.exception.status)
        self.assertEqual(caught.exception.body, "")
        self.assertIn("GET /pods/p", str(caught.exception))
        self.assertIn("connection lost", str(caught.exception))
        self.assert_requests(http, [("GET", "/pods/p", None)])

    def test_empty_response_returns_empty_dict(self):
        response = FakeResponse(200, b"", expose_status=False)
        http = self.mock_http([response])
        self.assertEqual(self.rp.get_pod("p"), {})
        self.assertTrue(response.closed)
        self.assert_requests(http, [("GET", "/pods/p", None)])

    def test_every_request_has_required_headers(self):
        http = self.mock_http([json_response({"id": "p"}), json_response({"id": "p"}), (204, b"")])
        self.assertEqual(self.rp.get_pod("p"), {"id": "p"})
        self.assertEqual(self.rp.start("p"), {"id": "p"})
        self.assertEqual(self.rp.terminate("p"), 204)
        self.assert_requests(http, [("GET", "/pods/p", None),
                                    ("POST", "/pods/p/action", {"action": "start"}),
                                    ("DELETE", "/pods/p", None)])

    def test_key_is_redacted_from_error_and_repr(self):
        body = {"title": self.KEY, "detail": "invalid " + self.KEY}
        http = self.mock_http([http_error(403, body)])
        with self.assertRaises(runpodkit.RunPodError) as caught:
            self.rp.get_pod("p")
        self.assertNotIn(self.KEY, str(caught.exception))
        self.assertNotIn(self.KEY, caught.exception.body)
        self.assertIn("[REDACTED]", str(caught.exception))
        self.assertNotIn(self.KEY, repr(self.rp))
        rp = runpodkit.RunPod(base_url="https://example.invalid/" + self.KEY)
        self.assertNotIn(self.KEY, repr(rp))
        self.assertIn("[REDACTED]", repr(rp))
        self.assert_requests(http, [("GET", "/pods/p", None)])

    def test_missing_key_raises(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("RUNPOD_API_KEY", None)
            os.environ.pop("RUNPOD_API_URL", None)
            with self.assertRaises(runpodkit.RunPodError) as caught:
                runpodkit.RunPod()
        self.assertIn("RUNPOD_API_KEY is not set", str(caught.exception))
        self.assertIsNone(caught.exception.status)
        self.assertEqual(caught.exception.body, "")

    def test_api_url_environment_override_strips_trailing_slash(self):
        with patch.dict(os.environ, {"RUNPOD_API_URL": "https://example.invalid/v2///"}, clear=False):
            rp = runpodkit.RunPod(timeout=7)
        http = self.mock_http([json_response({"pods": []})])
        self.assertEqual(rp.base_url, "https://example.invalid/v2")
        self.assertEqual(rp.list_pods(), [])
        self.assert_requests(http, [("GET", "/pods", None)],
                             base="https://example.invalid/v2", timeout=7)

    def test_default_api_url_when_environment_absent(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("RUNPOD_API_URL", None)
            os.environ.pop("RUNPOD_API_KEY", None)
            rp = runpodkit.RunPod(api_key=self.KEY)
        self.assertEqual(rp.base_url, self.BASE)

    def test_pod_state_none(self):
        self.assertEqual(runpodkit.pod_state(None), "NOTFOUND")

    def test_pod_state_empty_dict(self):
        self.assertEqual(runpodkit.pod_state({}), "NOTFOUND")

    def test_pod_state_numeric_404_body(self):
        self.assertEqual(runpodkit.pod_state({"status": 404, "detail": "pod not found"}), "NOTFOUND")

    def test_pod_state_running_without_runtime_is_starting(self):
        self.assertEqual(runpodkit.pod_state({"status": "RUNNING", "runtime": None}), "STARTING")

    def test_pod_state_running_fixture(self):
        self.assertEqual(runpodkit.pod_state(self.running), "RUNNING")

    def test_pod_state_exited_fixture(self):
        self.assertEqual(runpodkit.pod_state(self.exited), "EXITED")

    def test_pod_state_lowercase(self):
        self.assertEqual(runpodkit.pod_state({"status": "running", "runtime": {}}), "RUNNING")

    def test_ssh_endpoint_skips_http_port(self):
        self.assertEqual(self.running["runtime"]["ports"][0]["private"], 19123)
        self.assertEqual(runpodkit.ssh_endpoint(self.running), ("203.0.113.10", 22088))
        self.running["runtime"]["ports"] = self.running["runtime"]["ports"][:1]
        self.assertIsNone(runpodkit.ssh_endpoint(self.running))

    def test_ssh_endpoint_exited_ignores_stale_runtime(self):
        self.assertTrue(self.exited["runtime"]["ports"])
        self.assertIsNone(runpodkit.ssh_endpoint(self.exited))

    def test_ssh_endpoint_starting_is_none(self):
        self.running["status"] = "STARTING"
        self.assertIsNone(runpodkit.ssh_endpoint(self.running))

    def test_to_v1_running(self):
        expected = copy.deepcopy(self.running)
        expected.update(desiredStatus="RUNNING", publicIp="203.0.113.10", portMappings={"22": 22088})
        self.assertEqual(runpodkit.to_v1(self.running), expected)

    def test_to_v1_exited(self):
        expected = copy.deepcopy(self.exited)
        expected.update(desiredStatus="EXITED", publicIp="", portMappings={})
        self.assertEqual(runpodkit.to_v1(self.exited), expected)

    def test_to_v1_booting(self):
        for state in ("PROVISIONING", "CREATED", "STARTING", "RESTARTING", "INITIALIZING"):
            with self.subTest(state=state):
                pod = {"id": "p", "status": state, "runtime": None}
                self.assertEqual(runpodkit.to_v1(pod), dict(
                    pod, desiredStatus="RUNNING", publicIp="", portMappings={}))

    def test_to_v1_does_not_mutate_or_alias_input(self):
        original = copy.deepcopy(self.running)
        converted = runpodkit.to_v1(self.running)
        self.assertEqual(self.running, original)
        converted["runtime"]["ports"][1]["public"] = 9999
        self.assertEqual(self.running, original)

    def test_start_posts_action(self):
        http = self.mock_http([json_response(self.running)])
        self.assertEqual(self.rp.start("p/id"), self.running)
        self.assert_requests(http, [("POST", "/pods/p%2Fid/action", {"action": "start"})])

    def test_stop_posts_action(self):
        http = self.mock_http([json_response(self.exited)])
        self.assertEqual(self.rp.stop("p"), self.exited)
        self.assert_requests(http, [("POST", "/pods/p/action", {"action": "stop"})])

    def test_restart_posts_action(self):
        http = self.mock_http([json_response(self.running)])
        self.assertEqual(self.rp.restart("p"), self.running)
        self.assert_requests(http, [("POST", "/pods/p/action", {"action": "restart"})])

    def test_terminate_returns_204(self):
        http = self.mock_http([(204, b"")])
        self.assertEqual(self.rp.terminate("p"), 204)
        self.assert_requests(http, [("DELETE", "/pods/p", None)])

    def test_terminate_404_returns_404(self):
        http = self.mock_http([http_error(404, "gone")])
        self.assertEqual(self.rp.terminate("p"), 404)
        self.assert_requests(http, [("DELETE", "/pods/p", None)])

    def test_terminate_500_raises(self):
        http = self.mock_http([http_error(500, "server error")])
        with self.assertRaises(runpodkit.RunPodError) as caught:
            self.rp.terminate("p")
        self.assertEqual(caught.exception.status, 500)
        self.assertEqual(caught.exception.body, "server error")
        self.assert_requests(http, [("DELETE", "/pods/p", None)])

    def test_find_pod_live_beats_terminated_in_api_order(self):
        terminated = {"id": "dead", "name": "job", "status": "TERMINATED"}
        live = {"id": "live", "name": "job", "status": "EXITED"}
        pods = [{"id": "other", "name": "job-extra"}, terminated, live,
                {"id": "later", "name": "job", "status": "RUNNING", "runtime": {}}]
        http = self.mock_http([json_response({"pods": pods})])
        self.assertEqual(self.rp.find_pod("job", include_terminated=True), live)
        self.assert_requests(http, [("GET", "/pods", None)])

    def test_find_pod_excludes_terminated_by_default(self):
        http = self.mock_http([json_response({"pods": [
            {"id": "dead", "name": "job", "status": "TERMINATED"}]})])
        self.assertIsNone(self.rp.find_pod("job"))
        self.assert_requests(http, [("GET", "/pods", None)])

    def test_find_pod_include_terminated_returns_first(self):
        first = {"id": "first", "name": "job", "status": "TERMINATED"}
        second = dict(first, id="second")
        http = self.mock_http([json_response({"pods": [first, second]})])
        self.assertEqual(self.rp.find_pod("job", include_terminated=True), first)
        self.assert_requests(http, [("GET", "/pods", None)])

    def test_network_volumes(self):
        volumes = [{"id": "v1", "name": "storage"}, {"id": "v2", "size": 10}]
        http = self.mock_http([json_response({"networkVolumes": volumes})])
        self.assertEqual(self.rp.network_volumes(), volumes)
        self.assert_requests(http, [("GET", "/network-volumes", None)])

    def test_wait_status_success(self):
        clock = self.mock_clock(start=100)
        http = self.mock_http([json_response({"status": "STARTING"}), json_response(self.running)])
        self.assertEqual(self.rp.wait_status("p", "running", timeout=10, poll=2), self.running)
        self.assertEqual(clock.sleeps, [2])
        self.assert_requests(http, [("GET", "/pods/p", None)] * 2)

    def test_wait_status_timeout_caps_sleep_at_deadline(self):
        clock = self.mock_clock(start=100)
        http = self.mock_http([json_response({"status": "EXITED"}) for _ in range(3)])
        with self.assertRaises(runpodkit.RunPodError) as caught:
            self.rp.wait_status("p", "RUNNING", timeout=5, poll=3)
        self.assertIsInstance(caught.exception, runpodkit.RunPodTimeoutError)
        self.assertIsInstance(caught.exception, runpodkit.RunPodError)
        self.assertIsNone(caught.exception.status)
        self.assertEqual(caught.exception.body, "")
        self.assertEqual(str(caught.exception),
                         "timed out after 5s waiting for pod p to reach RUNNING (last state EXITED)")
        self.assertEqual(clock.sleeps, [3, 2])
        self.assertEqual(clock.now, 105)
        self.assert_requests(http, [("GET", "/pods/p", None)] * 3)

    def test_wait_status_tolerates_transient_errors(self):
        clock = self.mock_clock()
        http = self.mock_http([urllib.error.URLError("offline"), http_error(429, "slow down"),
                               http_error(503, "unavailable"), json_response(self.running)])
        self.assertEqual(self.rp.wait_status("p", "RUNNING", timeout=10, poll=2), self.running)
        self.assertEqual(clock.sleeps, [2, 2, 2])
        self.assert_requests(http, [("GET", "/pods/p", None)] * 4)

    def test_wait_status_auth_error_propagates(self):
        clock = self.mock_clock()
        http = self.mock_http([http_error(401, "unauthorized")])
        with self.assertRaises(runpodkit.RunPodError) as caught:
            self.rp.wait_status("p", "RUNNING")
        self.assertEqual(caught.exception.status, 401)
        self.assertEqual(caught.exception.body, "unauthorized")
        self.assertEqual(clock.sleeps, [])
        self.assert_requests(http, [("GET", "/pods/p", None)])

    def test_wait_status_notfound_returns_empty_dict(self):
        clock = self.mock_clock()
        http = self.mock_http([http_error(404, "gone")])
        self.assertEqual(self.rp.wait_status("p", "notfound"), {})
        self.assertEqual(clock.sleeps, [])
        self.assert_requests(http, [("GET", "/pods/p", None)])

    def test_wait_status_timeout_remembers_last_error(self):
        clock = self.mock_clock()
        http = self.mock_http([http_error(503, "unavailable"), http_error(503, "still unavailable")])
        with self.assertRaises(runpodkit.RunPodError) as caught:
            self.rp.wait_status("p", "RUNNING", timeout=1, poll=2)
        self.assertIsInstance(caught.exception, runpodkit.RunPodTimeoutError)
        self.assertIsInstance(caught.exception, runpodkit.RunPodError)
        self.assertIsNone(caught.exception.status)
        self.assertIn("last error: GET /pods/p → HTTP 503: still unavailable", str(caught.exception))
        self.assertEqual(clock.sleeps, [1])
        self.assert_requests(http, [("GET", "/pods/p", None)] * 2)

    def test_wait_ssh_regets_after_stale_endpoint_refused(self):
        clock = self.mock_clock()
        fresh = copy.deepcopy(self.running)
        fresh["runtime"]["ports"][1]["public"] = 22099
        http = self.mock_http([json_response(self.running), json_response(fresh)])
        connection = Mock(spec=["close"])
        with patch("runpodkit.client.socket.create_connection",
                   side_effect=[ConnectionRefusedError("stale port"), connection]) as connect:
            self.assertEqual(self.rp.wait_ssh("p", timeout=10, poll=2, tcp_timeout=1),
                             ("203.0.113.10", 22099))
        self.assertEqual(connect.call_args_list, [
            call(("203.0.113.10", 22088), timeout=1),
            call(("203.0.113.10", 22099), timeout=1),
        ])
        connection.close.assert_called_once_with()
        self.assertEqual(clock.sleeps, [2])
        self.assert_requests(http, [("GET", "/pods/p", None)] * 2)

    def test_wait_ssh_skips_starting(self):
        clock = self.mock_clock()
        starting = dict(self.running, status="STARTING")
        http = self.mock_http([json_response(starting), json_response(self.running)])
        connection = Mock(spec=["close"])
        with patch("runpodkit.client.socket.create_connection", return_value=connection) as connect:
            self.assertEqual(self.rp.wait_ssh("p", timeout=10, poll=2), ("203.0.113.10", 22088))
        connect.assert_called_once_with(("203.0.113.10", 22088), timeout=5)
        connection.close.assert_called_once_with()
        self.assertEqual(clock.sleeps, [2])
        self.assert_requests(http, [("GET", "/pods/p", None)] * 2)

    def test_wait_ssh_timeout_reports_last_endpoint(self):
        clock = self.mock_clock()
        http = self.mock_http([json_response(self.running), json_response(self.running)])
        with patch("runpodkit.client.socket.create_connection",
                   side_effect=ConnectionRefusedError("not ready")) as connect:
            with self.assertRaises(runpodkit.RunPodError) as caught:
                self.rp.wait_ssh("p", timeout=2, poll=6, tcp_timeout=1)
        self.assertIsInstance(caught.exception, runpodkit.RunPodTimeoutError)
        self.assertIsInstance(caught.exception, runpodkit.RunPodError)
        self.assertIsNone(caught.exception.status)
        self.assertEqual(caught.exception.body, "")
        self.assertEqual(str(caught.exception),
                         "timed out after 2s waiting for pod p SSH "
                         "(last state RUNNING; last endpoint ('203.0.113.10', 22088))")
        self.assertEqual(connect.call_args_list, [call(("203.0.113.10", 22088), timeout=1)] * 2)
        self.assertEqual(clock.sleeps, [2])
        self.assert_requests(http, [("GET", "/pods/p", None)] * 2)

    def test_create_body_as_is_without_gpu_ids(self):
        body = {"name": "job", "gpu": {"id": "chosen", "count": 2}, "env": {"A": "B"}}
        pod = {"id": "created", "name": "job"}
        http = self.mock_http([json_response({"pods": []}), json_response(pod, 201)])
        self.assertEqual(self.rp.create(body), pod)
        self.assert_create_posts(http, 1)
        self.assert_requests(http, [("GET", "/pods", None), ("POST", "/pods", body)])

    def test_create_missing_name_rejected_before_http(self):
        http = self.mock_http([])
        for body in ({}, {"name": ""}, {"name": None}, {"name": 123}, [], None):
            with self.subTest(body=body), self.assertRaises(ValueError):
                self.rp.create(body)
        self.assert_create_posts(http, 0)
        self.assert_requests(http, [])

    def test_create_empty_gpu_ids_rejected_before_http(self):
        http = self.mock_http([])
        with self.assertRaises(ValueError):
            self.rp.create({"name": "job"}, gpu_ids=[])
        self.assert_create_posts(http, 0)
        self.assert_requests(http, [])

    def test_create_invalid_gpu_id_rejected_before_http(self):
        http = self.mock_http([])
        for gpu_ids in ([""], [None], [1], ["A", ""]):
            with self.subTest(gpu_ids=gpu_ids), self.assertRaises(ValueError):
                self.rp.create({"name": "job"}, gpu_ids=gpu_ids)
        self.assert_create_posts(http, 0)
        self.assert_requests(http, [])

    def test_create_400_falls_back_after_name_lookup_preserving_count(self):
        body = {"name": "job", "gpu": {"id": "original", "count": 3}, "image": "image"}
        pod = {"id": "created", "name": "job"}
        http = self.mock_http([json_response({"pods": []}), http_error(400, "capacity"), json_response({"pods": []}), json_response(pod)])
        with patch.object(self.rp, "find_pod", wraps=self.rp.find_pod) as lookup:
            self.assertEqual(self.rp.create(body, gpu_ids=["A", "B"]), pod)
        lookup.assert_called_once_with("job", exclude_ids=frozenset())
        self.assert_create_posts(http, 2)
        self.assert_requests(http, [("GET", "/pods", None), 
            ("POST", "/pods", dict(body, gpu={"id": "A", "count": 3})),
            ("GET", "/pods", None),
            ("POST", "/pods", dict(body, gpu={"id": "B", "count": 3})),
        ])

    def test_create_name_guard_returns_existing_without_second_post(self):
        pod = {"id": "existing", "name": "job", "status": "STARTING"}
        http = self.mock_http([json_response({"pods": []}), http_error(400, "capacity"), json_response({"pods": [pod]})])
        self.assertEqual(self.rp.create({"name": "job"}, gpu_ids=["A", "B"]), pod)
        self.assert_create_posts(http, 1)
        self.assert_requests(http, [("GET", "/pods", None), ("POST", "/pods", {"name": "job", "gpu": {"id": "A", "count": 1}}),
                                    ("GET", "/pods", None)])

    def test_create_503_returns_recovered_pod_without_second_post(self):
        pod = {"id": "existing", "name": "job", "status": "STARTING"}
        http = self.mock_http([json_response({"pods": []}), http_error(503, "ambiguous"), json_response({"pods": [pod]})])
        self.assertEqual(self.rp.create({"name": "job"}, gpu_ids=["A", "B"]), pod)
        self.assert_create_posts(http, 1)
        self.assert_requests(http, [("GET", "/pods", None), ("POST", "/pods", {"name": "job", "gpu": {"id": "A", "count": 1}}),
                                    ("GET", "/pods", None)])

    def test_create_503_raises_without_second_post_when_lookup_empty(self):
        http = self.mock_http([json_response({"pods": []}), http_error(503, "ambiguous"), json_response({"pods": []})])
        with self.assertRaises(runpodkit.RunPodError) as caught:
            self.rp.create({"name": "job"}, gpu_ids=["A", "B"])
        self.assertEqual(caught.exception.status, 503)
        self.assertEqual(caught.exception.body, "ambiguous")
        self.assert_create_posts(http, 1)
        self.assert_requests(http, [("GET", "/pods", None), ("POST", "/pods", {"name": "job", "gpu": {"id": "A", "count": 1}}),
                                    ("GET", "/pods", None)])

    def test_create_timeout_raises_without_second_post(self):
        http = self.mock_http([json_response({"pods": []}), TimeoutError("timed out"), json_response({"pods": []})])
        with self.assertRaises(runpodkit.RunPodError) as caught:
            self.rp.create({"name": "job"}, gpu_ids=["A", "B"])
        self.assertIsNone(caught.exception.status)
        self.assertEqual(caught.exception.body, "")
        self.assertIn("POST /pods → TimeoutError: timed out", str(caught.exception))
        self.assert_create_posts(http, 1)
        self.assert_requests(http, [("GET", "/pods", None), ("POST", "/pods", {"name": "job", "gpu": {"id": "A", "count": 1}}),
                                    ("GET", "/pods", None)])

    def test_create_timeout_returns_recovered_pod_without_second_post(self):
        pod = {"id": "existing", "name": "job", "status": "STARTING"}
        http = self.mock_http([json_response({"pods": []}), TimeoutError("timed out"), json_response({"pods": [pod]})])
        self.assertEqual(self.rp.create({"name": "job"}, gpu_ids=["A", "B"]), pod)
        self.assert_create_posts(http, 1)
        self.assert_requests(http, [("GET", "/pods", None), ("POST", "/pods", {"name": "job", "gpu": {"id": "A", "count": 1}}),
                                    ("GET", "/pods", None)])

    def assert_create_no_fallback(self, status):
        http = self.mock_http([json_response({"pods": []}), http_error(status, "denied")])
        with self.assertRaises(runpodkit.RunPodError) as caught:
            self.rp.create({"name": "job"}, gpu_ids=["A", "B"])
        self.assertEqual(caught.exception.status, status)
        self.assertEqual(caught.exception.body, "denied")
        self.assert_create_posts(http, 1)
        self.assert_requests(http, [("GET", "/pods", None), ("POST", "/pods", {"name": "job", "gpu": {"id": "A", "count": 1}})])

    def test_create_401_has_exactly_one_post(self):
        self.assert_create_no_fallback(401)

    def test_create_403_has_exactly_one_post(self):
        self.assert_create_no_fallback(403)

    def test_create_429_has_exactly_one_post(self):
        self.assert_create_no_fallback(429)

    def test_create_all_gpus_refused_raises_last_error(self):
        http = self.mock_http([json_response({"pods": []}), http_error(400, "first refused"), json_response({"pods": []}),
                               http_error(409, "last refused")])
        with self.assertRaises(runpodkit.RunPodError) as caught:
            self.rp.create({"name": "job"}, gpu_ids=["A", "B"])
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.body, "last refused")
        self.assertEqual(str(caught.exception), "POST /pods → HTTP 409: last refused")
        self.assert_create_posts(http, 2)
        self.assert_requests(http, [("GET", "/pods", None), ("POST", "/pods", {"name": "job", "gpu": {"id": "A", "count": 1}}),
                                    ("GET", "/pods", None),
                                    ("POST", "/pods", {"name": "job", "gpu": {"id": "B", "count": 1}})])

    def test_create_does_not_mutate_caller_body(self):
        body = {"name": "job", "gpu": {"id": "original", "count": 2, "extra": [1]},
                "env": {"nested": ["value"]}}
        original = copy.deepcopy(body)
        gpu_ids = ["A", "B"]
        http = self.mock_http([json_response({"pods": []}), http_error(400, "capacity"), json_response({"pods": []}),
                               json_response({"id": "created"})])
        self.assertEqual(self.rp.create(body, gpu_ids=gpu_ids), {"id": "created"})
        self.assertEqual(body, original)
        self.assertEqual(gpu_ids, ["A", "B"])
        self.assert_create_posts(http, 2)
        self.assert_requests(http, [("GET", "/pods", None), ("POST", "/pods", dict(original, gpu={"id": "A", "count": 2})),
                                    ("GET", "/pods", None),
                                    ("POST", "/pods", dict(original, gpu={"id": "B", "count": 2}))])

    def test_create_fallback_lookup_error_aborts_without_second_post(self):
        http = self.mock_http([json_response({"pods": []}), http_error(400, "capacity"), http_error(502, "lookup failed")])
        with self.assertRaises(runpodkit.RunPodError) as caught:
            self.rp.create({"name": "job"}, gpu_ids=["A", "B"])
        self.assertEqual(caught.exception.status, 502)
        self.assertEqual(caught.exception.body, "lookup failed")
        self.assert_create_posts(http, 1)
        self.assert_requests(http, [("GET", "/pods", None), ("POST", "/pods", {"name": "job", "gpu": {"id": "A", "count": 1}}),
                                    ("GET", "/pods", None)])

    def test_create_ambiguous_lookup_error_chains_original_without_second_post(self):
        http = self.mock_http([json_response({"pods": []}), http_error(503, "ambiguous"), http_error(502, "lookup failed")])
        with self.assertRaises(runpodkit.RunPodError) as caught:
            self.rp.create({"name": "job"}, gpu_ids=["A", "B"])
        self.assertEqual(caught.exception.status, 503)
        self.assertEqual(caught.exception.body, "ambiguous")
        self.assertIn("create outcome UNKNOWN", str(caught.exception))
        self.assertIn("recovery lookup failed", str(caught.exception))
        self.assertIn("'job'", str(caught.exception))
        self.assertIsInstance(caught.exception.__cause__, runpodkit.RunPodError)
        self.assertEqual(caught.exception.__cause__.status, 502)
        self.assertEqual(caught.exception.__cause__.body, "lookup failed")
        self.assert_create_posts(http, 1)
        self.assert_requests(http, [("GET", "/pods", None), ("POST", "/pods", {"name": "job", "gpu": {"id": "A", "count": 1}}),
                                    ("GET", "/pods", None)])

    def test_create_success_without_id_recovers_without_second_post(self):
        pod = {"id": "existing", "name": "job", "status": "STARTING"}
        http = self.mock_http([json_response({"pods": []}), json_response({}, 201), json_response({"pods": [pod]})])
        self.assertEqual(self.rp.create({"name": "job"}, gpu_ids=["A", "B"]), pod)
        self.assert_create_posts(http, 1)
        self.assert_requests(http, [("GET", "/pods", None), ("POST", "/pods", {"name": "job", "gpu": {"id": "A", "count": 1}}),
                                    ("GET", "/pods", None)])

    def test_create_success_without_id_raises_when_recovery_empty(self):
        http = self.mock_http([json_response({"pods": []}), json_response({}, 201), json_response({"pods": []})])
        with self.assertRaises(runpodkit.RunPodError) as caught:
            self.rp.create({"name": "job"}, gpu_ids=["A", "B"])
        self.assertEqual(caught.exception.status, 201)
        self.assertEqual(caught.exception.body, "{}")
        self.assertIn("non-empty str id", str(caught.exception))
        self.assert_create_posts(http, 1)
        self.assert_requests(http, [("GET", "/pods", None), ("POST", "/pods", {"name": "job", "gpu": {"id": "A", "count": 1}}),
                                    ("GET", "/pods", None)])


    def test_create_snapshot_failure_raises_before_any_post(self):
        http = self.mock_http([http_error(502, "list down")])
        with self.assertRaises(runpodkit.RunPodError) as caught:
            self.rp.create({"name": "job"}, gpu_ids=["A", "B"])
        self.assertEqual(caught.exception.status, 502)
        self.assert_create_posts(http, 0)
        self.assert_requests(http, [("GET", "/pods", None)])

    def test_create_503_recovery_ignores_preexisting_same_name_pod(self):
        husk = {"id": "old-husk", "name": "job", "status": "EXITED"}
        http = self.mock_http([json_response({"pods": [husk]}), http_error(503, "ambiguous"),
                               json_response({"pods": [husk]})])
        with self.assertRaises(runpodkit.RunPodError) as caught:
            self.rp.create({"name": "job"}, gpu_ids=["A", "B"])
        self.assertEqual(caught.exception.status, 503)
        self.assertIn("create outcome UNKNOWN", str(caught.exception))
        self.assert_create_posts(http, 1)

    def test_create_503_recovery_returns_new_pod_not_husk(self):
        husk = {"id": "old-husk", "name": "job", "status": "EXITED"}
        new = {"id": "new-pod", "name": "job", "status": "STARTING"}
        http = self.mock_http([json_response({"pods": [husk]}), http_error(503, "ambiguous"),
                               json_response({"pods": [husk, new]})])
        self.assertEqual(self.rp.create({"name": "job"}, gpu_ids=["A", "B"]), new)
        self.assert_create_posts(http, 1)

    def test_create_guard_ignores_preexisting_and_keeps_falling_back(self):
        husk = {"id": "old-husk", "name": "job", "status": "RUNNING"}
        created = {"id": "new-pod", "name": "job"}
        http = self.mock_http([json_response({"pods": [husk]}), http_error(400, "capacity"),
                               json_response({"pods": [husk]}), json_response(created, 201)])
        self.assertEqual(self.rp.create({"name": "job"}, gpu_ids=["A", "B"]), created)
        self.assert_create_posts(http, 2)

class GpuTypesTests(helpers.OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.rp = runpodkit.RunPod(api_key="rpa_TESTKEY_0123456789")

    def test_secure_cheapest_first_filters_unknown_and_unoffered(self):
        http = self.mock_http([json_response(load_fixture("gpu_types.json"))])
        gpus = self.rp.gpu_types()
        self.assertEqual([g["id"] for g in gpus], ["NVIDIA GeForce RTX 3090", "NVIDIA RTX A5000", "NVIDIA A40"])
        self.assertEqual(gpus[0]["price"], 0.27)
        self.assertEqual(gpus[0]["stockStatus"], "Medium")
        call = http.calls[0]
        self.assertEqual(call["full_url"], "https://api.runpod.io/graphql")
        self.assertIn("secureCloud:true", call["body"]["query"])
        self.assertEqual(call["headers"]["Authorization"], "Bearer rpa_TESTKEY_0123456789")

    def test_community_prices(self):
        http = self.mock_http([json_response(load_fixture("gpu_types.json"))])
        gpus = self.rp.gpu_types(secure_cloud=False)
        self.assertEqual([g["id"] for g in gpus], ["NVIDIA RTX A2000", "NVIDIA RTX A5000", "NVIDIA GeForce RTX 3090"])
        self.assertIn("secureCloud:false", http.calls[0]["body"]["query"])

    def test_graphql_errors_raise_redacted(self):
        self.mock_http([json_response({"errors": [{"message": "bad key rpa_TESTKEY_0123456789"}]})])
        with self.assertRaises(runpodkit.RunPodError) as caught:
            self.rp.gpu_types()
        self.assertNotIn("rpa_TESTKEY", str(caught.exception))

    def test_bad_shape_raises(self):
        self.mock_http([json_response({"data": {}})])
        with self.assertRaises(runpodkit.RunPodError):
            self.rp.gpu_types()

    def test_secure_cloud_must_be_bool(self):
        with self.assertRaises(TypeError):
            self.rp.gpu_types(secure_cloud="yes")  # type: ignore[arg-type]

    def test_graphql_url_from_env(self):
        with patch.dict(os.environ, {"RUNPOD_GRAPHQL_URL": "https://example.test/graphql/"}):
            rp = runpodkit.RunPod(api_key="rpa_TESTKEY_0123456789")
        self.assertEqual(rp.graphql_url, "https://example.test/graphql")


if __name__ == "__main__":
    unittest.main()
