from __future__ import annotations

import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from typing import Optional


REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
LIB = REPO / "runpodkit" / "lib" / "runpod.sh"
FIXTURES = REPO / "tests" / "fixtures"


class BashTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        configured = os.environ.get("RUNPODKIT_TEST_BASHES")
        if configured is None:
            bash = shutil.which("bash")
            if bash is None:
                raise unittest.SkipTest("bash is missing")
            cls.bashes = [bash]
        else:
            cls.bashes = configured.split(":")
            for bash in cls.bashes:
                if not Path(bash).is_absolute():
                    raise RuntimeError("RUNPODKIT_TEST_BASHES requires an absolute path: " + bash)
                if not Path(bash).is_file() or not os.access(bash, os.X_OK):
                    raise RuntimeError("bash is not an executable file: " + bash)

    def workspace(self) -> Path:
        directory = tempfile.TemporaryDirectory(prefix="runpodkit-bash-")
        self.addCleanup(directory.cleanup)
        return Path(directory.name)

    def environment(self, directory: Path) -> dict[str, str]:
        # Deliberately inherit no credentials, shell startup hooks, or CLI overrides.
        return {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": str(directory),
            "PYTHONPATH": str(REPO),
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def recording_stub(self, directory: Path, bash: str) -> Path:
        # A space in the filename also verifies that the CLI override is quoted.
        stub = directory / "recording cli"
        stub.write_text(
            "#!" + bash + "\n" + textwrap.dedent("""\
                set -uo pipefail
                printf '%s\\n' "$@" >> "$RPK_ARGS"
                printf '%s\\n' "${RUNPOD_API_KEY:-}" >> "$RPK_KEYS"
                printf '%s\\n' "${RUNPOD_API_URL:-}" >> "$RPK_URLS"
                case "${RPK_MODE:-normal}" in
                    state-empty) exit 0 ;;
                    state-fail) printf '%s\\n' RUNNING; exit 7 ;;
                    ssh-fail) exit 7 ;;
                esac
                case "${1:-}" in
                    state|ssh) exec "$RPK_PYTHON" -m runpodkit "$@" ;;
                    get)
                        case "${RPK_MODE:-normal}" in
                            missing) printf '%s\\n' '{"detail": "pod not found"}'; exit 3 ;;
                            fail) exit 7 ;;
                        esac
                        printf '%s\\n' '{"id":"pod-id","status":"RUNNING","runtime":null}'
                        ;;
                    wait-ssh)
                        case "${RPK_MODE:-normal}" in
                            timeout) exit 3 ;;
                            fail) exit 7 ;;
                        esac
                        printf '%s\\n' '203.0.113.10 22088'
                        ;;
                    delete)
                        case "${RPK_MODE:-normal}" in
                            missing) printf '%s\\n' 404 ;;
                            fail) printf '%s\\n' 500; exit 1 ;;
                            transport) exit 1 ;;
                            *) printf '%s\\n' 204 ;;
                        esac
                        ;;
                    start|stop|restart)
                        if [ "${RPK_MODE:-normal}" = fail ]; then exit 7; fi
                        printf '%s\\n' '{"id":"pod-id"}'
                        ;;
                    *) exit 99 ;;
                esac
                """),
            encoding="utf-8",
        )
        stub.chmod(0o755)
        return stub

    def scenario(
        self, body: str, expected: str, *, stderr: str = "",
        argv: Optional[list[str]] = None, keys: Optional[list[str]] = None,
        urls: Optional[list[str]] = None,
    ) -> None:
        for bash in self.bashes:
            with self.subTest(bash=bash):
                directory = self.workspace()
                stub = self.recording_stub(directory, bash)
                env = self.environment(directory)
                env.update({
                    "RUNPODKIT_CLI": str(stub),
                    "RPK_ARGS": str(directory / "args"),
                    "RPK_KEYS": str(directory / "keys"),
                    "RPK_URLS": str(directory / "urls"),
                    "RPK_PYTHON": sys.executable,
                    "RPK_STUB": str(stub),
                    "RPK_REPO": str(REPO),
                    "RPK_FIXTURES": str(FIXTURES),
                })
                script = directory / "scenario.sh"
                script.write_text(
                    "set -uo pipefail\n. " + shlex.quote(str(LIB)) + "\n"
                    + textwrap.dedent(body).strip() + "\necho AFTER\n",
                    encoding="utf-8",
                )
                result = subprocess.run(
                    [bash, str(script)], cwd=directory, env=env,
                    capture_output=True, text=True, timeout=60,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("AFTER", result.stdout.splitlines())
                self.assertEqual(result.stdout, expected + "AFTER\n")
                self.assertEqual(result.stderr, stderr)
                self.assertNotIn("unbound variable", result.stderr)
                for filename, wanted in (("args", argv), ("keys", keys), ("urls", urls)):
                    path = directory / filename
                    actual = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
                    if wanted is not None:
                        self.assertEqual(actual, wanted)
                    if filename == "args":
                        self.assertNotIn("sekrit-RP", "\n".join(actual))
                        self.assertNotIn("sekrit-ENV", "\n".join(actual))

    def test_state_running(self) -> None:
        self.scenario('rp_state < "$RPK_FIXTURES/pod_running.json"', "RUNNING\n",
                      argv=["state", "-"], keys=[""])

    def test_state_exited(self) -> None:
        self.scenario('rp_state < "$RPK_FIXTURES/pod_exited.json"', "EXITED\n")

    def test_state_starting(self) -> None:
        self.scenario("printf '%s\\n' '{\"status\":\"RUNNING\",\"runtime\":null}' | rp_state",
                      "STARTING\n")

    def test_state_garbage(self) -> None:
        self.scenario("printf '%s\\n' garbage | rp_state", "NOTFOUND\n")

    def test_state_empty_stdin(self) -> None:
        self.scenario("rp_state < /dev/null", "NOTFOUND\n")

    def test_state_silent_cli(self) -> None:
        self.scenario("export RPK_MODE=state-empty\nrp_state < /dev/null\nprintf 'RC=%s\\n' \"$?\"",
                      "NOTFOUND\nRC=0\n")

    def test_state_failed_cli(self) -> None:
        self.scenario("export RPK_MODE=state-fail\nrp_state < /dev/null\nprintf 'RC=%s\\n' \"$?\"",
                      "NOTFOUND\nRC=0\n")

    def test_ssh_running(self) -> None:
        self.scenario('rp_ssh < "$RPK_FIXTURES/pod_running.json"',
                      "203.0.113.10 22088\n", argv=["ssh", "-"])

    def test_ssh_exited(self) -> None:
        self.scenario('rp_ssh < "$RPK_FIXTURES/pod_exited.json"\nprintf "RC=%s\\n" "$?"',
                      "RC=0\n")

    def test_ssh_exited_read_leaves_port_empty(self) -> None:
        self.scenario("""
            info=$(< "$RPK_FIXTURES/pod_exited.json")
            PH=old-host PP=old-port
            read PH PP < <(echo "$info" | rp_ssh)
            printf 'HOST=<%s> PORT=<%s>\n' "$PH" "$PP"
            """, "HOST=<> PORT=<>\n")

    def test_ssh_failed_cli(self) -> None:
        self.scenario('export RPK_MODE=ssh-fail\nrp_ssh < /dev/null\nprintf "RC=%s\\n" "$?"',
                      "RC=0\n")

    def test_nonexported_rp_key(self) -> None:
        self.scenario('RP=sekrit-RP\nrp_delete pod-id', "204\n",
                      argv=["delete", "pod-id"], keys=["sekrit-RP"])

    def test_exported_environment_key(self) -> None:
        self.scenario('unset RP\nexport RUNPOD_API_KEY=sekrit-ENV\nrp_delete pod-id',
                      "204\n", keys=["sekrit-ENV"])

    def test_rp_key_wins(self) -> None:
        self.scenario('RP=sekrit-RP\nexport RUNPOD_API_KEY=sekrit-ENV\nrp_delete pod-id',
                      "204\n", keys=["sekrit-RP"])

    def test_empty_rp_falls_back_to_environment_key(self) -> None:
        self.scenario('RP=\nexport RUNPOD_API_KEY=sekrit-ENV\nrp_delete pod-id',
                      "204\n", keys=["sekrit-ENV"])

    def test_neither_key_set(self) -> None:
        self.scenario('unset RP RUNPOD_API_KEY\nrp_delete pod-id', "204\n", keys=[""])

    def test_rp_key_does_not_leak(self) -> None:
        self.scenario("""
            RP=sekrit-RP
            unset RUNPOD_API_KEY
            rp_delete pod-id
            printf 'KEY_SET=<%s>\n' "${RUNPOD_API_KEY+x}"
            """, "204\nKEY_SET=<>\n", keys=["sekrit-RP"])

    def test_existing_caller_key_is_preserved(self) -> None:
        self.scenario("""
            RP=sekrit-RP
            export RUNPOD_API_KEY=sekrit-ENV
            rp_delete pod-id
            printf 'KEY=%s\n' "$RUNPOD_API_KEY"
            """, "204\nKEY=sekrit-ENV\n", keys=["sekrit-RP"])

    def test_nonexported_url_reaches_cli_without_leaking_export(self) -> None:
        self.scenario("""
            RUNPOD_API_URL=http://example.invalid/v2
            rp_delete pod-id
            if printenv RUNPOD_API_URL; then echo LEAK; fi
            printf 'URL=%s\n' "$RUNPOD_API_URL"
            """, "204\nURL=http://example.invalid/v2\n",
                      urls=["http://example.invalid/v2"])

    def test_get_missing_returns_zero_and_json(self) -> None:
        self.scenario("""
            export RPK_MODE=missing
            info=$(rp_get pod-id)
            printf 'RC=%s\n%s\n' "$?" "$info"
            printf '%s\n' "$info" | rp_state
            """, 'RC=0\n{"detail": "pod not found"}\nNOTFOUND\n',
                      argv=["get", "pod-id", "state", "-"])

    def test_get_success(self) -> None:
        self.scenario('rp_get pod-id\nprintf "RC=%s\\n" "$?"',
                      '{"id":"pod-id","status":"RUNNING","runtime":null}\nRC=0\n',
                      argv=["get", "pod-id"])

    def test_get_other_failure_returns_one(self) -> None:
        self.scenario('export RPK_MODE=fail\nrp_get pod-id\nprintf "RC=%s\\n" "$?"',
                      "RC=1\n")

    def test_wait_ssh_timeout_returns_one(self) -> None:
        self.scenario('export RPK_MODE=timeout\nrp_wait_ssh pod-id 5\nprintf "RC=%s\\n" "$?"',
                      "RC=1\n", argv=["wait-ssh", "pod-id", "--timeout", "5"])

    def test_wait_ssh_success(self) -> None:
        self.scenario('rp_wait_ssh pod-id 5\nprintf "RC=%s\\n" "$?"',
                      "203.0.113.10 22088\nRC=0\n",
                      argv=["wait-ssh", "pod-id", "--timeout", "5"])

    def test_wait_ssh_default_timeout(self) -> None:
        self.scenario('rp_wait_ssh pod-id', "203.0.113.10 22088\n",
                      argv=["wait-ssh", "pod-id", "--timeout", "320"])

    def test_wait_ssh_other_failure_returns_one(self) -> None:
        self.scenario('export RPK_MODE=fail\nrp_wait_ssh pod-id 5\nprintf "RC=%s\\n" "$?"',
                      "RC=1\n")

    def test_delete_prints_204(self) -> None:
        self.scenario('rp_delete pod-id\nprintf "RC=%s\\n" "$?"', "204\nRC=0\n",
                      argv=["delete", "pod-id"])

    def test_delete_missing_prints_404(self) -> None:
        self.scenario('export RPK_MODE=missing\nrp_delete pod-id\nprintf "RC=%s\\n" "$?"',
                      "404\nRC=0\n")

    def test_delete_preserves_failure_status_and_code(self) -> None:
        self.scenario('export RPK_MODE=fail\nrp_delete pod-id\nprintf "RC=%s\\n" "$?"',
                      "500\nRC=1\n")

    def test_delete_transport_failure(self) -> None:
        self.scenario('export RPK_MODE=transport\nrp_delete pod-id\nprintf "RC=%s\\n" "$?"',
                      "RC=1\n")

    def test_action_start(self) -> None:
        self.scenario('rp_action pod-id start\nprintf "RC=%s\\n" "$?"',
                      '{"id":"pod-id"}\nRC=0\n', argv=["start", "pod-id"])

    def test_action_stop(self) -> None:
        self.scenario('rp_action pod-id stop', '{"id":"pod-id"}\n', argv=["stop", "pod-id"])

    def test_action_restart(self) -> None:
        self.scenario('rp_action pod-id restart', '{"id":"pod-id"}\n', argv=["restart", "pod-id"])

    def test_action_preserves_cli_failure_status(self) -> None:
        self.scenario('export RPK_MODE=fail\nrp_action pod-id start\nprintf "RC=%s\\n" "$?"',
                      "RC=7\n")

    def test_action_invalid(self) -> None:
        self.scenario('rp_action pod-id bogus\nprintf "RC=%s\\n" "$?"', "RC=2\n",
                      stderr="rp_action: action must be start, stop, or restart\n", argv=[])

    def test_get_missing_id(self) -> None:
        self.scenario('rp_get\nprintf "RC=%s\\n" "$?"', "RC=2\n",
                      stderr="rp_get: ID is required\n", argv=[])

    def test_get_empty_id(self) -> None:
        self.scenario('rp_get ""\nprintf "RC=%s\\n" "$?"', "RC=2\n",
                      stderr="rp_get: ID is required\n", argv=[])

    def test_action_missing_arguments(self) -> None:
        self.scenario('rp_action\nprintf "RC=%s\\n" "$?"', "RC=2\n",
                      stderr="rp_action: ID and action are required\n", argv=[])

    def test_action_missing_action(self) -> None:
        self.scenario('rp_action pod-id\nprintf "RC=%s\\n" "$?"', "RC=2\n",
                      stderr="rp_action: ID and action are required\n", argv=[])

    def test_action_empty_id(self) -> None:
        self.scenario('rp_action "" start\nprintf "RC=%s\\n" "$?"', "RC=2\n",
                      stderr="rp_action: ID and action are required\n", argv=[])

    def test_delete_missing_id(self) -> None:
        self.scenario('rp_delete\nprintf "RC=%s\\n" "$?"', "RC=2\n",
                      stderr="rp_delete: ID is required\n", argv=[])

    def test_wait_ssh_missing_id(self) -> None:
        self.scenario('rp_wait_ssh\nprintf "RC=%s\\n" "$?"', "RC=2\n",
                      stderr="rp_wait_ssh: ID is required\n", argv=[])

    def test_cli_shell_function_state(self) -> None:
        self.scenario("""
            unset RUNPODKIT_CLI
            runpodkit() { PYTHONPATH="$RPK_REPO" "$RPK_PYTHON" -m runpodkit "$@"; }
            rp_state < "$RPK_FIXTURES/pod_running.json"
            """, "RUNNING\n", argv=[])

    def test_cli_shell_function_ssh(self) -> None:
        self.scenario("""
            unset RUNPODKIT_CLI
            runpodkit() { PYTHONPATH="$RPK_REPO" "$RPK_PYTHON" -m runpodkit "$@"; }
            rp_ssh < "$RPK_FIXTURES/pod_running.json"
            """, "203.0.113.10 22088\n", argv=[])

    def test_cli_shell_function_state_exited(self) -> None:
        self.scenario("""
            unset RUNPODKIT_CLI
            runpodkit() { PYTHONPATH="$RPK_REPO" "$RPK_PYTHON" -m runpodkit "$@"; }
            rp_state < "$RPK_FIXTURES/pod_exited.json"
            """, "EXITED\n", argv=[])

    def test_cli_shell_function_ssh_exited(self) -> None:
        self.scenario("""
            unset RUNPODKIT_CLI
            runpodkit() { PYTHONPATH="$RPK_REPO" "$RPK_PYTHON" -m runpodkit "$@"; }
            rp_ssh < "$RPK_FIXTURES/pod_exited.json"
            printf 'RC=%s\\n' "$?"
            """, "RC=0\n", argv=[])

    def test_cli_recording_function_key_environment_and_isolation(self) -> None:
        self.scenario("""
            unset RUNPODKIT_CLI RUNPOD_API_KEY
            RP=sekrit-RP
            runpodkit() {
                printenv RUNPOD_API_KEY
                "$RPK_STUB" "$@"
                RUNPOD_API_KEY=changed
                RUNPOD_API_URL=changed
            }
            RUNPOD_API_URL=http://example.invalid/v2
            rp_delete pod-id
            printf 'KEY_SET=<%s> URL=%s\n' "${RUNPOD_API_KEY+x}" "$RUNPOD_API_URL"
            """, "sekrit-RP\n204\nKEY_SET=<> URL=http://example.invalid/v2\n",
                      argv=["delete", "pod-id"], keys=["sekrit-RP"],
                      urls=["http://example.invalid/v2"])

    def test_posix_function_key_does_not_leak(self) -> None:
        self.scenario("""
            set -o posix
            unset RUNPODKIT_CLI RUNPOD_API_KEY
            RP=sekrit-RP
            runpodkit() { printenv RUNPOD_API_KEY; "$RPK_STUB" "$@"; }
            rp_delete pod-id
            printf 'KEY_SET=<%s>\n' "${RUNPOD_API_KEY+x}"
            """, "sekrit-RP\n204\nKEY_SET=<>\n", keys=["sekrit-RP"])

    def test_empty_cli_override_uses_shell_function(self) -> None:
        self.scenario("""
            RUNPODKIT_CLI=
            runpodkit() { "$RPK_STUB" "$@"; }
            rp_delete pod-id
            """, "204\n", argv=["delete", "pod-id"])

    def test_source_under_errexit_preserves_shell_state(self) -> None:
        self.scenario("""
            set -e
            trap ':' USR1
            IFS=:
            before_options=$(set +o)
            before_traps=$(trap -p)
            key=caller state=caller endpoint=caller status=caller id=caller action=caller
            . """ + shlex.quote(str(LIB)) + """
            [ "$(set +o)" = "$before_options" ]
            [ "$(trap -p)" = "$before_traps" ]
            [ "$IFS" = : ]
            rp_get pod-id >/dev/null
            rp_state < /dev/null
            rp_ssh < "$RPK_FIXTURES/pod_exited.json"
            rp_action pod-id start >/dev/null
            rp_delete pod-id >/dev/null
            rp_wait_ssh pod-id >/dev/null
            [ "$key/$state/$endpoint/$status/$id/$action" = caller/caller/caller/caller/caller/caller ]
            [ "$(set +o)" = "$before_options" ]
            [ "$(trap -p)" = "$before_traps" ]
            [ "$IFS" = : ]
            """, "NOTFOUND\n")

    def test_bash_syntax(self) -> None:
        for bash in self.bashes:
            with self.subTest(bash=bash):
                directory = self.workspace()
                result = subprocess.run(
                    [bash, "-n", str(LIB)], cwd=directory,
                    env=self.environment(directory), capture_output=True,
                    text=True, timeout=60,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertEqual(result.stderr, "")

    def test_no_forbidden_bash_constructs(self) -> None:
        source = LIB.read_text(encoding="utf-8")
        forbidden = (
            r"declare\s+-A", r"\bmapfile\b", r"\breadarray\b", r",,\}", r"\^\^\}",
            r"local\s+-n", r"\|&", r"declare\s+-g", r"readlink\s+-f", r"\brealpath\b",
            r"command\s+-v", r"type\s+-P", r"\bwhich\s", r"\$\{[^}]+\[@\]\}",
            r"\bexit\b",
        )
        for pattern in forbidden:
            with self.subTest(pattern=pattern):
                self.assertIsNone(re.search(pattern, source))


if __name__ == "__main__":
    unittest.main()
