import unittest

from defectcomplex.java_methods import (
    pair_changed_methods,
    replace_fixed_method_with_buggy,
)


BUGGY = """package demo;
class Calculator {
    int adjust(int value) {
        if (value > 0) {
            return value;
        }
        return 0;
    }
}
"""

FIXED = """package demo;
class Calculator {
    int adjust(int value) {
        if (value > 10) {
            int normalized = value - 1;
            normalized = Math.max(normalized, 0);
            return normalized;
        }
        return -1;
    }
}
"""


class JavaMethodTests(unittest.TestCase):
    def test_pairs_changed_method_and_filters_structure_lines(self):
        changes = pair_changed_methods(BUGGY, FIXED, file="src/main/java/demo/Calculator.java")
        self.assertEqual(len(changes), 1)
        change = changes[0]
        self.assertEqual(change.method_id, "Calculator#adjust(int)")
        self.assertEqual(change.pairing, "EXACT")
        self.assertEqual(change.fixed.start_line, 3)
        self.assertTrue(all(line not in change.lexical_effective_lines for line in (8, 10)))

    def test_method_level_reversion_only_replaces_target_method(self):
        change = pair_changed_methods(BUGGY, FIXED, file="Calculator.java")[0]
        isolated = replace_fixed_method_with_buggy(FIXED, change)
        self.assertIn("if (value > 0)", isolated)
        self.assertNotIn("Math.max", isolated)
        self.assertIn("package demo;", isolated)
        self.assertEqual(isolated.count("class Calculator"), 1)


if __name__ == "__main__":
    unittest.main()

