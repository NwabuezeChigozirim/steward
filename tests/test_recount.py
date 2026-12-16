import json
import os
import subprocess
import unittest

from helpers import ROOT, Machine

from steward import finish, habits, recount, review
from steward.config import ConfigError

HOOK = ROOT / "bin" / "steward-hook"
LONG = "I want the login page to show the company name and then " * 10


class HookCase(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        self.env = {"STEWARD_ETC": str(self.machine.etc), "STEWARD_STATE": str(self.machine.state),
                    "STEWARD_WORKSPACES": str(self.machine.workspaces), "STEWARD_ADMIN_HOME": str(self.machine.home)}
        self.saved = {k: os.environ.get(k) for k in (*self.env, "STEWARD_REVIEW", "STEWARD_RECOUNT", "CLAUDE_CODE_ENTRYPOINT")}
        for key in self.saved:
            os.environ.pop(key, None)
        os.environ.update(self.env)

    def tearDown(self):
        for key, value in self.saved.items():
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
        self.machine.close()

    def hook(self, event, agent="claude-code", env=None, **payload):
        payload = {"session_id": "s1", "cwd": str(self.machine.workspaces / "app"), **payload}
        return subprocess.run([str(HOOK), "--agent", agent, event], input=json.dumps(payload), capture_output=True,
                              text=True, env=dict(os.environ, **(env or {})), timeout=30)

    def say(self, text, **more):
        out = self.hook("prompt", prompt=text, **more).stdout
        return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""

    def tool(self, command="", tool="Bash", tool_input=None, **more):
        return self.hook("before-tool", tool_name=tool, tool_input=tool_input or {"command": command}, **more)

    def end(self, message, **more):
        return self.hook("stop", last_assistant_message=message, **more)


class RecountTest(HookCase):
    def test_long_instruction_waits_for_the_go_ahead(self):
        self.assertEqual(self.say("Fix the typo on the login page"), "")
        self.assertEqual(self.tool("git commit -m x").returncode, 0)
        self.assertIn("My understanding", self.say(LONG))
        for blocked in ("git commit -m x", "echo x > app.py", "npm install", "sed -i s/a/b/ app.py", "gh pr create --fill",
                        "docker compose up -d", "steward app deploy web", "cd /srv && rm old", "git checkout -b new"):
            self.assertEqual(self.tool(blocked).returncode, 2, blocked)
        for allowed in ("git status && git log -3", "rg name src | head", "cat app.py", "echo x > /tmp/notes", "git diff 2>/dev/null",
                        "docker ps", "docker logs web", "gh pr view 3", "steward help", "steward todo list", "git branch -a",
                        "python3 -c 'print(1)'", "curl -s https://example.org"):
            self.assertEqual(self.tool(allowed).returncode, 0, allowed)
        edit = {"file_path": str(self.machine.workspaces / "app" / "a.py"), "content": "x"}
        self.assertEqual(self.tool(tool="Write", tool_input=edit).returncode, 2)
        self.assertEqual(self.tool(tool="Write", tool_input={**edit, "file_path": "/tmp/x.py"}).returncode, 0)
        self.assertEqual(self.tool(tool="mcp__supabase__execute_sql", tool_input={"query": "select 1"}).returncode, 0)
        self.assertEqual(self.tool(tool="mcp__supabase__execute_sql", tool_input={"query": "update a set b=1"}).returncode, 2)
        self.assertEqual(self.tool(tool="mcp__supabase__apply_migration", tool_input={"query": "x"}).returncode, 2)
        self.end("Looked around.\n\n## My understanding\n- The name on the login page\n\nGo ahead?")
        self.say("<task-notification>go</task-notification>")
        self.assertEqual(self.tool("git commit -m x").returncode, 2, "a notification is not the operator")
        self.assertIn("still waiting", self.say("What about the mobile page?"))
        self.assertEqual(self.tool("git commit -m x").returncode, 2)
        self.assertIn("approved", self.say("Alright, proceed"))
        self.assertEqual(self.tool("git commit -m x").returncode, 0)
        resumed = json.loads(self.hook("session-start", source="compact").stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("The name on the login page", resumed)

    def test_question_needs_no_recount(self):
        self.say(LONG)
        self.end("It already shows the name.")
        self.assertEqual(self.tool("git commit -m x").returncode, 0)

    def test_waiting_for_background_work_keeps_the_lock(self):
        self.say(LONG)
        self.end("Still reading.", background_tasks=[{"id": "1", "status": "running"}])
        self.assertEqual(self.tool("git commit -m x").returncode, 2)

    def test_answer_through_the_question_tool_counts(self):
        self.say(LONG)
        self.end("My understanding: the name.")
        questions = [{"question": "Start?", "options": [{"label": "Go ahead"}, {"label": "Wait"}]}]
        self.hook("after-tool", tool_name="AskUserQuestion", tool_input={"questions": questions},
                  tool_response={"answers": {"Start?": "Go ahead"}})
        self.assertEqual(self.tool("git commit -m x").returncode, 0)

    def test_where_it_stays_out_of_the_way(self):
        for env in ({"STEWARD_REVIEW": "1"}, {"STEWARD_RECOUNT": "off"}, {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}):
            self.assertEqual(self.hook("prompt", prompt=LONG, env=env).stdout, "")
        self.assertEqual(self.say(LONG + " just do it"), "")
        self.assertEqual(self.say("Here is the log <pasted_content id=\"1\">" + LONG + "</pasted_content id=\"1\">"), "")
        self.assertEqual(self.tool("git commit -m x").returncode, 0)
        self.machine.config("recount", json.dumps({"words": 0}))
        self.assertEqual(self.say(LONG), "")
        self.assertIn("My understanding", self.say("Echo your understanding first"))

    def test_grok_learns_from_the_block(self):
        self.assertEqual(self.hook("prompt", agent="grok", prompt=LONG).stdout, "")
        blocked = self.hook("before-tool", agent="grok", tool_name="search_replace", tool_input={"file_path": "/srv/a.py"})
        self.assertEqual(blocked.returncode, 2)
        self.assertIn("My understanding", blocked.stderr)

    def test_reading_replies(self):
        for text in ("go", "Proceed", "yes, install the skills and start", "Alright, proceed, and let's use option A", "Looks right, go.",
                     "Alright, deploy the latest code then", "Merged, wire it", "Please do the commits", "good, also keep the logo",
                     "ok", "yes you can push"):
            self.assertTrue(recount.approves(text), text)
        for text in ("Yes, but I can't see the partners", "what does the second point mean?", "don't start yet", "no",
                     "wait, do not proceed until I check", "I have a question about the wildcard", "use the other one instead",
                     "Yeah, you're getting me. But I want one more change", "when I go to the page it is empty"):
            self.assertFalse(recount.approves(text), text)


class FinishTest(HookCase):
    def setUp(self):
        super().setUp()
        self.repo = self.machine.workspaces / "app"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "op@example.org")
        self.git("config", "user.name", "Op")
        (self.repo / "mine.txt").write_text("the operator's own unfinished work")

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True,
                       env=dict(os.environ, GIT_CONFIG_SYSTEM="/dev/null", GIT_CONFIG_GLOBAL="/dev/null"))

    def write(self, name="a.py"):
        (self.repo / name).write_text("x")
        self.hook("after-tool", tool_name="Write", tool_input={"file_path": str(self.repo / name)})

    def test_reminds_once_about_its_own_files(self):
        self.assertEqual(self.end("Done.").returncode, 0)
        self.write()
        first = self.end("All done.")
        self.assertEqual(first.returncode, 2)
        self.assertIn("a.py", first.stderr)
        self.assertNotIn("mine.txt", first.stderr)
        self.assertEqual(self.end("All done.").returncode, 0, "the same files are not repeated")
        self.write("b.py")
        self.assertEqual(self.end("Done. b.py is not committed yet, as you asked.").returncode, 0)
        self.write("c.py")
        self.assertEqual(self.end("Done.", stop_hook_active=True).returncode, 0)

    def test_committed_work_passes_and_shell_writes_count(self):
        self.write()
        self.git("add", "a.py")
        self.git("commit", "-q", "-m", "a")
        self.assertEqual(self.end("Done.").returncode, 0)
        (self.repo / "s.txt").write_text("x")
        self.hook("after-tool", tool_name="Bash", tool_input={"command": "echo x > s.txt"})
        self.assertIn("s.txt", self.end("Done.").stderr)

    def test_unpushed_commits(self):
        self.git("remote", "add", "origin", "https://example.org/x.git")
        self.write()
        self.git("add", "a.py")
        self.git("commit", "-q", "-m", "a")
        self.assertIn("not pushed", self.end("Done.").stderr)

    def test_what_counts_as_saying_so(self):
        for text in ("It is committed locally.", "Nothing is pushed yet.", "I haven't pushed it.", "Want me to commit and push this?"):
            self.assertTrue(finish.SAID.search(text), text)
        for text in ("Committed and pushed.", "All tests pass."):
            self.assertFalse(finish.SAID.search(text), text)


class StewardFilesTest(HookCase):
    def test_protected(self):
        state = self.machine.state
        for blocked in (f"rm {ROOT}/core/guards/recount.py", "rm -rf /etc/claude-code", "sed -i s/a/b/ /etc/codex/requirements.toml",
                        f"echo x > {state}/sessions/a.json", f"rm -rf {state}", f"git -C {ROOT} checkout other",
                        f"cd {ROOT} && git reset --hard HEAD~3",
                        "echo '{\"disableAllHooks\": true}' > ~/.claude/settings.json"):
            result = self.tool(blocked)
            self.assertEqual(result.returncode, 2, blocked)
            self.assertRegex(result.stderr, "steward-files|destructive")
        for allowed in (f"cat {ROOT}/core/guards/recount.py", f"git -C {ROOT} pull --ff-only", f"git -C {ROOT} log -3",
                        "ls /etc/claude-code", f"cp {ROOT}/README.md /tmp/x", "steward apply --check", "rm -rf /tmp/x"):
            self.assertEqual(self.tool(allowed).returncode, 0, allowed)
        for path in ("/etc/claude-code/managed-settings.d/50-steward.json", f"{ROOT}/lib/steward/guards.py"):
            self.assertEqual(self.tool(tool="Edit", tool_input={"file_path": path}).returncode, 2, path)
        settings = {"file_path": "/root/.claude/settings.json", "content": '{"theme": "dark"}'}
        self.assertEqual(self.tool(tool="Write", tool_input=settings).returncode, 0)
        settings["content"] = '{"disableAllHooks": true}'
        self.assertEqual(self.tool(tool="Write", tool_input=settings).returncode, 2)


class HabitsTest(HookCase):
    ASK = "Echo your understanding before you change anything"

    def answer(self, **changes):
        return json.dumps({"habits": [{"id": "recount-first", "summary": "Say the instruction back first",
                                       "suggestion": "Recount long instructions", "scope": "machine"}],
                           "seen": [{"index": i, "habit": "recount-first"} for i in range(3)], "corrections": [3], **changes})

    def test_repeated_requests_reach_the_operator(self):
        for session in ("s1", "s1", "s2"):
            self.hook("prompt", session_id=session, prompt=self.ASK)
        self.hook("prompt", session_id="s2", prompt="Those screens were meant for phones, like I explained")
        self.hook("prompt", prompt="go")
        fresh = habits.new_messages()
        self.assertEqual(len(fresh), 4)
        changed, missed = habits.apply(fresh, *habits.parse_answer(self.answer(), fresh, {}))
        review.advance(fresh, habits.cursor_file())
        self.assertEqual((changed, missed, habits.new_messages()), (["recount-first"], 1, []))
        self.assertEqual([e["kind"] for e in review.new_events()], ["correction"])
        self.assertIn("asked for this 3 times in 2 sessions", self.machine.run("review", "digest", extra_env=self.env).stdout)
        self.assertIn("keeps asking", self.hook("session-start").stdout)
        closed = self.machine.run("review", "dismiss", "recount-first", "--operator-approved", "built", extra_env=self.env)
        self.assertEqual(closed.returncode, 0, closed.stderr)
        self.assertEqual(habits.due(habits.load()), [])

    def test_answers_are_checked_and_secrets_removed(self):
        habits.remember("codex", "s", "/x", "here is the token: abcdefghijkl1234 " + "word " * 600 + "echo it back to me")
        fresh = habits.new_messages()
        self.assertNotIn("abcdefghijkl1234", fresh[0]["text"])
        self.assertTrue(fresh[0]["text"].endswith("echo it back to me"))
        for bad in ({"seen": [{"index": 9, "habit": "recount-first"}]}, {"seen": [{"index": 0, "habit": "nope"}]},
                    {"corrections": [True]}, {"habits": [{"id": "X"}]}):
            with self.assertRaises(ConfigError, msg=str(bad)):
                habits.parse_answer(self.answer(**bad), fresh, {})

    def test_review_that_never_runs_is_noticed(self):
        folder = self.machine.state / "events"
        folder.mkdir(parents=True)
        (folder / "2026-01.jsonl").write_text(json.dumps({"time": "2026-01-01T00:00:00Z", "kind": "correction",
                                                          "agent": "codex", "summary": "x"}) + "\n")
        self.assertIn("wait for the nightly review", self.hook("session-start").stdout)
        result = self.machine.run("doctor", "mistake-review", extra_env={**self.env, "STEWARD_SYSTEMD_DIR": str(self.machine.home)})
        self.assertIn("not installed", result.stdout)
        self.assertEqual(result.returncode, 1)


if __name__ == "__main__":
    unittest.main()
