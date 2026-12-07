from pathlib import Path
import shutil
import unittest

from defectcomplex.classification import classify_change
from defectcomplex.java_methods import pair_changed_methods


BUGGY = """package demo;
class Gate {
    boolean accepts(int value) {
        return value > 0;
    }
}
"""

FIXED = """package demo;
class Gate {
    boolean accepts(int value) {
        if (value == 10) {
            return false;
        }
        return value > 0;
    }
}
"""


class ClassificationTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("java"), "Java is required for ChangeDistiller")
    def test_changedistiller_maps_body_change(self):
        root = Path(__file__).resolve().parents[1]
        change = pair_changed_methods(BUGGY, FIXED, file="src/main/java/demo/Gate.java")[0]
        result = classify_change(
            change,
            fixed_file_source=FIXED,
            jar_path=root / "tools/changedistiller-0.0.1-SNAPSHOT-jar-with-dependencies.jar",
            cdmain_dir=root / "tools",
        )
        self.assertIn("BEHAVIORAL_LOCAL_CHANGE", result.categories)
        self.assertFalse(result.nonessential)


if __name__ == "__main__":
    unittest.main()

