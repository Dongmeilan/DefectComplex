from pathlib import Path
import tempfile
import unittest

from defectcomplex.screening import discover_visible_test_methods


TEST_SOURCE = """package demo;
import org.junit.jupiter.api.Test;
class CalculatorTest {
    @Test
    void acceptsPositiveValues() {}

    public void testLegacyZero() {}

    void helper() {}
}
"""


class TestDiscoveryTests(unittest.TestCase):
    def test_discovers_junit_and_legacy_test_methods(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "src/test/java/demo/CalculatorTest.java"
            path.parent.mkdir(parents=True)
            path.write_text(TEST_SOURCE, encoding="utf-8")
            selectors = discover_visible_test_methods(
                root,
                ["src/test/java"],
                ["demo.CalculatorTest"],
            )
        self.assertEqual(
            selectors,
            [
                "demo.CalculatorTest::acceptsPositiveValues",
                "demo.CalculatorTest::testLegacyZero",
            ],
        )


if __name__ == "__main__":
    unittest.main()

