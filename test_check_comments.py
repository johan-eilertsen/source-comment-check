import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CHECK = Path(__file__).resolve().with_name("check_comments.py")


class CommentCheckTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        self.env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                        GIT_AUTHOR_NAME="Tester", GIT_COMMITTER_NAME="Tester",
                        GIT_AUTHOR_EMAIL="tester@example.invalid", GIT_COMMITTER_EMAIL="tester@example.invalid")
        self.git("init", "-q")

    def git(self, *args):
        return subprocess.check_output(["git", *args], env=self.env, cwd=self.root, text=True).strip()

    def stage(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        self.git("--literal-pathspecs", "add", "--", path)

    def commit(self):
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def run_check(self, *args, status, directory=None):
        result = subprocess.run([sys.executable, "-B", str(CHECK), *args], cwd=directory or self.root,
                                env=self.env, capture_output=True, text=True)
        self.assertEqual(status, result.returncode, result.stderr)
        return result.stderr

    def run_github_event(self, event, ref, base, head, *, status, directory=None):
        env = dict(self.env, CHECK_SOURCE=str(CHECK.parent), GITHUB_EVENT_NAME=event,
                   GITHUB_REF=ref, BASE=base, HEAD_REVISION=head)
        result = subprocess.run(["bash", CHECK.with_name("check_github_event.sh"), sys.executable],
                                cwd=directory or self.root, env=env, capture_output=True, text=True)
        self.assertEqual(status, result.returncode, result.stderr)
        return result.stderr

    def test_installed_hook_checks_staged_changes_after_reinstallation(self):
        self.env["GIT_CONFIG_GLOBAL"] = str(self.root / ".git" / "test-global.gitconfig")
        installer = CHECK.with_name("install_hook.py")
        for _ in range(2):
            subprocess.run([sys.executable, installer], cwd=self.root, env=self.env,
                           check=True, capture_output=True, text=True)
        self.assertEqual(self.git("hook", "list", "pre-commit").splitlines(), ["source-comment-check"])

        clean = "export const value = 1;\n"
        violation = clean + "// explain the implementation\n"
        self.stage("app.js", clean)
        (self.root / "app.js").write_text(violation, encoding="utf-8")
        accepted = self.commit()
        self.assertEqual(self.git("show", "HEAD:app.js"), clean.strip())

        self.stage("app.js", violation)
        (self.root / "app.js").write_text(clean, encoding="utf-8")
        rejected = subprocess.run(["git", "commit", "-qm", "reject staged comment"], cwd=self.root,
                                  env=self.env, capture_output=True, text=True)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertEqual(rejected.stderr.count("app.js:2:"), 1, rejected.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD"), accepted)

    def test_pull_request_checks_only_the_topic_in_a_shallow_merge(self):
        self.stage("base.js", "export const base = 1; // old on topic\n")
        event_base = self.commit()
        self.git("branch", "topic")
        self.stage("upstream.js", "// already on target\n")
        self.commit()
        self.stage("base.js", "export const base = 2;\n")
        target = self.commit()

        self.git("checkout", "-q", "topic")
        self.stage("topic.js", "export const topic = 1;\n")
        clean = self.commit()
        self.stage("topic.js", "export const topic = 1;\n// new on topic\n")
        violation = self.commit()
        for branch, tip, status in (("clean-merge", clean, 0), ("rejected-merge", violation, 1)):
            with self.subTest(branch=branch), tempfile.TemporaryDirectory() as checkout:
                self.git("checkout", "-qb", branch, target)
                self.git("merge", "-q", "--no-ff", "-m", "Test merge", tip)
                merge = self.git("rev-parse", "HEAD")
                self.git("clone", "-q", "--depth=2", "--branch", branch, self.root.as_uri(), checkout)
                self.assertEqual(set(self.git("-C", checkout, "rev-list", "HEAD").splitlines()),
                                 {merge, target, tip})
                output = self.run_github_event("pull_request", "refs/pull/1/merge", event_base,
                                               merge, status=status, directory=checkout)
                findings = [line.split(": ", 2)[1] for line in output.splitlines()
                            if line.startswith("comment-check: ")]
                self.assertEqual(findings, ["topic.js:2"] if status else [], output)

    def test_push_checks_the_event_range_or_the_whole_new_branch(self):
        self.stage("existing.js", "// already on this branch\n")
        before = self.commit()
        self.stage("app.js", "export const value = 1;\n")
        head = self.commit()

        ref = "refs/heads/feature"
        self.run_github_event("push", ref, before, head, status=0)
        first_push = self.run_github_event("push", ref, "0" * len(head), head, status=1)
        self.assertIn("existing.js:1:", first_push)

        self.stage("app.js", "export const value = 1;\n// added in this push\n")
        self.commit()
        self.stage("other.js", "export const other = 1;\n")
        later = self.commit()
        output = self.run_github_event("push", ref, head, later, status=1)
        self.assertIn("app.js:2:", output)
        self.assertNotIn("existing.js", output)

    def test_unborn_repository_uses_staged_bytes(self):
        self.stage("app.js", "export const label = '// text';\n")
        (self.root / "app.js").write_text("// not staged\n")
        self.run_check("--staged", status=0)
        self.stage("app.js", "// explain the implementation\n")
        (self.root / "app.js").unlink()
        self.assertIn("app.js:1:", self.run_check("--staged", status=1))

    def test_literal_interpreter_input_uses_shell_file_line_numbers(self):
        source = """python3 - "$1" <<'PROGRAM'
value = "# ordinary text"
value += "x"  # noqa: E501
# explain the implementation
PROGRAM
result=$(node - arg 2>/dev/null <<-"SCRIPT"
\tconst sample = "// text";
\t/* explain the choice
\t   in two lines */
\tSCRIPT
)
"""
        self.stage("run.sh", source)
        output = self.run_check("--staged", status=1)
        self.assertEqual([line.split(":")[2] for line in output.splitlines()], ["4", "8"])
        self.commit()
        self.stage("run.sh", "true\n" + source)
        self.run_check("--staged", status=0)
        self.stage("run.sh", source.replace("two lines", "several lines"))
        self.assertIn("run.sh:8:", self.run_check("--staged", status=1))

    def test_script_input_and_regular_heredoc_data_are_distinct(self):
        source = """cat <<'PY'
# literal output
PY
python3 data.py <<'INPUT'
# input data
INPUT
node -e 'process.stdin.resume()' <<'DATA'
// input data
DATA
python3 3<<'VALUE'
# another descriptor
VALUE
node - <<'VALUE' < input.txt
// replaced input
VALUE
python3 - <<PY
# template that the shell expands
PY
"""
        self.stage("run.sh", source)
        self.run_check("--staged", status=0)
        self.stage("run.sh", source.replace("cat <<'PY'", "python3 <<'PY'"))
        self.assertIn("run.sh:2:", self.run_check("--staged", status=1))

    def test_shifted_legacy_comment_and_deletion_pass(self):
        self.stage("src/app.js", "// old comment\nexport const a = 1;\n")
        self.stage("removed.js", "// old comment\n")
        self.commit()
        self.stage("src/app.js", "const b = 2;\n// old comment\nexport const a = 3;\n")
        self.git("rm", "-q", "--", "removed.js")
        self.run_check("--staged", directory=self.root / "src", status=0)

    def test_committed_range_ignores_index_and_working_files(self):
        self.stage("app.js", "// old comment\nexport const a = 1;\n")
        base = self.commit()
        self.stage("app.js", "// old comment\nexport const a = 1;\n// explain a\n")
        head = self.commit()
        self.stage("app.js", "export const a = 1;\n")
        error = self.run_check("--base", base, "--head", head, status=1)
        self.assertIn("app.js:3:", error)
        self.assertNotIn("app.js:1:", error)
        self.run_check("--base", base, "--head", base, status=0)
        self.run_check("--base", base, "--head", "missing-revision", status=2)

    def test_removing_lines_inside_a_multiline_comment_still_edits_it(self):
        self.stage("app.js", "/*\nold text\nother text\n*/\nexport {};\n")
        self.commit()
        self.stage("app.js", "/*\nother text\n*/\nexport {};\n")
        self.assertIn("app.js:1:", self.run_check("--staged", status=1))

    def test_new_comment_previously_inside_string_is_detected(self):
        self.stage("app.js", "const value = `\n// looks like a comment\n`;\n")
        self.commit()
        self.stage("app.js", "const value = 1;\n// looks like a comment\n")
        self.assertIn("app.js:2:", self.run_check("--staged", status=1))

    def test_legacy_inline_comment_on_an_edited_line_is_reported(self):
        self.stage("app.js", "const value = 1; // old comment\n")
        self.commit()
        self.stage("app.js", "const value = 2; // old comment\n")
        self.assertIn("app.js:1:", self.run_check("--staged", status=1))

    def test_renamed_file_keeps_unchanged_comments(self):
        self.stage("app.js", "// old comment\nexport const value = 123;\n")
        self.commit()
        self.git("mv", "app.js", "renamed.js")
        self.run_check("--staged", status=0)
        self.stage("renamed.js", "// old comment\nexport const value = 123;\n// new\n")
        error = self.run_check("--staged", status=1)
        self.assertIn("renamed.js:3:", error)
        self.assertNotIn("renamed.js:1:", error)

    def test_exclusions_come_from_checked_tree_or_index(self):
        self.stage(".gitattributes", "*.min.js linguist-generated\nvendored.js linguist-vendored=true\n")
        base = self.commit()
        self.stage("app.min.js", "// from generator\n")
        self.stage("vendored.js", "// from vendor\n")
        (self.root / ".gitattributes").write_text("")
        self.run_check("--staged", status=0)
        head = self.commit()
        self.stage(".gitattributes", "")
        self.run_check("--base", base, "--head", head, status=0)

    def test_symlink_is_never_followed_and_binary_source_fails_closed(self):
        (self.root / "linked.js").symlink_to("missing-target")
        self.git("add", "--", "linked.js")
        self.run_check("--staged", status=0)
        (self.root / "binary.js").write_bytes(b"\0\xfe\xff")
        self.git("add", "--", "binary.js")
        self.assertIn("binary.js", self.run_check("--staged", status=2))

    def test_documentation_inputs_only_exempt_docblocks_in_marked_files(self):
        self.stage(".gitattributes", "api/*.ts source-comment-documentation\n")
        base = self.commit()
        doc = "/** Returns the public value. */\nexport const value = 1;\n"
        self.stage("api/value.ts", doc)
        self.stage("app.ts", doc)
        (self.root / ".gitattributes").write_text("*.ts source-comment-documentation\n")
        error = self.run_check("--staged", status=1)
        self.assertIn("app.ts:1:", error)
        self.assertNotIn("api/value.ts", error)
        self.stage("app.ts", "export const value = 1;\n")
        self.run_check("--staged", status=0)
        head = self.commit()
        self.stage(".gitattributes", "")
        self.run_check("--base", base, "--head", head, status=0)
        self.stage(".gitattributes", "api/*.ts source-comment-documentation\n")
        self.stage("api/value.ts", doc + "// line explanation\n/* block explanation */\n")
        error = self.run_check("--staged", status=1)
        self.assertIn("api/value.ts:3:", error)
        self.assertIn("api/value.ts:4:", error)

    def test_shebang_change_reclassifies_an_unchanged_data_line(self):
        self.stage("bin/run", "#!/bin/bash\ncat <<'END'\n# becomes code\nEND\n")
        base = self.commit()
        self.stage("bin/run", "#!/usr/bin/env python3\nvalue = 1\n# becomes code\n")
        error = self.run_check("--staged", status=1)
        self.assertIn("bin/run:3:", error)
        head = self.commit()
        self.stage("bin/run", "plain file\n")
        self.assertIn("bin/run:3:", self.run_check("--base", base, "--head", head, status=1))

    def test_unknown_extensionless_and_binary_files_are_not_source(self):
        (self.root / "data").write_bytes(b"\x7fELF\0" + b"\xff" * 20000)
        (self.root / "binary").write_bytes(b"#!/usr/bin/env python3\n" + b"a" * 10000 + b"\0\xff")
        self.git("add", "--", "data", "binary")
        self.stage("script", "#!/usr/bin/awk -f\n# data\n")
        self.run_check("--staged", status=0)
        self.commit()
        self.stage("script", "#!/bin/sh\n# data\n")
        self.assertIn("script:2:", self.run_check("--staged", status=1))

    def test_unusual_filename(self):
        name = "-line\nname.js"
        self.stage(name, "// new comment\n")
        self.stage("::error::file.js", "// new comment\n")
        diagnostic = self.run_check("--staged", status=1)
        self.assertIn("name.js", diagnostic)
        self.assertIn("::error::file.js", diagnostic)
        self.assertFalse(any(line.startswith("::") for line in diagnostic.splitlines()))


if __name__ == "__main__":
    unittest.main()
