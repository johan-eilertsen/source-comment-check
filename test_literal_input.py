import unittest

from comment_policy import prohibited_comments


class LiteralInputTests(unittest.TestCase):
    def assert_findings(self, source, *lines):
        self.assertEqual(list(prohibited_comments("run.sh", source)), [(line, line) for line in lines])

    def test_direct_programs_keep_standard_input(self):
        for command, marker in (("python3 -", "#"), ("node -", "//")):
            for suffix in (" >result 2>errors", " >>result", " 2>&1 | cat", " | cat", " && true",
                           " || false", " value", " 3>log", " 3<<<stuff", ";", " &"):
                with self.subTest(command=command, suffix=suffix):
                    self.assert_findings(f"{command} <<'CODE'{suffix}\n{marker} explanation\nCODE\n", 2)

    def test_data_consumers_and_replaced_input(self):
        for command in ("cat <<'DATA';", "read -r line <<'DATA' &", "python3 <<'DATA' -c 'print(input())'",
                        "python3 <<'DATA' >result script.py", "python3 - <<'DATA' 2>errors <input",
                        "python3 - <<'DATA' <&3", "python3 - <<'DATA' <<<other", "python3 - 3<<'DATA'",
                        "python3 - </dev/null | cat <<'DATA'"):
            with self.subTest(command=command):
                self.assert_findings(f"{command}\n# plain text\nDATA\n# shell comment\n", 4)

    def test_output_without_interpreter_arguments_preserves_input(self):
        for suffix in (">result", ">result;", "2>&1;", ">result &"):
            with self.subTest(suffix=suffix):
                self.assert_findings(f"python3 <<'CODE' {suffix}\n# explanation\nCODE\n", 2)
                self.assert_findings(f"node <<'CODE' {suffix}\n// explanation\nCODE\n", 2)
        self.assert_findings("python3 <<'CODE' 2>&1 | cat <input\n# explanation\nCODE\n", 2)
        self.assert_findings("node <<'CODE' | cat <input\n// explanation\nCODE\n", 2)
        self.assert_findings("cat <<'DATA'; # shell comment\n# plain text\nDATA\n", 1)

    def test_conditional_input_preserves_language_and_shell_lines(self):
        source = (
            "if cat <<'DATA'; then\n# text\nDATA\n"
            "node - <<-'CODE' &\n\t// explanation\n\tCODE\n"
            "fi\n# shell comment\n"
        )
        self.assert_findings(source, 5, 8)

    def test_condition_with_redirects_still_uses_the_correct_consumer(self):
        for suffix in (">out", "2>&1", "| cat", "3<<<stuff"):
            with self.subTest(suffix=suffix):
                self.assert_findings(f"if node - <<'DOC' {suffix}; then\n// text\nDOC\ntrue\nfi\n", 2)
                self.assert_findings(f"if cat <<'DOC' {suffix}; then\n# text\nDOC\ntrue\nfi\n")

    def test_explicit_standard_input_preserves_following_shell_lines(self):
        for redirect in ("0<<'DOC'", "0<< 'DOC'", "00<<'DOC'"):
            with self.subTest(redirect=redirect):
                self.assert_findings(f"python3 - {redirect}\n# explanation\nDOC\n# shell comment\n", 2, 4)
        self.assert_findings("node 0<<-'DOC'\n\t// explanation\n\tDOC\n# shell comment\n", 2, 4)
        self.assert_findings("python3 3<<'DOC'\n# data\nDOC\n# shell comment\n", 4)
        self.assert_findings("cat 0<<'DOC'\n# data\nDOC\n# shell comment\n", 4)

    def test_explicit_input_with_a_command_separator(self):
        self.assert_findings("if node 0<<'DOC'; then\n// explanation\nDOC\ntrue\nfi\n# shell\n", 2, 6)
        self.assert_findings("cat 0<<'DOC' &\n# data\nDOC\nwait\n# shell\n", 5)

    def test_only_the_last_pipeline_command_receives_the_redirect(self):
        self.assert_findings("cat | python3 - <<'DOC'\n# explanation\nDOC\n", 2)
        self.assert_findings("cat | cat | node <<'DOC'\n// explanation\nDOC\n", 2)
        self.assert_findings("cat | python3 file.py <<'DOC'\n# data\nDOC\n")
        self.assert_findings("python3 - | cat <<'DOC'\n# data\nDOC\n")

    def test_a_following_command_cannot_change_the_program_input(self):
        self.assert_findings("python3 0<<'DOC' 2>&1; echo done\n# explanation\nDOC\n# shell\n", 2, 4)
        self.assert_findings("python3 <<'DOC' >out file.py; echo done\n# data\nDOC\n")
        self.assert_findings("node - <<'DOC'; echo done\n// explanation\nDOC\n", 2)
        self.assert_findings("python3 <<'DOC'; cat <file\n# explanation\nDOC\n", 2)
        self.assert_findings("python3 - <<'DOC' <file; echo done\n# data\nDOC\n")
        self.assert_findings("cat <<'DOC'; python3 -\n# data\nDOC\n")

    def test_program_directives_and_templates_remain_exempt(self):
        self.assert_findings(
            "python3 - <<'CODE';\n# noqa: F401\nvalue = '# text'\nCODE\n"
            "python3 - <<EXPANDED\n# $template\nEXPANDED\n"
            "node - <<'JS' >result\nconst text = '// data';\nJS\n"
        )
