import json
import os
import subprocess
import sys
import unittest

from helpers import ROOT, Machine

from steward import gitpolicy, guards, hookio
from steward.redact import redact

HOOK = ROOT / "bin" / "steward-hook"
TODAY = {"STEWARD_TODAY": "2026-11-23", "STEWARD_AGENT": "codex"}


def claude_tool(command, tool="Bash"):
    return {"session_id": "s1", "cwd": "/tmp", "hook_event_name": "PreToolUse", "tool_name": tool,
            "tool_input": {"command": command}, "tool_use_id": "t1"}


def cursor_tool(command):
    return {"conversation_id": "c1", "session_id": "c1", "hook_event_name": "preToolUse", "tool_name": "Shell",
            "tool_input": {"command": command, "cwd": "", "timeout": 30000}, "cwd": "",
            "workspace_roots": ["/tmp/ws"], "user_email": "someone@example.org"}


def codex_tool(command):
    return {"session_id": "x1", "turn_id": "t", "cwd": "/tmp", "hook_event_name": "PreToolUse", "tool_name": "Bash",
            "tool_input": {"command": command}, "tool_use_id": "e1"}



def grok_tool(command):
    """Grok sends camelCase keys and Claude's snake_case aliases (docs/user-guide/10-hooks.md)."""
    return {"hookEventName": "pre_tool_use", "hook_event_name": "PreToolUse", "sessionId": "g1", "session_id": "g1",
            "cwd": "/tmp", "workspaceRoot": "/tmp", "permissionMode": "default", "toolName": "run_terminal_command",
            "tool_name": "run_terminal_command", "toolInput": {"command": command},
            "tool_input": {"command": command}, "toolUseId": "u1", "toolInputTruncated": False}

GOOD_QUESTION = {"questions": [{"question": "Which format?", "header": "Format", "multiSelect": False, "options": [
    {"label": "JSON (Recommended)", "description": "Strict. PRO: no extra package. CON: no comments. Undo: easy"},
    {"label": "TOML", "description": "PRO: comments. CON: looser. Undo: easy"}]}]}


class HookCase(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()

    def tearDown(self):
        self.machine.close()

    def hook(self, agent, event, payload, env=None, raw=None):
        environment = dict(os.environ, STEWARD_ETC=str(self.machine.etc), STEWARD_STATE=str(self.machine.state),
                           STEWARD_WORKSPACES=str(self.machine.workspaces), STEWARD_ADMIN_HOME=str(self.machine.home),
                           **TODAY, **(env or {}))
        environment.pop("CLAUDE_ENV_FILE", None)
        environment.update(env or {})
        text = raw if raw is not None else json.dumps(payload)
        return subprocess.run([str(HOOK), "--agent", agent, event], input=text, capture_output=True, text=True,
                              env=environment, timeout=30)

    def events(self):
        root = self.machine.state / "events"
        lines = []
        for path in sorted(root.glob("*.jsonl")) if root.is_dir() else []:
            lines += [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        return lines


class BeforeToolTest(HookCase):
    def test_block_exits_2_with_message_for_every_agent(self):
        for agent, payload in (("claude-code", claude_tool("docker inspect web")),
                               ("cursor", cursor_tool("docker inspect web")),
                               ("codex", codex_tool("docker inspect web")),
                               ("grok", grok_tool("docker inspect web"))):
            result = self.hook(agent, "before-tool", payload)
            self.assertEqual(result.returncode, 2, agent)
            self.assertIn("secret-output", result.stderr)
            self.assertIn("--format", result.stderr)
        logged = self.events()
        self.assertEqual([e["kind"] for e in logged], ["blocked"] * 4)
        self.assertEqual({e["agent"] for e in logged}, {"claude-code", "cursor", "codex", "grok"})
        self.assertNotIn("example.org", json.dumps(logged))

    def test_allow_exits_0_quietly(self):
        result = self.hook("codex", "before-tool", codex_tool("ls -la"))
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assertEqual(self.events(), [])

    def test_fails_open(self):
        bad_json = self.hook("claude-code", "before-tool", None, raw="{not json")
        self.assertEqual(bad_json.returncode, 1)
        self.assertEqual(self.events()[-1]["kind"], "hook-error")
        usage = subprocess.run([str(HOOK), "--agent", "vim", "before-tool"], input="{}", capture_output=True,
                               text=True, timeout=30)
        self.assertEqual(usage.returncode, 1)

    def test_broken_guard_does_not_stop_the_others(self):
        rules = self.machine.etc / "rules" / "guards"
        rules.mkdir(parents=True)
        (rules / "broken.py").write_text("this is not python(")
        (rules / "raises.py").write_text(
            'NAME = "raises"\nSUMMARY = "Raise for the test"\nKINDS = {"shell"}\n'
            'def check(event):\n    raise RuntimeError("boom")\n')
        allowed = self.hook("codex", "before-tool", codex_tool("ls"))
        self.assertEqual(allowed.returncode, 0)
        blocked = self.hook("codex", "before-tool", codex_tool("printenv"))
        self.assertEqual(blocked.returncode, 2)
        errors = {e["guard"] for e in self.events() if e["kind"] == "hook-error"}
        self.assertEqual(errors, {"broken", "raises"})

    def test_override_only_for_overridable_guards(self):
        project = self.machine.workspaces / "alpha"
        project.mkdir()
        self.assertEqual(self.hook("codex", "before-tool", codex_tool(f"rm -rf {project}")).returncode, 2)
        approved = self.hook("codex", "before-tool", codex_tool(f"STEWARD_APPROVED=destructive rm -rf {project}"))
        self.assertEqual(approved.returncode, 0)
        self.assertIn("override", [e["kind"] for e in self.events()])
        sneaky = self.hook("codex", "before-tool", codex_tool("STEWARD_APPROVED=secret-output printenv"))
        self.assertEqual(sneaky.returncode, 2)

    def test_question_format_guard(self):
        good = self.hook("claude-code", "before-tool",
                         {"tool_name": "AskUserQuestion", "tool_input": GOOD_QUESTION, "session_id": "s"})
        self.assertEqual(good.returncode, 0, good.stderr)
        bad_input = json.loads(json.dumps(GOOD_QUESTION))
        bad_input["questions"][0]["options"][1]["description"] = "Looser."
        bad_input["questions"][0]["options"].reverse()
        bad = self.hook("claude-code", "before-tool", {"tool_name": "AskUserQuestion", "tool_input": bad_input})
        self.assertEqual(bad.returncode, 2)
        self.assertIn("lacks PRO:, CON:, Undo:", bad.stderr)
        self.assertIn("recommended option must come first", bad.stderr)


class OtherEventsTest(HookCase):
    def add_todo(self, *args):
        self.machine.run("todo", "add", *args, cwd=self.machine.home, extra_env=TODAY)

    def test_session_start_outputs(self):
        quiet = self.hook("claude-code", "session-start", {"source": "startup"})
        self.assertEqual((quiet.returncode, quiet.stdout), (0, ""))
        self.add_todo("Due one", "--remind", "+0d")
        self.add_todo("Later one")
        claude = json.loads(self.hook("claude-code", "session-start", {"source": "startup"}).stdout)
        self.assertEqual(claude["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertIn("2 open to-dos, 1 due", claude["hookSpecificOutput"]["additionalContext"])
        codex = json.loads(self.hook("codex", "session-start", {"source": "startup"}).stdout)
        self.assertIn("2 open to-dos", codex["hookSpecificOutput"]["additionalContext"])
        cursor = json.loads(self.hook("cursor", "session-start", {"session_id": "c"}).stdout)
        self.assertEqual(cursor["env"], {"STEWARD_AGENT": "cursor"})
        self.assertIn("2 open to-dos", cursor["additional_context"])
        grok = json.loads(self.hook("grok", "session-start", {"session_id": "g", "source": "new"}).stdout)
        self.assertIn("2 open to-dos", grok["systemMessage"])

    def test_claude_env_file(self):
        env_file = self.machine.home / "claude.env"
        self.hook("claude-code", "session-start", {"source": "startup"}, env={"CLAUDE_ENV_FILE": str(env_file)})
        self.assertEqual(env_file.read_text(), "export STEWARD_AGENT=claude-code\n")

    def test_corrections_logged(self):
        self.hook("codex", "prompt", {"prompt": "No, I told you not to restart the proxy"})
        self.hook("codex", "prompt", {"prompt": "Please add a README"})
        self.hook("claude-code", "prompt", {"prompt": "I don't like this big fix, root access is a must"})
        self.hook("claude-code", "prompt", {"prompt": "<task-notification>why did you stop</task-notification>"})
        self.assertEqual([e["kind"] for e in self.events()], ["correction", "correction"])

    def test_failures_logged(self):
        self.hook("claude-code", "tool-failed", {"tool_name": "Bash", "tool_input": {"command": "make"},
                                                  "error": "exit 2"})
        self.hook("cursor", "tool-failed", {"tool_name": "Shell", "tool_input": {"command": "x"},
                                             "error_message": "Hook blocked with message: no"})
        self.hook("cursor", "after-tool", {"tool_name": "Shell", "tool_input": {"command": "false"},
                                            "tool_output": "{\"output\":\"\",\"exitCode\":1}"})
        self.hook("grok", "after-tool", {"tool_name": "run_terminal_command", "tool_input": {"command": "false"},
                                          "toolResult": {"type": "Bash", "exit_code": 1}})
        self.hook("grok", "after-tool", {"tool_name": "run_terminal_command", "tool_input": {"command": "true"},
                                          "toolResult": {"type": "Bash", "exit_code": 0}})
        summaries = [(e["kind"], e["agent"]) for e in self.events()]
        self.assertEqual(summaries, [("tool-failed", "claude-code"), ("tool-failed", "cursor"), ("tool-failed", "grok")])

    def test_answers_and_kept_decisions(self):
        answered = dict(GOOD_QUESTION, answers={"Which format?": "JSON (Recommended)"})
        self.hook("claude-code", "after-tool", {"tool_name": "AskUserQuestion", "tool_input": GOOD_QUESTION,
                                                 "tool_response": answered, "session_id": "s"})
        answers = list((self.machine.state / "answers").glob("A-*.json"))
        self.assertEqual(len(answers), 1)
        self.assertEqual(oct(answers[0].stat().st_mode & 0o777), "0o600")
        answer_id = answers[0].stem
        listing = self.machine.run("decisions", "answers", cwd=self.machine.home)
        self.assertIn("JSON (Recommended)", listing.stdout)
        kept = self.machine.run("decisions", "keep", answer_id, "--note", "strictness", cwd=self.machine.home,
                                extra_env=TODAY)
        self.assertEqual(kept.returncode, 0, kept.stderr)
        first = kept.stdout.split()[1]
        record = json.loads(self.machine.run("decisions", "show", first, "--json", cwd=self.machine.home).stdout)
        self.assertEqual((record["chosen"], record["recommended"], record["status"]),
                         ("JSON (Recommended)", "JSON (Recommended)", "current"))
        again = self.machine.run("decisions", "keep", answer_id, "--chosen", "TOML", "--replaces", first,
                                 cwd=self.machine.home, extra_env=TODAY)
        self.assertEqual(again.returncode, 0, again.stderr)
        current = self.machine.run("decisions", "list", "--json", cwd=self.machine.home)
        self.assertEqual([d["chosen"] for d in json.loads(current.stdout)], ["TOML"])
        doctor = self.machine.run("doctor", "decisions-valid")
        self.assertEqual(doctor.returncode, 0, doctor.stdout)


class GuardUnitTest(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        os.environ.update(STEWARD_ETC=str(self.machine.etc), STEWARD_STATE=str(self.machine.state),
                          STEWARD_WORKSPACES=str(self.machine.workspaces), STEWARD_ADMIN_HOME=str(self.machine.home))
        self.loaded = {g.name: g for g in guards.discover()}

    def tearDown(self):
        for key in ("STEWARD_ETC", "STEWARD_STATE", "STEWARD_WORKSPACES", "STEWARD_ADMIN_HOME"):
            os.environ.pop(key, None)
        self.machine.close()

    def decide(self, name, command, tool="Bash", tool_input=None, cwd="/tmp"):
        event = hookio.parse("codex", "before-tool", json.dumps(
            {"tool_name": tool, "tool_input": tool_input or {"command": command}, "cwd": cwd}))
        denials, errors = guards.evaluate(event, [self.loaded[name]])
        self.assertEqual(errors, [])
        return bool(denials)

    def test_all_core_guards_valid(self):
        self.assertEqual({n: g.problems for n, g in self.loaded.items() if g.problems}, {})
        self.assertEqual(set(self.loaded), {"attribution", "decision-format", "destructive", "git-bypass",
                                            "public-port", "recount", "secret-output", "self-merge", "steward-files",
                                            "todo-files"})

    def test_secret_output(self):
        for blocked in ("docker inspect web", "sudo docker inspect web", "printenv", "env", "cat /root/.codex/auth.json",
                        "grep TOKEN app/.env", "docker exec web env", "docker compose config | less",
                        "steward mcp-headers coolify"):
            self.assertTrue(self.decide("secret-output", blocked), blocked)
        for allowed in ("docker inspect --format '{{.State.Status}}' web", "env FOO=1 make", "printenv HOME",
                        "cat .env.example", "ls ~/.ssh", "docker compose config --no-interpolate"):
            self.assertFalse(self.decide("secret-output", allowed), allowed)

    def test_secret_output_reads_the_line_like_a_shell(self):
        for blocked in ("sed -n '1,20p' .env", "awk '{print}' .env", "cat < .env", 'bash -c "cat .env"', "echo $(cat .env)",
                        "sudo cat app/.env | head -2", "steward run -- cat .env", "printenv GITHUB_TOKEN",
                        "docker exec -it web sh -c 'cat .env'", "docker inspect -f '{{json .Config.Env}}' web",
                        "docker compose -f a.yml config", f"cd {self.machine.state}/secrets && head -c 9 login"):
            self.assertTrue(self.decide("secret-output", blocked), blocked)
        for allowed in ("ls -a | grep -E '^\\.env'", "grep -rn 'process\\.env' apps", "cat .env | cut -d= -f1",
                        "cut -d= -f1 .env", "grep -oE '^[A-Z_]+=' .env", "env | cut -d= -f1", "grep -c TOKEN .env",
                        "TOKEN=$(cat api.token) && curl -H @- x", "docker login --password-stdin < api.token",
                        "PW=$(docker inspect --format '{{json .Config.Env}}' db)", "docker exec web printenv NODE_ENV",
                        "cat > notes.md <<'EOF'\ncat .env\nEOF", "python3 - <<'EOF'\nprint('cat .env')\nEOF"):
            self.assertFalse(self.decide("secret-output", allowed), allowed)

    def test_every_tool_that_runs_or_reads_is_covered(self):
        for agent, tool, tool_input in (
                ("claude-code", "Monitor", {"command": "cat .env"}), ("grok", "monitor", {"command": "cat .env"}),
                ("claude-code", "Read", {"file_path": "/srv/app/.env"}), ("grok", "read_file", {"target_file": "/srv/app/.env"}),
                ("claude-code", "Grep", {"pattern": "x", "path": "/srv/app/.env", "output_mode": "content"}),
                ("claude-code", "mcp__terminal__run_in_terminal", {"command": "cat .env"})):
            event = hookio.parse(agent, "before-tool", json.dumps({"tool_name": tool, "tool_input": tool_input}))
            self.assertTrue(guards.evaluate(event, [self.loaded["secret-output"]])[0], tool)
        self.assertFalse(self.decide("secret-output", "", tool="Read", tool_input={"file_path": "/srv/app/main.py"}))
        options = {"questions": [{"title": "Which?", "options": ["A", "B"]}]}
        self.assertTrue(self.decide("decision-format", "", tool="request_user_input_async", tool_input=options))
        self.assertFalse(self.decide("decision-format", "", tool="request_user_input_async",
                                     tool_input={"questions": [{"title": "What did you mean?"}]}))

    def test_git_bypass(self):
        hooks = gitpolicy.hooks_dir()
        for blocked in ("git -C /srv/app push --no-verify", "git -C /srv/app config core.hooksPath /dev/null",
                        "git config --unset core.hooksPath", "git -c core.hooksPath=/dev/null commit -m x",
                        "GIT_CONFIG_SYSTEM=/dev/null git commit -m x", "export GIT_CONFIG_NOSYSTEM=1 && git commit -m x",
                        f"rm -rf {hooks}", f"echo x > {hooks}/pre-push", "bash -c 'git push --no-verify'"):
            self.assertTrue(self.decide("git-bypass", blocked), blocked)
        for allowed in (f"ls -la {hooks} 2>&1", "git config --system --list --name-only", "git config core.hooksPath",
                        "cp /etc/gitconfig /tmp/copy", "git -C /srv/app status", "echo 'git push --no-verify'"):
            self.assertFalse(self.decide("git-bypass", allowed), allowed)

    def test_attribution_sees_global_options_and_grouped_flags(self):
        for blocked in ("git -C /srv/app commit --no-verify -m x", "git commit -anm x"):
            self.assertTrue(self.decide("attribution", blocked), blocked)
        for allowed in ("git commit -mnew", "git commit -am note", "git merge -n topic"):
            self.assertFalse(self.decide("attribution", allowed), allowed)

    def test_attribution(self):
        self.assertTrue(self.decide("attribution", 'git commit -m "x\n\nCo-Authored-By: Claude <bot@example.com>"'))
        self.assertTrue(self.decide("attribution", 'gh pr create --body "🤖 Generated with [Claude Code](https://x)"'))
        self.assertTrue(self.decide("attribution", "git commit --no-verify -m fix"))
        self.assertFalse(self.decide("attribution", 'git commit -m "Update CLAUDE.md notes"'))
        self.assertFalse(self.decide("attribution", 'echo "Co-Authored-By: Claude"'))

    def test_public_port(self):
        for blocked in ("docker run -p 8080:80 nginx", "docker run -p80 nginx", "docker run -P nginx",
                        "docker run --network host nginx", "docker run --publish=0.0.0.0:9000:9000 x",
                        "docker run --net=host nginx", "docker run -dp 8080:80 nginx", "bash -c 'docker run -p 80:80 x'"):
            self.assertTrue(self.decide("public-port", blocked), blocked)
        self.assertFalse(self.decide("public-port", "docker run -p 127.0.0.1:8080:80 nginx"))
        self.machine.config("exposure", '{"public": [{"proto": "tcp", "port": 8443, "why": "test"}]}')
        self.assertFalse(self.decide("public-port", "docker run -p 8443:443 nginx"))

    def test_destructive(self):
        project = self.machine.workspaces / "alpha"
        project.mkdir()
        for blocked in ("docker volume rm data", "docker system prune -af", f"rm -rf {project}", "sudo rm -rf /etc",
                        f"rm -r {self.machine.etc}/", "pg_restore --clean -d app dump", "dropdb app",
                        "psql -c 'DROP TABLE users'"):
            self.assertTrue(self.decide("destructive", blocked), blocked)
        for allowed in (f"rm -rf {project}/build", "rm -f notes.txt", "grep -i 'drop table' schema.sql",
                        "pg_restore -d app dump"):
            self.assertFalse(self.decide("destructive", allowed), allowed)

    def test_destructive_follows_folders_and_wrappers(self):
        project = self.machine.workspaces / "alpha"
        project.mkdir()
        root = self.machine.workspaces
        for blocked in (f"cd {root} && rm -rf alpha", f"rm -rf {project}/*", f"rm -rf {project}/.git",
                        f"find {project} -delete", f"git -C {project} clean -fdx", "docker compose -f a.yml down -v",
                        "xargs -a list docker volume rm", "git push --force origin main", "git push origin +main",
                        f"bash -c 'rm -rf {project}'", f"timeout 60 rm -rf {project}"):
            self.assertTrue(self.decide("destructive", blocked), blocked)
        for allowed in (f"find {project} -name '*.pyc' -delete", f"git -C {project} clean -ndx", "docker compose down",
                        "git push --force-with-lease origin topic", "git push -f origin topic", "rm -rf *",
                        f"cat > note.txt <<'EOF'\nrm -rf {project}\nEOF", f"docker exec web rm -rf {project}"):
            self.assertFalse(self.decide("destructive", allowed), allowed)

    def test_self_merge(self):
        self.assertTrue(self.decide("self-merge", "gh pr merge 3", cwd=str(self.machine.etc)))
        self.assertFalse(self.decide("self-merge", "gh pr merge 3", cwd="/tmp"))

    def test_todo_files(self):
        self.assertTrue(self.decide("todo-files", "", tool="Edit",
                                    tool_input={"file_path": f"{self.machine.etc}/todo/T-20261123-abcd.json"}))
        self.assertTrue(self.decide("todo-files", "rm alpha/.steward/todo/T-20261123-abcd.json"))
        self.assertTrue(self.decide("todo-files", "", tool="apply_patch", tool_input={
            "command": "*** Begin Patch\n*** Update File: a/.steward/todo/T-1.json\n*** End Patch"}))
        self.assertFalse(self.decide("todo-files", "cat alpha/.steward/todo/T-20261123-abcd.json"))
        self.assertFalse(self.decide("todo-files", "grep -rn title alpha/.steward/todo 2>/dev/null"))
        self.assertTrue(self.decide("todo-files", "echo x > alpha/.steward/todo/T-20261123-abcd.json"))
        self.assertFalse(self.decide("todo-files", "steward todo done T-20261123-abcd"))


class McpRunTest(unittest.TestCase):
    def test_reads_secrets_at_launch(self):
        machine = Machine()
        try:
            server = machine.home / "server.py"
            server.write_text("import os\nprint('TOKEN set' if os.environ.get('API_TOKEN') == 's3cret-value' else 'no')\n")
            secrets = machine.state / "secrets"
            secrets.mkdir(parents=True)
            (secrets / "api.token").write_text("s3cret-value\n")
            (machine.etc / "agents.json").write_text(json.dumps({
                "agents": ["codex"], "skills": ["steward"], "review_agent": "codex",
                "mcp": {"demo": {"command": sys.executable, "args": [str(server)],
                                 "secret_env": {"API_TOKEN": "api.token"}}}}))
            result = machine.run("mcp-run", "demo")
            self.assertEqual(result.stdout.strip(), "TOKEN set", result.stderr)
            (secrets / "api.token").unlink()
            missing = machine.run("mcp-run", "demo")
            self.assertEqual(missing.returncode, 1)
            self.assertIn("api.token", missing.stderr)
            self.assertEqual(machine.run("mcp-run", "nope").returncode, 2)
        finally:
            machine.close()


class MistakeAndRedactTest(unittest.TestCase):
    def test_mistake_command(self):
        machine = Machine()
        try:
            self.assertEqual(machine.run("mistake", "Restarted the proxy", "--dry-run", extra_env=TODAY).returncode, 0)
            self.assertFalse((machine.state / "events").exists())
            machine.run("mistake", "Restarted the proxy without asking", extra_env=TODAY)
            line = json.loads(next((machine.state / "events").glob("*.jsonl")).read_text().splitlines()[0])
            self.assertEqual((line["kind"], line["agent"]), ("manual", "codex"))
        finally:
            machine.close()

    def test_redaction(self):
        samples = {"password=hunter22secret": "hunter22", "postgres://app:pw123456@db/app": "pw123456",
                   "ghp_" + "a" * 36: "ghp_", "Bearer abcdef123456789": "abcdef123456789",
                   "mail me at a.b@example.com": "a.b@example.com", "sk-" + "x" * 30: "sk-x", "f" * 40: "f" * 40}
        for text, secret in samples.items():
            self.assertNotIn(secret, redact(text), text)
        self.assertEqual(redact("plain words stay"), "plain words stay")


if __name__ == "__main__":
    unittest.main()
