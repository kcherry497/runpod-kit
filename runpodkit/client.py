from __future__ import annotations

import copy
import http.client
import json
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Iterable, Optional, Union

from . import __version__


BOOTING = frozenset({
    "PROVISIONING", "CREATED", "STARTING", "RESTARTING", "INITIALIZING",
})


class RunPodError(RuntimeError):
    def __init__(self, message: str, status: Optional[int] = None,
                 body: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.body = body[:500]


class RunPodTimeoutError(RunPodError):
    """Raised by wait_status/wait_ssh when the deadline passes; status is always None."""

    def __init__(self, message: str) -> None:
        super().__init__(message)


def pod_state(pod: object) -> str:
    if not isinstance(pod, dict):
        return "NOTFOUND"
    status = pod.get("status")
    if not isinstance(status, str) or not status:
        return "NOTFOUND"
    state = status.upper()
    if state == "RUNNING" and pod.get("runtime") is None:
        return "STARTING"
    return state


def ssh_endpoint(pod: object) -> Optional[tuple[str, int]]:
    if pod_state(pod) != "RUNNING":
        return None
    runtime = pod.get("runtime")
    if not isinstance(runtime, dict):
        return None
    ports = runtime.get("ports")
    if not isinstance(ports, list):
        return None
    for port in ports:
        if not isinstance(port, dict):
            continue
        private, public, ip = port.get("private"), port.get("public"), port.get("ip")
        if (type(private) is not int or private != 22 or port.get("type") != "tcp"
                or not isinstance(ip, str) or not ip):
            continue
        if isinstance(public, str) and public.isdecimal():
            try:
                public = int(public)
            except ValueError:
                continue
        if type(public) is int and public > 0:
            return ip, public
    return None


def to_v1(pod: dict) -> dict:
    if not isinstance(pod, dict):
        raise TypeError("to_v1 requires a pod dict")
    result = copy.deepcopy(pod)
    state = pod_state(pod)
    endpoint = ssh_endpoint(pod)
    result["desiredStatus"] = "RUNNING" if state in BOOTING or state == "RUNNING" else state
    result["publicIp"] = endpoint[0] if endpoint else ""
    result["portMappings"] = {"22": endpoint[1]} if endpoint else {}
    return result


def _error_message(method: str, path: str, status: int, body: str,
                   reason: object = "") -> str:
    prefix = f"{method} {path} → HTTP {status}"
    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        data = None
    if isinstance(data, dict) and isinstance(data.get("detail"), str):
        title = data.get("title")
        detail = data["detail"]
        if isinstance(title, str) and title:
            return f"{prefix}: {title}: {detail}"
        return f"{prefix}: {detail}"
    detail = " ".join((body or str(reason or "")).split())[:200]
    return f"{prefix}: {detail}" if detail else prefix


def _is_transient(error: RunPodError) -> bool:
    return error.status is None or error.status == 429 or error.status >= 500


def _positive_seconds(value: Union[int, float], name: str) -> None:
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not 0 < value < float("inf")):
        raise ValueError(f"{name} must be a finite number greater than zero")


def _pod_path(pod_id: str) -> str:
    if not isinstance(pod_id, str) or not pod_id:
        raise ValueError("pod_id must be a non-empty str for /pods/{id}")
    return "/pods/" + urllib.parse.quote(pod_id, safe="")


def _tcp_accepts(ip: str, port: int, timeout: float) -> bool:
    try:
        connection = socket.create_connection((ip, port), timeout=timeout)
        connection.close()
    except OSError:
        return False
    return True


class RunPod:
    def __init__(self, api_key: Optional[str] = None,
                 base_url: Optional[str] = None, timeout: float = 30) -> None:
        key = api_key if api_key is not None else os.environ.get("RUNPOD_API_KEY")
        if not key:
            raise RunPodError(
                "RUNPOD_API_KEY is not set (pass api_key= or export RUNPOD_API_KEY)"
            )
        if not isinstance(key, str):
            raise TypeError("api_key must be a str")
        _positive_seconds(timeout, "timeout")
        url = base_url if base_url is not None else os.environ.get(
            "RUNPOD_API_URL", "https://api.runpod.io/v2"
        )
        if not isinstance(url, str) or not url.rstrip("/"):
            raise ValueError("base_url must be a non-empty str")
        self._api_key = key
        self.base_url = url.rstrip("/")
        self.graphql_url = (os.environ.get("RUNPOD_GRAPHQL_URL") or "https://api.runpod.io/graphql").rstrip("/")
        self.timeout = timeout

    def __repr__(self) -> str:
        return self._redact(f"RunPod(base_url={self.base_url!r}, timeout={self.timeout!r})")

    def _redact(self, text: str) -> str:
        return text.replace(self._api_key, "[REDACTED]")

    def _shape_error(self, method: str, path: str, status: int,
                     data: object, expected: str) -> RunPodError:
        return RunPodError(
            self._redact(f"{method} {path} → HTTP {status}: expected {expected}"),
            status=status, body=self._redact(repr(data)),
        )

    def _request(self, method: str, path: str,
                 body: Optional[dict] = None, url: Optional[str] = None) -> tuple[int, object]:
        try:
            data = json.dumps(body).encode("utf-8") if body is not None else None
            request = urllib.request.Request(
                url or self.base_url + path, data=data, method=method,
                headers={
                    "Authorization": "Bearer " + self._api_key,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) runpodkit/" + __version__,
                },
            )
        except (TypeError, ValueError, UnicodeError) as error:
            raise ValueError(self._redact(
                f"{method} {path}: invalid request ({type(error).__name__}: {error})"
            )) from None
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                status = getattr(response, "status", None)
                if status is None:
                    status = response.getcode()
                raw = response.read()
        except urllib.error.HTTPError as error:
            try:
                text = error.read().decode("utf-8", errors="replace")
            except Exception:
                # An unreadable HTTP error still has a meaningful status/reason.
                text = ""
            finally:
                error.close()   # release the connection (Python 3.14+ warns on leaks)
            raise RunPodError(
                self._redact(_error_message(method, path, error.code, text, error.reason)),
                status=error.code, body=self._redact(text),
            ) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError,
                OSError, http.client.HTTPException) as error:
            raise RunPodError(self._redact(
                f"{method} {path} → {type(error).__name__}: {error}"
            )) from None
        if not raw:
            return status, {}
        text = raw.decode("utf-8", errors="replace")
        try:
            return status, json.loads(text)
        except ValueError:
            raise RunPodError(self._redact(
                f"{method} {path} → HTTP {status}: invalid JSON response"
            ), status=status, body=self._redact(text)) from None

    def list_pods(self) -> list[dict]:
        pods = []
        path = "/pods"
        cursors = set()
        page_number = 0
        while True:
            page_number += 1
            status, page = self._request("GET", path)
            if (not isinstance(page, dict) or not isinstance(page.get("pods"), list)
                    or any(not isinstance(pod, dict) for pod in page["pods"])):
                raise self._shape_error("GET", path, status, page, "a dict with a pods list of dicts")
            pods.extend(page["pods"])
            if "pagination" not in page:
                return pods
            pagination = page["pagination"]
            if (not isinstance(pagination, dict)
                    or ("hasNextPage" in pagination and type(pagination["hasNextPage"]) is not bool)):
                raise self._shape_error("GET", path, status, page, "pagination with boolean hasNextPage")
            if not pagination.get("hasNextPage", False):
                return pods
            cursor = pagination.get("nextCursor")
            if not isinstance(cursor, str) or not cursor or cursor in cursors or page_number == 1000:
                raise self._shape_error("GET", path, status, page,
                                        "a new non-empty nextCursor within 1000 pages")
            cursors.add(cursor)
            path = "/pods?cursor=" + urllib.parse.quote(cursor, safe="")

    def get_pod(self, pod_id: str) -> Optional[dict]:
        path = _pod_path(pod_id)
        try:
            status, pod = self._request("GET", path)
        except RunPodError as error:
            if error.status == 404:
                return None
            raise
        if not isinstance(pod, dict):
            raise self._shape_error("GET", path, status, pod, "a pod dict")
        return pod

    def find_pod(self, name: str, include_terminated: bool = False,
                 exclude_ids: Iterable[str] = ()) -> Optional[dict]:
        """First pod named `name` (live beats terminated), skipping `exclude_ids`."""
        excluded = frozenset(exclude_ids)
        terminated = None
        for pod in self.list_pods():
            if pod.get("name") != name or pod.get("id") in excluded:
                continue
            if pod_state(pod) != "TERMINATED":
                return pod
            if terminated is None:
                terminated = pod
        return terminated if include_terminated else None

    def _action(self, pod_id: str, action: str) -> dict:
        path = _pod_path(pod_id) + "/action"
        status, pod = self._request("POST", path, {"action": action})
        if not isinstance(pod, dict):
            raise self._shape_error("POST", path, status, pod, "a pod dict")
        return pod

    def start(self, pod_id: str) -> dict:
        return self._action(pod_id, "start")

    def stop(self, pod_id: str) -> dict:
        return self._action(pod_id, "stop")

    def restart(self, pod_id: str) -> dict:
        return self._action(pod_id, "restart")

    def terminate(self, pod_id: str) -> int:
        path = _pod_path(pod_id)
        try:
            status, _ = self._request("DELETE", path)
        except RunPodError as error:
            if error.status == 404:
                return 404
            raise
        return status

    def gpu_types(self, secure_cloud: bool = True) -> list[dict]:
        """GPU types with VRAM, price per GPU-hour and stock, cheapest first.

        REST v2 has no GPU listing, so this uses RunPod's GraphQL API (same key). Each item:
        {"id", "displayName", "memoryInGb", "price", "stockStatus", "securePrice",
        "communityPrice", "secureCloud", "communityCloud"}; "price" is the secure or community
        price per ``secure_cloud``. Types not offered in that cloud, or without VRAM/price data,
        are left out.
        """
        if not isinstance(secure_cloud, bool):
            raise TypeError("secure_cloud must be a bool")
        cloud = "true" if secure_cloud else "false"
        query = ("query { gpuTypes { id displayName memoryInGb secureCloud communityCloud "
                 "securePrice communityPrice lowestPrice(input:{gpuCount:1, secureCloud:%s}) "
                 "{ uninterruptablePrice stockStatus } } }" % cloud)
        status, data = self._request("POST", "/graphql", {"query": query}, url=self.graphql_url)
        if isinstance(data, dict) and data.get("errors"):
            raise RunPodError(self._redact(f"POST /graphql → HTTP {status}: {str(data['errors'])[:200]}"),
                              status=status, body=self._redact(repr(data)))
        items = ((data.get("data") or {}).get("gpuTypes") if isinstance(data, dict) else None)
        if not isinstance(items, list):
            raise self._shape_error("POST", "/graphql", status, data, "data.gpuTypes list")
        price_key, offer_key = ("securePrice", "secureCloud") if secure_cloud else ("communityPrice", "communityCloud")
        result = []
        for item in items:
            if not isinstance(item, dict):
                continue
            memory, price = item.get("memoryInGb"), item.get(price_key)
            if (not isinstance(item.get("id"), str) or item["id"] == "unknown" or not item.get(offer_key)
                    or isinstance(memory, bool) or not isinstance(memory, (int, float)) or memory <= 0
                    or isinstance(price, bool) or not isinstance(price, (int, float)) or price <= 0):
                continue
            lowest = item.get("lowestPrice") if isinstance(item.get("lowestPrice"), dict) else {}
            result.append({
                "id": item["id"], "displayName": item.get("displayName") or item["id"],
                "memoryInGb": memory, "price": price, "stockStatus": lowest.get("stockStatus"),
                "securePrice": item.get("securePrice"), "communityPrice": item.get("communityPrice"),
                "secureCloud": bool(item.get("secureCloud")), "communityCloud": bool(item.get("communityCloud")),
            })
        result.sort(key=lambda gpu: (gpu["price"], -gpu["memoryInGb"], gpu["id"]))
        return result

    def network_volumes(self) -> list[dict]:
        status, data = self._request("GET", "/network-volumes")
        if (not isinstance(data, dict) or not isinstance(data.get("networkVolumes"), list)
                or any(not isinstance(volume, dict) for volume in data["networkVolumes"])):
            raise self._shape_error("GET", "/network-volumes", status, data,
                                    "a dict with a networkVolumes list of dicts")
        return data["networkVolumes"]

    def _recover_create(self, name: str, error: RunPodError,
                        preexisting: frozenset) -> dict:
        try:
            # only a pod that did NOT exist before this create() can be ours
            existing = self.find_pod(name, exclude_ids=preexisting)
        except Exception as lookup_error:
            # The POST outcome is unknown AND we could not look: say so plainly, never retry.
            raise RunPodError(
                self._redact(
                    f"{error} — create outcome UNKNOWN (recovery lookup failed: {lookup_error}); "
                    f"a pod named {name!r} may exist and bill; check `runpodkit list` before retrying"
                ),
                status=error.status, body=error.body,
            ) from lookup_error
        if existing:
            return existing
        # Not visible (yet). The POST outcome is unknown, so never re-POST; say so.
        raise RunPodError(
            f"{error} — create outcome UNKNOWN: a pod named {name!r} may still "
            f"appear and bill; check `runpodkit list` before retrying",
            status=error.status, body=error.body,
        ) from None

    def create(self, body: dict, gpu_ids: Optional[list[str]] = None) -> dict:
        if not isinstance(body, dict) or not isinstance(body.get("name"), str) or not body["name"]:
            raise ValueError("POST /pods: body must be a dict with a non-empty str name")
        if gpu_ids is not None:
            if (not isinstance(gpu_ids, list) or not gpu_ids
                    or any(not isinstance(gpu, str) or not gpu for gpu in gpu_ids)):
                raise ValueError("POST /pods: gpu_ids must be a non-empty list of non-empty strings")
            if len(set(gpu_ids)) != len(gpu_ids):
                raise ValueError("POST /pods: gpu_ids must not contain duplicates")
        original = copy.deepcopy(body)
        attempts = list(gpu_ids) if gpu_ids is not None else [None]
        gpu = original.get("gpu")
        count = gpu["count"] if isinstance(gpu, dict) and "count" in gpu else 1
        # Snapshot same-name pods BEFORE the first POST, so the retry guard and
        # the 5xx recovery below can only ever hand back a pod THIS call made —
        # never an older husk with the same name (that would leave the new,
        # billing pod untracked). A failed snapshot raises before any POST.
        preexisting = frozenset(
            pod.get("id") for pod in self.list_pods() if pod.get("name") == original["name"])
        last_error: RunPodError
        for index, gpu_id in enumerate(attempts):
            if index:
                existing = self.find_pod(original["name"], exclude_ids=preexisting)
                if existing:
                    return existing
            payload = copy.deepcopy(original)
            if gpu_id is not None:
                payload["gpu"] = {"id": gpu_id, "count": count}
            try:
                status, pod = self._request("POST", "/pods", payload)
            except RunPodError as error:
                if error.status in (401, 403, 429):
                    raise
                if error.status is not None and 400 <= error.status < 500:
                    last_error = error
                    continue
                # Even invalid JSON on a successful create can mean money was spent.
                return self._recover_create(original["name"], error, preexisting)
            if isinstance(pod, dict) and isinstance(pod.get("id"), str) and pod["id"]:
                return pod
            error = self._shape_error("POST", "/pods", status, pod,
                                      "a pod dict with a non-empty str id")
            return self._recover_create(original["name"], error, preexisting)
        raise last_error

    def _pause(self, deadline: float, poll: float, message: str) -> None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RunPodTimeoutError(self._redact(message))
        time.sleep(min(poll, remaining))

    def wait_status(self, pod_id: str, want: str, timeout: float = 240,
                    poll: float = 6) -> dict:
        _pod_path(pod_id)
        _positive_seconds(timeout, "timeout")
        _positive_seconds(poll, "poll")
        if not isinstance(want, str) or not want:
            raise ValueError("GET /pods/{id}: want must be a non-empty status str")
        want = want.upper()
        deadline = time.monotonic() + timeout
        state, last_error = "NOTFOUND", None
        while True:
            try:
                pod = self.get_pod(pod_id)
                state = pod_state(pod)
                if state == want:
                    return pod if pod is not None else {}
            except RunPodError as error:
                if not _is_transient(error):
                    raise
                last_error = error
            suffix = f"; last error: {last_error}" if last_error is not None else ""
            self._pause(deadline, poll,
                        f"timed out after {timeout}s waiting for pod {pod_id} to reach {want} "
                        f"(last state {state}{suffix})")

    def wait_ssh(self, pod_id: str, timeout: float = 320, poll: float = 6,
                 tcp_timeout: float = 5) -> tuple[str, int]:
        _pod_path(pod_id)
        _positive_seconds(timeout, "timeout")
        _positive_seconds(poll, "poll")
        _positive_seconds(tcp_timeout, "tcp_timeout")
        deadline = time.monotonic() + timeout
        state, last_endpoint, last_error = "NOTFOUND", None, None
        while True:
            try:
                pod = self.get_pod(pod_id)
                state = pod_state(pod)
                endpoint = ssh_endpoint(pod)
                if endpoint is not None:
                    last_endpoint = endpoint
                    if _tcp_accepts(endpoint[0], endpoint[1], tcp_timeout):
                        return endpoint
            except RunPodError as error:
                if not _is_transient(error):
                    raise
                last_error = error
            suffix = f"; last error: {last_error}" if last_error is not None else ""
            self._pause(deadline, poll,
                        f"timed out after {timeout}s waiting for pod {pod_id} SSH "
                        f"(last state {state}; last endpoint {last_endpoint}{suffix})")
