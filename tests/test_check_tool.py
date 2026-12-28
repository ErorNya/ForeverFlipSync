"""tools/check.py runs the test files side by side: a failure in any of them must reach its exit code,
because the commit hook and CI read nothing else."""

__import__('_setup')

import contextlib
import importlib.util
import io
import pathlib
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
PASS = 'import unittest\nclass T(unittest.TestCase):\n    def test_a(self): pass\n'


class CheckToolTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location('sync_check_tool', ROOT / 'tools' / 'check.py')
        self.tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.tool)

    def run_files(self, files, pattern='test_*.py'):
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in files.items():
                (pathlib.Path(tmp) / name).write_text(text, encoding='utf-8')
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = self.tool.run_tests(pattern, pathlib.Path(tmp))
        return code, out.getvalue(), err.getvalue()

    def test_every_file_is_counted(self):
        code, out, _ = self.run_files({'test_a.py': PASS, 'test_b.py': PASS})
        self.assertEqual(code, 0)
        self.assertIn('2 tests in 2 files', out)

    def test_one_failing_or_broken_file_fails_the_run(self):
        for text in (PASS.replace('pass', 'self.fail("the reason")'), 'raise RuntimeError("the reason")\n'):
            with self.subTest(text=text):
                code, _, err = self.run_files({'test_a.py': PASS, 'test_b.py': text})
                self.assertEqual(code, 1)
                self.assertIn('the reason', err)

    def test_a_word_that_matches_nothing_is_no_success(self):
        self.assertNotEqual(self.run_files({'test_a.py': PASS}, 'test_*nothing*.py')[0], 0)


if __name__ == '__main__':
    unittest.main()
