import json
import os
import unittest
from datetime import date
from unittest import mock

from helpers import Machine

from steward import exposure, miniyaml
from steward.config import ConfigError

FILE = """
http:
  middlewares:
    gate:
      forwardAuth:
        address: 'http://outpost:9000/x'   # a comment
        trustForwardHeader: true
  routers:
    panel-https:
      entryPoints:
        - https
      middlewares:
        - gzip
      rule: Host(`panel.example.com`)
      tls: {  }
    panel-private-https:
      entryPoints:
        - https
      middlewares:
        - steward-gate
      rule: Host(`panel.example.com`)
      priority: 90
    panel-api-https:
      entryPoints:
        - https
      rule: Host(`panel.example.com`) && PathPrefix(`/api`)
      priority: 94
    panel-outpost-https:
      entryPoints:
        - https
      rule: Host(`panel.example.com`) && PathPrefix(`/outpost.goauthentik.io/`)
      priority: 100
    panel-http:
      entryPoints:
        - http
      middlewares:
        - redirect-to-https
      rule: Host(`panel.example.com`)
"""


class MiniYamlTest(unittest.TestCase):
    def test_reads_proxy_shapes(self):
        data = miniyaml.loads(FILE)
        routers = data["http"]["routers"]
        self.assertEqual(routers["panel-private-https"]["priority"], 90)
        self.assertEqual(routers["panel-https"]["tls"], {})
        self.assertEqual(routers["panel-https"]["middlewares"], ["gzip"])
        self.assertEqual(data["http"]["middlewares"]["gate"]["forwardAuth"]["address"], "http://outpost:9000/x")
        self.assertTrue(data["http"]["middlewares"]["gate"]["forwardAuth"]["trustForwardHeader"])

    def test_list_of_mappings_and_roundtrip(self):
        self.assertEqual(miniyaml.loads("items:\n  - name: a\n    port: 1\n  - name: b\n    port: 2\n"),
                         {"items": [{"name": "a", "port": 1}, {"name": "b", "port": 2}]})
        rendered = miniyaml.loads(exposure.render_middlewares())
        self.assertIn("100.64.0.0/10", rendered["http"]["middlewares"]["steward-tailnet"]["ipAllowList"]["sourceRange"])

    def test_refuses_what_it_does_not_understand(self):
        for text in ("a: &anchor x\n", "a: *ref\n", "a: |\n  text\n", "a: [x, y]\n", "a: 1\na: 2\n",
                     "a:\n\t- x\n"):
            with self.assertRaises(miniyaml.YamlError, msg=text):
                miniyaml.loads(text)


class LoadTest(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        os.environ["STEWARD_ETC"] = str(self.machine.etc)

    def tearDown(self):
        os.environ.pop("STEWARD_ETC", None)
        self.machine.close()

    def write(self, data):
        self.machine.config("exposure", json.dumps(data))

    def test_valid(self):
        self.write({"public": [{"proto": "tcp", "port": 443, "why": "web"}],
                    "hosts": [{"host": "Panel.Example.com", "class": "private", "why": "admin", "owner": "op",
                               "open_paths": [{"path": "/api", "why": "tokens"}], "until": "2026-12-31"}]})
        config = exposure.load()
        self.assertEqual(config["hosts"][0]["host"], "panel.example.com")
        self.assertEqual(config["hosts"][0]["until"], date(2026, 12, 31))
        self.assertIsNone(config["ports"][0]["until"])
        self.assertEqual(config["gate"], "steward-gate")

    def test_rejections(self):
        base = {"host": "a.example.com", "class": "private", "why": "x", "owner": "o"}
        for hosts, fragment in (([{**base, "class": "secret"}], "class must be"),
                                ([{**base, "class": "public", "open_paths": [{"path": "/x", "why": "y"}]}], "open_paths only"),
                                ([{**base, "private_paths": ["/admin"]}], "private_paths only"),
                                ([base, base], "declared twice"),
                                ([{**base, "until": "soon"}], "until must be"),
                                ([{k: v for k, v in base.items() if k != "owner"}], "must have host"),
                                ([{**base, "extra": 1}], "must have host")):
            self.write({"hosts": hosts})
            with self.assertRaisesRegex(ConfigError, fragment):
                exposure.load()
        self.write({"public": [{"proto": "tcp", "port": 70000, "why": "x"}]})
        with self.assertRaisesRegex(ConfigError, "port a number"):
            exposure.load()


def config(hosts, **extra):
    return {"ports": [], "hosts": hosts, "gate": "steward-gate", "gate_paths": ["/outpost.goauthentik.io"],
            "gate_login_host": "auth.example.com", "tailnet": "steward-tailnet", "headers": "steward-headers", **extra}


def host(name, cls, **extra):
    return {"host": name, "class": cls, "why": "x", "owner": "o", "until": None, "open_paths": [],
            "private_paths": [], "headers": True, **extra}


class EvaluateTest(unittest.TestCase):
    TODAY = date(2026, 11, 23)

    def file_routes(self, text=FILE):
        from pathlib import Path
        import tempfile
        with tempfile.TemporaryDirectory() as scratch:
            (Path(scratch) / "proxy.yaml").write_text(text)
            routes, problems = exposure.routes_from_files(Path(scratch))
        self.assertEqual(problems, [])
        return routes

    def problems(self, hosts, routes=None):
        return [p for _, p, _ in exposure.evaluate(config(hosts), routes or self.file_routes(), self.TODAY)]

    def test_priority_shadowing_and_open_paths(self):
        api = [{"path": "/api", "why": "tokens"}]
        self.assertEqual(self.problems([host("panel.example.com", "private", open_paths=api)]), [])
        missing = self.problems([host("panel.example.com", "private")])
        self.assertEqual(len(missing), 1)
        self.assertIn("panel-api-https", missing[0])
        bad = FILE.replace("priority: 90", "priority: 10")
        exposed = self.problems([host("panel.example.com", "private", open_paths=api)], self.file_routes(bad))
        self.assertTrue(any("panel-https" in p and "every path" in p for p in exposed))

    def test_a_path_without_the_gate_is_reported_when_nothing_is_declared_open(self):
        """With no open paths and no gate paths, every router with a path used to pass."""
        settings = {**config([host("panel.example.com", "private")]), "gate_paths": []}
        found = [p for _, p, _ in exposure.evaluate(settings, self.file_routes(), self.TODAY)]
        self.assertTrue(any("panel-api-https" in p and "/api" in p for p in found), found)

    def test_labels_and_undeclared(self):
        routes = exposure.routes_from_labels({"web": {
            "traefik.enable": "true", "traefik.http.routers.web.rule": "Host(`shop.example.com`)",
            "traefik.http.routers.web.entrypoints": "https",
            "traefik.http.routers.web.middlewares": "steward-headers@file,gzip"}, "x": {
            "traefik.enable": "true", "traefik.http.routers.y.rule": "Host(`k8a2j3h4g5f6d7s8a9q0w1.example.com`)",
            "traefik.http.routers.y.entrypoints": "https"}})
        self.assertEqual(routes[0].priority, len("Host(`shop.example.com`)"))
        problems = self.problems([host("shop.example.com", "public"), host("gone.example.com", "public")], routes)
        self.assertTrue(any("automatically generated" in p for p in problems))
        self.assertTrue(any("nothing routes to it" in p for p in problems))
        self.assertFalse(any("security headers" in p for p in problems))

    def test_coolify_label_casing_and_redirects(self):
        routes = exposure.routes_from_labels({"app": {
            "traefik.enable": "true",
            "traefik.http.routers.http-0-app.entryPoints": "http",
            "traefik.http.routers.http-0-app.middlewares": "redirect-to-https",
            "traefik.http.routers.http-0-app.rule": "Host(`p.example.com`) && PathPrefix(`/`)",
            "traefik.http.routers.https-0-app.entryPoints": "https",
            "traefik.http.routers.https-0-app.middlewares": "steward-gate@file",
            "traefik.http.routers.https-0-app.rule": "Host(`p.example.com`) && PathPrefix(`/`)"}})
        self.assertEqual({r.name: r.redirect_only for r in routes}, {"http-0-app": True, "https-0-app": False})
        self.assertEqual(self.problems([host("p.example.com", "private")], routes), [])

    def test_public_tailnet_expiry(self):
        routes = exposure.routes_from_labels({"a": {
            "traefik.enable": "true", "traefik.http.routers.a.rule": "Host(`a.example.com`)",
            "traefik.http.routers.a.entrypoints": "https"}})
        public = self.problems([host("a.example.com", "public", private_paths=["/admin"],
                                     until=date(2026, 11, 1))], routes)
        self.assertTrue(any("security headers" in p for p in public))
        self.assertTrue(any("/admin is meant to be behind" in p for p in public))
        self.assertTrue(any("expired on 2026-11-01" in p for p in public))
        self.assertEqual(self.problems([host("a.example.com", "public", headers=False)], routes), [])
        tailnet = self.problems([host("a.example.com", "tailnet")], routes)
        self.assertTrue(any("not limited to Tailscale" in p for p in tailnet))


class OutsideTest(unittest.TestCase):
    def run_with(self, responses, hosts):
        def fake(url, headers=None, timeout=10):
            return responses[(url, bool(headers))]
        with mock.patch.object(exposure, "probe", side_effect=fake):
            return [p for _, p, _ in exposure.outside_problems(config(hosts))]

    def test_classes(self):
        url = "https://p.example.com/"
        plain = ("http://p.example.com/", False)
        gated = (302, "https://auth.example.com/login", "")
        to_https = (301, "https://p.example.com/", "")
        self.assertEqual(self.run_with({plain: to_https, (url, False): gated, (url, True): gated},
                                       [host("p.example.com", "private")]), [])
        open_http = self.run_with({plain: (200, "", ""), (url, False): gated, (url, True): gated},
                                  [host("p.example.com", "private")])
        self.assertIn("over plain HTTP", open_http[0])
        forged = self.run_with({plain: to_https, (url, False): gated, (url, True): (200, "", "")},
                               [host("p.example.com", "private")])
        self.assertIn("forged identity header", forged[0])
        elsewhere = self.run_with({plain: to_https, (url, False): (302, "https://evil.example.net/", ""), (url, True): gated},
                                  [host("p.example.com", "private")])
        self.assertEqual(len(elsewhere), 1)
        self.assertEqual(self.run_with({(url, False): (200, "", "")}, [host("p.example.com", "public")]), [])
        self.assertIn("answers 502", self.run_with({(url, False): (502, "", "")}, [host("p.example.com", "public")])[0])
        self.assertIn("tailnet-only", self.run_with({plain: to_https, (url, False): (200, "", "")},
                                                    [host("p.example.com", "tailnet")])[0])
        self.assertEqual(self.run_with({plain: to_https, (url, False): (403, "", "")}, [host("p.example.com", "tailnet")]), [])


class CommandTest(unittest.TestCase):
    def test_status_and_middlewares_dry_run(self):
        machine = Machine()
        try:
            (machine.etc / "machine.json").write_text(json.dumps({"name": "t", "role": "dev",
                                                                 "capabilities": ["exposure"]}))
            dynamic = machine.home / "dynamic"
            dynamic.mkdir()
            (dynamic / "proxy.yaml").write_text(FILE)
            machine.config("exposure", json.dumps({"hosts": [
                {"host": "panel.example.com", "class": "private", "why": "admin", "owner": "op",
                 "open_paths": [{"path": "/api", "why": "tokens"}]}]}))
            env = {"STEWARD_TRAEFIK_DYNAMIC": str(dynamic)}
            status = machine.run("exposure", "status", extra_env=env)
            self.assertIn("private  panel.example.com", status.stdout)
            dry = machine.run("exposure", "middlewares", "--dry-run", extra_env=env)
            self.assertIn(f"write {dynamic}/steward.yaml", dry.stdout)
            self.assertEqual(machine.run("exposure", "middlewares", extra_env=env).returncode, 2)
        finally:
            machine.close()


if __name__ == "__main__":
    unittest.main()
