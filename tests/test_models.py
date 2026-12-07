import unittest

from defectcomplex.models import Gate, MethodChange, MethodScreenResult, MethodSource


class ModelTests(unittest.TestCase):
    def test_method_admission_requires_every_method_gate(self):
        method = MethodSource("A.java", "A", "m", (), False, 1, 2, "void m() {}")
        change = MethodChange("A.java", method, method, [1], [1], [1], "EXACT")
        result = MethodScreenResult("Lang", 1, "A#m()", "A.java", ["BEHAVIORAL_LOCAL_CHANGE"], [Gate("one", True)], change)
        self.assertTrue(result.admitted)
        result.gates.append(Gate.fail("two", "failed"))
        self.assertFalse(result.admitted)


if __name__ == "__main__":
    unittest.main()

