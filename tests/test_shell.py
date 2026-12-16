import unittest

import helpers  # noqa: F401 - puts lib on the path

from steward.shell import calls, program, segments, written


def names(command):
    return [c.name for c in calls(command) if c.name]


class CallsTest(unittest.TestCase):
    def test_data_is_not_a_command(self):
        for command, expected in (
                ("cat > run.sh <<'EOF'\npnpm install\nEOF", ["cat"]),
                ("cat <<-EOF > x\n\tmake\n\tEOF\nls", ["cat", "ls"]),
                ("ps aux | rg 'lint|pytest|x && make'", ["ps", "rg"]),
                ('git commit -m "$(cat <<\'EOF\'\nDon\'t run (make) here\nEOF\n)"', ["git", "cat"]),
                ("echo hi # make && ls", ["echo"]), ("echo a\\;b; ls", ["echo", "ls"])):
            self.assertEqual(names(command), expected, command)

    def test_nested_commands_are_found(self):
        for command, expected in (
                ("bash -lc 'cd app && npm install'", ["bash", "cd", "npm"]), ("sudo -u app timeout -k 5 60 make", ["make"]),
                ("bash <<'EOF'\nmake\nEOF", ["bash", "make"]), ("for f in a b; do make $f; done", ["make"]),
                ("(cd x; make) & ls", ["cd", "make", "ls"]), ("if true; then make; fi", ["true", "make"]),
                ("x=`make` ls", ["ls", "make"]), ("env A=1 make", ["make"]), ("env", ["env"]),
                ("docker exec -e A=1 web sh -c 'make'", ["docker", "sh", "make"]),
                ("docker compose -f a.yml exec web make", ["docker", "make"]), ("eval 'make'", ["eval", "make"])):
            self.assertEqual(names(command), expected, command)

    def test_context(self):
        make = [c for c in calls("steward run --cpus 2 -- bash -c 'npm ci && make' && make") if c.name in ("make", "npm")]
        self.assertEqual([c.bounded for c in make], [True, True, False])
        self.assertEqual([c.container for c in calls("docker exec web make")], [False, True])
        self.assertEqual(calls("cd /srv && cd app && ls", "/tmp")[-1].cwd, "/srv/app")
        self.assertEqual(calls("cd $X && ls", "/tmp")[-1].cwd, "")
        first = calls("cat a 2>&1 | cut -f1 | wc -l")[0]
        self.assertEqual(([s.name for s in first.stages], first.args, first.writes), (["cut", "wc"], ["a"], []))
        self.assertEqual(calls("echo $(cat x)")[1].inside, "echo")
        self.assertEqual(calls("A=$(cat x)")[1].inside, "=")
        self.assertEqual(calls("sort < in > out")[0].reads, ["in"])
        self.assertEqual([written(c) for c in calls("cp a b; sed -i s/x/y/ c; echo 2>/dev/null >> d")],
                         [["b"], ["s/x/y/", "c"], ["/dev/null", "d"]])

    def test_never_fails_on_broken_input(self):
        for command in ("", "'", '"', "$(", "`", "<<EOF", "cat <<EOF\nno end", "a | | b", ")", "${", "$((", ">", "\\"):
            calls(command)
        calls("$(" * 3000)

    def test_older_helpers(self):
        self.assertEqual(segments("sudo ufw allow 22 && ls"), [["ufw", "allow", "22"], ["ls"]])
        self.assertEqual(program(["A=1", "sudo", "-u", "x", "ls", "-l"]), ("ls", ["-l"]))


if __name__ == "__main__":
    unittest.main()
