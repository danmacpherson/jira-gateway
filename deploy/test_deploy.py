"""deploy.sh post-check parsing, against fake gcloud and curl: python3 -m unittest discover -s deploy

Runs `deploy.sh --execute post` with a PATH whose gcloud and curl are stubs, so nothing
reaches GCP or the network. Needs bash and jq.
"""

import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent

FAKE_GCLOUD = r"""#!/bin/bash
# Fake gcloud: only `run services describe`.
for a in "$@"; do
  if [ "$a" = "--format=json" ]; then
    echo '{"status":{"latestCreatedRevisionName":"r1","latestReadyRevisionName":"r1","traffic":[{"revisionName":"r1","percent":100}]}}'
    exit 0
  fi
done
echo "https://gw.example"
"""

# Fake curl: writes the body chosen by FAKE_MODE to the -o file and prints the status.
FAKE_CURL = r"""#!/bin/bash
out="" auth="" url=""
while [ $# -gt 0 ]; do
  case "$1" in
  -o) out=$2; shift ;;
  -H) auth=$2; shift ;;
  -w|--connect-timeout|--max-time) shift ;;
  -*) ;;
  *) url=$1 ;;
  esac
  shift
done
case "$url" in
*/healthz) body='{"status":"ok"}' code=200 ;;
*)
  code=401
  case "$FAKE_MODE" in
  current) body='{"code":"unauthenticated","error":"unauthorized"}' ;;
  reordered) body='{"error":"unauthorized","code":"unauthenticated","extra":1}' ;;
  stale) body='{"error":"unauthorized"}' ;;
  wrongcode) body='{"code":"not_granted","error":"not granted"}' ;;
  html) body='<html>401</html>' ;;
  esac
  ;;
esac
printf '%s' "$body" >"$out"
printf '%s' "$code"
"""


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "needs bash and jq")
class PostCheckTest(unittest.TestCase):
    def setUp(self):
        self.bin = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.bin)
        for name, text in (("gcloud", FAKE_GCLOUD), ("curl", FAKE_CURL)):
            p = self.bin / name
            p.write_text(text)
            p.chmod(p.stat().st_mode | stat.S_IXUSR)
        # A copy of deploy/, so neither a developer's gateway.local.env nor
        # the placeholder project id or cloud id decides the outcome.
        self.deploy = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.deploy)
        for f in ("deploy.sh", "render.py", "gateway.env", "config.tmpl.json"):
            shutil.copy(HERE / f, self.deploy / f)
        (self.deploy / "gateway.local.env").write_text(
            "P=test-project\nCLOUD_ID=11111111-2222-3333-4444-555555555555\n"
        )

    def post(self, mode, *flags):
        env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}", FAKE_MODE=mode)
        return subprocess.run(
            ["bash", str(self.deploy / "deploy.sh"), *flags, "post"],
            check=False,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_execute_refuses_the_placeholder_project(self):
        (self.deploy / "gateway.local.env").unlink()
        r = self.post("current", "--execute")
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("placeholder", r.stderr)
        self.assertNotIn("ok   no token", r.stdout)
        # A dry run prints the commands with the placeholder.
        r = self.post("current")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("--project example-project", r.stdout + r.stderr)

    def deploy_dry_run(self):
        (self.deploy / "grants.example.json").write_text(
            (HERE / "grants.example.json").read_text()
        )
        r = subprocess.run(
            [
                "bash",
                str(self.deploy / "deploy.sh"),
                "--grants",
                str(self.deploy / "grants.example.json"),
                "deploy",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout + r.stderr

    def test_dynamic_grants_keep_cpu_allocated(self):
        # The refresh timer runs between requests, so it needs CPU outside them.
        out = self.deploy_dry_run()
        self.assertIn(" --no-cpu-throttling ", out)
        self.assertNotIn(" --cpu-throttling ", out)

    def test_static_grants_throttle_cpu(self):
        (self.deploy / "gateway.local.env").write_text(
            "P=test-project\nCLOUD_ID=\nGRANTS_PROPERTY_KEY=\n"
        )
        out = self.deploy_dry_run()
        self.assertIn(" --cpu-throttling ", out)
        self.assertNotIn(" --no-cpu-throttling ", out)

    def dry_run(self, *args):
        r = subprocess.run(
            ["bash", str(self.deploy / "deploy.sh"), *args],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def gcloud_lines(self, r):
        lines = [
            ln for ln in (r.stdout + r.stderr).splitlines() if ln.startswith("+ gcloud")
        ]
        self.assertTrue(lines)
        return lines

    def test_second_environment_dry_run(self):
        prod = self.deploy / "prod.local.env"
        prod.write_text(
            "P=my-team-prod-gw\nN=jira-gw-prod\nMIN_INSTANCES=1\n"
            "CLOUD_ID=11111111-2222-3333-4444-555555555555\n"
        )
        r = self.dry_run("--local", str(prod), "deploy")
        for line in self.gcloud_lines(r):
            self.assertIn(" --project my-team-prod-gw ", line + " ")
        out = r.stdout + r.stderr
        self.assertIn("+ gcloud run deploy jira-gw-prod ", out)
        self.assertIn(" --min-instances 1 ", out)
        for s in (
            "grants",
            "read-client-id",
            "read-client-secret",
            "write-client-id",
            "write-client-secret",
        ):
            self.assertIn(f"+ gcloud secrets versions list jira-gw-prod-{s} ", out)
            self.assertIn("/etc/jira-gateway/", out)
        self.assertIn("prod.local.env overrides N", r.stderr)
        self.assertIn(
            "target: service jira-gw-prod in project my-team-prod-gw, region us-central1",
            r.stderr,
        )
        self.assertIn("audience jira-gw-prod, grants dynamic: property", r.stderr)

    def test_image_digest_is_per_target(self):
        # A second environment must not deploy the first one's digest.
        prod = self.deploy / "prod.local.env"
        prod.write_text(
            "P=my-team-prod-gw\nN=jira-gw-prod\n"
            "CLOUD_ID=11111111-2222-3333-4444-555555555555\n"
        )
        dev = self.dry_run("deploy")
        dev = dev.stdout + dev.stderr
        prd = self.dry_run("--local", str(prod), "deploy")
        prd = prd.stdout + prd.stderr
        dev_path = f"{self.deploy}/out/test-project/fullsend-jira-gateway/image-digest"
        prd_path = f"{self.deploy}/out/my-team-prod-gw/jira-gw-prod/image-digest"
        self.assertIn(f"+ cat {dev_path}\n", dev)
        self.assertIn(f"+ cat {prd_path}\n", prd)
        self.assertNotIn(dev_path, prd)
        self.assertNotIn(f"{self.deploy}/out/image-digest", dev + prd)

    def test_deploy_without_digest_names_the_image_step(self):
        prod = self.deploy / "prod.local.env"
        prod.write_text(
            "P=my-team-prod-gw\nN=jira-gw-prod\n"
            "CLOUD_ID=11111111-2222-3333-4444-555555555555\n"
        )
        # A digest for the default target must not be used for prod.
        other = self.deploy / "out/test-project/fullsend-jira-gateway"
        other.mkdir(parents=True)
        (other / "image-digest").write_text("sha256:" + "0" * 64)
        env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}")
        r = subprocess.run(
            [
                "bash",
                str(self.deploy / "deploy.sh"),
                "--execute",
                "--local",
                str(prod),
                "deploy",
            ],
            check=False,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(
            f"deploy: no image digest at {self.deploy}/out/my-team-prod-gw/"
            "jira-gw-prod/image-digest; run the image step for this target first: "
            f"{self.deploy}/deploy.sh --execute --local {prod} image",
            r.stderr,
        )
        self.assertNotIn("gcloud run deploy", r.stdout + r.stderr)

    def test_project_flag_in_every_command(self):
        r = self.dry_run("--project", "flag-project-123", "inventory")
        for line in self.gcloud_lines(r):
            self.assertIn(" --project flag-project-123 ", line + " ")
        self.assertIn("command line overrides P", r.stderr)

    def test_execute_with_project_flag_passes_the_placeholder(self):
        # gateway.env keeps the placeholder P; --project replaces it.
        (self.deploy / "gateway.local.env").write_text(
            "CLOUD_ID=11111111-2222-3333-4444-555555555555\n"
        )
        r = self.post("current", "--execute", "--project", "my-team-prod-gw")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("in project my-team-prod-gw,", r.stderr)

    def test_warning_block_dynamic(self):
        r = self.dry_run("deploy")
        err = r.stderr
        self.assertIn(
            "target: service fullsend-jira-gateway in project test-project", err
        )
        self.assertIn("before you add --execute, check:", err)
        self.assertIn("reachable from the internet", err)
        self.assertIn("Any admin of a Jira project", err)
        self.assertIn("CPU stays allocated", err)
        self.assertIn("All traffic moves to the new revision", err)
        self.assertIn(
            "Rolling back (docs/deploy.md) moves traffic to an earlier revision only;"
            " it does not remove secret versions, IAM bindings or pushed images.",
            err,
        )
        # The warning is on stderr; stdout carries only the printed commands.
        self.assertNotIn("target:", r.stdout)
        self.assertNotIn("check:", r.stdout)

    def test_warning_block_static(self):
        (self.deploy / "gateway.local.env").write_text(
            "P=test-project\nCLOUD_ID=\nGRANTS_PROPERTY_KEY=\n"
        )
        err = self.deploy_dry_run()
        self.assertIn("grants static: ", err)
        self.assertNotIn("Any admin of a Jira project", err)
        self.assertNotIn("CPU stays allocated", err)
        self.assertIn("All traffic moves to the new revision", err)

    def test_warning_block_read_only_step(self):
        r = self.dry_run("inventory")
        self.assertIn("This step changes nothing", r.stderr)
        self.assertNotIn("billed", r.stderr)
        self.assertNotIn("All traffic moves", r.stderr)

    def test_current_body_passes(self):
        r = self.post("current", "--execute")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("ok   no token: 401", r.stdout)
        self.assertIn("ok   revision r1 ready", r.stdout)
        # --execute prints the target too, before the first command.
        self.assertIn(
            "\ntarget: service fullsend-jira-gateway in project test-project",
            "\n" + r.stderr,
        )

    def test_field_order_and_extra_fields_pass(self):
        r = self.post("reordered", "--execute")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_bad_bodies_fail(self):
        for mode in ("stale", "wrongcode", "html"):
            with self.subTest(mode):
                r = self.post(mode, "--execute")
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn("FAIL no token", r.stderr)


if __name__ == "__main__":
    unittest.main()
