"""Run with python3 -m unittest discover -s tests. All release/PR traffic is simulated."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CASK = "Casks/wifi-lens.rb"
OLD = hashlib.sha256(b"old release").hexdigest()
NEW = hashlib.sha256(b"new release").hexdigest()
GH = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
world = Path(os.environ["WORLD"])
with (world / "calls").open("a") as log:
    print("gh", *args, file=log)
if args[:1] == ["api"] and "/releases/" in args[1]:
    tag_fixture = world / ("tag-" + args[1].split("/")[-1])
    print((tag_fixture if "/releases/tags/" in args[1] and tag_fixture.exists() else world / "release").read_text())
elif args[:2] == ["pr", "list"]:
    if os.environ.get("LIST_ERROR"): sys.exit(9)
    assert args[args.index("--base")+1] == "main"
    branch = args[args.index("--head")+1]
    prs = [p for p in json.loads((world / "prs").read_text()) if p["branch"] == branch and p["base"] == "main"]
    subprocess.run(["jq", "-r", args[args.index("--jq")+1]], input=json.dumps(prs), text=True, check=True)
elif args[:2] != ["pr", "create"]: sys.exit("Unexpected gh operation")
'''
CURL = r'''#!/usr/bin/env python3
import os, sys
from pathlib import Path
world = Path(os.environ["WORLD"])
with (world/"calls").open("a") as log: print("curl", *sys.argv[1:], file=log)
if os.environ.get("DOWNLOAD_ERROR"): sys.exit(22)
Path(sys.argv[sys.argv.index("--output")+1]).write_bytes((world/"dmg").read_bytes())
'''
BREW = r'''#!/usr/bin/env python3
import os, subprocess, sys
from pathlib import Path
world = Path(os.environ["WORLD"]); tap = world/"tap"; cask = tap/"Casks/wifi-lens.rb"
if sys.argv[1] == "tap":
    cask.parent.mkdir(parents=True, exist_ok=True)
    cask.write_bytes(subprocess.check_output(["git", "show", "HEAD:Casks/wifi-lens.rb"]))
elif sys.argv[1] == "--repository": print(tap)
elif sys.argv[1] in ("style", "audit"):
    value = subprocess.check_output(["git", "hash-object", str(cask)], text=True).strip()
    with (world/"calls").open("a") as log: print("brew", sys.argv[1], value, file=log)
    if os.environ.get("BREW_FAILURE") == sys.argv[1]: sys.exit(1)
else: sys.exit("Unexpected brew command")
'''


class UpdateCaskTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Read the actual step bodies; do not duplicate a second version of the gate.
        cls.jobs = json.loads(subprocess.check_output(["ruby", "-ryaml", "-rjson", "-e",
            'puts JSON.generate(YAML.load_file(ARGV.first).fetch("jobs"))',
            str(ROOT/".github/workflows/update-casks.yml")], text=True))

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.world = w = Path(temp.name)
        (w/"bin").mkdir()
        for name, body in (("gh", GH), ("curl", CURL), ("brew", BREW)):
            f = w/"bin"/name; f.write_text(body); f.chmod(0o755)
        self.env = dict(os.environ, PATH=str(w/"bin")+":"+os.environ["PATH"], WORLD=str(w),
                        GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file",
                        GIT_AUTHOR_NAME="fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
                        GIT_COMMITTER_NAME="fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid",
                        GITHUB_REPOSITORY="example/tap", TAG_INPUT="", GH_TOKEN="")
        (w/"calls").write_text(""); (w/"prs").write_text("[]")
        (w/"dmg").write_bytes(b"new release")
        self.work = w/"seed"
        self.work.mkdir()
        for name in ("scripts", ".github"):
            shutil.copytree(ROOT/name, self.work/name)
        (self.work/"Casks").mkdir()
        (self.work/CASK).write_text(f'cask "wifi-lens" do\n  version "2.1.1"\n  sha256 "{OLD}"\nend\n')
        self.git("init", "-q", "-b", "main")
        self.git("add", "."); self.git("commit", "-qm", "fixture")
        self.git("clone", "-q", "--bare", str(self.work), str(w/"origin"))
        self.git("remote", "add", "origin", str(w/"origin"))
        self.event_sha = self.git("rev-parse", "HEAD")
        self.release()

    def run_cmd(self, *args, cwd=None, check=True, **env):
        result = subprocess.run(args, cwd=cwd or self.work, env=dict(self.env, **env), capture_output=True, text=True)
        if check: self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def git(self, *args, cwd=None):
        return self.run_cmd("git", *args, cwd=cwd).stdout.strip()

    def release(self, tag="v2.1.2", digest=NEW, **changes):
        asset = dict(name="WiFiLens.dmg", browser_download_url="https://fixture.invalid/WiFiLens.dmg")
        if digest is not None: asset["digest"] = "sha256:"+digest
        value = dict(tag_name=tag, draft=False, prerelease=False, assets=[asset])
        value.update(changes)
        (self.world/"release").write_text(json.dumps(value))

    def step(self, job, check=True, **env):
        w = self.world; checkout = w/job
        self.git("clone", "-q", str(w/"origin"), str(checkout))
        self.git("checkout", "--detach", self.event_sha, cwd=checkout)
        script = next(s["run"] for s in self.jobs[job]["steps"] if "run" in s)
        return self.run_cmd("bash", "-c", script, cwd=checkout, GITHUB_WORKSPACE=str(checkout),
                            GITHUB_OUTPUT=str(w/(job+".out")), check=check, **env)

    def preflight(self, **env):
        self.step("check", **env)
        out = self.world/"check.out"
        return dict(line.split("=", 1) for line in out.read_text().splitlines()) if out.exists() else {}

    def outputs(self, **env):
        return {k.upper(): v for k, v in self.preflight(**env).items()}

    def calls(self):
        return (self.world/"calls").read_text()

    def plan(self, tag="", **env):
        return self.run_cmd("scripts/update-wifi-lens-cask.sh", "--plan", tag, check=False, **env)

    def pending(self, sha=OLD, with_note=False):
        branch = "automation/update-wifi-lens-2.1.2"
        self.git("switch", "-qc", branch)
        self.run_cmd("scripts/update-wifi-lens-cask.sh", "--apply", "2.1.2", sha)
        if with_note: (self.work/"review-note").write_text("keep this")
        self.git("add", "."); self.git("commit", "-qm", "pending")
        head = self.git("rev-parse", "HEAD")
        self.git("push", "-q", "origin", branch)
        self.git("switch", "-q", "main")
        (self.world/"prs").write_text(json.dumps([dict(branch=branch, base="main", isCrossRepository=False, headRefOid=head)]))
        return branch, head

    def test_unchanged_digest_short_circuits_before_download_or_pr_query(self):
        self.release("v2.1.1", OLD)
        self.assertEqual(self.preflight(), {})
        self.assertNotIn("curl", self.calls()); self.assertNotIn("gh pr", self.calls())

    def test_legacy_asset_without_digest_still_detects_same_tag_replacement(self):
        self.release("v2.1.1", None); (self.world/"dmg").write_bytes(b"old release")
        unchanged = self.plan(); self.assertEqual(unchanged.returncode, 0); self.assertEqual(unchanged.stdout, "")
        (self.world/"dmg").write_bytes(b"new release")
        self.assertEqual(self.plan().stdout.strip(), "2.1.1 "+NEW)

    def test_same_tag_changed_digest_requires_mac_validation(self):
        self.release("v2.1.1", NEW)
        out = self.outputs(); self.assertEqual(out["VERSION"], "2.1.1"); self.assertEqual(out["SHA256"], NEW)
        self.step("validate", **out)
        self.assertIn("brew audit "+out["BLOB"], self.calls())

    def test_bad_or_mismatched_release_never_produces_a_candidate(self):
        cases = [(dict(draft=True), ""), (dict(prerelease=True), ""), (dict(assets=[]), ""),
                 (dict(tag="v2.0.9"), "v2.0.9"), (dict(tag="v2.1.2"), "v2.2.0"),
                 (dict(digest="bad"), ""), (dict(digest=OLD), "")]
        for options, tag in cases:
            with self.subTest(options=options, tag=tag):
                self.release(**options)
                result = self.plan(tag); self.assertNotEqual(result.returncode, 0); self.assertFalse(result.stdout)
        self.release()
        self.assertNotEqual(self.plan(DOWNLOAD_ERROR="1").returncode, 0)
        self.assertNotEqual(self.step("check", check=False, LIST_ERROR="1").returncode, 0)

    def test_matching_open_pr_skips_mac_and_spurious_fork_pr_does_not(self):
        self.pending(NEW)
        prs = json.loads((self.world/"prs").read_text())
        (self.world/"prs").write_text(json.dumps(prs + [dict(prs[0], isCrossRepository=True)]))
        self.assertEqual(self.preflight(), {})
        shutil.rmtree(self.world/"check")
        (self.world/"prs").write_text(json.dumps([dict(prs[0], isCrossRepository=True), dict(prs[0], base="other")]))
        self.assertEqual(self.outputs()["SHA256"], NEW)

    def test_new_candidate_verified_before_pr_and_does_not_touch_main(self):
        out = self.outputs()
        self.step("validate", **out); self.step("publish", **out)
        self.assertIn("brew style "+out["BLOB"], self.calls()); self.assertIn("brew audit "+out["BLOB"], self.calls())
        self.assertIn("gh pr create", self.calls())
        self.assertEqual(self.git("--git-dir", str(self.world/"origin"), "rev-parse",
                                  "automation/update-wifi-lens-2.1.2:"+CASK), out["BLOB"])
        self.assertNotEqual(self.git("--git-dir", str(self.world/"origin"), "rev-parse", "main:"+CASK), out["BLOB"])

    def test_mismatched_pending_pr_is_corrected_in_place_without_erasing_other_files(self):
        branch, head = self.pending(with_note=True)
        out = self.outputs()
        self.step("validate", **out); self.step("publish", **out)
        repo = str(self.world/"origin")
        self.assertNotIn("gh pr create", self.calls())
        self.assertEqual(self.git("--git-dir", repo, "rev-parse", branch+"^"), head)
        self.assertEqual(self.git("--git-dir", repo, "show", branch+":review-note"), "keep this")
        self.assertEqual(self.git("--git-dir", repo, "rev-parse", branch+":"+CASK), out["BLOB"])

    def test_brew_failures_are_not_swallowed_and_publish_depends_on_success(self):
        out = self.outputs()
        self.assertEqual(self.jobs["validate"]["needs"], "check")
        self.assertEqual(self.jobs["validate"]["if"], "needs.check.outputs.version != ''")
        self.assertEqual(self.jobs["publish"]["needs"], ["check", "validate"])
        self.assertNotIn("if", self.jobs["publish"])
        self.assertEqual(self.jobs["check"]["permissions"], {"contents":"read", "pull-requests":"read"})
        self.assertEqual(self.jobs["validate"]["permissions"], {"contents":"read"})
        for which in ("style", "audit"):
            with self.subTest(which=which):
                result = self.step("validate", check=False, BREW_FAILURE=which, **out)
                self.assertNotEqual(result.returncode, 0)
                shutil.rmtree(self.world/"validate")
        self.assertNotIn("gh pr create", self.calls())

    def test_advanced_main_does_not_publish_stale_cask(self):
        out = self.outputs()
        self.run_cmd("scripts/update-wifi-lens-cask.sh", "--apply", "2.1.3", OLD)
        self.git("commit", "-qam", "newer cask"); self.git("push", "-q", "origin", "main")
        self.step("publish", **out)
        self.assertNotIn("gh pr create", self.calls())
        self.assertEqual(self.git("--git-dir", str(self.world/"origin"), "for-each-ref", "--format=%(refname)", "refs/heads/automation"), "")

    def test_matching_head_with_merge_conflict_repairs_the_same_pr(self):
        branch, head = self.pending(NEW)
        self.run_cmd("scripts/update-wifi-lens-cask.sh", "--apply", "2.1.1", "e"*64)
        self.git("commit", "-qam", "main cask advanced"); self.git("push", "-q", "origin", "main")
        self.event_sha = self.git("rev-parse", "HEAD")
        self.assertEqual(self.run_cmd("git", "merge-tree", "--write-tree", self.event_sha, head, check=False).returncode, 1)
        out = self.outputs(); self.step("validate", **out); self.step("publish", **out)
        bare = str(self.world/"origin")
        self.git("--git-dir", bare, "merge-base", "--is-ancestor", self.event_sha, branch)
        self.git("--git-dir", bare, "merge-base", "--is-ancestor", head, branch)
        self.assertEqual(self.git("--git-dir", bare, "rev-parse", branch+":"+CASK), out["BLOB"])
        self.assertNotIn("gh pr create", self.calls())

    def test_unrelated_orphan_is_never_overwritten(self):
        branch, head = self.pending(NEW, with_note=True)
        (self.world/"prs").write_text("[]")
        result = self.step("check", check=False)
        self.assertNotEqual(result.returncode, 0); self.assertIn("leaving it untouched", result.stderr)
        bare = str(self.world/"origin")
        blob = self.git("--git-dir", bare, "rev-parse", branch+":"+CASK)
        self.assertNotEqual(self.step("publish", check=False, VERSION="2.1.2", SHA256=NEW, BLOB=blob).returncode, 0)
        self.assertEqual(self.git("--git-dir", bare, "rev-parse", branch), head)
        self.assertNotIn("gh pr create", self.calls())

    def test_verified_orphan_can_resume_pr_creation_without_rewriting_history(self):
        branch, head = self.pending(NEW)
        (self.world/"prs").write_text("[]")
        out = self.outputs(); self.step("validate", **out); self.step("publish", **out)
        self.assertEqual(self.git("--git-dir", str(self.world/"origin"), "rev-parse", branch), head)
        self.assertIn("gh pr create", self.calls())

    def test_replaced_release_or_new_latest_between_mac_and_publish_does_not_write(self):
        out = self.outputs(); self.step("validate", **out)
        for spec, binary in [({"digest":OLD}, None), ({"tag":"v2.1.3"}, None), ({"digest":None}, b"changed again")]:
            with self.subTest(spec=spec):
                self.release(**spec)
                if binary: (self.world/"dmg").write_bytes(binary)
                result = self.step("publish", check=False, **out)
                self.assertNotEqual(result.returncode, 0); self.assertIn("changed during validation", result.stderr)
                shutil.rmtree(self.world/"publish")
        self.assertNotIn("gh pr create", self.calls())
        self.assertEqual(self.git("--git-dir", str(self.world/"origin"), "for-each-ref", "--format=%(refname)", "refs/heads/automation"), "")

    def test_manual_tag_is_reverified_as_that_specific_tag_not_latest(self):
        self.release()
        shutil.copyfile(self.world/"release", self.world/"tag-v2.1.2")
        self.release("v2.1.3", OLD)
        out = self.outputs(TAG_INPUT="v2.1.2"); self.step("validate", **out)
        self.step("publish", TAG_INPUT="v2.1.2", **out)
        self.assertIn("gh pr create", self.calls()); self.assertNotIn("releases/latest", self.calls())

    def test_git_filter_cannot_publish_bytes_the_mac_did_not_validate(self):
        out = self.outputs(); self.step("validate", **out)
        attributes = self.world/"attributes"
        attributes.write_text("Casks/wifi-lens.rb filter=fixture\n")
        result = self.step("publish", check=False, GIT_CONFIG_COUNT="2",
                           GIT_CONFIG_KEY_0="core.attributesFile", GIT_CONFIG_VALUE_0=str(attributes),
                           GIT_CONFIG_KEY_1="filter.fixture.clean",
                           GIT_CONFIG_VALUE_1="sed 's/2[.]1[.]2/2.1.9/g'", **out)
        self.assertNotEqual(result.returncode, 0); self.assertIn("Final Git tree", result.stderr)
        self.assertNotIn("gh pr create", self.calls())

if __name__ == "__main__":
    unittest.main()
