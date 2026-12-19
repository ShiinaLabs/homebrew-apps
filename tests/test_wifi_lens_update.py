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
elif args[:1] == ["api"] and "/collaborators/" in args[1]:
    if os.environ.get("PERMISSION_ERROR"): sys.exit(1)
    print(os.environ.get("WRITER_PERMISSION", "read"))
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
world = Path(os.environ["WORLD"]); tap = world/"tap"
args = sys.argv[1:]
if args[0] == "tap":
    assert args == ["tap", "ShiinaLabs/apps"]
    if not tap.exists():
        # Entirely synthetic repository/CLI; GIT_ALLOW_PROTOCOL=file forbids network.
        subprocess.run(["git", "clone", "-q", str(world/"origin"), str(tap)], check=True)
        remote = os.environ.get("FIXTURE_BREW_REMOTE", "https://github.com/shiinalabs/homebrew-apps")
        subprocess.run(["git", "-C", str(tap), "remote", "set-url", "origin", remote], check=True)
elif args[0] == "--repository": print(tap)
elif args[0] == "trust":
    assert len(args) == 3 and args[1] == "--cask" and args[2].startswith("shiinalabs/apps/")
    origin = subprocess.check_output(["git", "-C", str(tap), "remote", "get-url", "origin"], text=True).strip()
    if origin != "https://github.com/shiinalabs/homebrew-apps":
        sys.exit("Homebrew 6 refuses individual trust for a custom tap remote")
    config = Path(os.environ["XDG_CONFIG_HOME"])
    assert config.parent == Path(os.environ["RUNNER_TEMP"]) and config.is_dir()
    with (config/"trusted-casks").open("a") as f: print(args[2].split("/")[-1], file=f)
    with (world/"calls").open("a") as log: print("brew", *args, file=log)
elif args[0] in ("style", "audit"):
    assert "--tap" not in args and "--cask" in args
    if args[0] == "audit": assert "--strict" in args and "--online" in args
    names = [arg.split("/")[-1] for arg in args[1:] if not arg.startswith("-")]
    approved = (Path(os.environ["XDG_CONFIG_HOME"])/"trusted-casks").read_text().splitlines()
    for name in names:
        assert name in approved
        value = subprocess.check_output(["git", "hash-object", str(tap/"Casks"/(name+".rb"))], text=True).strip()
        with (world/"calls").open("a") as log: print("brew", args[0], value, file=log)
    if os.environ.get("BREW_FAILURE") == args[0]: sys.exit(1)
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
        self.env = dict(os.environ, RUNNER_TEMP=str(w), PATH=str(w/"bin")+":"+os.environ["PATH"], WORLD=str(w),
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
        (self.work/"Casks/kipless.rb").write_text(f'cask "kipless" do\n  version "1.2.1"\n  sha256 "{OLD}"\nend\n')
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

    def audit_pipeline(self, changes=(), event="pull_request", stale=False, same_repo=False, **extra):
        # In a normal PR run only reviewed main is checked out. Its Git database
        # receives a merge ref; the workflow must never execute anything from it.
        base = self.git("rev-parse", "HEAD")
        for path, data in changes:
            f = self.work/path
            if data is None: f.unlink()
            elif isinstance(data, tuple):
                if f.exists(): f.unlink()
                f.symlink_to(data[0])
            else:
                f.parent.mkdir(parents=True, exist_ok=True); f.write_text(data)
        if changes:
            self.git("add", "-A"); self.git("commit", "-qm", "fixture input")
        tested = self.git("rev-parse", "HEAD")
        is_pr = event == "pull_request"
        self.git("push", "-q", "origin", "HEAD:"+("refs/pull/73/merge" if is_pr else "refs/heads/main"))
        checkout = self.world/"audit-checkout"
        self.git("clone", "-q", str(self.world/"origin"), str(checkout))
        self.git("checkout", "--detach", base if is_pr else tested, cwd=checkout)
        audit = json.loads(subprocess.check_output(["ruby", "-ryaml", "-rjson", "-e",
            'puts JSON.generate(YAML.load_file(ARGV.first)["jobs"]["audit"]["steps"])',
            str(ROOT/".github/workflows/audit.yml")], text=True))
        self.assertFalse(audit[0]["with"]["persist-credentials"])
        self.assertIn("refs/heads/main", audit[0]["with"]["ref"])
        env = dict(GITHUB_SHA=("0"*40 if stale else tested), PR_NUMBER=("73" if is_pr else ""),
                   GITHUB_REF=("refs/pull/73/merge" if is_pr else "refs/heads/main"), GITHUB_WORKSPACE=str(checkout),
                   SAME_REPOSITORY=str(same_repo).lower(), GITHUB_ACTOR="maintainer", **extra)
        for step in audit[1:]:
            result = self.run_cmd("bash", "-c", step["run"], cwd=checkout, check=False, **env)
            if result.returncode: break
        return result

    def test_pull_request_audit_only_loads_numeric_updates_from_reviewed_templates(self):
        new = (self.work/CASK).read_text().replace("2.1.1","2.1.2").replace(OLD, NEW)
        result = self.audit_pipeline([(CASK, new), (".rubocop.yml", "# PR-only configuration fixture"),
                                      ("scripts/marker", "PR-only text file")])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.world/"tap"/CASK).read_text(), new)
        self.assertFalse((self.world/"tap/.rubocop.yml").exists())
        self.assertFalse((self.world/"tap/scripts/marker").exists())
        self.assertIn("brew trust --cask shiinalabs/apps/kipless", self.calls())
        self.assertIn("brew trust --cask shiinalabs/apps/wifi-lens", self.calls())
        self.assertEqual(self.calls().count("brew audit "), 2)
        self.assertEqual(self.calls().count("brew style "), 2)
        self.assertFalse(list(self.world.glob("brew-audit.*")))

    def test_pr_definition_change_fails_before_trust(self):
        changed = (self.work/CASK).read_text().replace("end", '  desc "New maintainer wording"\nend')
        result = self.audit_pipeline([(CASK, changed)], WRITER_PERMISSION="admin")
        self.assertNotEqual(result.returncode, 0); self.assertIn("manual review", result.stderr)
        self.assertFalse(self.calls()); self.assertFalse((self.world/"tap").exists())

    def test_pr_symlink_fails_before_trust(self):
        result = self.audit_pipeline([(CASK, ("kipless.rb",))])
        self.assertNotEqual(result.returncode, 0); self.assertIn("manual review", result.stderr)
        self.assertFalse(self.calls())

    def test_new_pr_cask_or_stale_merge_never_passes_as_audited(self):
        result = self.audit_pipeline([("Casks/new-cask.rb", 'cask "new-cask" do\nend\n')])
        self.assertNotEqual(result.returncode, 0); self.assertIn("maintainer", result.stderr)
        shutil.rmtree(self.world/"audit-checkout")
        result = self.audit_pipeline(stale=True)
        self.assertNotEqual(result.returncode, 0); self.assertIn("different commit", result.stderr)
        self.assertFalse(self.calls())

    def test_published_main_audits_legitimate_new_and_changed_definitions(self):
        revised = (self.work/CASK).read_text().replace("end", '  desc "Revised, reviewed wording"\nend')
        result = self.audit_pipeline([(CASK, revised), ("Casks/new-cask.rb", 'cask "new-cask" do\nend\n')], event="push")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.world/"tap"/CASK).read_text(), revised)
        self.assertEqual(self.calls().count("brew audit "), 3)
        self.assertIn("brew trust --cask shiinalabs/apps/new-cask", self.calls())

    def test_verified_writer_can_audit_an_actual_new_cask_on_repository_pr(self):
        value = 'cask "extra" do\n  desc "A maintained cask"\nend\n'
        result = self.audit_pipeline([("Casks/extra.rb", value)], same_repo=True, WRITER_PERMISSION="write")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.world/"tap/Casks/extra.rb").read_text(), value)
        self.assertIn("brew trust --cask shiinalabs/apps/extra", self.calls())
        self.assertEqual(self.calls().count("brew audit "), 3)

    def test_same_repo_but_unverified_writer_cannot_expand_trusted_definitions(self):
        result = self.audit_pipeline([("Casks/unverified.rb", "example")], same_repo=True, PERMISSION_ERROR="1")
        self.assertNotEqual(result.returncode, 0); self.assertIn("limiting this PR", result.stderr)
        self.assertNotIn("brew trust", self.calls()); self.assertFalse((self.world/"tap").exists())

    def test_audit_rejects_noncanonical_origin_before_trusting_any_cask(self):
        result = self.audit_pipeline(FIXTURE_BREW_REMOTE="https://example.invalid/homebrew-apps")
        self.assertNotEqual(result.returncode, 0); self.assertNotIn("brew trust", self.calls())

if __name__ == "__main__":
    unittest.main()
