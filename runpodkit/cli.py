from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Callable, Optional

from . import RunPod, RunPodError, RunPodTimeoutError, __version__, pod_state, ssh_endpoint


def _redact(text: str) -> str:
    key = os.environ.get("RUNPOD_API_KEY")
    # Real keys are long; redacting a short placeholder (e.g. "k") would mangle ordinary output.
    return text.replace(key, "[REDACTED]") if key and len(key) >= 8 else text


def _error(message: object) -> None:
    print("runpodkit: " + " ".join(_redact(str(message)).split()), file=sys.stderr)


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        _error(message)
        raise SystemExit(2)


def _emit_json(obj: object, with_env: bool) -> None:
    def strip_env(pod: object) -> object:
        if isinstance(pod, dict) and not with_env:
            return {key: value for key, value in pod.items() if key != "env"}
        return pod

    clean = [strip_env(pod) for pod in obj] if isinstance(obj, list) else strip_env(obj)
    text = json.dumps(clean, indent=2)
    key = os.environ.get("RUNPOD_API_KEY")
    if key:
        text = text.replace(json.dumps(key)[1:-1], "[REDACTED]")
    print(text)


def _read_pod(pod_id: str) -> object:
    if pod_id != "-":
        return RunPod().get_pod(pod_id)
    try:
        return json.load(sys.stdin)
    except ValueError:
        return None


def _cmd_list(args: argparse.Namespace) -> int:
    pods = RunPod().list_pods()
    if not args.all:
        pods = [pod for pod in pods if pod_state(pod) != "TERMINATED"]
    _emit_json(pods, args.with_env)
    return 0


def _cmd_get(args: argparse.Namespace) -> int:
    pod = RunPod().get_pod(args.id)
    _emit_json(pod if pod is not None else {"detail": "pod not found"}, args.with_env)
    return 3 if pod is None else 0


def _cmd_state(args: argparse.Namespace) -> int:
    print(pod_state(_read_pod(args.id)))
    return 0


def _cmd_ssh(args: argparse.Namespace) -> int:
    endpoint = ssh_endpoint(_read_pod(args.id))
    if endpoint is None:
        return 1
    print(_redact(f"{endpoint[0]} {endpoint[1]}"))
    return 0


def _cmd_wait_ssh(args: argparse.Namespace) -> int:
    try:
        ip, port = RunPod().wait_ssh(args.id, timeout=args.timeout)
    except RunPodTimeoutError as error:
        _error(error)
        return 3
    print(_redact(f"{ip} {port}"))
    return 0


def _cmd_wait_status(args: argparse.Namespace) -> int:
    try:
        pod = RunPod().wait_status(args.id, args.status, timeout=args.timeout)
    except RunPodTimeoutError as error:
        _error(error)
        return 3
    _emit_json(pod, args.with_env)
    return 0


def _cmd_start(args: argparse.Namespace) -> int:
    _emit_json(RunPod().start(args.id), args.with_env)
    return 0


def _cmd_stop(args: argparse.Namespace) -> int:
    _emit_json(RunPod().stop(args.id), args.with_env)
    return 0


def _cmd_restart(args: argparse.Namespace) -> int:
    _emit_json(RunPod().restart(args.id), args.with_env)
    return 0


def _cmd_delete(args: argparse.Namespace) -> int:
    try:
        status = RunPod().terminate(args.id)
    except RunPodError as error:
        if error.status is not None:
            print(error.status)
        raise
    print(status)
    return 0


def _cmd_create(args: argparse.Namespace) -> int:
    if args.body == "-":
        body = json.load(sys.stdin)
    else:
        with open(args.body, encoding="utf-8") as source:
            body = json.load(source)
    if not isinstance(body, dict):
        raise ValueError("create body must be a JSON object")
    _emit_json(RunPod().create(body, gpu_ids=args.gpu), args.with_env)
    return 0


def _cmd_volumes(args: argparse.Namespace) -> int:
    _emit_json(RunPod().network_volumes(), with_env=True)
    return 0


def _cmd_gpus(args: argparse.Namespace) -> int:
    gpus = RunPod().gpu_types(secure_cloud=not args.community)
    if args.min_vram is not None:
        gpus = [gpu for gpu in gpus if gpu["memoryInGb"] >= args.min_vram]
    _emit_json(gpus, True)
    return 0


def _cmd_bash_lib(args: argparse.Namespace) -> int:
    print(Path(__file__).resolve().parent / "lib" / "runpod.sh")   # a path, never a secret
    return 0


def _cmd_version(args: argparse.Namespace) -> int:
    print("runpodkit " + __version__)
    return 0


_COMMANDS: dict[str, Callable[[argparse.Namespace], int]] = {
    "list": _cmd_list,
    "get": _cmd_get,
    "state": _cmd_state,
    "ssh": _cmd_ssh,
    "wait-ssh": _cmd_wait_ssh,
    "wait-status": _cmd_wait_status,
    "start": _cmd_start,
    "stop": _cmd_stop,
    "restart": _cmd_restart,
    "delete": _cmd_delete,
    "create": _cmd_create,
    "volumes": _cmd_volumes,
    "gpus": _cmd_gpus,
    "bash-lib": _cmd_bash_lib,
    "version": _cmd_version,
}


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="runpodkit",
        description=("Manage RunPod pods using RUNPOD_API_KEY and RUNPOD_API_URL. "
                     "Exit codes: 0 ok, 1 error, 2 usage, 3 not found / timeout."),
    )
    parser.add_argument("--version", action="version", version=f"runpodkit {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    help_by_command = {
        "list": "list pods (TERMINATED hidden unless --all)",
        "get": "print pod JSON by ID",
        "state": "print the pod state word; ID or - for pod JSON on stdin",
        "ssh": "print the SSH host and port; ID or - for pod JSON on stdin",
        "wait-ssh": "wait for a reachable SSH endpoint and print its host and port",
        "wait-status": "wait for a pod status and print pod JSON",
        "start": "start a pod and print pod JSON",
        "stop": "stop a pod and print pod JSON",
        "restart": "restart a pod and print pod JSON",
        "delete": "terminate a pod and print the HTTP status",
        "create": "create a pod from a JSON body and print pod JSON",
        "volumes": "list network volumes as JSON",
        "gpus": "list GPU types with VRAM, price/hr and stock, cheapest first",
        "bash-lib": "print the path to the Bash library",
        "version": "print the runpodkit version",
    }
    for name in _COMMANDS:
        command = commands.add_parser(name, help=help_by_command[name],
                                      description=help_by_command[name])
        if name in {"get", "state", "ssh", "wait-ssh", "wait-status",
                    "start", "stop", "restart", "delete"}:
            command.add_argument("id", help="pod ID or - for pod JSON on stdin"
                                 if name in {"state", "ssh"} else "pod ID")
        if name == "list":
            command.add_argument("--all", action="store_true", help="include TERMINATED pods")
        if name in {"list", "get", "wait-status", "start", "stop", "restart", "create"}:
            command.add_argument("--with-env", action="store_true",
                                 help="keep the pod env (may contain secrets)")
        if name == "wait-status":
            command.add_argument("status", help="target pod status (case insensitive)")
        if name in {"wait-ssh", "wait-status"}:
            command.add_argument("--timeout", type=float,
                                 default=320 if name == "wait-ssh" else 240,
                                 help="maximum wait in seconds (default: %(default)s)")
        if name == "gpus":
            command.add_argument("--community", action="store_true", help="community-cloud prices")
            command.add_argument("--min-vram", type=float, help="only GPUs with at least this many GB")
        if name == "create":
            command.add_argument("--body", required=True, help="JSON body file or - for stdin")
            command.add_argument("--gpu", action="extend", nargs="+",
                                 help="GPU IDs to try in order; may be repeated")
    return parser


def _silence_stdout() -> None:
    sink = open(os.devnull, "w", encoding="utf-8")
    try:
        os.dup2(sink.fileno(), sys.stdout.fileno())
    except (AttributeError, OSError, ValueError):
        # In-process callers may supply a stream without a file descriptor.
        sys.stdout = sink
    else:
        sink.close()


def main(argv: Optional[list[str]] = None) -> int:
    try:
        try:
            args = _parser().parse_args(argv)
        except SystemExit as error:
            if isinstance(error.code, int):
                return error.code
            return 0 if error.code is None else 2
        code = _COMMANDS[args.command](args)
        sys.stdout.flush()
        return code
    except BrokenPipeError:
        _silence_stdout()
        return 1
    except KeyboardInterrupt:
        return 130
    except (RunPodError, ValueError, OSError) as error:
        _error(error)
        return 1
